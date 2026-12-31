"""Optional HN LLM recovery. Keep the failed RSS receipt independent."""
from datetime import datetime, timezone
from html import unescape
import json
import re
from urllib.parse import parse_qsl, urlsplit
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import Source
from .fetch import USER_AGENT
from .parse import RawEntry, _clean_excerpt, _clean_text


RSS = "https://hnrss.org/newest?q=LLM"
UPSTREAM = ("https://hn.algolia.com/api/v1/search_by_date?"
            "query=%22LLM%22&restrictSearchableAttributes=title&tags=%28story%2Cpoll%29")
LIMIT = 1_000_000


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _entry(source: Source, hit: dict, now: datetime) -> RawEntry:
    key = hit["objectID"]
    tags = hit["_tags"]
    if (not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", key)
            or (hit.get("story_id") is not None and str(hit["story_id"]) != key)
            or not isinstance(tags, list) or not {"story", "poll"}.intersection(tags)
            or "comment" in tags or f"story_{key}" not in tags):
        raise ValueError("invalid story identity")
    title = _clean_text(unescape(hit["title"]))
    if "llm" not in title.casefold():
        raise ValueError("unexpected title")
    stamp = hit["created_at"]
    published = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if (published > now or type(hit["created_at_i"]) is not int
            or int(published.timestamp()) != hit["created_at_i"]
            or published.strftime("%Y-%m-%dT%H:%M:%SZ") != stamp):
        raise ValueError("invalid publication date")
    comments = f"https://news.ycombinator.com/item?id={key}"
    original = hit.get("url")
    if original is not None and not isinstance(original, str):
        raise ValueError("invalid link")
    url = original or comments
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username is not None or parts.password is not None
            or re.search(r"[\x00-\x20<>]", url)):
        raise ValueError("invalid link")
    if parts.hostname == "news.ycombinator.com" and parts.path == "/item" and url != comments:
        raise ValueError("conflicting story link")
    text = hit.get("story_text")
    if text is not None and not isinstance(text, str):
        raise ValueError("invalid story text")
    if not original and not text and "poll" not in tags:
        raise ValueError("unverified self post")
    if any(type(hit[k]) is not int or hit[k] < 0 for k in ("points", "num_comments")):
        raise ValueError("invalid counts")
    # Mirror HN RSS GetDescription and the normal 200-character projection.
    prefix = unescape(text) if text else f"Article URL: {url}"
    excerpt = _clean_excerpt(
        f"{prefix} Comments URL: {comments} Points: {hit['points']} # Comments: {hit['num_comments']}"
    )
    return RawEntry(source, title, _clean_text(url), published, excerpt)


def parse_upstream(source: Source, data: bytes, now: datetime) -> list[RawEntry]:
    if source.id != "hnrss-llm" or source.url != RSS or len(data) > LIMIT:
        raise ValueError("wrong source or response size")
    payload = json.loads(data)
    pairs = parse_qsl(payload["params"], strict_parsing=True)
    params = dict(pairs)
    expected = dict(parse_qsl(urlsplit(UPSTREAM).query))
    if (len(params) != len(pairs) or payload["query"] != '"LLM"'
            or type(payload["page"]) is not int or payload["page"] != 0
            or type(payload["hitsPerPage"]) is not int or payload["hitsPerPage"] != 20
            or any(params.get(k) != v for k, v in expected.items())
            or set(params) - set(expected) - {"advancedSyntax", "analyticsTags"}):
        raise ValueError("upstream search changed")
    hits = payload["hits"]
    if not isinstance(hits, list) or len(hits) != 20 or len({hit["objectID"] for hit in hits}) != 20:
        raise ValueError("incomplete or duplicate search")
    items = [_entry(source, hit, now) for hit in hits]
    if any(a.published_at < b.published_at for a, b in zip(items, items[1:])):
        raise ValueError("unexpected search order")
    return items


def read_upstream(source: Source, timeout: float) -> list[RawEntry]:
    request = Request(UPSTREAM, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            if (response.status != 200 or response.geturl() != UPSTREAM
                    or response.headers.get_content_type() != "application/json"):
                raise ValueError("unexpected response")
            data = response.read(LIMIT + 1)
    except HTTPError as exc:
        exc.close()
        raise
    return parse_upstream(source, data, datetime.now(timezone.utc))
