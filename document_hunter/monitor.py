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

def scan(url):
    req=urllib.request.Request(url,headers={"User-Agent":"AmericaWatchDocumentHunter/0.1 (public document monitoring)"})
    with urllib.request.urlopen(req,timeout=30) as r:
        body=r.read(8_000_001)
        if len(body)>8_000_000: raise ValueError("response exceeds limit")
        parser=Links()
        parser.feed(body.decode(r.headers.get_content_charset() or "utf-8",errors="replace"))
        hrefs=set(parser.links)
        if body.lstrip().startswith(b"{"):
            data=json.loads(body)
            for item in data.get("results", []):
                for key in ("html_url", "pdf_url", "url"):
                    if isinstance(item.get(key), str): hrefs.add(item[key])
        if body.lstrip().startswith((b"<?xml", b"<rss", b"<feed")):
            root=ET.fromstring(body)
            for el in root.iter():
                if el.tag.split("}")[-1]=="link":
                    href=el.get("href") or el.text
                    if href: hrefs.add(href.strip())
        links=set()
        for href in hrefs:
            link=urllib.parse.urldefrag(urllib.parse.urljoin(r.url,href))[0]
            p=urllib.parse.urlsplit(link)
            if p.scheme=="https" and p.hostname and (p.hostname.endswith(".gov") or p.hostname=="gov"):
                links.add(link)
        if not links: raise ValueError("no government links extracted")
        return sorted(links)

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
                links = scan(endpoint)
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
