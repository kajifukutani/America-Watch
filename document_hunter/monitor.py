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
class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links=set()
    def handle_starttag(self, tag, attrs):
        if tag=="a":
            href=dict(attrs).get("href")
            if href: self.links.add(href)

FALLBACKS = {"SEC": ["https://www.sec.gov/news/pressreleases.rss"], "HHS": ["https://www.hhs.gov/rss/news.xml"], "State Department": ["https://www.state.gov/rss-feed/press-releases/feed/"], "Oversight.gov": ["https://www.oversight.gov/rss.xml"],"DOJ": ["https://www.justice.gov/opa/press-release/rss", "https://www.justice.gov/api/v1/press_releases.json"], "GAO": ["https://www.gao.gov/rss/reports.xml"]}

def government_url(base, href):
    link = urllib.parse.urldefrag(urllib.parse.urljoin(base, href))[0]
    parts = urllib.parse.urlsplit(link)
    if parts.scheme == "https" and parts.hostname and parts.hostname.endswith(".gov"):
        return link
    return None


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

    hrefs = set()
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
        hrefs.update(parser.links)

    entries = {}
    for item in items:
        link = government_url(base, item["url"])
        if link:
            entries.setdefault(link, {
                "title": item["title"],
                "published_at": item["published_at"],
            })
    links = {link for href in hrefs if (link := government_url(base, href))}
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
    known={url for records in endpoints.values() for url in records}
    added=[]
    for url in sorted(set(links)):
        if url not in seen:
            seen[url]={"first_seen":now,"last_seen":now}
            if not baseline and url not in known: added.append(url)
        else:
            seen[url]["last_seen"]=now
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
                if urllib.parse.urlsplit(url).path.lower().endswith((".pdf", ".zip", ".xlsx", ".docx"))
            ],
        }
    report["coverage"] = summarize_coverage(report["sources"])
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(state,indent=2,ensure_ascii=False))
    temp.replace(path)
    print(json.dumps(report,indent=2,ensure_ascii=False))
if __name__=="__main__": run()
