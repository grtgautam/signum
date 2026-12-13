"""FR-06: a code past its expiry is refused with the reason expired."""

import os
import time

from app.settings import get_settings
from conftest import enrol_kiosk, first_location, issue_code, make_org, signin


async def test_fr_06_expired_code_is_refused(client):
    os.environ["QR_TTL_SECONDS"] = "1"
    get_settings.cache_clear()
    try:
        await make_org()
        await signin(client)
        kiosk_id, secret = await enrol_kiosk(client, await first_location(client))
        data = await issue_code(client, kiosk_id, secret)

        time.sleep(2.1)
        response = await client.get(data["address"], follow_redirects=False)
        assert response.status_code == 200
        assert response.headers["X-Refusal-Reason"] == "expired"
        assert "The code has expired." in response.text
    finally:
        os.environ.pop("QR_TTL_SECONDS", None)
        get_settings.cache_clear()
