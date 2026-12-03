"""Load editorial submissions, preserve site metadata, and verify publication."""
from datetime import date, datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
FIELDS = ("date", "category", "path", "title", "summary")
JST = ZoneInfo("Asia/Tokyo")


class ArticleError(ValueError):
    pass


class ArticleHTML(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.meta = {}
        self.canonical = []
        self.links = set()
        self.feed(content.decode("utf-8"))
        self.close()

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "meta":
            key = attrs.get("property") or attrs.get("name")
            if key:
                self.meta.setdefault(key, []).append(attrs.get("content"))
        if tag == "link" and attrs.get("rel") == "canonical":
            self.canonical.append(attrs.get("href"))
        if tag == "a":
            self.links.add(attrs.get("href"))


def read_submission(folder, config, today):
    slug = folder.name
    if not SLUG.fullmatch(slug) or not folder.is_dir() or folder.is_symlink():
        raise ArticleError("invalid_submission_directory")
    manifest = folder / "article.json"
    html = folder / "article.html"
    if any(file.is_symlink() or not file.is_file() for file in (manifest, html)):
        raise ArticleError("missing_submission_file")
    row = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(row, dict):
        raise ArticleError("invalid_manifest")
    if any(not isinstance(row.get(field), str) or not row[field].strip() for field in FIELDS):
        raise ArticleError("missing_index_field")
    if date.fromisoformat(row["date"]).isoformat() != row["date"]:
        raise ArticleError("invalid_article_date")
    if row["path"] != f"news/{slug}.html" or not slug.startswith(row["date"] + "-"):
        raise ArticleError("invalid_article_path")
    if row["date"] > today.isoformat():
        raise ArticleError("future_article_date")
    story = row.get("story_id")
    if not isinstance(story, str) or not SLUG.fullmatch(story):
        raise ArticleError("invalid_story_id")
    timestamp = datetime.fromisoformat(row.get("verified_at", ""))
    if timestamp.tzinfo is None or timestamp.astimezone(JST).date() > today:
        raise ArticleError("invalid_source_verification_date")
    sources = row.get("verified_sources")
    if not isinstance(sources, list) or not sources:
        raise ArticleError("missing_verified_sources")
    content = html.read_bytes()
    page = ArticleHTML(content)
    for source in sources:
        if not isinstance(source, str):
            raise ArticleError("invalid_source_url")
        url = urlsplit(source)
        if url.scheme != "https" or not url.hostname or url.username or url.password or source not in page.links:
            raise ArticleError("verified_source_missing_from_html")
    url = config["base_url"] + row["path"]
    expected = {
        "og:type": "article", "og:url": url, "og:site_name": config["site_name"],
        "og:title": row["title"], "og:description": row["summary"],
        "twitter:site": config["twitter_site"], "twitter:title": row["title"],
        "twitter:description": row["summary"],
    }
    card = page.meta.get("twitter:card")
    if card == ["summary_large_image"]:
        if len(page.meta.get("og:image", [])) != 1 or not (page.meta["og:image"][0] or "").startswith("https://"):
            raise ArticleError("missing_card_image")
    elif card != ["summary"]:
        raise ArticleError("missing_twitter_card")
    if page.canonical != [url] or any(page.meta.get(key) != [value] for key, value in expected.items()):
        raise ArticleError("invalid_social_metadata")
    index_row = {field: row[field] for field in FIELDS}
    return index_row, content, story


def digest(content):
    return sha256(content).hexdigest()


def public_matches(base, path, expected):
    url = base + path
    request = Request(url, headers={"Cache-Control": "no-cache", "User-Agent": "AmericaWatch-PublicVerifier"})
    with urlopen(request, timeout=15) as response:
        return response.status == 200 and response.geturl() == url and response.read(len(expected) + 1) == expected


def verify_public(root, config, record):
    index = (root / "articles.json").read_bytes()
    row = record["row"]
    content = (root / row["path"]).read_bytes()
    if digest(content) != record["sha256"] or sum(entry == row for entry in json.loads(index)) != 1:
        raise ArticleError("published_content_changed")
    return public_matches(config["base_url"], "articles.json", index) and public_matches(
        config["base_url"], row["path"], content
    )
