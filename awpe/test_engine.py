from datetime import datetime
from email.message import Message
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from awpe.articles import ArticleError, JST, digest, read_submission, verify_public
from awpe.buffer import Buffer, BufferError, read_policies, retry_after
from awpe.engine import Engine, Ledger, git, initial_ledger, initialize, jst_date, post_text, production_enabled, stage_publication, write_json


CONFIG = json.loads(Path("awpe/config.json").read_text(encoding="utf-8"))
START = int(datetime(2026, 12, 4, 12, tzinfo=JST).timestamp())
SLUG = "2026-12-04-test"
PATH = f"news/{SLUG}.html"
BASE = CONFIG["base_url"]
SOURCE = "https://example.org/official"
ROW = {"date": "2026-12-04", "category": "経済", "path": PATH, "title": "記事見出し", "summary": "記事要旨"}
QUOTA = {"1000-in-30days": {"remaining": 700, "reset": 30000, "30_day": True}}


def submission(queue, slug=SLUG, **changes):
    path = f"news/{slug}.html"
    row = ROW | {"path": path} | changes
    url = BASE + path
    folder = queue / "queue" / slug
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {
        "story_id": slug, "verified_at": "2026-12-04T09:00:00+09:00", "verified_sources": [SOURCE],
    } | row
    write_json(folder / "article.json", manifest)
    tags = {
        "og:type": "article", "og:url": url, "og:site_name": CONFIG["site_name"],
        "og:title": row["title"], "og:description": row["summary"],
        "twitter:card": "summary", "twitter:site": CONFIG["twitter_site"],
        "twitter:title": row["title"], "twitter:description": row["summary"],
    }
    html = "\n".join(f'<meta name="{key}" content="{value}">' for key, value in tags.items())
    content = f'{html}<link rel="canonical" href="{url}"><p><a href="{SOURCE}">出典</a></p>'.encode()
    (folder / "article.html").write_bytes(content)
    return folder, content


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        work = Path(self.temp.name)
        self.root = work / "site"
        self.state = work / "state"
        self.queue = work / "submissions"
        self.root.mkdir()
        remote = work / "remote"
        git(work, "init", "--bare", str(remote))
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "AWPE Test")
        git(self.root, "config", "user.email", "test@example.org")
        git(self.root, "remote", "add", "origin", str(remote))
        write_json(self.root / "articles.json", [])
        git(self.root, "add", "articles.json")
        git(self.root, "commit", "-m", "initial")
        git(self.root, "push", "origin", "main")
        initialize(self.root, self.state, CONFIG)
        self.ledger = Ledger(self.state, CONFIG["ledger_ref"])
        self.now = START
        self.engine = Engine(self.root, self.queue, self.ledger, CONFIG, "test-key", lambda: self.now)
        self.engine.buffer = Mock(spec=Buffer)
        self.engine.buffer.history.side_effect = self.history
        self.engine.buffer.send.return_value = {"id": "buffer-id", "status": "sent"}
        self.build = self.enterContext(patch("awpe.engine.request_pages_build"))
        self.public = self.enterContext(patch("awpe.engine.verify_public", return_value=True))

    def history(self, since, after):
        self.engine.observe_quota(QUOTA)
        return {"edges": [], "pageInfo": {"hasNextPage": False}}

    def test_atomic_publish_before_delivery_and_rerun(self):
        _, content = submission(self.queue)
        def send(text):
            git(self.root, "fetch", "origin", CONFIG["ledger_ref"])
            snapshot = json.loads(git(self.root, "show", "FETCH_HEAD:ledger.json"))
            self.assertEqual(snapshot["articles"][PATH]["status"], "in_flight")
            self.assertEqual(set(git(self.root, "diff-tree", "--no-commit-id", "--name-only", "-r", "main").splitlines()),
                             {"articles.json", PATH})
            self.assertIn("詳細・出典はこちら👇\n" + BASE + PATH, text)
            self.assertEqual((self.root / PATH).read_bytes(), content)
            return {"id": "buffer-id", "status": "sent"}
        self.engine.buffer.send.side_effect = send
        self.engine.run()
        self.engine.run()
        self.engine.buffer.send.assert_called_once()
        self.assertEqual(self.ledger.data["articles"][PATH]["status"], "sent")

    def test_recovers_after_main_push_before_ledger_update(self):
        _, content = submission(self.queue)
        self.assertEqual(self.engine.admissions(2), [PATH])
        stage_publication(self.root, [(ROW, content)])
        before = git(self.root, "rev-parse", "HEAD")
        self.engine.run()
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), before)
        self.assertEqual(self.ledger.data["articles"][PATH]["status"], "sent")
        self.engine.buffer.send.assert_called_once()

    def test_public_lag_requests_build_and_blocks_buffer(self):
        submission(self.queue)
        self.public.return_value = False
        self.engine.run()
        self.build.assert_called_once()
        self.engine.buffer.history.assert_not_called()
        self.engine.buffer.send.assert_not_called()
        self.now += 1800
        self.public.return_value = True
        self.engine.run()
        self.engine.buffer.send.assert_called_once()

    def test_unknown_response_is_reconciled_without_resend(self):
        submission(self.queue)
        self.engine.buffer.send.side_effect = BufferError("buffer_transport_or_json")
        self.engine.run()
        self.now += 1800
        self.engine.run()
        self.assertEqual(self.ledger.data["articles"][PATH]["status"], "unknown")
        self.now += 3600
        self.engine.buffer.history.side_effect = None
        self.engine.buffer.history.return_value = {
            "edges": [{"node": {"id": "delivered", "channelId": CONFIG["channel"], "status": "sent",
                                "text": post_text(ROW["title"], BASE + PATH)}}],
            "pageInfo": {"hasNextPage": False},
        }
        self.engine.run()
        self.engine.buffer.send.assert_called_once()
        self.assertEqual(self.ledger.data["articles"][PATH]["buffer_id"], "delivered")

    def test_crash_after_mutation_waits_without_retry(self):
        submission(self.queue)
        self.engine.buffer.send.side_effect = SystemExit
        with self.assertRaises(SystemExit):
            self.engine.run()
        self.assertEqual(Ledger(self.state, CONFIG["ledger_ref"]).data["articles"][PATH]["status"], "in_flight")
        self.now += 1800
        self.engine.run()
        self.engine.buffer.send.assert_called_once()

    def test_429_retries_after_cooldown(self):
        submission(self.queue)
        self.engine.buffer.send.side_effect = [BufferError("buffer_http_429", retry=1800, rejected=True),
                                               {"id": "buffer-id", "status": "sent"}]
        self.engine.run()
        self.now += 1799
        self.engine.run()
        self.engine.buffer.send.assert_called_once()
        self.now += 1
        self.engine.run()
        self.assertEqual(self.engine.buffer.send.call_count, 2)

    def test_known_async_failure_is_held(self):
        submission(self.queue)
        self.engine.buffer.send.return_value = {"id": "buffer-id", "status": "sending"}
        self.engine.run()
        self.now += 1800
        self.engine.buffer.history.side_effect = None
        self.engine.buffer.history.return_value = {
            "edges": [{"node": {"id": "buffer-id", "status": "error"}}],
            "pageInfo": {"hasNextPage": False},
        }
        self.engine.run()
        self.assertEqual(self.ledger.data["articles"][PATH]["reason"], "buffer_post_error")
        self.engine.buffer.send.assert_called_once()

    def test_legacy_index_path_blocked(self):
        write_json(self.root / "articles.json", [ROW])
        submission(self.queue)
        self.engine.run()
        self.engine.buffer.send.assert_not_called()
        self.assertEqual(self.ledger.data["queue_errors"][SLUG], "duplicate_article_or_story")

    def test_unverified_source_blocked(self):
        submission(self.queue, verified_sources=[])
        self.engine.run()
        self.engine.buffer.send.assert_not_called()
        self.assertEqual(self.ledger.data["queue_errors"][SLUG], "missing_verified_sources")

    def test_two_per_run_and_jst_daily_limit(self):
        for index in range(3):
            submission(self.queue, slug=f"{SLUG}-{index}", title=f"記事 {index}")
        self.ledger.data["attempts"] = [START] * 10
        self.engine.run()
        self.engine.run()
        self.assertEqual(self.engine.buffer.send.call_count, 2)
        self.now += 86400
        self.engine.run()
        self.assertEqual(self.engine.buffer.send.call_count, 3)

    def test_shared_and_local_api_budgets(self):
        config = CONFIG | {"api_budget_30d": 2}
        self.engine.config = config
        self.engine.reserve_request()
        self.engine.reserve_request()
        with self.assertRaisesRegex(BufferError, "buffer_local_30d_limit"):
            self.engine.reserve_request()
        record = {}
        self.engine.observe_quota({"1000-in-30days": {"remaining": 50, "reset": 60, "30_day": True}})
        self.engine.dispatch(record)
        self.engine.buffer.send.assert_not_called()

    def test_key_expiry_stops_engine(self):
        self.engine.config = CONFIG | {"key_expires": "2026-12-04"}
        submission(self.queue)
        self.engine.run()
        self.assertFalse((self.root / PATH).exists())

    def test_deleted_ledger_cannot_be_used(self):
        (self.state / "ledger.json").unlink()
        with self.assertRaises(FileNotFoundError):
            Ledger(self.state, CONFIG["ledger_ref"])

    def test_public_verifier_rejects_modified_local_html(self):
        _, content = submission(self.queue)
        (self.root / "news").mkdir()
        (self.root / PATH).write_bytes(content + b"changed")
        write_json(self.root / "articles.json", [ROW])
        with self.assertRaisesRegex(ArticleError, "published_content_changed"):
            verify_public(self.root, CONFIG, {"row": ROW, "sha256": digest(content)})

    def test_canonical_and_source_link_are_required(self):
        folder, content = submission(self.queue)
        (folder / "article.html").write_bytes(content.replace(BASE.encode(), b"https://wrong.example/"))
        with self.assertRaisesRegex(ArticleError, "invalid_social_metadata"):
            read_submission(folder, CONFIG, jst_date(START))


class CutoverTest(unittest.TestCase):
    def test_production_requires_both_reviewed_flags_and_honors_emergency_stop(self):
        env = {"AWPE_MODE": "run"}
        flags = {"production_enabled": True, "legacy_publish_disabled": True}
        self.assertTrue(production_enabled(flags, env))
        self.assertFalse(production_enabled(flags, env | {"AWPE_ENABLED": "false"}))
        self.assertFalse(production_enabled(flags, {"AWPE_MODE": "check-pages"}))
        for key in flags:
            with self.subTest(key=key):
                self.assertFalse(production_enabled(flags | {key: False}, env))
                self.assertFalse(production_enabled(flags | {key: "true"}, env))


class BufferTest(unittest.TestCase):
    def test_multiple_quota_headers_and_retry_after(self):
        headers = Message()
        headers.add_header("RateLimit", '"150-in-15min"; r=149; t=880')
        headers.add_header("RateLimit", '"1000-in-30days"; r=900; t=1000')
        headers.add_header("Retry-After", "120")
        self.assertEqual(read_policies(headers)["1000-in-30days"]["remaining"], 900)
        self.assertEqual(retry_after(headers), 120)

    def test_quota_window_is_matched_by_policy_duration(self):
        headers = Message()
        headers["RateLimit"] = '"monthly-free"; r=900; t=1000'
        headers["RateLimit-Policy"] = '"monthly-free"; q=1000; w=2592000'
        self.assertTrue(read_policies(headers)["monthly-free"]["30_day"])

    def test_mutation_error_message_is_not_exposed(self):
        buffer = Buffer(CONFIG, "test-key", Mock(), Mock())
        with patch.object(buffer, "call", return_value={"createPost": {
            "__typename": "MutationError", "message": "sensitive provider response"
        }}):
            with self.assertRaisesRegex(BufferError, "^buffer_mutation_MutationError$"):
                buffer.send("test text")


if __name__ == "__main__":
    unittest.main()
