"""Marketing pages are public only on explicit opt-in. No external requests."""
import json
import re
from typing import get_args
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from cutover.app import create_app
from workroom.channels import Channel


ORIGIN = "https://team.example.org"


@pytest.fixture
def launch(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_PUBLIC_HOST", "team.example.org")
    monkeypatch.setenv("RELAY_INDEX_PUBLIC_SITE", "1")
    monkeypatch.delenv("RELAY_PILOT_URL", raising=False)
    return lambda: TestClient(create_app(tmp_path), base_url=ORIGIN)


def test_only_configured_https_pages_are_advertised(launch):
    with launch() as client:
        pages = ["/", "/workflows", "/cutover"]
        robots = client.get("/robots.txt").text
        assert "Disallow: /api/" in robots and f"Sitemap: {ORIGIN}/sitemap.xml" in robots
        feed = client.get("/sitemap.xml")
        assert feed.headers["content-type"].startswith("application/xml")
        urls = ElementTree.fromstring(feed.content).findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}loc")
        assert [url.text for url in urls] == [ORIGIN + path for path in pages]
        cards = set()
        for path in pages:
            r = client.get(path + "?utm_source=private-probe", headers={"X-Forwarded-Host": "other.example"})
            assert r.status_code == 200 and "x-robots-tag" not in r.headers
            assert "private-probe" not in r.text and "other.example" not in r.text
            assert r.text.count(f'rel="canonical" href="{ORIGIN}{path}"') == 1
            assert f'property="og:url" content="{ORIGIN}{path}"' in r.text
            schema = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', r.text)[1])
            assert schema["url"] == ORIGIN + path
            assert schema["@type"] == ("WebSite" if path == "/" else "WebPage")
            card = schema["image"]
            assert card.startswith(ORIGIN + "/") and f'property="og:image" content="{card}"' in r.text
            assert client.get(card).headers["content-type"] == "image/jpeg"
            cards.add(card)
        assert len(cards) == 3
        assert client.get("/workflows.html", follow_redirects=False).headers["location"] == "/workflows"
        assert client.get("/share.jpg").url.path == "/share-agents.jpg"
        for path in ("/work", "/signin", "/review", "/api/reviews/sample/1"):
            r = client.get(path)
            assert r.headers["x-robots-tag"] == "noindex, nofollow" and 'rel="canonical"' not in r.text
        assert client.get("/api/work/jobs").status_code == 401
        assert client.get("http://team.example.org/").status_code == 403
        assert client.get("https://other.example/robots.txt").status_code == 400


def test_indexing_is_opt_in_and_never_on_loopback(launch, monkeypatch):
    with launch() as client:
        assert client.get("http://127.0.0.1:8765/").headers["x-robots-tag"].startswith("noindex")
        assert client.get("https://localhost/sitemap.xml").status_code == 404
    monkeypatch.delenv("RELAY_INDEX_PUBLIC_SITE")
    with launch() as client:
        assert client.get("/robots.txt").text == "User-agent: *\nDisallow: /\n"
        assert client.get("/sitemap.xml").status_code == 404
        assert 'rel="canonical"' not in client.get("/").text
        assert client.get("/workflows").headers["x-robots-tag"].startswith("noindex")


def test_workflow_directory_and_pilot_link_are_server_rendered(launch, monkeypatch):
    with launch() as client:
        start = client.get("/").text
        assert 'href="/workflows"' in start and 'href="/work">Open workspace' in start
        assert 'href="/work#engineering"' in start and "Request a pilot" not in start
        html = client.get("/workflows").text
        assert set(re.findall(r'<section id="(\w+)">', html)) == set(get_args(Channel))
        for channel in get_args(Channel):
            assert f'href="/work#{channel}"' in html
    monkeypatch.setenv("RELAY_PILOT_URL", "https://form.example.org/start?a=1&b=2")
    with launch() as client:
        for path in ("/", "/workflows", "/cutover"):
            html = client.get(path).text
            assert 'href="https://form.example.org/start?a=1&amp;b=2" rel="noreferrer">Request a pilot' in html
            assert 'src="https://form.example.org' not in html


@pytest.mark.parametrize("key,value", [
    ("RELAY_PUBLIC_HOST", "evil.example.org/path"), ("RELAY_PUBLIC_HOST", "localhost"),
    ("RELAY_PILOT_URL", "http://form.example"), ("RELAY_PILOT_URL", "javascript:alert(0)"),
    ("RELAY_PILOT_URL", "https://name:secret@form.example/"),
])
def test_invalid_public_settings_fail_before_launch(launch, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match=key):
        launch()
