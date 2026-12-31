"""Regression tests for live-testing bug 17: homepage links and logos.

Sign-in, auth, register, 404 and dashboard pages all have a one-click route
to the public homepage with a clear "Signum homepage" accessible name.
Public footer has an explicit Home link. Kiosk screen and phone payment
pages keep their lockdown and have no homepage escape.
"""

from pathlib import Path

from starlette.requests import Request

from conftest import first_location, make_org, signin
from app.settings import get_settings
from app.templating import templates

ROOT = Path(__file__).resolve().parent.parent


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _render(template: str, query: str = "") -> str:
    scope = {
        "type": "http", "method": "GET", "path": "/kiosk/screen",
        "query_string": query.encode(), "headers": [],
    }
    return templates.env.get_template(template).render(
        request=Request(scope), settings=get_settings()
    )


def _home_links(html: str) -> list[str]:
    links = []
    for chunk in html.split("<a ")[1:]:
        tag = chunk.split(">", 1)[0]
        if 'href="/"' in tag or 'href="/?lang=lt"' in tag:
            links.append("<a " + tag + ">")
    return links


# ----------------------------------------------------------- auth screens
def test_signin_has_linked_logo_and_visible_home_link():
    html = _text("app/templates/auth/signin.html")
    assert '<a class="auth-mark-link" href="/" aria-label="Signum homepage">' in html
    assert "Back to homepage" in html
    assert 'aria-label="Signum homepage"' in html
    # The shared public footer also has the explicit Home link.
    assert 'aria-label="Signum homepage">{% if lang == \'lt\' %}Pradžia{% else %}Home{% endif %}</a>' in _text(
        "app/templates/public/_footer.html"
    )


def test_all_auth_and_account_screens_have_logo_or_home_links():
    for path in (
        "app/templates/auth/totp.html",
        "app/templates/auth/totp_setup.html",
        "app/templates/auth/register_kiosk.html",
        "app/templates/kiosk/connect.html",
        "app/templates/operator/signin.html",
        "app/templates/auth/signout.html",
        "app/templates/auth/choose.html",
        "app/templates/auth/invite.html",
        "app/templates/account/password.html",
        "app/templates/account/totp.html",
    ):
        html = _text(path)
        assert 'aria-label="Signum homepage"' in html, path
        assert ">Back to homepage</a>" in html, path
    for path in (
        "app/templates/auth/totp.html",
        "app/templates/auth/totp_setup.html",
        "app/templates/auth/register_kiosk.html",
        "app/templates/auth/register.html",
        "app/templates/kiosk/connect.html",
        "app/templates/operator/signin.html",
    ):
        assert 'class="auth-mark-link" href="/" aria-label="Signum homepage"' in _text(path), path


def test_register_card_mark_and_topbar_logo_both_link_home():
    register = _text("app/templates/auth/register.html")
    topbar = _text("app/templates/_topbar.html")
    assert register.count('aria-label="Signum homepage"') >= 2
    assert 'class="auth-mark-link" href="/" aria-label="Signum homepage"' in register
    assert 'class="wordmark" href="/{{ lang_q }}" aria-label="Signum homepage"' in topbar


async def test_rendered_public_404_and_register_have_home_controls(client):
    landing = await client.get("/")
    assert landing.status_code == 200
    assert '<a class="wordmark" href="/" aria-label="Signum homepage">Signum</a>' in landing.text
    # Explicit footer Home text link, not only the logo.
    assert '<a href="/" aria-label="Signum homepage">Home</a>' in landing.text
    # Public logo still works.
    assert 'href="/"' in landing.text

    register = await client.get("/register")
    assert register.status_code == 200
    assert 'class="auth-mark-link" href="/" aria-label="Signum homepage"' in register.text
    assert 'class="wordmark" href="/" aria-label="Signum homepage"' in register.text
    assert ">Back to homepage</a>" in register.text

    missing = await client.get("/this-page-does-not-exist")
    assert missing.status_code == 404
    assert 'class="btn btn-primary wide" href="/" aria-label="Signum homepage">Back to homepage</a>' in missing.text
    assert ">Back to homepage</a>" in missing.text

    signed_out = await client.get("/signout")
    assert signed_out.status_code == 200
    assert 'aria-label="Signum homepage"' in signed_out.text
    assert ">Back to homepage</a>" in signed_out.text


# ------------------------------------------------------------- dashboard
async def test_dashboard_logo_and_explicit_homepage_link(client):
    await make_org()
    await signin(client)
    page = await client.get("/app")
    assert page.status_code == 200
    # Sidebar logo goes to the public homepage, not the Overview page.
    assert '<a class="wordmark" href="/" aria-label="Signum homepage">Signum</a>' in page.text
    # Overview navigation stays clear.
    assert 'href="/app" class="active" aria-current="page"' in page.text
    assert "<span>Overview</span>" in page.text
    # Explicit Homepage link in the sidebar and footer.
    assert '<a href="/" aria-label="Signum homepage">' in page.text
    assert "<span>Homepage</span>" in page.text
    assert 'aria-label="Help"><a href="/" aria-label="Signum homepage">Homepage</a>' in page.text
    for link in _home_links(page.text):
        assert 'aria-label="Signum homepage"' in link, link


# ---------------------------------------------------------- kiosk lockdown
def test_kiosk_screen_and_phone_pages_have_no_homepage_escape():
    kiosk = _text("app/templates/kiosk/screen.html")
    assert 'href="/"' not in kiosk
    assert "Signum homepage" not in kiosk
    assert "Homepage" not in kiosk
    assert "Back to homepage" not in kiosk
    assert "_topbar.html" not in kiosk
    assert "_footer.html" not in kiosk
    # Rendered EN/LT kiosk still has no home link.
    for query in ("", "lang=lt"):
        rendered = _render("kiosk/screen.html", query)
        assert 'href="/"' not in rendered
        assert "Signum homepage" not in rendered
    # Phone payment header is plain text, never a link.
    pay_header = _text("app/templates/pay/_header.html")
    assert '<span class="wordmark">Signum</span>' in pay_header
    assert 'href="/"' not in pay_header
    for name in ("form.html", "result.html", "cancelled.html", "declined.html"):
        pay = _text(f"app/templates/pay/{name}")
        assert 'href="/"' not in pay, name
        assert 'aria-label="Signum homepage"' not in pay, name


# --------------------------------------------------------------- focus
def test_home_logo_links_have_visible_focus_styles():
    css = _text("app/static/app.css")
    assert ".auth-mark-link:focus-visible { outline: 3px solid var(--accent); outline-offset: 4px; }" in css
    assert ":focus-visible {\n  outline: 3px solid var(--accent);\n  outline-offset: 2px;" in css
    assert ".page-app a:focus-visible" in css
    assert "a:focus-visible" not in css or "outline: none" not in css.split("a:focus-visible")[1][:120]
    assert "/static/app.css?v=75" in _text("app/templates/base.html")
