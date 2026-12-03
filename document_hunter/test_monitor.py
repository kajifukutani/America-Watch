import unittest
from monitor import record_links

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
                with patch.object(monitor,"SOURCES",{"A":"https://example.gov/"}), patch.object(monitor,"scan",side_effect=OSError("offline")), patch("builtins.print"):
                    monitor.run()
                self.assertEqual(json.loads(p.read_text()),state)
            finally:
                os.chdir(old)

if __name__=="__main__": unittest.main()
