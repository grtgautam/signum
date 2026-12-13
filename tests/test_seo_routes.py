"""robots.txt and sitemap.xml: public pages only, absolute URLs, no payment paths."""

import xml.etree.ElementTree as ET

from app.settings import get_settings


async def test_robots_allows_the_public_pages_and_hides_the_rest(client):
    response = await client.get("/robots.txt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "cache-control" in response.headers

    text = response.text
    assert text.startswith("User-agent: *")
    for path in ("/", "/faq", "/privacy", "/verify", "/signin", "/register", "/static/"):
        assert f"Allow: {path}" in text
    for path in ("/app", "/ops", "/kiosk", "/pay", "/p", "/api", "/healthz"):
        assert f"Disallow: {path}" in text
    assert text.rstrip().endswith(f"Sitemap: {get_settings().app_base_url}/sitemap.xml")


async def test_how_and_safety_pages_exist(client):
    for path in ("/how", "/safety"):
        page = await client.get(path)
        assert page.status_code == 200
        assert "Signum" in page.text


async def test_sitemap_lists_public_pages_absolutely(client):
    response = await client.get("/sitemap.xml")
    assert response.status_code == 200
    assert "application/xml" in response.headers["content-type"]

    tree = ET.fromstring(response.text)
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    locs = [node.text for node in tree.iter(f"{ns}loc")]

    base = get_settings().app_base_url.rstrip("/")
    assert locs == [
        f"{base}/", f"{base}/how", f"{base}/safety", f"{base}/faq",
        f"{base}/privacy", f"{base}/verify", f"{base}/signin", f"{base}/register",
    ]
    assert len(locs) == len(set(locs))
    assert not any("/pay" in loc or "/app" in loc or "/kiosk" in loc for loc in locs)
    assert not any(loc.endswith("//") for loc in locs)
