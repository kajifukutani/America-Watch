import unittest
from monitor import record_links, scan, summarize_coverage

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
