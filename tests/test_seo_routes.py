"""robots.txt and sitemap.xml: real public pages only, real private paths
only, and the configured live base URL."""

import xml.etree.ElementTree as ET

from app.settings import get_settings


async def test_robots_allows_the_public_pages_and_hides_the_rest(client):
    response = await client.get("/robots.txt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    assert "User-agent: *" in text
    assert text.count("User-agent:") == 1
    disallows = [line.split("Disallow:", 1)[1].strip()
                 for line in text.splitlines() if line.startswith("Disallow:")]
    # Every disallowed path is a real private route, including the legacy
    # /operator redirects, the old /p payment aliases and the health check.
    for path in ("/ops", "/operator", "/app", "/kiosk", "/signin", "/register",
                 "/invite", "/staff-check", "/pay", "/p", "/api", "/signout",
                 "/healthz"):
        assert path in disallows
    # No path that does not exist may be named; /admin and the removed
    # /poster are not routes.
    for path in ("/admin", "/poster"):
        assert path not in disallows
        assert f"Disallow: {path}\n" not in text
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
        f"{base}/terms", f"{base}/faq", f"{base}/verify",
    ]
    assert len(locs) == len(set(locs))
    for private in ("/ops", "/app", "/kiosk", "/signin", "/register", "/api",
                    "/staff-check", "/pay", "/invite", "/admin"):
        assert not any(private in loc for loc in locs)
    assert not any(loc.endswith("//") for loc in locs)
    for placeholder in ("example.com", "localhost", "127.0.0.1"):
        if base and placeholder in base:
            continue
        assert placeholder not in response.text


async def test_poster_route_is_gone(client):
    for path in ("/poster", "/poster?lang=lt"):
        response = await client.get(path, follow_redirects=False)
        assert response.status_code == 404
        assert "location" not in response.headers
    robots = await client.get("/robots.txt")
    assert "/poster" not in robots.text
    sitemap = await client.get("/sitemap.xml")
    assert "/poster" not in sitemap.text


async def test_terms_and_verify_are_linked_not_orphans(client):
    home = await client.get("/")
    register = await client.get("/register")
    safety = await client.get("/safety")
    for text in (home.text, register.text, safety.text):
        assert 'href="/terms"' in text
    assert 'href="/verify"' not in home.text
    assert 'href="/verify"' in safety.text
