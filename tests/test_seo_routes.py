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
    assert text.count("User-agent:") == 1
    assert text.count("Disallow:") == 6
    for path in ("/ops", "/app", "/kiosk", "/signin", "/register", "/api"):
        assert f"\nDisallow: {path}\n" in text
    # no route that does not exist may be named
    for path in ("/admin", "/pay", "/p", "/healthz"):
        assert path not in text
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
        f"{base}/", f"{base}/how", f"{base}/safety", f"{base}/privacy",
        f"{base}/faq",
    ]
    assert len(locs) == len(set(locs))
    for private in ("/ops", "/app", "/kiosk", "/signin", "/register", "/api",
                    "/verify"):
        assert not any(private in loc for loc in locs)
    assert not any(loc.endswith("//") for loc in locs)
