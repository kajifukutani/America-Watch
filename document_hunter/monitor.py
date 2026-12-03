import argparse
import http.client
import re
import time
import json, hashlib, urllib.request, urllib.parse, datetime, pathlib
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

DOJ_EPSTEIN_URL = "https://www.justice.gov/epstein/doj-disclosures"
HOUSE_EPSTEIN_URL = "https://oversight.house.gov/?s=Epstein"
NARA_UAP_URL = "https://www.archives.gov/research/topics/uaps/rg-615"

CDC_MMWR_URL = "https://www.cdc.gov/mmwr/"
CDC_MMWR_PUBMED_URL = (
    "https://pubmed.ncbi.nlm.nih.gov/?term=%22MMWR+Morb+Mortal+Wkly+Rep%22%5Bjour%5D&sort=date"
)

PRIMARY_SOURCES = {
 "CDC":CDC_MMWR_URL,
 "FBI Vault":"https://vault.fbi.gov/recently-added",
 "CIA Reading Room":"https://www.cia.gov/readingroom/",
 "National Archives":"https://www.archives.gov/press/press-releases",
 "National Archives (UAP)":NARA_UAP_URL,
 "SEC":"https://www.sec.gov/newsroom/press-releases",
 "GAO":"https://www.gao.gov/reports-testimonies",
 "DOJ":"https://www.justice.gov/news",
 "DOJ (Epstein)":DOJ_EPSTEIN_URL,
 "Federal Register":"https://www.federalregister.gov/api/v1/documents.json?per_page=100&order=newest",
 "House Oversight":"https://oversight.house.gov/",
 "House Oversight (Epstein)":HOUSE_EPSTEIN_URL,
 "White House":"https://www.whitehouse.gov/briefings-statements/",
}

SOURCES = {
    **PRIMARY_SOURCES,
 "Oversight.gov":"https://www.oversight.gov/reports",
 "USASpending":"https://www.usaspending.gov/",
 "Congress.gov":"https://www.congress.gov/",
 "HHS":"https://www.hhs.gov/press-room/index.html",
 "State Department":"https://www.state.gov/press-releases/",
 "USAID":"https://www.usaid.gov/",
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


FALLBACKS = {"CDC": [CDC_MMWR_PUBMED_URL], "SEC": ["https://www.sec.gov/news/pressreleases.rss"], "HHS": ["https://www.hhs.gov/rss/news.xml"], "State Department": ["https://www.state.gov/rss-feed/press-releases/feed/"], "Oversight.gov": ["https://www.oversight.gov/rss.xml"],"DOJ": ["https://www.justice.gov/opa/press-release/rss", "https://www.justice.gov/api/v1/press_releases.json"], "GAO": ["https://www.gao.gov/rss/reports.xml"]}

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


def document_id(url):
    canonical_url = government_url("", url)
    if canonical_url is None:
        raise ValueError("expected an HTTPS government document URL")
    return "url-sha256:" + hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()


def record_documents(source, agency, endpoint, urls, entries, now):
    documents = source.setdefault("documents", {})
    first_seen = {}
    for observations in source["endpoints"].values():
        for observed_url, observation in observations.items():
            url = government_url("", observed_url)
            if url in urls:
                stamp = observation["first_seen"]
                first_seen[url] = min(first_seen.get(url, stamp), stamp)

    ids = {}
    for url in sorted(urls):
        identifier = document_id(url)
        ids[url] = identifier
        record = documents.setdefault(identifier, {
            "document_id": identifier,
            "agency": agency,
            "document_url": url,
            "title": None,
            "published_at": None,
            "document_type": None,
            "content_hash": None,
            "importance": None,
            "verification_status": "unverified",
            "publication_status": "unpublished",
        })
        record["source_url"] = endpoint
        record["first_seen_at"] = min(
            record.get("first_seen_at", now), first_seen.get(url, now)
        )
        record["last_seen_at"] = now
        metadata = entries.get(url, {})
        for field in ("title", "published_at"):
            if metadata.get(field):
                record[field] = metadata[field]
        if has_document_suffix(url):
            record["document_type"] = pathlib.PurePosixPath(
                urllib.parse.urlsplit(url).path
            ).suffix.lower()[1:]
        digest = source.get("document_hashes", {}).get(url, {}).get("sha256")
        if digest:
            if record["content_hash"] and record["content_hash"] != digest:
                record["verification_status"] = "unverified"
            record["content_hash"] = digest
    return ids


def cdc_mmwr_report_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.netloc != "www.cdc.gov" or not re.fullmatch(
        r"/mmwr/volumes/\d+/(wr|rr|ss|su)/[a-z]+[0-9]+[a-z][0-9]+\.html?", parts.path
    ):
        return None
    query = "&".join(part for part in parts.query.split("&") if part.split("=", 1)[0] != "s_cid")
    return urllib.parse.urlunsplit(parts._replace(query=query))


def epstein_index_entry(source, url, title):
    parts = urllib.parse.urlsplit(url)
    if source == DOJ_EPSTEIN_URL and parts.netloc == "www.justice.gov":
        collection = re.fullmatch(r"/epstein/doj-disclosures/data-set-(\d+)-files/?", parts.path)
        if collection:
            title = f"DOJ Epstein Library — Data Set {collection[1]}"
        elif not (
            (parts.path.startswith("/opa/pr/") and "epstein" in parts.path)
            or ("letter to congress" in (title or "").lower()
                and (re.fullmatch(r"/opa/media/\d+/dl", parts.path)
                     or parts.path == "/letter-to-congress.pdf"))
        ):
            return None
    elif source == HOUSE_EPSTEIN_URL and parts.netloc == "oversight.house.gov":
        if not title or not re.fullmatch(r"/(?:release|report)/[^/]+/?", parts.path):
            return None
    else:
        return None
    return {
        "url": urllib.parse.urlunsplit(parts._replace(query="")),
        "title": title,
        "published_at": None,
        "is_report": True,
    }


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
            if url in (DOJ_EPSTEIN_URL, HOUSE_EPSTEIN_URL):
                record = epstein_index_entry(url, link, title)
                if record:
                    items.append(record)
                continue
            if url == NARA_UAP_URL:
                parts = urllib.parse.urlsplit(link)
                if parts.netloc == "catalog.archives.gov" and re.fullmatch(r"/id/[0-9]+/?", parts.path):
                    link = urllib.parse.urlunsplit(parts._replace(path=parts.path.rstrip("/"), query=""))
                    if title and title.startswith("National Archives Identifier"):
                        title = None
                    items.append({"url": link, "title": title, "published_at": None,
                                  "is_report": True})
                continue
            if url == CDC_MMWR_PUBMED_URL:
                parts = urllib.parse.urlsplit(link)
                if title and parts.netloc == "pubmed.ncbi.nlm.nih.gov" and re.fullmatch(
                    r"/[0-9]+/", parts.path
                ):
                    items.append({"url": link, "title": title, "published_at": None,
                                  "is_report": True})
                continue
            if url == CDC_MMWR_URL:
                link = cdc_mmwr_report_url(link)
                if link:
                    items.append({"url": link, "title": title, "published_at": None,
                                  "is_report": True})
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

MAX_DOCUMENT_BYTES = 5_000_000
MAX_DOCUMENT_CHECKS = 12
DOCUMENT_TIMEOUT = 5


class GovernmentRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not government_url(req.full_url, newurl):
            raise ValueError("document redirect leaves HTTPS government domains")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def document_hash(url):
    if not government_url("", url):
        raise ValueError("unsupported document URL")
    request = urllib.request.Request(url, headers={
        "User-Agent": "AmericaWatchDocumentHunter/0.1 (public document monitoring)",
        "Accept-Encoding": "identity",
    })
    opener = urllib.request.build_opener(GovernmentRedirect())
    deadline = time.monotonic() + DOCUMENT_TIMEOUT
    digest = hashlib.sha256()
    size = 0
    prefix = bytearray()
    with opener.open(request, timeout=DOCUMENT_TIMEOUT) as response:
        if (response.status != 200 or response.headers.get("Content-Range")
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
            raise ValueError("document response is partial or encoded")
        length = response.headers.get("Content-Length")
        expected = int(length) if length is not None else None
        if expected is not None and not 0 < expected <= MAX_DOCUMENT_BYTES:
            raise ValueError("document exceeds size limit or is empty")
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("document download exceeded time budget")
            chunk = response.read1(min(65_536, MAX_DOCUMENT_BYTES - size + 1))
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_DOCUMENT_BYTES:
                raise ValueError("document exceeds size limit")
            digest.update(chunk)
            prefix.extend(chunk[:max(0, 5 - len(prefix))])
        if expected is not None and size != expected:
            raise ValueError("incomplete document")
    if not prefix.startswith((b"%PDF-", b"PK\x03\x04", b"PK\x05\x06")):
        raise ValueError("response does not have a PDF or ZIP signature")
    return digest.hexdigest()


def check_documents(state, candidates, now):
    pending = []
    for name, urls in candidates.items():
        for url in urls:
            previous = state[name].get("document_hashes", {}).get(url, {})
            pending.append((previous.get("last_attempt_at", ""), name, url))

    checks = []
    for _, name, url in sorted(pending)[:MAX_DOCUMENT_CHECKS]:
        history = state[name].setdefault("document_hashes", {})
        record = history.setdefault(url, {})
        record["last_attempt_at"] = now
        check = {"agency": name, "url": url, "document_id": document_id(url)}
        try:
            current = document_hash(url)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            checks.append({**check, "status": "error", "error": str(exc)})
            continue

        previous = record.get("sha256")
        status = "baseline"
        if previous is not None:
            status = "unchanged" if previous == current else "changed"
        record.update(sha256=current, last_verified_at=now)
        checks.append({**check, "status": status, "sha256": current,
                       "previous_sha256": previous})
    return {"checks": checks, "deferred": len(pending) - len(checks)}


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


def run(sources=None):
    if sources is None:
        sources = SOURCES
    path=pathlib.Path("document_hunter/state.json")
    state=json.loads(path.read_text()) if path.exists() else {}
    report={"checked_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),"sources":{}}
    candidates = {}
    observed_metadata = {}
    report["out_of_scope_sources"] = sorted(set(SOURCES) - set(sources))
    for name, url in sources.items():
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
        candidates[name] = {
            link for link in links
            if has_document_suffix(link) or entries.get(link, {}).get("is_document")
        }
        observed_metadata[name] = entries
        report["sources"][name] = {
            "status": "baseline" if baseline else "ok",
            "endpoint": endpoint,
            "prior_errors": errors,
            "previous_success_at": previous_success,
            "last_success_at": report["checked_at"],
            "link_count": len(links),
            "new_entry_metadata": {url: entries[url] for url in added if url in entries},
            "new_links": added,
            "document_candidates": [url for url in added if url in candidates[name]],
        }
    report["document_checks"] = check_documents(state, candidates, report["checked_at"])
    for name, urls in candidates.items():
        urls = urls | {
            url for url, metadata in observed_metadata[name].items() if metadata.get("is_report")
        }
        if not urls:
            continue
        source_report = report["sources"][name]
        ids = record_documents(
            state[name], name, source_report["endpoint"], urls,
            observed_metadata[name], report["checked_at"],
        )
        source_report["observed_document_count"] = len(ids)
        source_report["new_document_ids"] = [
            ids[url] for url in source_report["new_links"] if url in ids
        ]
    report["coverage"] = summarize_coverage(report["sources"])
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(state,indent=2,ensure_ascii=False))
    temp.replace(path)
    print(json.dumps(report,indent=2,ensure_ascii=False))
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--document-id", metavar="URL", help="print the shared ID for a document URL")
    parser.add_argument("--primary-only", action="store_true", help="scan the sources selected for hourly monitoring")
    args = parser.parse_args()
    if args.document_id is None:
        run(PRIMARY_SOURCES if args.primary_only else SOURCES)
    else:
        try:
            print(document_id(args.document_id))
        except ValueError as exc:
            parser.error(str(exc))
