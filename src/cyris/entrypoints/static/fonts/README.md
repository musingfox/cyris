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
