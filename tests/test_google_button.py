"""The hosted edition's three Google buttons follow Google's branding guidelines, from our own site.

https://developers.google.com/identity/branding-guidelines allows three phrases and asks for the
standard G, Google Sans Medium 14/20, a 40px button and 12/10/12px padding. The G and the font are
files of ours (`static/google-g.png`, `static/fonts/GoogleSans-Medium-Latin.woff2`, under the
font's OFL), so no page asks another origin for either.
`workers/app/test/hosted_google_login.test.js` loads the two sign-in pages; this reads the
settings template, the catalogs, the stylesheet both pages take their rules from and the Worker's
policy, and holds them to the rules.
"""

import json
import re
import struct
from pathlib import Path

import pytest
from css_rules import colour_literals, declarations_under

import cyris.entrypoints

pytestmark = [pytest.mark.unit, pytest.mark.guard]

ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(cyris.entrypoints.__file__).parent / "static"
TEMPLATE = Path(cyris.entrypoints.__file__).parent / "templates" / "settings.html.j2"
LOCALES = ROOT / "src/cyris/locales"
LOGIN = ROOT / "workers/app/src/hosted_login.js"
CSS = STATIC / "google-button.css"

# The phrases the guidelines' "Allowed Text" lists.
ALLOWED = {"Sign in with Google", "Sign up with Google", "Continue with Google"}
# The keys of the three buttons: /login's, the link page's second button (the same key), and the
# settings page's.
BUTTON_KEYS = ("sign_in.google", "account.google_link")


def _rules() -> str:
    return re.sub(r"/\*.*?\*/", "", CSS.read_text("utf-8"), flags=re.DOTALL)


def _rule(selector: str) -> dict[str, str]:
    body = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", _rules())[1]
    return {
        k.strip(): v.strip() for k, v in (d.split(":", 1) for d in body.split(";") if d.strip())
    }


@pytest.mark.parametrize("key", BUTTON_KEYS)
def test_a_google_button_says_a_phrase_the_guidelines_allow(key: str) -> None:
    assert json.loads((LOCALES / "en.json").read_text("utf-8"))[key] in ALLOWED


def test_the_settings_button_uses_googles_own_wording_in_zh_hant() -> None:
    # The wording the guidelines' Traditional Chinese page gives (branding-guidelines?hl=zh-tw).
    zh = json.loads((LOCALES / "zh-Hant.json").read_text("utf-8"))["account.google_link"]

    assert zh["text"] == "使用 Google 帳戶繼續"
    assert zh["source"] in ALLOWED


def test_the_three_buttons_are_google_buttons_drawn_by_one_stylesheet() -> None:
    template = TEMPLATE.read_text("utf-8")
    login = LOGIN.read_text("utf-8")

    assert '<link rel="stylesheet" href="/static/google-button.css">' in template
    assert re.search(
        r'<button class="google-button"[^>]*id="google-link"[^>]*>{{ t\("account.google_link"\) }}',
        template,
    )
    assert re.search(
        r'class="google-button">\$\{escape\(t\("sign_in.google"\)\)\}</button></form>`;', login
    )
    assert re.search(
        r'name="provider" value="\$\{GOOGLE\}" class="google-button">'
        r'\$\{escape\(t\("sign_in.google"\)\)\}',
        login,
    )
    # /login takes its rules from the file the settings page links, so the three cannot differ.
    assert 'BUILT.files["/static/google-button.css"]' in login


def test_the_button_is_the_guidelines_dark_style_at_40px() -> None:
    button = _rule(".google-button")

    assert button["background"] == "#131314"
    assert button["color"] == "#e3e3e3"
    assert button["border"] == "1px solid #8e918f"
    assert button["height"] == "40px"
    assert button["font-size"] == "calc(14px * var(--type-scale, 1))"
    assert button["line-height"] == "20px"
    assert button["font-weight"] == "500"
    assert button["font-family"].startswith("'Google Sans'")
    # 12px before the G and 12px after the text, each with the 1px stroke inside; 10px after the G.
    assert button["padding"] == "0 11px"
    assert button["gap"] == "10px"


# Each palette a reader can see: their `data-theme` (None when they chose none) and the system's
# colour scheme.
DARK = [(theme, scheme) for theme in ("dark-1", "dark-2") for scheme in ("dark", "light")] + [
    (None, "dark")
]
LIGHT = [(theme, scheme) for theme in ("light-1", "light-2") for scheme in ("dark", "light")] + [
    (None, "light")
]


@pytest.mark.parametrize(("theme", "scheme"), DARK)
def test_the_dark_palettes_keep_the_guidelines_dark_style_and_its_g(theme, scheme) -> None:
    css = CSS.read_text("utf-8")
    button = declarations_under(css, ".google-button", theme, scheme)
    mark = declarations_under(css, ".google-button::before", theme, scheme)

    assert (button["background"], button["color"], button["border"]) == (
        "#131314",
        "#e3e3e3",
        "1px solid #8e918f",
    )
    assert "border-color" not in button
    assert "background-image" not in mark
    assert mark["background"].startswith("url(/static/google-g.png)")


@pytest.mark.parametrize(("theme", "scheme"), LIGHT)
def test_the_light_palettes_take_the_guidelines_light_style_and_its_g(theme, scheme) -> None:
    css = CSS.read_text("utf-8")
    button = declarations_under(css, ".google-button", theme, scheme)
    mark = declarations_under(css, ".google-button::before", theme, scheme)

    # The guidelines' Light row: fill #FFFFFF, a 1px #747775 stroke inside, #1F1F1F text.
    assert (button["background"], button["color"], button["border-color"]) == (
        "#ffffff",
        "#1f1f1f",
        "#747775",
    )
    assert mark["background-image"] == "url(/static/google-g-light.png)"


def test_each_g_is_its_own_buttons_crop_at_the_same_size() -> None:
    sizes = {
        name: struct.unpack(">II", (STATIC / name).read_bytes()[16:24])
        for name in ("google-g.png", "google-g-light.png")
    }

    assert sizes["google-g.png"] == sizes["google-g-light.png"]
    assert (STATIC / "google-g.png").read_bytes() != (STATIC / "google-g-light.png").read_bytes()


def test_the_g_is_googles_own_png_at_twice_its_size_or_more_and_not_resized_unevenly() -> None:
    mark = _rule(".google-button::before")
    png = (STATIC / "google-g.png").read_bytes()
    width, height = struct.unpack(">II", png[16:24])

    assert mark["background"] == "url(/static/google-g.png) center / 20px 20px no-repeat"
    assert (mark["width"], mark["height"]) == ("20px", "20px")
    assert width == height >= 40


def test_a_google_button_keeps_the_44px_tap_area() -> None:
    assert "inset: min(0px, calc((100% - 44px) / 2))" in _rules()


def test_a_pressed_google_button_fades_as_every_button_does() -> None:
    css = (ROOT / "src/cyris/entrypoints/static/google-button.css").read_text(encoding="utf-8")
    assert ".google-button:where(:not(:disabled)):active { opacity: .7; }" in css


def test_the_font_is_ours_and_travels_with_its_licence() -> None:
    fonts = STATIC / "fonts"

    assert (fonts / "GoogleSans-Medium-Latin.woff2").stat().st_size > 0
    licence = (fonts / "GoogleSans.LICENSE").read_text("utf-8")
    assert "The Google Sans Project Authors" in licence
    assert "SIL Open Font License, Version 1.1" in licence


def test_the_buttons_stylesheet_names_no_origin_but_ours() -> None:
    urls = re.findall(r"url\(([^)]*)\)", _rules())

    assert urls
    assert all(url.startswith("/static/") for url in urls)
    assert "//" not in _rules().replace("/static/", "")


def test_the_sign_in_pages_policy_loads_the_font_and_the_g_from_this_site_alone() -> None:
    policy = LOGIN.read_text("utf-8").split("async function pagePolicy", 1)[1].split("\n}", 1)[0]

    assert "font-src 'self'" in policy
    assert "img-src 'self'" in policy
    # A provider's origin is the form's destination and nothing else, for each provider whose button
    # the page draws (`shown`): the policy names none that is not drawn.
    assert re.findall(r"[^\n]*form-action[^\n]*", policy) == [
        "    [\"form-action 'self'\","
        ' ...shown.map((client) => PROVIDERS[client.name].origin)].join(" "),'
    ]
    assert "GOOGLE_ORIGIN" not in policy


def test_the_settings_page_names_no_third_party_font_or_image() -> None:
    page = TEMPLATE.read_text("utf-8")

    assert "fonts.googleapis.com" not in page
    assert "gstatic.com" not in page
    assert not re.findall(r'(?:src|href)="https?://[^"]*"', page)


def test_the_buttons_colours_are_the_spec_exceptions_for_the_guidelines() -> None:
    # `colour_literals` names each literal `COLOUR_EXCEPTIONS` lacks.
    assert colour_literals(CSS.read_text("utf-8")) == []
