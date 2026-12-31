import gzip
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zlib

from pipeline import fetch, run_m1
from pipeline.config import load_sources
from pipeline.normalize import normalize_entry
from pipeline.parse import parse_feed
from pipeline.storage import select_new_items


SOURCES = {source.id: source for source in load_sources(run_m1.DEFAULT_CONFIG)}
DM = SOURCES["google-deepmind-blog"]
AI = SOURCES["arxiv-cs-ai"]
CL = SOURCES["arxiv-cs-cl"]
HN = SOURCES["hnrss-llm"]
EMPTY = b"<rss><channel/></rss>"
FEED = b"""<rss><channel><item><title>Test</title>
<link>https://arxiv.org/abs/2612.00001</link>
<pubDate>Wed, 30 Dec 2026 00:00:00 -0500</pubDate>
<description>sample</description></item></channel></rss>"""


def gateway_error(code=502):
    return HTTPError(HN.url, code, "gateway error", {}, BytesIO())


class SourceRecovery(unittest.TestCase):
    def test_gzip_and_plain_have_identical_rows(self):
        plain = parse_feed(DM, FEED)
        self.assertEqual(parse_feed(DM, gzip.compress(FEED)), plain)
        self.assertEqual(len(plain), 1)

    def test_corrupted_or_excessive_gzip_rejected(self):
        compressed = gzip.compress(FEED)
        bad = (compressed[:-1], compressed + b"junk", compressed[:-8] + b"\0" * 8,
               gzip.compress(b" " * (4 * 1024 * 1024 + 1)))
        for payload in bad:
            with self.subTest(size=len(payload)), self.assertRaises((ValueError, zlib.error)):
                parse_feed(DM, payload)

    def test_arxiv_host_change_preserves_paper_identity_and_date(self):
        self.assertEqual(AI.url, "https://rss.arxiv.org/rss/cs.AI")
        self.assertEqual(CL.url, "https://export.arxiv.org/rss/cs.CL")
        a, b = (parse_feed(s, FEED)[0] for s in (AI, CL))
        first, second = (normalize_entry(r, r.published_at) for r in (a, b))
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.published_at, "2026-12-30T05:00:00Z")
        self.assertEqual(select_new_items([first], {second.id}), [])

    def test_retry_only_one_hn_llm_502(self):
        for src, code, attempts in ((HN, 502, 2), (HN, 403, 1), (AI, 502, 1)):
            with self.subTest(source=src.id, code=code), patch.object(fetch, "sleep"), \
                 patch.object(fetch, "urlopen", side_effect=[gateway_error(code), gateway_error(code)]) as get:
                result = fetch.fetch_source(src, timeout=1, dry_run=False)
                self.assertEqual(get.call_count, attempts)
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.retried_502, attempts == 2)
                self.assertTrue(result.error.startswith(f"HTTP {code}:"))
                self.assertTrue(all(call.args[0].full_url == src.url for call in get.call_args_list))

    def test_manifest_keeps_retry_and_health_separate(self):
        for payload, status, healthy in ((FEED, "success", 1), (EMPTY, "success", 0),
                                         (b"<rss>", "failed", 0)):
            with self.subTest(status=status, healthy=healthy), TemporaryDirectory() as root, \
                 patch.object(run_m1, "ROOT", Path(root)), patch.object(run_m1, "load_sources", return_value=[HN]), \
                 patch.object(run_m1, "git_commit_or_none", return_value=None), patch("builtins.print"), \
                 patch.object(fetch, "sleep"), patch.object(fetch, "urlopen") as get:
                response = get.return_value.__enter__.return_value
                response.read.return_value = payload
                response.headers = {"Content-Type": "application/xml"}
                get.side_effect = [gateway_error(), get.return_value]
                run_m1.main([])
                (path,) = Path(root).glob("data/manifests/*/*.json")
                manifest = json.loads(path.read_text())
                row = manifest["source_results"][0]
                self.assertTrue(row["retried_502"])
                self.assertEqual(row["status"], status)
                self.assertEqual(row["item_count"], healthy)
                self.assertEqual(manifest["source_health"]["healthy_include"], healthy)
                self.assertEqual(manifest["snapshot_item_count"], healthy)

    def test_dry_run_never_retries(self):
        with patch.object(fetch, "urlopen", side_effect=AssertionError):
            self.assertFalse(fetch.fetch_source(HN, timeout=1, dry_run=True).retried_502)
