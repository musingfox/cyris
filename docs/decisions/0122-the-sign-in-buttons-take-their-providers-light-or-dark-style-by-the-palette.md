---
status: accepted
date: 2026-12-24
decision-makers: "the owner"
---

# The sign-in buttons take their provider's light or dark style by the palette's shade

Supersedes in part [ADR-0105](0105-a-hosted-reader-may-also-sign-in-with-claude.md): its "Dark
variant (these pages are dark only)". The rest of ADR-0105 stands.

## Context and Problem Statement

[ADR-0105](0105-a-hosted-reader-may-also-sign-in-with-claude.md) drew the Claude button in
Anthropic's Dark variant because, on 2026-12-17, every page was dark. On 2026-12-20 the owner
decided that every page takes one of four palettes that differ only in colour: dark-1 萊姆夜,
dark-2 琥珀炭, light-1 橄欖紙 and light-2 深青霧 (values in
`src/cyris/adapters/output/palettes.json`; prose in
[the UI language](../design/ui-language.md) §2 *Palettes* and the button exceptions in §4).
[ADR-0114](0114-the-reader-picks-a-theme-kept-with-the-settings-and-cached-per-browser.md) lets a
reader pick one, and a page with none picked follows the system. Both providers' guidelines
(<https://developers.google.com/identity/branding-guidelines>,
<https://platform.claude.com/docs/en/manage-claude/oauth-apps/buttons>) define a light and a dark
style and let a site choose between them, not recolour them. Which style does each button take now?

## Considered Options

* One Dark style on every palette
* The provider's style of the palette's shade: Dark under dark-1 and dark-2, Light under light-1 and
  light-2
* Recolour each button to our palette

## Decision Outcome

Chosen option: "the provider's style of the palette's shade", because it is the one choice a
provider's guidelines allow that follows the page: a button recoloured to our palette breaks them,
and one Dark style leaves a dark button on the two light palettes.

* Under dark-1 and dark-2 each button takes its provider's Dark style. Under light-1 and light-2,
  and for a reader who chose none while the system asks for light, it takes the Light style.
* The Claude markup still carries `claude-button-dark` on every button; the CSS puts the light
  values back under the light palettes (`static/claude-button.css`). The Google "G" is swapped for
  `google-g-light.png`, cropped from Google's own asset bundle (`static/google-button.css`).
* Neither button is recoloured to our palettes, and no Neutral style is drawn.

### Consequences

* Good, because each button matches the page's shade and still follows its provider's guidelines.
* Good, because no markup changes: the shade is chosen by CSS alone.
* Bad, because the Claude markup's `claude-button-dark` no longer says which style is drawn; the
  CSS does.
* Bad, because each provider's button now has two styles to keep to the guidelines.

## More Information

* Held by `tests/test_claude_button.py` and `tests/test_google_button.py` (each palette and system
  scheme draws the style of its shade), and `workers/app/test/hosted_claude_login.test.js` and
  `hosted_google_login.test.js` (the sign-in pages carry the light palettes' override).
