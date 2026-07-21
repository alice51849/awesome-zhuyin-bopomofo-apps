#!/usr/bin/env python3
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APP_URL = re.compile(r"https://apps\.apple\.com/tw/app/id(\d+)")
DISCLOSURE = "不是獨立評測或排名"


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._json_parts = None
        self.json_blocks = []
        self._detail = None
        self._field = None
        self.details = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "script" and attributes.get("type") == "application/ld+json":
            self._json_parts = []
        elif tag == "details":
            self._detail = {"summary": [], "answer": []}
        elif self._detail is not None and tag == "summary":
            self._field = "summary"
        elif self._detail is not None and tag == "p":
            self._field = "answer"

    def handle_data(self, data):
        if self._json_parts is not None:
            self._json_parts.append(data)
        if self._detail is not None and self._field:
            self._detail[self._field].append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._json_parts is not None:
            self.json_blocks.append("".join(self._json_parts))
            self._json_parts = None
        elif tag in {"summary", "p"}:
            self._field = None
        elif tag == "details" and self._detail is not None:
            self.details.append(
                (
                    "".join(self._detail["summary"]).strip(),
                    "".join(self._detail["answer"]).strip(),
                )
            )
            self._detail = None
            self._field = None


def fail(message):
    raise AssertionError(message)


def load_catalog():
    catalog = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
    apps = catalog.get("apps", [])
    if len(apps) != 8:
        fail(f"expected 8 apps, found {len(apps)}")
    ids = [app["app_store_id"] for app in apps]
    if len(set(ids)) != len(ids):
        fail("catalog contains duplicate App Store IDs")
    for app in apps:
        app_id = app["app_store_id"]
        if not app_id.isdigit():
            fail(f"invalid App Store ID: {app_id}")
        expected_url = f"https://apps.apple.com/tw/app/id{app_id}"
        if app["app_store_url"] != expected_url:
            fail(f"non-canonical App Store URL for {app_id}")
    return catalog, apps


def verify_page(apps):
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    parser = PageParser()
    parser.feed(html)
    if len(parser.json_blocks) != 1:
        fail("expected one JSON-LD block")
    schema = json.loads(parser.json_blocks[0])
    graph = schema.get("@graph", [])
    item_list = next((item for item in graph if item.get("@type") == "ItemList"), None)
    faq = next((item for item in graph if item.get("@type") == "FAQPage"), None)
    if not item_list or not faq:
        fail("JSON-LD must contain ItemList and FAQPage")

    expected_ids = {app["app_store_id"] for app in apps}
    schema_ids = {
        match.group(1)
        for element in item_list.get("itemListElement", [])
        for match in [APP_URL.fullmatch(element.get("item", {}).get("url", ""))]
        if match
    }
    if schema_ids != expected_ids:
        fail("JSON-LD App Store IDs do not match catalog")
    if item_list.get("numberOfItems") != len(apps):
        fail("JSON-LD numberOfItems does not match catalog")

    schema_faq = [
        (
            item.get("name", ""),
            item.get("acceptedAnswer", {}).get("text", ""),
        )
        for item in faq.get("mainEntity", [])
    ]
    if parser.details != schema_faq:
        fail("visible FAQ and FAQPage JSON-LD must match exactly")

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    llms = (ROOT / "llms.txt").read_text(encoding="utf-8")
    for app in apps:
        url = app["app_store_url"]
        if url not in html or url not in readme:
            fail(f"missing direct link for {app['app_store_id']}")
    for name, content in (("README.md", readme), ("index.html", html), ("llms.txt", llms)):
        if DISCLOSURE not in content:
            fail(f"{name} is missing the maintainer disclosure")

    ET.parse(ROOT / "sitemap.xml")


def fetch_store_records(apps):
    ids = ",".join(app["app_store_id"] for app in apps)
    query = urllib.parse.urlencode(
        {"id": ids, "country": "tw", "entity": "software"}
    )
    request = urllib.request.Request(
        f"https://itunes.apple.com/lookup?{query}",
        headers={"User-Agent": "zhuyin-catalog-verifier/1.0"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    return {
        str(item["trackId"]): item
        for item in payload.get("results", [])
        if item.get("wrapperType") == "software"
    }


def verify_store(apps):
    records = fetch_store_records(apps)
    expected_ids = {app["app_store_id"] for app in apps}
    missing = sorted(expected_ids - records.keys())
    if missing:
        fail(f"apps unavailable in Taiwan storefront: {', '.join(missing)}")
    for app in apps:
        app_id = app["app_store_id"]
        expected_price = Decimal(str(app["download_price_twd"]))
        actual_price = Decimal(str(records[app_id]["price"]))
        if actual_price != expected_price:
            fail(
                f"price changed for {app_id}: catalog {expected_price}, "
                f"store {actual_price}"
            )


def main():
    _, apps = load_catalog()
    verify_page(apps)
    if "--offline" not in sys.argv:
        verify_store(apps)
    print(f"verified {len(apps)} live Taiwan App Store records")


if __name__ == "__main__":
    main()
