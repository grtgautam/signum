"""Kiosk settings as five plain steps, plus seed coherence.

The wizard keeps every existing field name and route; it only changes how
the choices are presented: radio cards with examples, fields shown only for
the chosen option, a customer preview, a review step and a save state.
The library seed kiosk must ask for nothing extra and must not show a
car-park scene; parking keeps the plate and the cafe keeps the order number.
"""

import importlib.util
import re
from pathlib import Path

from sqlalchemy import select

from conftest import csrf, first_location, make_org, signin

ROOT = Path(__file__).resolve().parents[1]

FIELD_NAMES = [
    "name", "context_type", "context_label", "amount_mode", "fixed_amount",
    "fixed_label", "max_amount", "background_scene", "background",
] + [f"preset_{kind}_{i}" for i in range(1, 7) for kind in ("label", "amount")]

STEPS = [
    "1</span> Basics",
    "2</span> What the customer types",
    "3</span> How much does the customer pay?",
    "4</span> Screen picture",
    "5</span> Check and save",
]


async def enrol(client, location_id, name="Library kiosk", **fields):
    page = await client.get(f"/app/locations/{location_id}/kiosks/new")
    data = {"name": name, "csrf": csrf(page.text)}
    data.update(fields)
    response = await client.post(f"/app/locations/{location_id}/kiosks/new", data=data)
    assert response.status_code == 200, response.text
    return re.search(r"<code>([A-Z0-9]{12})</code>", response.text).group(1)


async def save(client, kiosk_id, **fields):
    page = await client.get(f"/app/kiosks/{kiosk_id}")
    data = {"csrf": csrf(page.text)}
    data.update(fields)
    return await client.post(
        f"/app/kiosks/{kiosk_id}/settings", data=data, follow_redirects=False
    )


def tag_with(html: str, needle: str) -> str:
    match = re.search(r"<[^>]*" + re.escape(needle) + r"[^>]*>", html)
    assert match, needle
    return match.group(0)


def test_euro_input_rejects_non_finite_and_huge_values():
    from app.templating import euro_input

    assert euro_input("3,5") == "€3.50"
    assert euro_input("20.00") == "€20.00"
    for bad in ("", "NaN", "sNaN", "Infinity", "-Infinity", "1e999999",
                "1e999999999", "abc", "-1", "3."):
        assert euro_input(bad) == "€—", bad


# ------------------------------------------------------------------ wizard
async def test_new_kiosk_page_is_five_steps_with_examples_and_preview(client):
    await make_org(location_name="Library, Vilnius")
    await signin(client)
    location_id = await first_location(client)
    page = await client.get(f"/app/locations/{location_id}/kiosks/new")
    assert page.status_code == 200
    html = page.text

    for step in STEPS:
        assert step in html
    # Every field the server reads is still posted under its old name.
    for field in FIELD_NAMES:
        assert f'name="{field}"' in html, field
    # Plain choices with examples, not dropdowns.
    for text in (
        "Nothing extra", "library printing",
        "Vehicle plate", "ABC 123",
        "Order number", "order 0042",
        "Table number", "table 7",
        "Something else", "locker",
        "The customer chooses", "One fixed price",
        "Show price buttons",
        "Plain default background", "Parking", "For parking only", "Library", "For a library.",
        "Preview — all steps shown together", "Not created yet.", "Create",
    ):
        assert text in html, text
    assert '<select name="context_type"' not in html
    assert '<select name="amount_mode"' not in html
    assert '<select name="background_scene"' not in html

    # Defaults are the safe ones: nothing extra, customer chooses, plain scene.
    assert "checked" in tag_with(html, 'name="context_type" value="none"')
    assert "checked" in tag_with(html, 'name="amount_mode" value="customer"')
    assert "checked" in tag_with(html, 'name="background_scene" value=""')
    # Irrelevant fields start hidden: fixed price, preset buttons, the
    # context label and the plate privacy warning.
    assert "hidden" in tag_with(html, 'data-mode-block="fixed"')
    assert "hidden" not in tag_with(html, 'data-mode-block="customer"')
    assert "hidden" in tag_with(html, "data-preset-block")
    assert "hidden" in tag_with(html, "data-context-label-wrap")
    assert "hidden" in tag_with(html, 'data-context-note="parking_plate"')
    assert "hidden" in tag_with(html, "data-preview-context")
    # Review step is rendered by the server too, so it is right without JS.
    assert "Nothing extra — they just pay" in html
    assert "Plain default background" in html
    assert 'data-save-state' in html
    assert "/static/kiosk_settings.js?v=11" in html


async def test_edit_page_shows_only_the_chosen_options(client, db):
    from app.models import Kiosk

    await make_org(location_name="Library, Vilnius")
    await signin(client)
    kiosk_id = await enrol(
        client, await first_location(client),
        amount_mode="customer", context_type="none", context_label="",
        background_scene="", max_amount="20.00",
        show_presets="1", preset_label_1="Printing", preset_amount_1="3.00",
        preset_label_2="Printing and binding", preset_amount_2="6.00",
    )
    stored = await db.get(Kiosk, kiosk_id)
    assert stored.context_type == "none" and stored.context_label is None
    assert stored.background_scene is None
    assert stored.amount_presets == [
        {"label": "Printing", "amount_minor": 300},
        {"label": "Printing and binding", "amount_minor": 600},
    ]

    html = (await client.get(f"/app/kiosks/{kiosk_id}")).text
    for step in STEPS:
        assert step in html
    assert "All changes saved" in html
    assert "Save" in html
    # Presets are on, so their fields show; parking wording never appears for
    # a neutral/library kiosk (no plate warning, no parking scene option).
    assert "hidden" not in tag_with(html, "data-preset-block")
    assert "checked" in tag_with(html, "data-preset-toggle")
    assert 'data-context-note="parking_plate"' not in html
    assert "Vehicle plate" not in html and "For parking only." not in html
    assert "Printing €3.00" in html  # review step
    # Name and location are facts here, not editable fields.
    assert 'name="name"' not in html
    assert "Library kiosk" in html and "Library, Vilnius" in html


async def test_plate_kiosk_shows_the_privacy_warning(client):
    await make_org()
    await signin(client)
    kiosk_id = await enrol(
        client, await first_location(client), name="Parking kiosk 1",
        amount_mode="customer", context_type="parking_plate", context_label="",
        background_scene="parking",
        show_presets="1", preset_label_1="Parking 1 hour", preset_amount_1="5.00",
    )
    html = (await client.get(f"/app/kiosks/{kiosk_id}")).text
    assert "checked" in tag_with(html, 'name="context_type" value="parking_plate"')
    assert "checked" in tag_with(html, 'name="background_scene" value="parking"')
    assert "hidden" not in tag_with(html, 'data-context-note="parking_plate"')
    assert "can identify a person" in html
    assert "hidden" not in tag_with(html, "data-context-label-wrap")
    assert "hidden" not in tag_with(html, "data-preview-context")


def test_wizard_script_keeps_preview_review_and_save_state_in_step():
    script = (ROOT / "app/static/kiosk_settings.js").read_text(encoding="utf-8")
    for hook in (
        "data-kiosk-settings-form", "data-save-state", "Unsaved changes",
        "beforeunload", "data-preview-amount", "data-review",
        "data-context-note", "data-preset-toggle",
        # Hidden fields are cleared (with restore) so stale presets, a stale
        # maximum or a stale fixed price are never saved behind the user.
        "clearGroup", "restoreGroup",
    ):
        assert hook in script, hook
    css = (ROOT / "app/static/app.css").read_text(encoding="utf-8")
    assert ".kiosk-preview-wrap { position: sticky" in css
    assert ".kiosk-save-bar {" in css and "position: sticky" in css


# ------------------------------------------------------- save regression
async def test_settings_save_still_works_and_is_audited(client, db):
    from app.models import AuditLog, Kiosk

    await make_org(location_name="Library, Vilnius")
    await signin(client)
    kiosk_id = await enrol(
        client, await first_location(client),
        amount_mode="customer", context_type="none", background_scene="",
        show_presets="1", preset_label_1="Printing", preset_amount_1="3.00", max_amount="20.00",
    )

    # Switch to one fixed price the way the wizard posts it: the customer
    # fields are cleared, the context and scene ride along unchanged.
    response = await save(
        client, kiosk_id,
        amount_mode="fixed", fixed_amount="3.50", fixed_label="Printing, one job",
        max_amount="", context_type="none", context_label="", background_scene="",
        **{f"preset_{kind}_{i}": "" for i in range(1, 7) for kind in ("label", "amount")},
    )
    assert response.status_code == 303, response.text
    stored = await db.get(Kiosk, kiosk_id)
    await db.refresh(stored)
    assert stored.amount_mode == "fixed"
    assert stored.fixed_amount_minor == 350
    assert stored.amount_presets == [] and stored.max_amount_minor is None
    assert stored.context_type == "none" and stored.background_scene is None

    audits = (
        await db.execute(
            select(AuditLog).where(AuditLog.action == "kiosk.settings_updated")
        )
    ).scalars().all()
    assert audits and "amount mode" in audits[-1].target

    html = (await client.get(f"/app/kiosks/{kiosk_id}")).text
    assert "hidden" not in tag_with(html, 'data-mode-block="fixed"')
    assert "hidden" in tag_with(html, 'data-mode-block="customer"')
    assert "Printing, one job · €3.50" in html


async def test_custom_context_still_needs_its_label(client):
    await make_org()
    await signin(client)
    location_id = await first_location(client)
    page = await client.get(f"/app/locations/{location_id}/kiosks/new")
    response = await client.post(
        f"/app/locations/{location_id}/kiosks/new",
        data={"name": "Locker kiosk", "csrf": csrf(page.text),
              "amount_mode": "customer", "context_type": "custom",
              "context_label": "", "background_scene": ""},
    )
    assert response.status_code == 400
    # The failed form comes back as the same wizard with the choice kept.
    assert "checked" in tag_with(response.text, 'name="context_type" value="custom"')
    assert "hidden" not in tag_with(response.text, 'data-context-note="custom"')


# ------------------------------------------------------------------- seed
async def test_seed_kiosks_match_their_places():
    spec = importlib.util.spec_from_file_location("seed_ctx", ROOT / "scripts/seed.py")
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    demo_json = ROOT / ".demo.json"
    before = demo_json.read_bytes() if demo_json.exists() else None
    try:
        await seed.main(force=True)
    finally:
        if before is None:
            demo_json.unlink(missing_ok=True)
        else:
            demo_json.write_bytes(before)

    from app.db import SessionLocal
    from app.models import Kiosk

    async with SessionLocal() as session:
        kiosks = {row.name: row for row in (await session.execute(select(Kiosk))).scalars()}

    library = kiosks["Library kiosk"]
    assert library.context_type == "none"
    assert library.context_label is None
    assert library.background_scene == "library"  # never the car park
    assert library.background_image is None
    assert library.amount_mode == "customer"
    assert library.amount_presets == seed.LIBRARY_PRESETS

    for name in ("Parking kiosk 1", "Parking kiosk 2"):
        assert kiosks[name].context_type == "parking_plate"
        assert kiosks[name].context_label == "Vehicle plate"
        assert kiosks[name].background_scene == "parking"
        assert kiosks[name].amount_presets == seed.PARKING_PRESETS

    cafe = kiosks["Cafe kiosk"]
    assert cafe.context_type == "order_number"
    assert cafe.context_label == "Order number"
    assert cafe.background_scene == "cafe"
    assert cafe.amount_presets == seed.CAFE_PRESETS


async def test_show_presets_off_clears_presets_server_side(client, db):
    """Toggle off clears presets on the server, not only in the script.

    An unchecked checkbox posts nothing; stale preset fields riding along
    (no-JS or forged) must not be saved, and switching back on saves the
    presets again.
    """
    from app.models import Kiosk

    await make_org(location_name="Library, Vilnius")
    await signin(client)
    kiosk_id = await enrol(
        client, await first_location(client),
        amount_mode="customer", context_type="none", background_scene="",
        show_presets="1",
        preset_label_1="Printing", preset_amount_1="3.00", max_amount="20.00",
    )
    stored = await db.get(Kiosk, kiosk_id)
    assert stored.amount_presets == [{"label": "Printing", "amount_minor": 300}]

    # Off (field absent, as a browser posts it) with stale fields attached,
    # one of them invalid: cleared, not saved and not an error.
    response = await save(
        client, kiosk_id,
        amount_mode="customer", context_type="none", context_label="",
        background_scene="", max_amount="20.00",
        preset_label_1="Printing", preset_amount_1="not-a-price",
        preset_label_2="Binding", preset_amount_2="6.00",
    )
    assert response.status_code == 303, response.text
    db.expire_all()
    stored = await db.get(Kiosk, kiosk_id)
    assert stored.amount_presets == []

    # Explicit off value behaves the same on enrolment.
    other_id = await enrol(
        client, await first_location(client), name="Second kiosk",
        amount_mode="customer", context_type="none", background_scene="",
        show_presets="0",
        preset_label_1="Printing", preset_amount_1="3.00",
    )
    db.expire_all()
    assert (await db.get(Kiosk, other_id)).amount_presets == []

    # Back on: presets save again.
    response = await save(
        client, kiosk_id,
        amount_mode="customer", context_type="none", context_label="",
        background_scene="", max_amount="20.00", show_presets="1",
        preset_label_1="Printing", preset_amount_1="3.00",
    )
    assert response.status_code == 303, response.text
    db.expire_all()
    stored = await db.get(Kiosk, kiosk_id)
    assert stored.amount_presets == [{"label": "Printing", "amount_minor": 300}]
