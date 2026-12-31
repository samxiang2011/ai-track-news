from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from pipeline import fetch, hn_upstream as alt, run_m1
from pipeline.config import load_sources
from pipeline.normalize import normalize_entry


HN = next(s for s in load_sources(run_m1.DEFAULT_CONFIG) if s.id == "hnrss-llm")
NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)


def fixture():
    hits = []
    for n in range(20):
        key = str(1000 + n)
        stamp = datetime(2026, 12, 30, 23, 59 - n, tzinfo=timezone.utc)
        hits.append(dict(objectID=key, _tags=["story", "story_" + key], title="LLM " + key,
                         url="https://example.org/" + key, created_at=stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
                         created_at_i=int(stamp.timestamp()), points=1, num_comments=0))
    del hits[0]["url"]
    hits[0]["story_text"] = "A self post"
    return dict(query='"LLM"', page=0, hitsPerPage=20, params=urlsplit(alt.UPSTREAM).query, hits=hits)


def parse(payload):
    return alt.parse_upstream(HN, json.dumps(payload).encode(), NOW)


def http(code):
    return HTTPError(HN.url, code, "error", {}, BytesIO())


class HNUpstream(unittest.TestCase):
    def test_self_and_article_links(self):
        rows = parse(fixture())
        self.assertEqual(rows[0].url, "https://news.ycombinator.com/item?id=1000")
        self.assertEqual(rows[1].url, "https://example.org/1001")
        self.assertEqual(rows[0].published_at.isoformat(), "2026-12-30T23:59:00+00:00")
        self.assertTrue(rows[0].excerpt.startswith("A self post Comments URL:"))
        self.assertTrue(rows[1].excerpt.startswith("Article URL:"))
        self.assertEqual(len({normalize_entry(r, NOW).id for r in rows}), 20)

    def test_reject_wrong_query_and_incomplete_page(self):
        for change in (dict(query="AI"), dict(page=1), dict(hitsPerPage=21),
                       dict(params="query=LLM"), dict(hits=fixture()["hits"][:19])):
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                parse(dict(fixture(), **change))

    def test_reject_single_bad_item_and_misordered_page(self):
        for change in (dict(title="AI"), dict(objectID="1000"), dict(story_id=1000),
                       dict(_tags=["comment", "story_1001"]), dict(created_at_i=1),
                       dict(created_at="2027-01-01T00:00:00Z"), dict(url="file:///tmp/x"),
                       dict(url="https://news.ycombinator.com/item?id=999")):
            payload = fixture()
            payload["hits"][1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse(payload)
        payload = fixture()
        payload["hits"].reverse()
        with self.assertRaises(ValueError):
            parse(payload)

    def test_failed_response_closes_without_retry(self):
        with patch.object(alt, "build_opener") as opener:
            response = opener.return_value.open.return_value
            response.__enter__.return_value.status = 200
            response.__enter__.return_value.geturl.return_value = alt.UPSTREAM
            response.__enter__.return_value.headers.get_content_type.return_value = "application/json"
            response.__enter__.return_value.read.return_value = b"{"
            with self.assertRaises(ValueError):
                alt.read_upstream(HN, 1)
            response.__exit__.assert_called_once()
            opener.return_value.open.assert_called_once()

    def test_only_double_502_with_explicit_opt_in(self):
        for codes, enabled, expected in (([502, 502], True, 1), ([502, 403], True, 0),
                                          ([403], True, 0), ([502, 502], False, 0)):
            with self.subTest(codes=codes, enabled=enabled), TemporaryDirectory() as root, \
                 patch.object(run_m1, "ROOT", Path(root)), patch.object(run_m1, "load_sources", return_value=[HN]), \
                 patch.object(run_m1, "git_commit_or_none", return_value=None), patch("builtins.print"), \
                 patch.object(fetch, "sleep"), patch.object(fetch, "urlopen", side_effect=list(map(http, codes))) as rss, \
                 patch.object(alt, "read_upstream", side_effect=TimeoutError) as upstream:
                run_m1.main(["--hn-llm-upstream"] if enabled else [])
                self.assertEqual(rss.call_count, len(codes))
                self.assertEqual(upstream.call_count, expected)
                (path,) = Path(root).glob("data/manifests/*/*.json")
                manifest = json.loads(path.read_text())
                row = manifest["source_results"][0]
                self.assertEqual(row["status"], "failed")
                self.assertEqual(manifest["snapshot_item_count"], 0)
                self.assertEqual(manifest["source_health"]["healthy_include"], 0)
                if expected:
                    self.assertEqual(row["fallback"]["status"], "failed")
                    self.assertEqual(row["fallback"]["error"], "TimeoutError")

    def test_primary_failure_and_recovery_kept_separate_across_runs(self):
        with TemporaryDirectory() as root, patch.object(run_m1, "ROOT", Path(root)), \
             patch.object(run_m1, "load_sources", return_value=[HN]), \
             patch.object(run_m1, "git_commit_or_none", return_value=None), patch("builtins.print"), \
             patch.object(run_m1, "_run_id", side_effect=["one-live", "two-live"]), \
             patch.object(fetch, "sleep"), patch.object(fetch, "urlopen", side_effect=[http(502) for _ in range(4)]), \
             patch.object(alt, "read_upstream", return_value=parse(fixture())) as upstream:
            for _ in range(2):
                run_m1.main(["--hn-llm-upstream", "--max-items-per-source", "3"])
            self.assertEqual(upstream.call_count, 2)
            paths = sorted(Path(root).glob("data/manifests/*/*.json"))
            first, second = [json.loads(p.read_text()) for p in paths]
            self.assertEqual([first["snapshot_item_count"], second["snapshot_item_count"]], [3, 0])
            for manifest in (first, second):
                row = manifest["source_results"][0]
                self.assertEqual((row["status"], row["item_count"]), ("failed", 0))
                self.assertTrue(row["error"].startswith("HTTP 502:"))
                self.assertTrue(row["retried_502"])
                self.assertEqual((row["fallback"]["status"], row["fallback"]["item_count"]), ("success", 3))
                self.assertEqual(manifest["source_health"]["healthy_include"], 0)
