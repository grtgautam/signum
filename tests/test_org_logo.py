"""The company logo shown on the kiosk header."""

import io

from PIL import Image

from conftest import csrf, enrol_kiosk, first_location, make_org, signin

PASSWORD = "correct horse battery staple"


def logo_bytes(fmt="PNG", mode="RGBA") -> bytes:
    buffer = io.BytesIO()
    colour = (20, 120, 90, 255) if mode == "RGBA" else (20, 120, 90)
    Image.new(mode, (160, 90), colour).save(buffer, format=fmt)
    return buffer.getvalue()


async def upload_logo(client, filename, raw, mime):
    token = csrf((await client.get("/app/settings")).text)
    return await client.post(
        "/app/settings/logo",
        data={"csrf": token},
        files={"logo": (filename, raw, mime)},
    )


async def test_org_logo_png_jpeg_webp_uploads_and_shows_on_kiosk(client):
    info = await make_org()
    await signin(client)

    for fmt, mode, filename, mime in (
        ("PNG", "RGBA", "logo.png", "image/png"),
        ("JPEG", "RGB", "logo.jpg", "image/jpeg"),
        ("WEBP", "RGBA", "logo.webp", "image/webp"),
    ):
        response = await upload_logo(client, filename, logo_bytes(fmt, mode), mime)
        assert response.status_code == 303, response.text
        served = await client.get(f"/org/{info['org_id']}/logo")
        assert served.status_code == 200
        assert served.headers["content-type"] == "image/webp"

    page = await client.get("/app/settings")
    assert f"/org/{info['org_id']}/logo" in page.text

    location_id = await first_location(client)
    kiosk_id, secret = await enrol_kiosk(client, location_id)
    me = await client.get(
        "/kiosk/api/me", headers={"Authorization": f"Kiosk {kiosk_id}:{secret}"}
    )
    assert me.status_code == 200
    assert me.json()["logo_url"].startswith(f"/org/{info['org_id']}/logo?v=")


async def test_org_logo_bad_files_show_a_form_error(client):
    info = await make_org()
    await signin(client)

    cases = (
        ("empty.png", b"", "image/png", "Choose a logo file"),
        ("logo.txt", logo_bytes(), "text/plain", "JPEG, PNG or WebP"),
        ("logo.png", b"this is not a picture", "image/png", "JPEG, PNG or WebP"),
        ("big.png", b"\0" * (2 * 1024 * 1024 + 1), "image/png", "2 MB"),
    )
    for filename, raw, mime, message in cases:
        response = await upload_logo(client, filename, raw, mime)
        assert response.status_code == 400, (filename, response.text)
        assert message in response.text
        assert (await client.get(f"/org/{info['org_id']}/logo")).status_code == 404
