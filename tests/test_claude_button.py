"""The hosted edition's Claude buttons follow Anthropic's buttons page, from our own site.

https://platform.claude.com/docs/en/manage-claude/oauth-apps/buttons gives the button's HTML, its
CSS and its logo, allows six phrases, and lets a site change only its size and whether it is the
light or the dark button. `static/claude-button.css` is that CSS, the sign-in pages carry it inline
and the settings page links it, and each button holds the logo inline, so no page asks another
origin for anything. `workers/app/test/hosted_claude_login.test.js` loads the two sign-in pages;
this reads the settings template, the catalogs, the stylesheet both pages take their rules from and
the Worker's source, and holds them to the rules.
"""

import json
import re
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
CSS = STATIC / "claude-button.css"

# The phrases the buttons page lists.
ALLOWED = {
    "Sign in with Claude",
    "Sign up with Claude",
    "Continue with Claude",
    "Log in with Claude",
    "Link your Claude account",
    "Link your Claude identity",
}
# The keys of the buttons: /login's and the link page's (the same key), and the settings page's.
BUTTON_KEYS = ("sign_in.claude", "account.claude_link")
# The path of the logo the page gives, which the sign-in pages and the settings template each hold:
# its first and last commands, and how many it has.
LOGO_START = "M11.376 24L10.776 23.544L10.44 22.8"
LOGO_END = "L12.096 23.712L11.376 24Z"
LOGO_COMMANDS = 159


def _rules() -> str:
    return re.sub(r"/\*.*?\*/", "", CSS.read_text("utf-8"), flags=re.DOTALL)


def _rule(selector: str) -> dict[str, str]:
    body = re.search(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", _rules())[1]
    return {
        k.strip(): v.strip() for k, v in (d.split(":", 1) for d in body.split(";") if d.strip())
    }


def _logo(source: str) -> str:
    [path] = re.findall(r'<path fill="#D97757" d="([^"]*)"/>', source)
    return " ".join(path.split())


@pytest.mark.parametrize("key", BUTTON_KEYS)
def test_a_claude_button_says_a_phrase_the_page_allows(key: str) -> None:
    assert json.loads((LOCALES / "en.json").read_text("utf-8"))[key] in ALLOWED


def test_the_settings_button_keeps_its_english_in_zh_hant_as_the_page_lists_no_translation() -> (
    None
):
    zh = json.loads((LOCALES / "zh-Hant.json").read_text("utf-8"))["account.claude_link"]

    assert zh["text"] == zh["source"] == "Link your Claude account"


def test_the_sign_in_pages_have_no_zh_hant_button_since_they_are_english() -> None:
    assert "sign_in.claude" not in json.loads((LOCALES / "zh-Hant.json").read_text("utf-8"))


def test_the_buttons_are_the_dark_variant_in_a_form_with_the_logo_inline() -> None:
    template = TEMPLATE.read_text("utf-8")
    login = LOGIN.read_text("utf-8")

    assert '<link rel="stylesheet" href="/static/claude-button.css">' in template
    assert re.search(
        r'<button class="claude-button claude-button-dark" type="button" id="claude-link"'
        r' aria-describedby="claude-state" hidden><svg xmlns="http://www.w3.org/2000/svg"'
        r' viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="#D97757" d="'
        r'[^"]*"/></svg>{{ t\("account.claude_link"\) }}</button>',
        template,
    )
    # A form posts the sign-in pages' button: a submit button, the page's own words for it.
    assert re.search(
        r'<button type="submit" \${attributes}class="claude-button claude-button-dark">'
        r'\${CLAUDE_MARK}\${escape\(t\("sign_in.claude"\)\)}</button>',
        login,
    )
    assert 'BUILT.files["/static/claude-button.css"]' in login


def test_the_logo_is_the_pages_in_the_template_and_the_worker_alike() -> None:
    template = _logo(TEMPLATE.read_text("utf-8"))
    login = _logo(
        re.search(r"const CLAUDE_MARK =.*?\n  \"</svg>\";", LOGIN.read_text("utf-8"), re.S)[0]
    )

    assert template == login
    assert template.startswith(LOGO_START)
    assert template.endswith(LOGO_END)
    assert len(re.findall(r"[A-Za-z]", template)) == LOGO_COMMANDS


def test_the_stylesheet_is_the_buttons_pages_css_with_a_font_size_that_follows_the_reader() -> None:
    button = _rule(".claude-button")
    dark = _rule(".claude-button-dark")

    assert button["--claude-button-fill"] == "#FFFFFF"
    assert button["--claude-button-fill-hover"] == "#F5F4ED"
    assert button["--claude-button-text"] == "#141413"
    assert button["--claude-button-border"] == "#87867F"
    assert dark == {
        "--claude-button-fill": "#141413",
        "--claude-button-fill-hover": "#262624",
        "--claude-button-text": "#FAF9F5",
        "--claude-button-border": "#73726C",
    }
    assert button["gap"] == "calc(10em / 14)"
    assert button["min-height"] == "calc(40em / 14)"
    assert button["padding"] == "calc(8em / 14) calc(12em / 14)"
    assert button["border"] == "1px solid var(--claude-button-border)"
    assert button["border-radius"] == "calc(8em / 14)"
    assert button["font"].startswith("500 0.875rem/1.4286 ui-sans-serif, system-ui, -apple-system")
    # The one change to the page's CSS: its font-size line, the size change the page allows.
    assert button["font-size"] == "calc(0.875rem * var(--type-scale, 1))"
    assert _rule(".claude-button svg") == {
        "flex": "none",
        "width": "calc(20em / 14)",
        "height": "calc(20em / 14)",
    }
    assert _rule(".claude-button path") == {"fill": "#D97757", "stroke": "none"}
    assert ".claude-button:focus-visible" in _rules()


LIGHT_VARIANT = {
    "--claude-button-fill": "#FFFFFF",
    "--claude-button-fill-hover": "#F5F4ED",
    "--claude-button-text": "#141413",
    "--claude-button-border": "#87867F",
}
DARK_VARIANT = {
    "--claude-button-fill": "#141413",
    "--claude-button-fill-hover": "#262624",
    "--claude-button-text": "#FAF9F5",
    "--claude-button-border": "#73726C",
}


@pytest.mark.parametrize(
    ("theme", "scheme", "variant"),
    [
        ("dark-1", "dark", DARK_VARIANT),
        ("dark-2", "dark", DARK_VARIANT),
        ("dark-1", "light", DARK_VARIANT),
        ("dark-2", "light", DARK_VARIANT),
        (None, "dark", DARK_VARIANT),
        ("light-1", "dark", LIGHT_VARIANT),
        ("light-2", "dark", LIGHT_VARIANT),
        ("light-1", "light", LIGHT_VARIANT),
        ("light-2", "light", LIGHT_VARIANT),
        (None, "light", LIGHT_VARIANT),
    ],
)
def test_a_dark_marked_button_draws_the_variant_of_its_palettes_shade(
    theme, scheme, variant
) -> None:
    css = CSS.read_text("utf-8")
    # `.claude-button-dark` overrides `.claude-button`, so a button carrying both draws the later.
    drawn = {
        **declarations_under(css, ".claude-button", theme, scheme),
        **declarations_under(css, ".claude-button-dark", theme, scheme),
    }

    assert {name: drawn[name] for name in variant} == variant


def test_the_buttons_rules_use_no_token_of_the_sites_and_no_origin() -> None:
    rules = _rules()

    assert set(re.findall(r"var\(--([\w-]+)", rules)) <= {
        "claude-button-fill",
        "claude-button-fill-hover",
        "claude-button-text",
        "claude-button-border",
        "type-scale",
    }
    assert "url(" not in rules
    assert "//" not in rules


def test_the_buttons_colours_are_the_spec_exceptions_for_the_page() -> None:
    # `colour_literals` names each literal `COLOUR_EXCEPTIONS` lacks.
    assert colour_literals(CSS.read_text("utf-8")) == []


def test_the_sign_in_pages_policy_names_claudes_origin_for_the_form_only() -> None:
    source = LOGIN.read_text("utf-8")
    policy = source.split("async function pagePolicy", 1)[1].split("\n}", 1)[0]
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("//"))

    # One origin of Claude's, `auth.claude.com`, which is where the reader's form goes.
    assert 'const CLAUDE_AUTH_URL = "https://auth.claude.com/oauth/authorize";' in source
    assert "[CLAUDE]: { authorize: CLAUDE_AUTH_URL, origin: CLAUDE_ORIGIN," in source
    assert "font-src" in policy
    assert re.findall(r"[^\n]*CLAUDE[^\n]*", policy) == []
    # The only addresses the Worker's login code names are the two providers' and Claude's own
    # published issuer and token endpoint, none of them in a page's markup.
    assert sorted(set(re.findall(r"https://[\w.-]+", code))) == [
        "https://accounts.google.com",
        "https://auth.claude.com",
        "https://identity.anthropic.com",
        "https://oauth2.googleapis.com",
    ]


def test_the_generic_button_rule_skips_the_claude_button_only_on_a_page_that_draws_it() -> None:
    source = LOGIN.read_text("utf-8")

    assert '"button{height:46px;padding:0 24px;' in source
    assert (
        "const SKIPPING_CLAUDE_RULE ="
        ' "button:where(:not(.claude-button)){height:46px;padding:0 24px;";' in source
    )
    assert (
        "drawn(CLAUDE) ? STYLE.replace(GENERIC_BUTTON_RULE, SKIPPING_CLAUDE_RULE) : STYLE" in source
    )


def test_the_settings_field_is_hidden_until_the_worker_answers_and_has_its_own_ids() -> None:
    template = TEMPLATE.read_text("utf-8")
    script = (STATIC / "settings.js").read_text("utf-8")

    assert '<div class="field" id="claude-field" hidden>' in template
    for element in ("claude-state", "claude-link", "claude-unlink", "claude-result"):
        assert f'id="{element}"' in template
    assert 'wireSignIn("claude", {' in script
    assert "`/api/account/${name}`" in script
    # A 404, which a Worker with no Claude client or a browser the field is not drawn to answers,
    # leaves the field hidden.
    assert "if (res.status === 404) return;" in script


def test_the_settings_script_names_the_four_notices_a_claude_link_comes_back_with() -> None:
    script = (STATIC / "settings.js").read_text("utf-8")
    login = LOGIN.read_text("utf-8")

    for outcome in ("linked", "elsewhere", "failed", "pending"):
        assert f'"claude-{outcome}": () =>' in script
        assert f"{outcome}: `${{SHARED_PAGE}}#claude-{outcome}`" in login
