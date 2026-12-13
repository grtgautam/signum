"""FR-02: the signed payload has nine fields in a fixed order."""

from app.security import payload


def test_fr_02_payload_has_nine_fields():
    text = payload.build(
        org_id="AB12CD34EF56", kiosk_id="GH78JK90LM12", amount_minor=500, currency="EUR",
        iat=1764412345, exp=1764412435, nonce="q8Zt0m2Xb7Lk4Vn1Pq3RxA", key_id="NP34QR56",
    )
    assert text == "v1|AB12CD34EF56|GH78JK90LM12|500|EUR|1764412345|1764412435|q8Zt0m2Xb7Lk4Vn1Pq3RxA|NP34QR56"
    parsed = payload.parse(text.encode())
    assert parsed.amount_minor == 500
    assert parsed.currency == "EUR"
    assert parsed.exp - parsed.iat == 90


def test_fr_02_payload_rejects_a_changed_shape():
    for bad in (
        "v1|A|B|500|EUR|1|2|q8Zt0m2Xb7Lk4Vn1Pq3RxA",
        "v2|AB12CD34EF56|GH78JK90LM12|500|EUR|1764412345|1764412435|q8Zt0m2Xb7Lk4Vn1Pq3RxA|NP34QR56",
        "v1|AB12CD34EF56|GH78JK90LM12|0|EUR|1764412345|1764412435|q8Zt0m2Xb7Lk4Vn1Pq3RxA|NP34QR56",
        "v1|AB12CD34EF56|GH78JK90LM12|500|eur|1764412345|1764412435|q8Zt0m2Xb7Lk4Vn1Pq3RxA|NP34QR56",
        "v1|AB12CD34EF56|GH78JK90LM12|500|EUR|1764412435|1764412345|q8Zt0m2Xb7Lk4Vn1Pq3RxA|NP34QR56",
    ):
        try:
            payload.parse(bad.encode())
        except payload.PayloadError:
            continue
        raise AssertionError(f"accepted a bad payload: {bad}")
