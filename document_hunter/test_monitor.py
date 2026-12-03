import unittest
from monitor import document_id, record_documents, record_links, scan, summarize_coverage

class HistoryTests(unittest.TestCase):
    def test_baseline_and_reappearance(self):
        s={}
        self.assertEqual(record_links(s,"A","rss",["a"],"1"),(True,[]))
        self.assertEqual(record_links(s,"A","rss",["b"],"2"),(False,["b"]))
        self.assertEqual(record_links(s,"A","rss",["a","b"],"3"),(False,[]))
        self.assertEqual(s["A"]["endpoints"]["rss"]["a"],{"first_seen":"1","last_seen":"3"})
    def test_endpoint_switch(self):
        s={}
        record_links(s,"A","rss",["a"],"1")
        self.assertEqual(record_links(s,"A","api",["b"],"2"),(True,[]))
        self.assertEqual(record_links(s,"A","api",["a","b","c"],"3"),(False,["c"]))

    def test_legacy_url_aliases_keep_history_and_do_not_emit_duplicates(self):
        endpoint = "https://example.gov/"
        url = "https://example.gov/report?id=1"
        state = {"A": {"endpoints": {
            endpoint: {
                "https://EXAMPLE.gov:443/report?id=1": {"first_seen": "1", "last_seen": "2"},
                url: {"first_seen": "2", "last_seen": "2"},
            },
            "rss": {
                "https://EXAMPLE.gov/report?id=2": {"first_seen": "1", "last_seen": "2"}
            },
        }}}
        self.assertEqual(record_links(state, "A", endpoint, [
            url, url + "#page=2", "https://example.gov/report?id=2",
            "https://example.gov/report?id=3",
        ], "3"), (False, ["https://example.gov/report?id=3"]))
        seen = state["A"]["endpoints"][endpoint]
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[url], {"first_seen": "1", "last_seen": "3"})

    def test_failed_scan_preserves_history(self):
        import json
        import tempfile
        import os
        from pathlib import Path
        from unittest.mock import patch
        import monitor
        with tempfile.TemporaryDirectory() as directory:
            old=os.getcwd()
            try:
                os.chdir(directory)
                p=Path("document_hunter/state.json")
                p.parent.mkdir()
                state={}
                record_links(state,"A","https://example.gov/",["https://example.gov/a.pdf"],"1")
                p.write_text(json.dumps(state))
                with patch.object(monitor,"SOURCES",{"A":"https://example.gov/"}), patch.object(monitor,"scan",side_effect=OSError("offline")), patch("builtins.print") as output:
                    monitor.run()
                self.assertEqual(json.loads(p.read_text()),state)
                report = json.loads(output.call_args.args[0])
                self.assertEqual(report["sources"]["A"]["last_success_at"], "1")
                self.assertIn("offline", report["sources"]["A"]["error"])
                self.assertEqual(report["coverage"]["status"], "FAIL")
            finally:
                os.chdir(old)

class DocumentRecordTests(unittest.TestCase):
    def test_id_is_shared_by_url_aliases_and_preserves_query_identity(self):
        url = "https://example.gov/report.pdf"
        self.assertEqual(document_id(url), document_id("https://EXAMPLE.gov:443/report.pdf#page=2"))
        self.assertNotEqual(document_id(url + "?version=1"), document_id(url + "?version=2"))
        with self.assertRaises(ValueError):
            document_id("https://example.com/report.pdf")

    def test_record_carries_metadata_and_legacy_history_between_endpoints(self):
        url = "https://example.gov/report.pdf"
        state = {}
        record_links(state, "A", "rss", [url], "1")
        record_links(state, "A", "api", [url], "2")
        source = state["A"]
        source["document_hashes"] = {url: {"sha256": "old-digest"}}
        ids = record_documents(source, "A", "api", {url}, {
            url: {"title": "Audit", "published_at": "2026-12-02"},
        }, "2")
        record = source["documents"][ids[url]]
        self.assertEqual(record["first_seen_at"], "1")
        self.assertEqual(record["last_seen_at"], "2")
        self.assertEqual(record["content_hash"], "old-digest")
        self.assertEqual(record["verification_status"], "unverified")
        record.update(verification_status="verified", publication_status="published")
        record_documents(source, "A", "rss", {url}, {}, "3")
        self.assertEqual(record["verification_status"], "verified")
        source["document_hashes"][url]["sha256"] = "new-digest"
        record_documents(source, "A", "rss", {url}, {}, "4")
        self.assertEqual(len(source["documents"]), 1)
        self.assertEqual(record["title"], "Audit")
        self.assertEqual(record["published_at"], "2026-12-02")
        self.assertEqual(record["source_url"], "rss")
        self.assertEqual(record["content_hash"], "new-digest")
        self.assertEqual(record["verification_status"], "unverified")
        self.assertEqual(record["publication_status"], "published")


class StructuredSourceTests(unittest.TestCase):
    def test_rss_uses_item_links_and_keeps_missing_publication_date_unknown(self):
        from unittest.mock import MagicMock, patch

        response = MagicMock()
        response.url = "https://example.gov/feed"
        response.read.return_value = b"""<rss><channel>
            <link>https://example.gov/</link>
            <item><title>Audit</title><link>/report.pdf#page=2</link>
                <pubDate>Wed, 02 Dec 2026 12:30:00 GMT</pubDate></item>
            <item><title>Notice</title><link>/notice</link></item>
        </channel></rss>"""
        with patch("urllib.request.urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            links, entries = scan(response.url)
        self.assertEqual(links, ["https://example.gov/notice", "https://example.gov/report.pdf"])
        self.assertEqual(entries["https://example.gov/report.pdf"], {
            "title": "Audit",
            "published_at": "Wed, 02 Dec 2026 12:30:00 GMT",
        })
        self.assertIsNone(entries["https://example.gov/notice"]["published_at"])


    def test_json_keeps_document_and_landing_page_metadata(self):
        from unittest.mock import MagicMock, patch

        response = MagicMock()
        response.url = "https://example.gov/api"
        response.read.return_value = b"""{"results": [{
            "html_url": "/notice", "pdf_url": "/notice.pdf",
            "title": "Notice", "publication_date": "2026-12-02"
        }]}"""
        with patch("urllib.request.urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            links, entries = scan(response.url)
        self.assertEqual(links, ["https://example.gov/notice", "https://example.gov/notice.pdf"])
        for url in links:
            self.assertEqual(entries[url], {"title": "Notice", "published_at": "2026-12-02"})


class HTMLSourceTests(unittest.TestCase):
    def test_document_links_keep_labels_and_filter_navigation(self):
        from unittest.mock import MagicMock, patch

        response = MagicMock()
        response.url = "https://example.gov/list"
        response.headers.get_content_charset.return_value = "utf-8"
        response.read.return_value = b"""<nav>
          <a href="/about">About</a><a href="/guide.pdf">Guide</a>
        </nav><main>
          <a href="#top">Top</a><a href="/list">Listing</a>
          <a href="https://EXAMPLE.gov:443/REPORT.PDF#page=2"><b>Annual</b> report</a>
          <a href="/REPORT.PDF">Copy</a>
          <a href="/file?id=8" type="application/pdf">Audit</a>
          <a href="/files/9" download>Data</a>
          <a href="/notice">Notice</a>
          <a href="https://example.com/report.pdf">External</a>
        </main><footer><a href="/contact">Contact</a></footer>"""
        with patch("urllib.request.urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            links, entries = scan(response.url)
        base = "https://example.gov"
        self.assertEqual(links, [base + path for path in (
            "/REPORT.PDF", "/file?id=8", "/files/9", "/guide.pdf", "/notice",
        )])
        self.assertEqual(entries[base + "/REPORT.PDF"], {
            "title": "Annual report", "published_at": None, "is_document": True,
        })
        self.assertTrue(entries[base + "/file?id=8"]["is_document"])
        self.assertTrue(entries[base + "/files/9"]["is_document"])


class DocumentHashTests(unittest.TestCase):
    def test_stream_hash_rejects_oversize_partial_and_html_responses(self):
        from hashlib import sha256
        from io import BytesIO
        from unittest.mock import MagicMock, patch
        import monitor

        pdf = b"%PDF-1.7\nexample"
        for body, length, status, expected in (
            (pdf, str(len(pdf)), 200, sha256(pdf).hexdigest()),
            (pdf, str(len(pdf) + 1), 200, "incomplete"),
            (pdf, str(monitor.MAX_DOCUMENT_BYTES + 1), 200, "size limit"),
            (pdf, None, 206, "partial"),
            (b"<html>blocked</html>", None, 200, "signature"),
            (pdf + bytes(monitor.MAX_DOCUMENT_BYTES), None, 200, "size limit"),
        ):
            with self.subTest(length=length, status=status, expected=expected):
                response = MagicMock()
                response.status = status
                response.headers = {"Content-Length": length}
                response.read1.side_effect = BytesIO(body).read
                with patch("urllib.request.build_opener") as opener:
                    opener.return_value.open.return_value.__enter__.return_value = response
                    if expected == sha256(pdf).hexdigest():
                        self.assertEqual(monitor.document_hash("https://example.gov/a.pdf"), expected)
                    else:
                        with self.assertRaisesRegex(ValueError, expected):
                            monitor.document_hash("https://example.gov/a.pdf")

    def test_external_document_redirect_is_rejected(self):
        from urllib.request import Request
        from monitor import GovernmentRedirect

        request = Request("https://example.gov/a.pdf")
        with self.assertRaisesRegex(ValueError, "leaves HTTPS government domains"):
            GovernmentRedirect().redirect_request(
                request, None, 302, "Found", {}, "https://example.com/a.pdf"
            )

    def test_run_checks_known_documents_even_without_new_links(self):
        import json
        from pathlib import Path
        from unittest.mock import patch
        import monitor

        source_url = "https://example.gov/list"
        document_url = "https://example.gov/a.pdf"
        state = {}
        record_links(state, "A", source_url, [document_url], "2026-12-01T00:00:00+00:00")
        with (
            patch.object(monitor, "SOURCES", {"A": source_url}),
            patch.object(monitor, "scan", return_value=([document_url], {})),
            patch.object(monitor, "document_hash", return_value="test-hash"),
            patch.object(Path, "exists", return_value=True),
            patch.object(Path, "read_text", return_value=json.dumps(state)),
            patch.object(Path, "mkdir"),
            patch.object(Path, "write_text") as save,
            patch.object(Path, "replace"),
            patch("builtins.print") as output,
        ):
            monitor.run()
        report = json.loads(output.call_args.args[0])
        self.assertEqual(report["sources"]["A"]["new_links"], [])
        self.assertEqual(report["document_checks"]["checks"][0]["status"], "baseline")
        updated = json.loads(save.call_args.args[0])
        self.assertEqual(updated["A"]["document_hashes"][document_url]["sha256"], "test-hash")
        identifier = document_id(document_url)
        self.assertEqual(report["document_checks"]["checks"][0]["document_id"], identifier)
        record = updated["A"]["documents"][identifier]
        self.assertEqual(record["content_hash"], "test-hash")
        self.assertEqual(record["first_seen_at"], "2026-12-01T00:00:00+00:00")
        self.assertIsNone(record["published_at"])

    def test_rotation_and_hash_history_survive_fetch_failure(self):
        from unittest.mock import patch
        import monitor

        state = {"A": {"endpoints": {}}}
        a = "https://example.gov/a.pdf"
        b = "https://example.gov/b.pdf"
        candidates = {"A": {a, b}}
        with patch.object(monitor, "MAX_DOCUMENT_CHECKS", 1), patch.object(
            monitor, "document_hash", side_effect=["first", "other", OSError("offline"),
                                                   "other", "updated"]
        ):
            statuses = []
            for stamp in ("1", "2", "3", "4", "5"):
                result = monitor.check_documents(state, candidates, stamp)
                statuses.append(result["checks"][0]["status"])
                self.assertEqual(result["deferred"], 1)
                if stamp == "3":
                    self.assertEqual(state["A"]["document_hashes"][a]["sha256"], "first")
                    self.assertEqual(state["A"]["document_hashes"][a]["last_verified_at"], "1")
            self.assertEqual(statuses, ["baseline", "baseline", "error", "unchanged", "changed"])
            self.assertEqual(result["checks"][0]["previous_sha256"], "first")
            self.assertEqual(state["A"]["document_hashes"][a]["sha256"], "updated")


class CDCSourceTests(unittest.TestCase):
    def test_mmwr_only_tracks_reports_and_deduplicates_campaign_links(self):
        from unittest.mock import MagicMock, patch
        from monitor import CDC_MMWR_URL

        root = "https://www.cdc.gov"
        path = "/mmwr/volumes/75/wr/mm7546a1.htm"
        response = MagicMock()
        response.url = CDC_MMWR_URL
        response.headers.get_content_charset.return_value = "utf-8"
        response.read.return_value = f"""<a href="{path}?s_cid=one">Report title</a>
            <a href="{path}?s_cid=two">Same report</a>
            <a href="/mmwr/volumes/75/wr/index.html">Volume list</a>
            <a href="https://example.gov{path}">External agency</a>""".encode()
        with patch("urllib.request.urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            links, entries = scan(CDC_MMWR_URL)
        self.assertEqual(links, [root + path])
        self.assertEqual(entries[root + path], {
            "title": "Report title", "published_at": None, "is_report": True,
        })


class UAPSourceTests(unittest.TestCase):
    def test_uap_collection_tracks_canonical_catalog_record_ids(self):
        from unittest.mock import MagicMock, patch
        from monitor import NARA_UAP_URL

        response = MagicMock()
        response.url = NARA_UAP_URL
        response.headers.get_content_charset.return_value = "utf-8"
        response.read.return_value = b"""<a href="https://catalog.archives.gov/id/493468575/?q=uap">
          National Archives Identifier: 493468575</a>
          <a href="https://catalog.archives.gov/id/493468575#overview">UAP record title</a>
          <a href="/research/topics/uaps/faqs">Collection FAQ</a>
          <a href="https://example.gov/id/493468576">Other site</a>"""
        with patch("urllib.request.urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            links, entries = scan(NARA_UAP_URL)
        url = "https://catalog.archives.gov/id/493468575"
        self.assertEqual(links, [url])
        self.assertEqual(entries[url], {
            "title": "UAP record title", "published_at": None, "is_report": True,
        })


class EpsteinIndexTests(unittest.TestCase):
    def test_doj_uses_public_index_links_without_individual_files(self):
        from monitor import DOJ_EPSTEIN_URL, epstein_index_entry

        dataset = DOJ_EPSTEIN_URL + "/data-set-12-files"
        self.assertEqual(epstein_index_entry(DOJ_EPSTEIN_URL, dataset + "?ref=home", "View files"), {
            "url": dataset,
            "title": "DOJ Epstein Library — Data Set 12",
            "published_at": None,
            "is_report": True,
        })
        self.assertIsNone(epstein_index_entry(
            DOJ_EPSTEIN_URL, "https://www.justice.gov/epstein/files/DataSet%201/record.pdf", "PDF"
        ))

    def test_house_search_canonicalizes_official_report_url(self):
        from monitor import HOUSE_EPSTEIN_URL, epstein_index_entry

        url = "https://oversight.house.gov/report/official-report/"
        result = epstein_index_entry(HOUSE_EPSTEIN_URL, url + "?highlight=Epstein", "Report")
        self.assertEqual(result["url"], url)
        self.assertIsNone(epstein_index_entry(HOUSE_EPSTEIN_URL, "https://example.gov/report/fake", "Fake"))


class CoverageTests(unittest.TestCase):
    def test_partial_coverage(self):
        coverage = summarize_coverage({
            "A": {"status": "baseline"},
            "B": {"status": "ok"},
            "C": {"status": "error"},
        })
        self.assertEqual(coverage, {
            "status": "DEGRADED",
            "succeeded": 2,
            "failed": 1,
            "total": 3,
            "success_percent": 66.67,
            "follow_up_sources": ["C"],
        })

    def test_full_coverage(self):
        self.assertEqual(summarize_coverage({"A": {"status": "ok"}})["status"], "OK")


if __name__=="__main__": unittest.main()
