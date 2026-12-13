"""SEC-05: Argon2id, a minimum length, and a lockout after repeated failures."""

from conftest import PASSWORD, make_org, signin_attempt


async def test_sec_05_hash_is_argon2id():
    from app.security import passwords

    digest = passwords.hash_password(PASSWORD)
    assert digest.startswith("$argon2id$")
    assert passwords.verify_password(digest, PASSWORD)
    assert not passwords.verify_password(digest, "wrong password here")


async def test_sec_05_lockout_after_five_failures(client):
    await make_org(email="locked@example.test")

    for _ in range(5):
        response = await signin_attempt(client, "locked@example.test", "wrong password")
        assert response.status_code == 400
        assert "Email or password is not correct." in response.text

    blocked = await signin_attempt(client, "locked@example.test", PASSWORD)
    assert blocked.status_code == 423
    assert "locked" in blocked.text


async def test_sec_05_unknown_email_gets_the_same_message(client):
    response = await signin_attempt(client, "nobody@example.test", PASSWORD)
    assert response.status_code == 400
    assert "Email or password is not correct." in response.text
