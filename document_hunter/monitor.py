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

def run():
    path=pathlib.Path("document_hunter/state.json")
    state=json.loads(path.read_text()) if path.exists() else {}
    report={"checked_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),"sources":{}}
    for name,url in SOURCES.items():
        try:
            errors=[]
            for endpoint in [url]+FALLBACKS.get(name,[]):
                try:
                    links=scan(endpoint)
                    break
                except Exception as e:
                    errors.append(f"{endpoint}: {e}")
            else:
                raise ValueError("; ".join(errors))
            old=state.get(name)
            added=sorted(set(links)-set(old)) if old is not None else []
            report["sources"][name]={"status":"baseline" if old is None else "ok","endpoint":endpoint,"prior_errors":errors,"link_count":len(links),"new_links":added,"document_candidates":[x for x in added if urllib.parse.urlsplit(x).path.lower().endswith((".pdf",".zip",".xlsx",".docx"))]}
            state[name]=links
        except Exception as e:
            report["sources"][name]={"status":"error","error":str(e)}
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(state,indent=2,ensure_ascii=False))
    print(json.dumps(report,indent=2,ensure_ascii=False))
if __name__=="__main__": run()
