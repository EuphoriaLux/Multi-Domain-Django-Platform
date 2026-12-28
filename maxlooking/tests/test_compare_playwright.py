"""Exercise the private editor with synthetic files and no external network."""

from io import BytesIO
from urllib.parse import urlsplit

import pytest
from PIL import Image
from playwright.sync_api import expect

from crush_lu.tests.conftest import (
    _restore_migration_seeded_rows as _restore_migration_seeded_rows,
)

# live_server flushes the shared test database. The automatic restore hook
# only covers crush_lu.tests, so opt in here before the first transaction.
pytestmark = [
    pytest.mark.playwright,
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("_restore_migration_seeded_rows"),
]


@pytest.fixture
def editor(page, live_server):
    origin = f"http://maxlooking.localhost:{urlsplit(live_server.url).port}"
    blocked = []

    def local_only(route):
        request = route.request
        if request.url.startswith(("blob:", "data:")) or (
            request.method == "GET"
            and (
                request.url == origin + "/compare/"
                or request.url.startswith(origin + "/static/maxlooking/")
            )
            and not urlsplit(request.url).query
        ):
            return route.continue_()
        blocked.append((request.method, request.resource_type))
        route.abort()

    page.context.route("**/*", local_only)
    assert page.goto(origin + "/compare/").status == 200
    yield page
    assert not blocked


def portrait(color, center=None):
    image = Image.new("RGB", (1440, 1440), color)
    if center:
        image.paste(center, (180, 180, 1260, 1260))
    exif = Image.Exif()
    exif[270] = "Private caption"
    data = BytesIO()
    image.save(data, format="JPEG", exif=exif)
    return {"name": "photo.jpg", "mimeType": "image/jpeg", "buffer": data.getvalue()}


def export(page, ratio):
    page.locator(f'[data-ratio="{ratio}"]').click()
    with page.expect_download() as download:
        page.locator("#export").click()
    with Image.open(download.value.path()) as image:
        assert image.format == "JPEG" and not image.getexif()
        assert 0 < image.width <= 1080
        assert image.height == round(image.width * (1.25 if ratio == "portrait" else 1))
        return image.convert("RGB")


def test_export_tracks_favorite_and_independent_zoom(editor):
    expect(editor.locator("#export")).to_be_disabled()
    editor.locator("#pick-a").set_input_files(portrait("blue"))
    expect(editor.locator("#canvas-a")).to_be_visible()
    expect(editor.locator("#favorite-a")).to_have_attribute("aria-pressed", "true")
    editor.locator("#pick-b").set_input_files(portrait("red", center="lime"))
    expect(editor.locator("#canvas-b")).to_be_visible()

    # B has a red border that disappears when zoomed into its green center.
    editor.locator("#favorite-b").click()
    expect(editor.locator("#favorite-b")).to_have_attribute("aria-pressed", "true")
    square = export(editor, "square")
    assert square.getpixel((square.width // 20, square.height // 2))[0] > 220
    zoom_a = editor.locator("#zoom-a").input_value()
    editor.locator("#zoom-b").press("End")
    expect(editor.locator("#zoom-a")).to_have_value(zoom_a)
    circle = export(editor, "circle")
    assert circle.getpixel((circle.width // 20, circle.height // 2))[1] > 220

    editor.locator("#favorite-a").click()
    tall = export(editor, "portrait")
    assert tall.getpixel((tall.width // 2, tall.height // 2))[2] > 220


def test_invalid_file_recovery_and_clear_on_mobile(editor):
    editor.set_viewport_size({"width": 390, "height": 844})
    editor.locator("#pick-a").set_input_files(
        {"name": "broken.jpg", "mimeType": "image/jpeg", "buffer": b"broken"}
    )
    expect(editor.get_by_role("alert")).to_be_visible()
    expect(editor.locator("#export")).to_be_disabled()
    for slot in ("a", "b"):
        editor.locator(f"#pick-{slot}").set_input_files(portrait("blue"))
        expect(editor.locator(f"#canvas-{slot}")).to_be_visible()
    expect(editor.locator("#export")).to_be_enabled()
    assert editor.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    editor.locator("#clear").click()
    expect(editor.locator("#export")).to_be_disabled()
    for slot in ("a", "b"):
        expect(editor.locator(f"#canvas-{slot}")).to_be_hidden()
        expect(editor.locator(f"#pick-{slot}")).to_have_value("")


def test_two_file_picker_preserves_favorite_and_crop_position(editor):
    a = editor.locator("#pick-a")
    expect(a).to_be_hidden()
    a.set_input_files([portrait("red", center="lime"), portrait("blue")])
    expect(editor.locator("#canvas-b")).to_be_visible()
    expect(editor.locator("#favorite-a")).to_have_attribute("aria-pressed", "true")
    editor.locator("#zoom-a").press("End")
    before = export(editor, "square")
    assert before.getpixel((before.width // 8, before.height // 2))[1] > 220
    for _ in range(10):
        editor.locator("#canvas-a").press("Shift+ArrowRight")
    after = export(editor, "square")
    assert after.getpixel((after.width // 8, after.height // 2))[0] > 220
    editor.locator("#favorite-b").click()
    a.set_input_files(portrait("white"))
    expect(editor.locator("#zoom-a")).to_have_value("100")
    expect(editor.locator("#favorite-b")).to_have_attribute("aria-pressed", "true")
    after = export(editor, "square")
    assert after.getpixel((after.width // 2, after.height // 2))[2] > 220


def test_sample_can_be_replaced_and_clears_on_leaving(editor):
    editor.locator("#sample").click()
    expect(editor.locator("#canvas-b")).to_be_visible()
    editor.locator("#pick-b").set_input_files(portrait("blue"))
    expect(editor.locator("#favorite-b")).to_have_attribute("aria-pressed", "true")
    image = export(editor, "square")
    assert image.getpixel((image.width // 2, image.height // 2))[2] > 220
    editor.evaluate("window.dispatchEvent(new Event('pagehide'))")
    expect(editor.locator("#export")).to_be_disabled()
    for slot in ("a", "b"):
        canvas = editor.locator(f"#canvas-{slot}")
        expect(canvas).to_be_hidden()
        expect(canvas).to_have_attribute("width", "0")


def test_drag_pan_reset_and_invalid_replacement(editor):
    editor.locator("#pick-a").set_input_files(portrait("red", center="lime"))
    canvas = editor.locator("#canvas-a")
    expect(canvas).to_be_visible()
    editor.locator('[data-ratio="square"]').click()
    editor.locator("#zoom-a").press("End")
    box = canvas.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    editor.mouse.move(x, y)
    editor.mouse.down()
    editor.mouse.move(x + box["width"], y, steps=4)
    editor.mouse.up()
    after = export(editor, "square")
    assert after.getpixel((after.width // 10, after.height // 2))[0] > 220
    editor.locator("#reset-a").click()
    expect(editor.locator("#zoom-a")).to_have_value("100")
    editor.locator("#pick-a").set_input_files(
        {"name": "invalid.txt", "mimeType": "text/plain", "buffer": b"invalid"}
    )
    expect(editor.get_by_role("alert")).to_contain_text("JPEG")
    assert export(editor, "square").size == (1080, 1080)


def test_signed_in_editor_is_empty_and_links_back_on_small_phones(
    editor, client, django_user_model, settings
):
    user = django_user_model.objects.create_user("test-editor")
    client.force_login(user)
    name = settings.SESSION_COOKIE_NAME
    editor.context.add_cookies(
        [{"name": name, "value": client.cookies[name].value, "url": editor.url}]
    )
    editor.set_viewport_size({"width": 320, "height": 640})
    editor.reload()
    expect(editor.get_by_role("link", name="Profile")).to_have_attribute(
        "href", "/profile/"
    )
    expect(editor.get_by_role("button", name="Sign out")).to_be_visible()
    expect(editor.locator("#export")).to_be_disabled()
    assert editor.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert editor.locator('form input[type="file"]').count() == 0
