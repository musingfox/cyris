# Self-hosted fonts

`Geist-Variable.woff2` and `GeistMono-Variable.woff2` are the variable files of the `geist` npm
package, version **1.9.2** (`dist/fonts/geist-sans/Geist-Variable.woff2`,
`dist/fonts/geist-mono/GeistMono-Variable.woff2`), unchanged.

Licence: SIL Open Font License 1.1, copyright Vercel in collaboration with basement.studio; the
full text is `Geist.LICENSE` beside them (the package's `LICENSE.txt`).

SHA-256, so a replacement is a visible change:

- `Geist-Variable.woff2`: `3626eba547294501c8a4d662c7d9ea3b49734409a4c5a1ccf12fa86429b1687e`
- `GeistMono-Variable.woff2`: `5d93ee62680bbec1abc5405c2658311f9396f6f9a821ef8551ec463887e600d4`

`fonts.css` declares the two faces; `onboarding.html.j2`, `settings.html.j2` and `labels.html.j2`
link it before `style.css`, and the published pages and the hosted account page carry its rules
inline (`SiteLinks.font_faces` in `html_digest.py`, `hosted_account.js`). Replace a file only by taking a new pinned version of the package and
updating the version and hashes here.

## Google Sans, for the Google sign-in button

`GoogleSans-Medium-Latin.woff2` is Google Sans cut down for the one button that needs it, drawn to
Google's branding guidelines (`../google-button.css`, `docs/design/ui-language.md` §1). It is **not**
loaded by `fonts.css`: only the settings page and the hosted sign-in pages that carry the button take it.

Source: `ofl/googlesans/GoogleSans[GRAD,opsz,wght].ttf` of <https://github.com/google/fonts> (METADATA.pb:
`license: "OFL"`, upstream <https://github.com/googlefonts/googlesans>, v14.000), SHA-256
`d0a87d835a944b8b40d0e82a5651bb59ab97b936a2aeed5946eb57e7b2a3a90a`. Licence: SIL Open Font License 1.1,
copyright 2025 The Google Sans Project Authors, no Reserved Font Name; the full text is
`GoogleSans.LICENSE` beside it (`ofl/googlesans/OFL.txt`), and redistributing a subset under the OFL is
allowed so long as it travels with it.

Made with fontTools (`instancer`, then `subset`): the variable font fixed at `wght=500` (Medium),
`opsz=18`, `GRAD=0`; Basic Latin U+0020–007E; layout features `kern liga calt ccmp locl mark mkmk`; name
records 2, 4 and 6 set to Medium; written as WOFF2. SHA-256:
`1b8565caea06c46f2be5075c1ed1d1173a6b30f88dbb2e39fe6da17973d7f869`. The Traditional Chinese label's Chinese
characters are outside the subset and draw in the system faces; its `Google` draws in this one.

The G, `../google-g.png`, is not a font: it is Google's official artwork, the 80×80 crop at (40, 40) of
`Android + Web/PNG @4x/Dark/Theme=Dark, Show text=No, Shape=Square, Platform=Android+Web@4x.png` in
<https://developers.google.com/static/identity/images/signin-assets.zip>, unaltered (SHA-256 of the
crop `2ff3c1882456b0e5bc4d7802e186babe0be4067d46bc04d1c88b80b1f57b99f9`). The light palettes' G,
`../google-g-light.png`, is the same 80×80 crop at (40, 40) of
`Android + Web/PNG @4x/Light/Theme=Light, Show text=No, Shape=Square, Platform=Android+Web@4x.png` in the
same bundle, unaltered (SHA-256 of the crop
`3d408fa6f2cdba8c29ee582b76cb2a1f91b31387da09b4472092480aa6de53fa`). Each crop keeps its button's own fill
around the G, the Dark one's `#131314` and the Light one's `#ffffff`, so each style takes its own. The bundle's SVG draws
the G with `foreignObject` conic gradients that Safari and Firefox do not all render, so the raster is
used.
