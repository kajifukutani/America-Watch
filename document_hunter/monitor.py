import http.client
import json, hashlib, urllib.request, urllib.parse, datetime, pathlib
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

SOURCES = {
 "FBI Vault":"https://vault.fbi.gov/recently-added",
 "CIA Reading Room":"https://www.cia.gov/readingroom/",
 "National Archives":"https://www.archives.gov/press/press-releases",
 "Oversight.gov":"https://www.oversight.gov/reports",
 "USASpending":"https://www.usaspending.gov/",
 "Congress.gov":"https://www.congress.gov/",
 "SEC":"https://www.sec.gov/newsroom/press-releases",
 "HHS":"https://www.hhs.gov/press-room/index.html",
 "State Department":"https://www.state.gov/press-releases/",
 "USAID":"https://www.usaid.gov/",
 "GAO":"https://www.gao.gov/reports-testimonies",
 "DOJ":"https://www.justice.gov/news",
 "Federal Register":"https://www.federalregister.gov/api/v1/documents.json?per_page=100&order=newest",
 "House Oversight":"https://oversight.house.gov/",
 "White House":"https://www.whitehouse.gov/briefings-statements/",
}


DOCUMENT_SUFFIXES = (".pdf", ".zip", ".xlsx", ".docx")
DOCUMENT_MEDIA_TYPES = {
    "application/pdf",
    "application/zip",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
NAVIGATION_TAGS = {"nav", "footer"}


def has_document_suffix(url):
    return urllib.parse.urlsplit(url).path.lower().endswith(DOCUMENT_SUFFIXES)


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []
        self.navigation_depth = 0
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        if tag in NAVIGATION_TAGS:
            self.navigation_depth += 1
        if tag != "a":
            return
        self.finish_anchor()
        attrs = dict(attrs)
        href = (attrs.get("href") or "").strip()
        if href and not href.startswith("#"):
            self.anchor = (href, attrs, self.navigation_depth > 0, [])

    def handle_data(self, data):
        if self.anchor:
            self.anchor[3].append(data)

    def handle_endtag(self, tag):
        if tag == "a":
            self.finish_anchor()
        if tag in NAVIGATION_TAGS:
            self.finish_anchor()
            self.navigation_depth = max(0, self.navigation_depth - 1)

    def finish_anchor(self):
        if not self.anchor:
            return
        href, attrs, in_navigation, text = self.anchor
        self.anchor = None
        media_type = (attrs.get("type") or "").partition(";")[0].strip().lower()
        is_document = "download" in attrs or media_type in DOCUMENT_MEDIA_TYPES
        self.items.append((href, " ".join("".join(text).split()) or None,
                           in_navigation, is_document))


FALLBACKS = {"SEC": ["https://www.sec.gov/news/pressreleases.rss"], "HHS": ["https://www.hhs.gov/rss/news.xml"], "State Department": ["https://www.state.gov/rss-feed/press-releases/feed/"], "Oversight.gov": ["https://www.oversight.gov/rss.xml"],"DOJ": ["https://www.justice.gov/opa/press-release/rss", "https://www.justice.gov/api/v1/press_releases.json"], "GAO": ["https://www.gao.gov/rss/reports.xml"]}

def government_url(base, href):
    try:
        parts = urllib.parse.urlsplit(urllib.parse.urljoin(base, href))
        hostname, port = parts.hostname, parts.port
    except ValueError:
        return None
    if (parts.scheme != "https" or not hostname or not hostname.endswith(".gov")
            or parts.username is not None):
        return None
    authority = hostname if port in (None, 443) else f"{hostname}:{port}"
    return urllib.parse.urlunsplit(("https", authority, parts.path or "/", parts.query, ""))


def feed_items(root):
    for item in root.iter():
        if item.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        fields = {}
        for element in item:
            key = element.tag.rsplit("}", 1)[-1]
            if key == "link" and element.get("rel", "alternate") != "alternate":
                continue
            value = element.get("href") if key == "link" else None
            value = value or element.text
            if value and value.strip():
                fields.setdefault(key, value.strip())
        if "link" in fields:
            yield {
                "url": fields["link"],
                "title": fields.get("title"),
                "published_at": fields.get("pubDate") or fields.get("published"),
            }


def scan(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": "AmericaWatchDocumentHunter/0.1 (public document monitoring)"}
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        body = response.read(8_000_001)
        if len(body) > 8_000_000:
            raise ValueError("response exceeds limit")
        base = response.url
        encoding = response.headers.get_content_charset() or "utf-8"

    links = set()
    items = []
    if body.lstrip().startswith(b"{"):
        for item in json.loads(body).get("results", []):
            for key in ("html_url", "pdf_url", "url"):
                if isinstance(item.get(key), str) and item[key].strip():
                    items.append({
                        "url": item[key],
                        "title": item.get("title"),
                        "published_at": item.get("publication_date") or item.get("date"),
                    })
    elif body.lstrip().startswith((b"<?xml", b"<rss", b"<feed")):
        items.extend(feed_items(ET.fromstring(body)))
    else:
        parser = Links()
        parser.feed(body.decode(encoding, errors="replace"))
        parser.close()
        parser.finish_anchor()
        page_url = government_url(base, base)
        for href, title, in_navigation, is_document in parser.items:
            link = government_url(base, href)
            if not link or link == page_url:
                continue
            is_document = is_document or has_document_suffix(link)
            if in_navigation and not is_document:
                continue
            links.add(link)
            if is_document:
                items.append({"url": link, "title": title, "published_at": None,
                              "is_document": True})

    entries = {}
    for item in items:
        link = government_url(base, item["url"])
        if link:
            metadata = {key: value for key, value in item.items() if key != "url"}
            if link not in entries or (metadata["title"] and not entries[link]["title"]):
                entries[link] = metadata
    links.update(entries)
    if not links:
        raise ValueError("no government links extracted")
    return sorted(links), entries


def record_links(state, name, endpoint, links, now):
    # Keep history even when a link disappears from a rolling feed.
    source=state.setdefault(name, {"endpoints": {}})
    endpoints=source["endpoints"]
    baseline=endpoint not in endpoints
    seen=endpoints.setdefault(endpoint,{})
    known = {government_url("", url) or url for records in endpoints.values() for url in records}
    aliases = {}
    for old_url in seen:
        aliases.setdefault(government_url("", old_url) or old_url, []).append(old_url)

    added = []
    for url in sorted({government_url("", link) or link for link in links}):
        previous = aliases.get(url, [])
        if previous:
            first_seen = min(seen[old_url]["first_seen"] for old_url in previous)
            for old_url in previous:
                del seen[old_url]
        else:
            first_seen = now
            if not baseline and url not in known:
                added.append(url)
        seen[url] = {"first_seen": first_seen, "last_seen": now}
    return baseline, added

def summarize_coverage(sources):
    failed = [name for name, result in sources.items() if result["status"] == "error"]
    total = len(sources)
    succeeded = total - len(failed)
    status = "FAIL"
    if succeeded:
        status = "DEGRADED" if failed else "OK"
    return {
        "status": status,
        "succeeded": succeeded,
        "failed": len(failed),
        "total": total,
        "success_percent": round(100 * succeeded / total, 2) if total else 0,
        "follow_up_sources": failed,
    }


def run():
    path=pathlib.Path("document_hunter/state.json")
    state=json.loads(path.read_text()) if path.exists() else {}
    report={"checked_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),"sources":{}}
    for name, url in SOURCES.items():
        previous_success = max(
            (record["last_seen"]
             for records in state.get(name, {}).get("endpoints", {}).values()
             for record in records.values()),
            default=None,
        )
        errors = []
        for endpoint in [url] + FALLBACKS.get(name, []):
            try:
                links, entries = scan(endpoint)
                break
            except (OSError, ValueError, ET.ParseError, http.client.HTTPException) as exc:
                errors.append(f"{endpoint}: {exc}")
        else:
            report["sources"][name] = {
                "status": "error",
                "error": "; ".join(errors),
                "previous_success_at": previous_success,
                "last_success_at": previous_success,
            }
            continue
        baseline, added = record_links(state, name, endpoint, links, report["checked_at"])
        report["sources"][name] = {
            "status": "baseline" if baseline else "ok",
            "endpoint": endpoint,
            "prior_errors": errors,
            "previous_success_at": previous_success,
            "last_success_at": report["checked_at"],
            "link_count": len(links),
            "new_entry_metadata": {url: entries[url] for url in added if url in entries},
            "new_links": added,
            "document_candidates": [
                url for url in added
                if has_document_suffix(url) or entries.get(url, {}).get("is_document")
            ],
        }
    report["coverage"] = summarize_coverage(report["sources"])
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(state,indent=2,ensure_ascii=False))
    temp.replace(path)
    print(json.dumps(report,indent=2,ensure_ascii=False))
if __name__=="__main__": run()
