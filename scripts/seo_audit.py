#!/usr/bin/env python3
"""Quality checks for PromptSeen AI's static HTML SEO implementation."""
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse, unquote
import json
import re
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://promptseen-ai.github.io"
HTML_FILES = sorted(p for p in ROOT.rglob("*.html") if not any(x.startswith(".") for x in p.relative_to(ROOT).parts))
ERRORS, WARNINGS = [], []
PAGES = {}

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = self.description = self.canonical = None
        self.robots = self.og_title = self.og_url = self.twitter_card = None
        self.h1 = 0
        self.ids = set()
        self.links = []
        self.jsonld = []
        self._title = False
        self._script_type = None
        self._script_data = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title": self._title = True
        if tag == "h1": self.h1 += 1
        if a.get("id"): self.ids.add(a["id"])
        if tag == "meta":
            key = a.get("name", "").lower()
            prop = a.get("property", "").lower()
            if key == "description": self.description = a.get("content", "")
            if key == "robots": self.robots = a.get("content", "")
            if key == "twitter:card": self.twitter_card = a.get("content", "")
            if prop == "og:title": self.og_title = a.get("content", "")
            if prop == "og:url": self.og_url = a.get("content", "")
        if tag == "link" and a.get("rel", "").lower() == "canonical":
            self.canonical = a.get("href", "")
        if tag == "a" and a.get("href"): self.links.append(a["href"])
        if tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._script_type = True
            self._script_data = []

    def handle_endtag(self, tag):
        if tag == "title": self._title = False
        if tag == "script" and self._script_type:
            raw = "".join(self._script_data).strip()
            try: self.jsonld.append(json.loads(raw))
            except Exception as exc: ERRORS.append(f"{self.path}: invalid JSON-LD ({exc})")
            self._script_type = None

    def handle_data(self, data):
        if self._title: self.title = (self.title or "") + data
        if self._script_type: self._script_data.append(data)

for path in HTML_FILES:
    rel = path.relative_to(ROOT).as_posix()
    parser = PageParser()
    parser.path = rel
    try: parser.feed(path.read_text(encoding="utf-8"))
    except Exception as exc:
        ERRORS.append(f"{rel}: HTML read/parse failure: {exc}")
        continue
    PAGES[rel] = parser
    if not parser.title or not parser.title.strip(): ERRORS.append(f"{rel}: missing title")
    elif len(parser.title) > 70: WARNINGS.append(f"{rel}: title is {len(parser.title)} characters")
    if not parser.description or not parser.description.strip(): ERRORS.append(f"{rel}: missing meta description")
    elif len(parser.description) > 170: WARNINGS.append(f"{rel}: meta description is {len(parser.description)} characters")
    if not parser.canonical: ERRORS.append(f"{rel}: missing canonical")
    if parser.h1 != 1: ERRORS.append(f"{rel}: expected exactly one H1, found {parser.h1}")
    if not parser.robots or "noindex" in parser.robots.lower(): ERRORS.append(f"{rel}: missing or non-indexable robots directive")
    if not parser.og_title or not parser.og_url: WARNINGS.append(f"{rel}: incomplete Open Graph metadata")
    if not parser.twitter_card: WARNINGS.append(f"{rel}: missing Twitter/X card metadata")
    types = []
    for block in parser.jsonld:
        blocks = block if isinstance(block, list) else [block]
        for item in blocks:
            if isinstance(item, dict):
                types.extend(item.get("@type", []) if isinstance(item.get("@type"), list) else [item.get("@type")])
    if not types: WARNINGS.append(f"{rel}: no valid JSON-LD block found")
    if "Article" in types and "BreadcrumbList" not in types:
        WARNINGS.append(f"{rel}: Article schema has no BreadcrumbList schema")

titles, descriptions, canonicals = {}, {}, {}
for rel, p in PAGES.items():
    for label, value, bucket in [("title", p.title, titles), ("meta description", p.description, descriptions), ("canonical", p.canonical, canonicals)]:
        if value:
            key = value.strip().lower()
            if key in bucket: ERRORS.append(f"{rel}: duplicate {label} also used by {bucket[key]}")
            else: bucket[key] = rel
    expected = BASE + ("/" if rel == "index.html" else "/" + rel)
    if p.canonical and p.canonical.rstrip("/") != expected.rstrip("/"):
        ERRORS.append(f"{rel}: canonical mismatch; expected {expected}")

for rel, p in PAGES.items():
    for href in p.links:
        parsed = urlparse(href)
        if parsed.scheme or parsed.netloc or href.startswith("#"): continue
        target_path = unquote(parsed.path)
        if not target_path: target = ROOT / rel
        else:
            target = (ROOT / Path(rel).parent / target_path).resolve()
        try: target.relative_to(ROOT.resolve())
        except ValueError:
            ERRORS.append(f"{rel}: internal link escapes site root: {href}")
            continue
        if target.is_dir(): target = target / "index.html"
        if not target.exists(): ERRORS.append(f"{rel}: broken local link: {href}")
        elif parsed.fragment and target.suffix == ".html":
            target_rel = target.relative_to(ROOT).as_posix()
            target_parser = PAGES.get(target_rel)
            if target_parser and parsed.fragment not in target_parser.ids:
                WARNINGS.append(f"{rel}: fragment #{parsed.fragment} not found in {target_rel}")

sitemap = ROOT / "sitemap.xml"
try:
    tree = ET.parse(sitemap)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    urls = [e.text for e in tree.findall(".//sm:loc", ns)]
    if len(urls) != len(set(urls)): ERRORS.append("sitemap.xml: duplicate URL entries")
    expected_urls = {BASE + ("/" if rel == "index.html" else "/" + rel) for rel in PAGES}
    for url in sorted(expected_urls - set(urls)): ERRORS.append(f"sitemap.xml: missing page {url}")
    for url in urls:
        if url not in expected_urls: WARNINGS.append(f"sitemap.xml: URL has no matching HTML file: {url}")
except Exception as exc: ERRORS.append(f"sitemap.xml parse error: {exc}")

for name in ("robots.txt", "llms.txt"):
    if not (ROOT / name).exists(): ERRORS.append(f"missing required file: {name}")
robots = (ROOT / "robots.txt").read_text(encoding="utf-8") if (ROOT / "robots.txt").exists() else ""
if "sitemap:" not in robots.lower(): ERRORS.append("robots.txt: sitemap directive missing")

for warning in WARNINGS: print("WARN:", warning)
for error in ERRORS: print("ERROR:", error)
print(f"SEO audit scanned {len(HTML_FILES)} HTML page(s): {len(ERRORS)} error(s), {len(WARNINGS)} warning(s).")
sys.exit(1 if ERRORS else 0)
