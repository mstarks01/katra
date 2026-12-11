"""The **Brand**: the display name and the logo, their rules, their save on
the Settings page and the route of the logo (#2723), and the tab icons and
the sidebar logo of each page (#2725).

The logo tests run the real image decoder, which ``cargo build --release
--locked`` builds in ``image_decoder/``, as ``tests/test_image_decoder.py``
does.
"""

from __future__ import annotations

import base64
import hashlib
import logging
from datetime import UTC

import pytest
from fastapi.testclient import TestClient

from katra import brand
from katra.brand import (
    BRAND_NAME_VAR,
    DEFAULT_BRAND,
    DEFAULT_NAME,
    LOGO_ROW,
    LOGO_RULE,
    MAX_LOGO_BYTES,
    MAX_NAME_CHARS,
    Logo,
    logo_icon,
    logo_upload,
    logo_value,
    name_refusal,
    read_brand,
)
from katra.images import ImageDecoderMissing
from tests.image_checks import png_chunk
from tests.test_image_decoder import _alpha, _chunks, _made, _png
from tests.test_settings_save import (
    App,
    age_the_sessions,
    check,
    revision,
    save,
)
from tests.test_webapp import LOOPBACK, SAME_ORIGIN
from tests.test_webapp_settings import page_data, rows_of
from webapp.page import STACK_ICON


def upload(client, data: bytes | None, rev=None, path="/settings"):
    """A save of the logo file ``data``, or of the default icon for ``None``,
    and no other change."""
    body: dict[str, object] = {
        "revision": revision(client) if rev is None else rev,
        "changes": {},
        "remove": [],
        "confirmed_deletions": [],
        "logo": None if data is None else base64.b64encode(data).decode(),
    }
    return client.post(path, json=body, headers=SAME_ORIGIN)


def refusal_of(response) -> dict:
    assert response.status_code == 422, response.text
    [error] = response.json()["errors"]
    return error


class TestTheNameRule:
    @pytest.mark.parametrize(
        "name",
        [
            "Acme Security",
            "Société Générale",
            "R-D 2 (EU)",
            "Nguyễn",
            "e\u0301e\u0301",
            "",
            "  ",
        ],
    )
    def test_a_name_of_letters_digits_spaces_and_the_punctuation_passes(self, name):
        assert name_refusal(name) is None

    @pytest.mark.parametrize(
        "name",
        [
            "<b>Acme</b>",
            'Acme "Secure"',
            "Acme\tSecurity",
            "Acme\x00",
            "Acme\u202eytiruceS",
            "Acme\u200b",
            "Acme {{x}}",
            "Acme\\n",
            "Acme $HOME",
            "Acme`id`",
            "AT&amp;T",
            "\u3164",
            "Acme\u115f",
            "Acme\ufe0f",
            "Acme\U000e0100",
            "Acme\u034f",
            "\u0301Acme",
            "Acme \u0301",
            "e\u0301\u0301\u0301",
            "---",
        ],
    )
    def test_markup_control_invisible_and_stacked_characters_are_refused(self, name):
        refusal = name_refusal(name)

        assert refusal is not None
        assert name not in refusal

    @pytest.mark.parametrize(
        "name",
        ["Acme\u17b4", "Acme\u17b5", "Acme \u2139", "Acme 1\u20e3"],
    )
    def test_each_character_that_a_report_shows_as_a_code_point_is_refused(self, name):
        """A Khmer inherent vowel is a mark and U+2139 is a letter, by their
        categories, and U+20E3 is a mark after a digit. A report shows each
        one as its code point, so the name rule refuses it and says so."""
        assert name_refusal(name) == (
            "holds a control, formatting, invisible or emoji character"
        )

    def test_the_limit_counts_the_trimmed_name(self):
        assert name_refusal(f"  {'a' * MAX_NAME_CHARS}  ") is None
        assert name_refusal("a" * (MAX_NAME_CHARS + 1)) is not None


class TestTheReader:
    def test_no_name_and_no_logo_is_the_default(self):
        assert read_brand({}, None) == DEFAULT_BRAND
        assert read_brand({BRAND_NAME_VAR: " "}, None).name == DEFAULT_NAME

    def test_the_name_is_trimmed(self):
        assert read_brand({BRAND_NAME_VAR: "  Acme  "}, None).name == "Acme"

    def test_a_refused_name_reads_as_the_default_and_logs_no_value(self, caplog):
        brand = read_brand({BRAND_NAME_VAR: "<script>"}, None)

        assert brand.name == DEFAULT_NAME
        assert BRAND_NAME_VAR in caplog.text
        assert "<script>" not in caplog.text

    def test_a_stored_png_reads_with_its_size_and_digest(self):
        png = _png(80, 64)
        stored = base64.b64encode(png).decode()

        logo = read_brand({}, stored).logo

        assert logo == Logo(png, 80, 64, hashlib.sha256(png).hexdigest())

    @pytest.mark.parametrize(
        "row", ["not base64!", base64.b64encode(b"GIF89a....").decode(), ""]
    )
    def test_a_row_that_holds_no_png_reads_as_no_logo(self, row, caplog):
        caplog.set_level(logging.ERROR)

        assert read_brand({}, row).logo is None
        assert LOGO_ROW in caplog.text


class TestTheLogoRule:
    def test_a_png_is_stored_as_the_decoded_png_with_no_metadata(self):
        uploaded = _png(128, 64, png_chunk(b"tEXt", b"Comment\x00a secret note"))

        logo = logo_upload(uploaded)

        assert isinstance(logo, Logo)
        assert (logo.width, logo.height) == (128, 64)
        assert logo.png != uploaded
        assert b"a secret note" not in logo.png
        assert logo.png.startswith(b"\x89PNG\r\n\x1a\n")

    @pytest.mark.parametrize("fmt", ["webp", "jpeg"])
    def test_a_webp_or_jpeg_is_stored_as_a_png(self, fmt):
        logo = logo_upload(_made(fmt, 96, 64))

        assert isinstance(logo, Logo)
        assert logo.png.startswith(b"\x89PNG\r\n\x1a\n")

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param(b'<svg xmlns="http://www.w3.org/2000/svg"/>', id="svg"),
            pytest.param(b"GIF89a" + b"\x00" * 32, id="gif"),
            pytest.param(b"BM" + b"\x00" * 64, id="bmp"),
            pytest.param(b"", id="empty"),
        ],
    )
    def test_each_other_format_is_refused_before_the_decoder_runs(
        self, data, monkeypatch
    ):
        monkeypatch.setattr("katra.brand.decode_image", pytest.fail)

        refusal = logo_upload(data)

        assert refusal == f"The file is not a PNG, WebP or JPEG image. {LOGO_RULE}"

    def test_a_file_over_the_byte_limit_is_refused_before_the_decoder_runs(
        self, monkeypatch
    ):
        monkeypatch.setattr("katra.brand.decode_image", pytest.fail)

        refusal = logo_upload(b"\x89PNG\r\n\x1a\n" + b"\x00" * MAX_LOGO_BYTES)

        assert isinstance(refusal, str)
        assert refusal.endswith(LOGO_RULE)

    @pytest.mark.parametrize(
        ("width", "height"), [(513, 64), (64, 513), (512, 63), (200, 20)]
    )
    def test_a_size_outside_the_rule_is_refused(self, width, height):
        refusal = logo_upload(_png(width, height))

        assert isinstance(refusal, str)
        assert refusal.endswith(LOGO_RULE)

    @pytest.mark.parametrize(("width", "height"), [(512, 512), (64, 64), (1, 64)])
    def test_the_edges_of_the_rule_pass(self, width, height):
        assert isinstance(logo_upload(_png(width, height)), Logo)

    def test_a_png_that_does_not_decode_is_refused(self):
        refusal = logo_upload(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

        assert isinstance(refusal, str)
        assert refusal.endswith(LOGO_RULE)


class TestTheSave:
    def test_a_logo_goes_through_the_check_and_the_save_with_a_record(self, tmp_path):
        app = App(tmp_path)
        before = app.stored()

        checked = upload(app.client, _png(128, 64), path="/settings/check")

        assert checked.status_code == 200, checked.text
        assert checked.json()["key_changes"] == {LOGO_ROW: "set"}
        assert app.stored() == before

        saved = upload(app.client, _png(128, 64))

        assert saved.status_code == 200, saved.text
        stored = app.stored()
        assert stored.revision == before.revision + 1
        assert LOGO_ROW not in stored.values
        logo = logo_upload(_png(128, 64))
        assert isinstance(logo, Logo)
        assert stored.logo == logo_value(logo)
        assert app.changed()[-1] == {LOGO_ROW: "set"}
        assert app.app.state.cell.brand.logo == logo
        row = rows_of(app.client)[LOGO_ROW]
        assert row["value"] == logo.digest
        assert (row["image"]["width"], row["image"]["height"]) == (128, 64)

    def test_the_logo_row_shows_its_last_change(self, tmp_path):
        """The logo row shows the account and the time of the newest
        ``settings_changed`` Audit Record that names its settings row, as each
        row that a save sets does."""
        app = App(tmp_path)
        assert "changed_by" not in rows_of(app.client)[LOGO_ROW]

        upload(app.client, _png(128, 64))

        record = [r for r in app.records() if r.entry.event == "settings_changed"]
        assert rows_of(app.client)[LOGO_ROW]["changed_by"] == {
            "account": record[-1].entry.actor.name,
            "time": record[-1].time.astimezone(UTC).isoformat(),
            "seq": record[-1].seq,
        }

    def test_the_default_icon_deletes_the_row(self, tmp_path):
        app = App(tmp_path)
        upload(app.client, _png(128, 64))

        restored = upload(app.client, None)

        assert restored.status_code == 200, restored.text
        assert app.stored().logo is None
        assert app.changed()[-1] == {LOGO_ROW: "removed"}
        assert app.app.state.cell.brand.logo is None

    def test_a_refused_file_says_the_rule_on_the_row_and_writes_nothing(self, tmp_path):
        app = App(tmp_path)
        before = app.stored()

        refused = upload(app.client, b'<svg xmlns="http://www.w3.org/2000/svg"/>')

        error = refusal_of(refused)
        assert error["key"] == LOGO_ROW
        assert LOGO_RULE in error["message"]
        assert app.stored() == before
        assert app.changed() == []

    def test_a_file_of_exactly_the_byte_limit_reaches_the_rule(self, tmp_path):
        """The body limit of the save admits a file of the byte limit, so the
        rule answers it and not the body limit."""
        app = App(tmp_path)
        bare = _png(128, 64)
        pad = MAX_LOGO_BYTES - len(bare) - 12
        file = bare[:33] + png_chunk(b"zzZz", b"\x00" * pad) + bare[33:]
        assert len(file) == MAX_LOGO_BYTES

        checked = upload(app.client, file, path="/settings/check")

        assert checked.status_code == 200, checked.text

    def test_a_name_with_spaces_at_its_ends_is_refused_by_the_value_rule(
        self, tmp_path
    ):
        """The page trims the name; a save that sends the spaces gets the
        refusal of the value rule, so no stored row holds them."""
        app = App(tmp_path)

        error = refusal_of(check(app.client, {"brand.name": "  Acme  "}))

        assert error["key"] == "brand.name"
        assert "whitespace at an end" in error["message"]

    @pytest.mark.parametrize("logo", [7, ["a"], "not base64!"])
    def test_a_logo_of_another_shape_is_a_400(self, tmp_path, logo):
        app = App(tmp_path)
        body = {"revision": revision(app.client), "changes": {}, "logo": logo}

        refused = app.client.post("/settings", json=body, headers=SAME_ORIGIN)

        assert refused.status_code == 400

    def test_a_stale_session_cannot_save_a_logo(self, tmp_path):
        """A logo save needs a recent login, as each Settings write (ADR
        0139)."""
        app = App(tmp_path)
        rev = revision(app.client)
        age_the_sessions(app.store)

        refused = upload(app.client, _png(128, 64), rev=rev)

        assert refused.status_code == 401
        assert refused.json()["reason"] == "reauth-required"
        assert app.stored().logo is None

    def test_the_name_saves_as_a_setting_and_the_cell_holds_it(self, tmp_path):
        app = App(tmp_path)

        saved = save(app.client, {"brand.name": "Acme Security"})

        assert saved.status_code == 200, saved.text
        assert app.stored().values[BRAND_NAME_VAR] == "Acme Security"
        assert app.changed()[-1] == {
            BRAND_NAME_VAR: {"old": None, "new": "Acme Security"}
        }
        assert app.app.state.cell.brand.name == "Acme Security"

    def test_a_refused_name_is_refused_on_its_row(self, tmp_path):
        app = App(tmp_path)

        error = refusal_of(check(app.client, {"brand.name": "Acme <b>"}))

        assert error["key"] == "brand.name"
        assert "Acme <b>" not in error["message"]

    def test_the_process_environment_sets_the_name(self, tmp_path):
        app = App(tmp_path, **{BRAND_NAME_VAR: "Env Name"})

        with app.client:
            assert app.app.state.cell.brand.name == "Env Name"
            row = rows_of(app.client)["brand.name"]
        assert (row["source"], row["value"]) == ("process", "Env Name")

    def test_the_page_shows_the_default_name_and_no_logo(self, tmp_path):
        app = App(tmp_path)

        rows = rows_of(app.client)

        assert (rows["brand.name"]["source"], rows["brand.name"]["value"]) == (
            "default",
            DEFAULT_NAME,
        )
        assert rows[LOGO_ROW]["value"] is None
        assert "brand" in [
            s["id"] for s in page_data(app.client.get("/settings"))["sections"]
        ]


class TestTheLogoRoute:
    def test_it_serves_the_stored_png_with_fixed_headers_to_any_caller(self, tmp_path):
        app = App(tmp_path)
        upload(app.client, _png(128, 64))
        logo = app.app.state.cell.brand.logo
        anonymous = TestClient(app.app, base_url=LOOPBACK)

        served = anonymous.get("/brand/logo")

        assert served.status_code == 200
        assert served.content == logo.png
        assert served.headers["content-type"] == "image/png"
        assert served.headers["x-content-type-options"] == "nosniff"
        assert served.headers["etag"] == f'"{logo.digest}"'
        assert served.headers["cache-control"] == "no-cache"
        assert served.headers["content-security-policy"] == "default-src 'none'"

    def test_a_known_digest_gets_a_304(self, tmp_path):
        app = App(tmp_path)
        upload(app.client, _png(128, 64))
        etag = app.client.get("/brand/logo").headers["etag"]

        again = app.client.get("/brand/logo", headers={"If-None-Match": etag})

        assert again.status_code == 304
        assert again.content == b""

    def test_no_logo_is_a_404(self, tmp_path):
        app = App(tmp_path)

        assert app.client.get("/brand/logo").status_code == 404


class TestTheTabIcons:
    @pytest.mark.parametrize("side", [32, 180])
    def test_each_icon_route_serves_a_square_png_with_the_logo_headers(
        self, tmp_path, side
    ):
        app = App(tmp_path)
        upload(app.client, _png(128, 64))
        logo = app.app.state.cell.brand.logo
        anonymous = TestClient(app.app, base_url=LOOPBACK)

        served = anonymous.get(f"/brand/icon-{side}")
        again = anonymous.get(
            f"/brand/icon-{side}", headers={"If-None-Match": served.headers["etag"]}
        )

        assert served.status_code == 200
        assert served.content == logo_icon(logo, side)
        assert _chunks(served.content)[0][1][:8] == side.to_bytes(4) * 2
        assert _alpha(served.content, 0, 0) == 0
        assert served.headers["content-type"] == "image/png"
        assert served.headers["x-content-type-options"] == "nosniff"
        assert served.headers["etag"] == (
            f'"{hashlib.sha256(served.content).hexdigest()}"'
        )
        assert served.headers["cache-control"] == "no-cache"
        assert served.headers["content-security-policy"] == "default-src 'none'"
        assert again.status_code == 304

    @pytest.mark.parametrize("side", [32, 180])
    def test_no_logo_is_a_404(self, tmp_path, side):
        app = App(tmp_path)

        answer = app.client.get(f"/brand/icon-{side}")

        assert (answer.status_code, answer.json()) == (
            404,
            {"message": "No logo is set."},
        )

    def test_a_logo_with_no_icon_is_a_404_that_says_so(self, tmp_path, monkeypatch):
        app = App(tmp_path)
        upload(app.client, _png(128, 64))
        monkeypatch.setattr(
            "webapp.deployment_settings.logo_icon", lambda logo, side: None
        )

        answer = app.client.get("/brand/icon-32")

        assert (answer.status_code, answer.json()) == (
            404,
            {"message": "The tab icon is not available."},
        )

    def test_the_decoder_makes_each_icon_once_for_each_logo(self, monkeypatch):
        logo = logo_upload(_png(128, 64))
        assert isinstance(logo, Logo)
        runs = []
        real = brand.decode_image

        def counted(data, *, square=None):
            runs.append(square)
            return real(data, square=square)

        monkeypatch.setattr(brand, "decode_image", counted)
        brand._icon.cache_clear()

        for _ in range(3):
            logo_icon(logo, 32)
            logo_icon(logo, 180)

        assert runs == [32, 180]

    def test_a_missing_decoder_is_kept_as_no_icon(self, monkeypatch, caplog):
        logo = logo_upload(_png(128, 64))
        assert isinstance(logo, Logo)
        runs = []

        def missing(data, *, square=None):
            runs.append(square)
            raise ImageDecoderMissing("not built")

        monkeypatch.setattr(brand, "decode_image", missing)
        brand._icon.cache_clear()

        with caplog.at_level(logging.ERROR, logger="katra.brand"):
            icons = [logo_icon(logo, 32) for _ in range(3)]
        brand._icon.cache_clear()

        assert (icons, runs) == ([None] * 3, [32])
        assert "found no image decoder" in caplog.text

    def test_a_logo_the_decoder_refuses_has_no_icon(self, caplog):
        brand._icon.cache_clear()
        changed = Logo(_png(128, 64)[:40], 128, 64, "00" * 32)

        with caplog.at_level(logging.ERROR, logger="katra.brand"):
            assert logo_icon(changed, 32) is None
        assert "refused the stored brand.logo" in caplog.text


class TestThePages:
    def test_a_page_links_the_icons_and_shows_the_logo_in_the_sidebar(self, tmp_path):
        app = App(tmp_path)
        upload(app.client, _png(128, 64))
        logo = app.app.state.cell.brand.logo

        page = app.client.get("/settings")

        version = f"?v={logo.digest[:16]}"
        assert '<link rel="icon" type="image/png" sizes="32x32"' in page.text
        assert f'href="/brand/icon-32{version}"' in page.text
        assert f'href="/brand/icon-180{version}"' in page.text
        assert (
            f'<img class="brand-logo" src="/brand/logo{version}" alt="{DEFAULT_NAME}"'
            ' width="64" height="32">' in page.text
        )
        assert "img-src 'self'" in page.headers["content-security-policy"]

    def test_the_login_page_links_the_icons(self, tmp_path):
        app = App(tmp_path)
        upload(app.client, _png(128, 64))
        anonymous = TestClient(app.app, base_url=LOOPBACK)

        page = anonymous.get("/login")

        assert 'rel="apple-touch-icon"' in page.text

    def test_no_logo_links_no_icon_and_keeps_the_stack_icon(self, tmp_path):
        app = App(tmp_path)

        page = app.client.get("/settings")

        assert "<link" not in page.text
        assert STACK_ICON in page.text
        assert '<img class="brand-logo"' not in page.text
