---
status: accepted
accepted: 2026-09-17
updated: 2026-12-20
---

# cyris UI design spec

Every change that touches a reader-facing page follows this spec: `src/cyris/adapters/output/templates/`
(archive, digest, raw), `src/cyris/entrypoints/templates/` (settings, labels, onboarding),
`src/cyris/entrypoints/static/` (the settings, labels and onboarding scripts and `style.css`), and any
page added later.

- **This document explains the design direction; the code is the truth.** The rendered pages are the
  reference implementation: the templates in `src/cyris/adapters/output/templates/` and
  `src/cyris/entrypoints/templates/`, the tokens and components in `_tokens.css.j2` and
  `_components.css.j2`, and the palettes in `adapters/output/palettes.json`. This document
  is a cache of what they do and why, and points at them instead of copying their values. When it
  disagrees with the code, the code is right, and this document is fixed in the same change.
- **Where a component still differs from the spec,** restyle it to the spec when you touch it, and do not write another copy of the old style.
- **To depart from the design, write the reason down.** When you need a component or value this
  document does not describe, put the value where the code keeps it (a partial, the palette file, a
  test's constant) and write its reason into this document in the same change.

## 1. Principles

1. **One language, two densities.** Reading surfaces (archive, digest, raw) are loose; operating surfaces
   (raw's triage view, settings) are compact. Both share the tokens and components and differ only in
   which part of the spacing scale they use.
2. **Layers come from background and hairlines first; light and shadow mark only what is raised or lit.** From deepest to lightest the layers are
   `--bg`, `--bg-elev`, `--surface` and `--surface-2`, and object edges are a 1px `--border`. The app
   follows the landing page's look (owner, 2026-12-06), so one thing is raised on purpose: no button
   glows (owner, 2026-12-19: an accent glow read as a generated page), and
   a surface the page raises over its background casts `--shadow-card`: the topic, source and import dialogs, the
   archive's latest-issue card, the triage card, onboarding's step, and the tour's coach, its demo
   link's line and its next-issue explainer (§4 *coach*, *next-issue explainer*, §6 *tour*; owner,
   2026-12-13), which show only on the tour's own pages, never on an issue a run wrote. A resting reading surface casts
   none, so a Topics card or a panel of rows is flat (owner, 2026-12-06). The shadow is a token (`_tokens.css.j2`). The digest's hover focus casts
   no glow and no shadow: the item under the pointer is marked by its `--surface` background alone
   (owner, 2026-12-19).
   The hosted wizard's waiting page has a ring of `--accent` light while an issue is made (§6
   *onboarding*; owner, 2026-12-09). The tour's pointer (§4 *tour pointer*; owner, 2026-12-13) is
   lit on purpose too: soft `--accent` light, `--glow-tour-explained` round what a step explains
   and `--glow-tour-control` round each control that moves the step on, each hugging that one
   element in its own shape, never a container round it, joined to the coach by one line. They
   show only while a step runs, on the tour's own pages, never on an issue a run wrote. The interest map's star chart (§6 *interest*) is the one exception at rest: a tag suppressed now keeps an
   `--accent` halo for as long as its hold lasts, and the star under the pointer glows while it is
   there, because the chart draws "lit" as light rather than as a deeper fill (owner, 2026-11-30).
   The halos are inside the map's SVG, never on a surface. Any other resting surface
   casts no shadow, so the layers stay readable from their backgrounds alone.
3. **Shapes are rounded, in a few sizes the landing page sets (owner, 2026-12-06).** Buttons,
   segmented controls, tags, pills and the settings category list's items are pills, `--r-tag`; inputs,
   selects, notices and a story's image use `--r-field`; toggle tiles, choice lists, checklists, panels,
   tables, the stats card, the Features panel, Topics cards and the archive's headline card use
   `--r-card`; the triage card, the topic, source and import dialogs, onboarding's step card and the tour's coach and next-issue explainer use `--r-step`,
   and `--r-step-sm` below 720px (the topic dialog is the whole screen there, with no radius). Every
   radius is one of these tokens or a dot's `50%`. `--r-control` is the old control radius, which only
   the sign-in mail's button still uses (§6 *sign-in mail*): restyle that component to the tokens above
   when you touch it. What a script draws inside an SVG, the interest map's tag panel, is drawn by that
   script (§4 *interest graph*).
4. **UI text has two voices.** Tabs, field names, states and step markers use the label role (§3).
   Buttons and navigation links use the action role (§3) (owner, 2026-12-06). Both are Geist in normal
   case (owner, 2026-12-19: uppercase mono labels read as a generated page).
5. **Colour has only two meanings.** `--accent` means the primary action, the selected item or a positive
   result, except that a segmented control's selected cell is neutral outside onboarding (§4); `--warn` means a destructive action or an error. A neutral result (for example rejected) uses
   `--text-dim`. Semantic colours are not used for decoration. One exception: on the interest map an
   `--accent` halo marks a tag suppressed now, which is none of the three, and it is mostly on
   down-voted tags (owner, 2026-11-30). `--warn` was not taken instead, since a hold is neither a
   destructive action nor an error. The tour pointer (§4) is `--accent` because it marks the step's
   one action, or the one thing the step explains next to it: it is the primary action's colour
   carried to where the action is (owner, 2026-12-13). Chapter 3's simulated window keeps to the
   three meanings: its connecting step open now is filled `--accent` as the chapter's line is, the
   tool and Cyris once linked are joined in `--accent` (a positive result), and a citation pressed
   has the selected item's `--accent` edge; its typing, the tool's call into Cyris and its marks are
   `--text-dim` or `--text`.
6. **No hardcoded values.** Colours, spacing, font sizes, radii and durations all come from tokens; a
   literal outside the tokens is allowed only as one of the exceptions §2 lists.
7. **The chrome is English; content names its own language.** A screen reader picks its voice from
   `lang` (WCAG 3.1.1, 3.1.2). Every page's `<html lang>` is `en`, the language of its labels, except the hosted
   document pages (§6 *document*), whose labels follow the reader and whose `<html lang>` is the tag of that catalog. A block of
   digest text, which the model writes in `[digest] output_language`, carries that tag as its `lang`, and
   an English control inside it (a vote group, a topic dialog's count and `Close`) carries `lang="en"`. A pebble's title,
   which is the summarizer's translation of the article's headline or, when it gave none, the
   source's own title, carries `lang=""`, since the item does not record which of the two it holds;
   a topic's heading, the summaries and the headline rows' titles, which the model writes in the
   output language, keep its tag. The archive
   headline card's title follows its lead, so a group's heading keeps the tag and a single article's
   title carries `lang=""`. Text passed through
   untranslated, which is the low-score read rows' pebbles, the follow lane's pebbles while
   `digest.summarize_follow` is off, Tracking, a topic dialog's member list and every raw row,
   carries `lang=""`, HTML's unknown
   language: no reliable tag for it exists. So does a pebble, sand line or headline row that holds the
   article's own excerpt, under its own title or a model-written one, because no usable LLM wrote it or the model wrote no summary for
   it; the step that writes that fallback marks the item, so the page and the mail tag those items by
   what wrote them, not by their section. A value that is not a BCP 47 tag, such as a plain language
   name an older config still holds, also renders as `lang=""`, never as a wrong tag.
8. **Ornaments a generated page reaches for are left out (owner, 2026-12-19 and 2026-12-20).** Each was
   on these pages and was removed after the owner saw it beside the page without it:
   - an accent underline under the current page's link: it is `--text` at weight 600 instead (§4 *site bar*);
   - an accent line before a section marker or a landing page kicker: the label role alone marks a section;
   - a glow, a lift or a scale on hover: the digest's hover focus recedes the rest of a layer and moves
     nothing (principle 2), and only the brand mark's petals turn;
   - a grid behind a page: `--grid` is the interest chart's gridline, a mark of data;
   - an index padded with zeros (`001`): a Briefs row shows its plain position;
   - a logo recoloured per theme, or given a glow or another plate (§2, the logo's colour guide).

   These stay, by the owner's choice: the landing page's card hover light and waitlist cursor light,
   the raw page's link underline on hover, Tracking's `▸` before a heading, and the footer's `//`.
   `tests/test_ui_spec.py` holds the removed ones out.

## 2. Token

The complete token set is what `templates/_tokens.css.j2` declares, in that order; `static/style.css`
must match it, and `tests/test_digest_css_partials.py` compares them. A token is added, changed or
removed there, not here.

- **Units are always px.** Sizes are never in rem; em is used only for letter spacing.
- **There is one breakpoint: 720px.** Container widths are 960px for archive and raw and 1240px for digest
  and settings. Layout problems at widths above 720px (for example digest's dead zone in column count at
  880–1160px) are solved with fluid rules such as `auto-fit`, `minmax` and `clamp`, never with a second
  breakpoint.
- **Allowed literal exceptions:** the colour literals are `COLOUR_EXCEPTIONS` in `tests/css_rules.py`: the
  landing page's card shadows. The landing page still writes dark-1's primary hover and its bar's ground
  as literals (`WEBSITE_DARK_LITERALS` in `tests/test_ui_spec.py`); the app takes both from tokens. The other exceptions are the dots'
  `border-radius: 50%`, the digest hover focus's timings and release delay (`digest.html.j2`, §4
  *Hover focus*; owner, 2026-11-02 and 2026-11-12), and the site bar's brand mark
  turning 30° on hover, `.5s cubic-bezier(.2, .7, .2, 1)`, which is the landing page's (owner,
  2026-12-06). The shadow is black because it has to be darker than `--bg`, the deepest token, to
  show under a raised card, `--shadow-card`'s as much as the landing page's; the timings are
  the values the owner settled on for this one effect, and nothing else on the site takes them but
  the interest map's hover, which recedes the rest of the map on the same opacity timing and waits
  the same release delay to let go (owner, 2026-11-30), so they are not tokens. The interest map's
  other numbers are its own: the halo breathes on `pulse`, the keyframes `_tokens.css.j2` holds, and its entrance's
  sweep and fades, and every size it draws, are in its script
  (`adapters/output/scripts/interest_map.js`), which runs them. The topic dialog's zoom, fade, backdrop and
  touch pull (§4 *topic dialog*; owner, 2026-11-12) are the same kind of exception: their numbers live in
  `_topic_dialog_script.html.j2`, which runs them, and the backdrop's in its rule in `digest.html.j2`. The
  tour's motion (§4 *coach*, *tour pointer*, *next-issue explainer*, *simulated window*; owner,
  2026-12-13) is another:
  one curve, the topic dialog's `cubic-bezier(.2, .8, .2, 1)`, and three lengths, 200, 450 and
  650ms, with a new glow's one breath over 2.4s, the scroll cue's one nudge over 1.4s (§6 *tour*),
  the explainer's hold of the issue without a vote for 900ms before it replays the next one, the
  same 900ms between the lines of a chapter 3 answer, and a simulated window's typing, 28ms a
  character;
  their numbers live in `static/tour.js`, which runs them. The pointer's
  geometry, its glow 4px outside its target, its line 2.5px wide with 10px turns ending 12px out
  from the target in a dot of 4.5px radius, is drawing geometry (below), in `static/tour_route.js`. The coach's
  column, `min(400px, 38vw)`, the phone sheet's most, 60% of the window, and the next-issue
  explainer's most, 1040px wide, are layout the owner settled on with the coach, written in
  `static/tour.css`.
  **The Google sign-in button is an exception to this site's tokens as a whole**, not to one colour:
  Google's Sign in with Google branding guidelines
  (<https://developers.google.com/identity/branding-guidelines>) fix the button's look, and a button that
  carries Google's mark has to follow them, so `static/google-button.css` draws it in their values and
  not ours. Under the dark palettes it is the guidelines' Dark style, `#131314` fill, a 1px `#8e918f`
  stroke inside the box and `#e3e3e3` text; under the light palettes (light-1, light-2, and a reader who
  chose none while the system asks for light) it is their Light style, `#ffffff` fill, a 1px `#747775`
  stroke and `#1f1f1f` text, so the button matches the page's shade (owner, 2026-12-20); no Neutral style is
  drawn. All six are in `COLOUR_EXCEPTIONS`; 40px high as the bundle's buttons are, with 12px before
  Google's G, 10px after it and 12px after the text; the text in Google Sans Medium at 14px on a 20px line,
  self-hosted (below). The G is Google's own artwork from its asset bundle
  (<https://developers.google.com/static/identity/images/signin-assets.zip>), cropped from the Dark
  button's 4x PNG (`static/google-g.png`) and from the Light button's (`static/google-g-light.png`) and
  shown at 20px, so it is neither redrawn nor recoloured; each crop carries its button's own fill around
  the G, as the bundle's buttons do, so each style takes its own crop. The guidelines allow a rectangular or a pill shape; it is rectangular with Claude's 8px radius (owner,
  2026-12-17), so the sign-in buttons match. What stays ours is the 44px tap area (the table's *tap area*) and the pressed and disabled states; the
  guidelines give no hover or focus. Its text is 14px times `--type-scale` (§3), as
  every other text is (owner, 2026-12-17); the guidelines' 14px is its size at the normal setting. Its text is one of the guidelines' phrases (`Sign in with Google`, `Sign up with
  Google`, `Continue with Google`) and never `Link Google account`. The Account category's button is
  `Continue with Google`, and the help above it says that it links the account.
  **The Claude sign-in button is the same kind of exception**, to Anthropic's buttons page
  (<https://platform.claude.com/docs/en/manage-claude/oauth-apps/buttons>), which gives the button's HTML,
  its CSS and its logo and lets a site change only its size and whether it is the light or the dark
  button. `static/claude-button.css` is that CSS as given. Every button is marked as its Dark variant
  (`claude-button` with `claude-button-dark`), which the dark palettes draw: `#141413` fill, `#FAF9F5`
  text, a 1px `#73726C` border, `#262624` on hover; under the light palettes the file's last rules put
  the light variant's values back, `#FFFFFF` fill, `#141413` text, a 1px `#87867F` border, `#F5F4ED` on
  hover (owner, 2026-12-20). Both have an 8px radius and are 40px high at the page's 14px, with a 20px
  logo `#D97757` before its words, in the system's sans-serif at weight 500; every one of these
  colours is in `COLOUR_EXCEPTIONS`. It takes none of the site's shape tokens, shadows or states, and its logo is inline and not moved,
  so no page loads anything for it. The one change to the page's CSS is its `font-size` line, 0.875rem
  times `--type-scale` (§3), the size change the page allows and the reader's text size as the Google
  button's; the sign-in pages set no `--type-scale`, so there it is 0.875rem. The sign-in pages' own
  `button` rule skips `.claude-button` (`:where(:not(.claude-button))`), as the page asks of a site's
  rules. Its text is one of the page's phrases: `Continue with Claude` on `/login` and the link's page,
  `Link your Claude account` in Settings, in English in the Traditional Chinese catalog too, since the
  page lists no translation. On the sign-in pages it is the card's width, 12px under the other buttons.
  A new colour exception is added to `COLOUR_EXCEPTIONS`; any other is written into this bullet.
- **The logo is one mark on one plate, in every theme (owner, 2026-12-20).** This is the brand's
  colour guide:
  - The mark is the brand lime `#bfe47a`, `--iris`, on the landing page and the app's pages alike.
  - It sits on a rounded square plate, `rx` 28 of 128, filled `#11111a` and ringed 4 of 128 in
    `#2a2a40` (`--iris-plate` and `--iris-rim`). The three are `:root` tokens no palette overrides. The petals fill .72 of the plate. `website/assets/favicon.svg` is the reference.
  - The plate is why one mark serves dark and light alike; light no longer swaps anything.
  - The smallest size is the site bar's 20px. On hover only the petals turn, never the plate.
  - Never recolour the mark to a theme's accent, and never give it a glow, a gradient or another plate.
  - `#c6ff3d`, the lime before 2026-12-20, stays only in the launch film.
- **Text reaches 4.5:1 on every background,** in every palette (§2 *Palettes*). Every text colour passes 4.5:1 against `--bg`,
  `--bg-elev`, `--surface` and `--surface-2`, so `--text-dim` is the dimmest text there is: labels,
  footers and the rejected state all use it. `--text-faint` is not a text colour; it is for non-text
  marks such as the triage card's hover border, and passes 3:1 against the same four. A faint text
  that passed 4.5:1 would sit within 1.2:1 of `--text-dim`, so the two were merged for text
  (2026-10-02). `tests/test_ui_spec.py` computes the ratios.
- Inline SVG illustration coordinates, paths and stroke widths are drawing geometry, not UI spacing.
  Illustrations inherit token colours; their outer size and margins still use the spacing scale.
- **All spacing is on the scale,** with no exceptions.

### Palettes

Every page takes one of four palettes, which differ only in colour (owner, 2026-12-20): dark-1 萊姆夜,
dark-2 琥珀炭, light-1 橄欖紙 and light-2 深青霧. Their values are `src/cyris/adapters/output/palettes.json`,
each naming the colour tokens `_tokens.css.j2` declares; every other token is shared.

- **Primary and secondary.** The primary colour is `--accent` with its `--accent-dim`,
  `--accent-hover` and `--accent-tint`: the action, the selected item and a positive result (§1
  principle 5). The secondary colour is the hue the neutral ladder takes, `--bg` through
  `--text-faint`; it adds no semantic colour.
- **Where each is declared.** dark-1 is `:root`'s, each other palette is `:root[data-theme="…"]`'s,
  and a page whose `<html>` carries no `data-theme` follows the system: light-1 under
  `prefers-color-scheme: light`, dark-1 otherwise. Each sets its own `color-scheme`, and every
  page's head asks for `light dark` (§6). `PALETTE_RULES` in `tests/css_rules.py` lists the rules;
  `_tokens.css.j2` and `static/style.css` write them out, and the hosted Worker's own sheets build
  them from the file (`paletteRules` in `workers/app/src/hosted_legal.js`).
- **The same contrast rule holds in each.** `--text`, `--text-dim`, `--accent` and `--warn` pass
  4.5:1 against the four backgrounds, and `--text-faint` passes 3:1 as a mark. The primary button's
  `--bg` label passes 4.5:1 on `--accent` and on `--accent-hover`, and `--accent` as text passes
  4.5:1 on `--accent-tint` laid over `--bg` and `--surface`, where the score pill sits. A light
  palette's accent is dark for that reason. `tests/test_ui_spec.py` computes the ratios.
- **The mail** takes light-1 by default and dark-1 under `prefers-color-scheme: dark` (§6 *email*). The
  landing page's light theme is light-1 (`tests/test_ui_spec.py` holds its copy to the file).
- **A reader picks one** in Settings, Interface, Theme: `interface.theme`, "system" or a palette's
  name, kept with the other settings so it follows the reader to each device they sign in on
  ([ADR-0114](../decisions/0114-the-reader-picks-a-theme-kept-with-the-settings-and-cached-per-browser.md)).
  Each page's head runs `templates/_theme_script.html.j2` before any style, which sets
  `data-theme` from the browser's cache (`localStorage` `cyris-theme`), or from the
  `data-theme-saved` a hosted tenant's page is served with, since that page has no storage; a
  value no palette has sets none, so the page follows the system. The server's value refreshes the
  cache when the page asks it anyway: the site bar's `GET /api/vote`, and `GET /api/settings` on
  settings and onboarding. A page that asks neither, such as a signed-out one, uses the cache alone.
- **The logo is not a palette colour** (the logo's colour guide, above).

## 3. Type

The table below is the baseline, for `--type-scale: 1`. It was set on 2026-09-17 and lowered one step
across the board on 2026-09-21 (each value multiplied by 0.875 and rounded): after reading with it, the
original baseline was judged too large, and the multiplier's three steps are for readers to fine-tune, so
`Smaller` should not serve as the normal size.

- **Every `font-size` is written as `calc(baseline * var(--type-scale))`**, with a clamp wrapped inside,
  for example `calc(clamp(46px, 7vw, 84px) * var(--type-scale))`. The later font size setting
  (`digest.type_scale`, ADR-0013) changes only the multiplier, never this table.
- Control heights, column widths and spacing do not scale with the multiplier.
- The multiplier has only three values: 0.875, 1 and 1.125. It is `digest.type_scale` in D1 `settings`,
  set in the Digest category of `/settings`; the app Worker adds `<style>html:root{--type-scale:X}</style>`
  to every HTML page it serves, so published issues follow it too (issues rendered before this setting existed
  have hardcoded font sizes and are unaffected). Opening pages.dev directly always gives 1, and so does the
  mail (§6 *email*).
- No text is uppercased, in CSS or in the HTML: text keeps the case it is written in (owner, 2026-12-19).

| Role | Spec | Used for |
|---|---|---|
| display | Geist 600, clamp(36px, 5.2vw, 56px), line height 1.06, letter spacing −0.035em (Traditional Chinese: line height 1.18, letter spacing −0.015em); no word in it is set apart (owner, 2026-12-19: one accented word reads as a generated page) | Page titles (archive, raw, interest, labels, onboarding, settings) |
| issue title | Geist 500, clamp(56px, 8.75vw, 119px), line height .92, letter spacing −0.03em | The digest masthead title |
| hero line | Geist 600, larger than any other text on the landing page, with tight line height and negative letter spacing; no word in it is set apart (owner, 2026-12-19). The values are `.hero h1` in `website/index.html` | The landing page's hero `h1`, the line under the logo. It stays larger than every `h2` on the page (§4 *landing page*) (owner, 2026-12-02 for the emphasis, 2026-12-03 approving the page) |
| heading | Geist 600, 24px, line height 1.3, letter spacing −0.025em (Traditional Chinese −0.01em) (owner, 2026-12-06) | Panel titles, settings category titles |
| title | Geist 600, 18–19px, line height 1.3 | List items, source names; triage card title 26px, the archive headline card's title 22px |
| body | Geist 400, 18px, line height 1.65, `--text-dim` | Descriptions, summaries |
| small | Geist 400, 14px, line height 1.5, `--text-dim` | Field help, table content |
| label | Geist 500, 12px, normal case, letter spacing 0, `--text-dim` (owner, 2026-12-19) | Tabs, field names, states, section markers, the onboarding step label |
| action | Geist 500, 13px, normal case, letter spacing 0, line height 1.5 (a primary button 600) (owner, 2026-12-06) | Buttons, the site bar's links, a segmented control's cells, a fold's summary |
| data | Geist Mono 400, 14px, `tabular-nums`; archive dates 19px | Dates, scores, counts, URLs, commands |

## 4. Components

Each component has exactly one stylesheet (§7). Heights in the table are fixed and do not change with
`--type-scale`.

| Component | Spec |
|---|---|
| **site bar** | Full width, sticky, height `--bar-h`, frosted: its translucent background over a 24px backdrop blur, and a 1px `--border-strong` at 55% at the bottom (owner, 2026-12-06). On the left, the ring mark (the landing page's inline SVG, 20px, in `--accent`, turning 30° on hover) plus the wordmark `Cyris` in Geist 600, 14px; on the right, links in the action role, `Archive` · `Settings`, spaced `--s-5`. The current page is `--text` at weight 600, with no underline or accent (owner, 2026-12-19). `Settings` reuses the `/api/vote` probe and is hidden when not authorized. An answer with `"votes":false` opens Settings and `Archive` and leaves the vote buttons and `.gated` controls closed; the Worker's answer has no `votes` field and opens them all. `Sign in` shows in its place only on an Access redirect, linking to `/login?next=` plus this page, so signing in returns here; every other probe outcome hides it, the app Worker's own 403 and a failed probe included. `Feedback` (`回饋`) is the hosted edition's alone and is not in the template the editions share: the hosted Worker puts it into the site bar of every page it serves a signed-in reader, the digest, raw and archive pages, the settings page, the wizard and the pending page, just before `Sign out`, so it sits in the same place on all of them, and a self-hosted page has none, since its address would be the hosted operator's (owner, 2026-12-04; §6 *feedback*). `Sign out`, linking to `/logout`, shows last only on the hosted Worker's answer (`"settings_link":true`), so a hosted reader signs out from any page; a cloud or local page never shows it (owner, 2026-11-24). On /settings the brand link and `Archive` show only once the probe answers authorized, which keeps them off a page that has no archive beside it; a local `cyris triage-ui` answers `{"authorized":true}` on its SQLite file and `{"authorized":true,"votes":false}` on D1, so they show there either way, and its archive address says what to do when no page exists yet. The Archive link has its own class, `.archive-link`, so that answer opens it while `.gated` stays closed. The wordmark stays at phone width |
| **interest graph** | Only on the interest page (§6 *interest*), drawn as a star chart (owner, 2026-11-30). Each tag is a small star, `.graph-node`, that always shows its vote polarity: its fill is `--accent` for net up and `--text-dim` for net down, at half strength mixed with `--text-faint` when no hold is on it. Brightness, the tag's largest share of suppression time left, adds the other half on top, so a lit star is suppressed now and a dimmer one has less time left. A tied tag is a hollow ring in `--text-dim`. A tag suppressed now also has an `--accent` halo under its star, wider and stronger the more time is left, that breathes on `pulse` (§1 principles 2 and 5). Its label is in `--font-mono` and `--text-dim`, smaller than the label role so the stars stay the brightest marks, centred under the star and cut with an ellipsis past a fixed width, the whole tag staying in its panel and the table; it carries `lang=""`. The layout keeps every label clear of every other label and star and inside the frame (§6 *interest*). Edges between tags that co-occur are `--border-strong` hairlines, finer than a border so the stars lead. The drawing sits on the `--grid` squares with a `--border-strong` tick at each corner. Pointing at a star lights it, its neighbours' labels in `--text` and its edges in `--accent`, rings it in `--accent`, recedes everything else, and opens a square `--surface` panel with a `--border` edge on the side away from its neighbours, so it covers as few of them as it can: the tag whole in `--text`, then its polarity and votes and its time left in `--text-dim`, in the label role's case, letter spacing and `tabular-nums` but smaller than the role, to fit beside a star (§4 *Interaction*). The sizes are the star chart's own, in `interest.html.j2` and `interest_map.js`; the stars' fills are the component partial's. The page's table gives the same counts, polarity and days left in words, and is the text equivalent of the map |
| **reading progress** | Only on the digest. A 3px strip fixed along the bottom edge of the site bar, inside its box, so it covers none of its links and nothing the bar does not already cover; it takes no pointer events and is hidden from assistive technology. It spans the site bar's inner column, at most 1240px with `--s-4` inside each end as `.site-bar-inner` has, so it starts under the brand and ends under the last link rather than at the window's edges; the digest probe's `progress-in-column-*` checks hold it at 1440 and 2000px. One segment per layer of the issue (§6 *digest*), as wide as that layer's share of the issue's items (a Tracking hit is not an item, so it adds no width), divided by a 1px `--bg` hairline, so the strip reads as one line with small dividers rather than a broken one, as `--s-1` gaps made it until 2026-10-29; each is `--border-strong`. An issue with no layer, only the masthead and Tracking, still draws the strip, as one segment that is that page's whole (owner, 2026-10-31). A layer before the one shown is filled `--accent`, a layer after it is empty, and the one shown fills as far as the bottom of the window has passed through it. Widths come from item counts, not heights, because only one layer is laid out at a time. It moves only with the scroll and the layer switch, with no transition. Without script it is not drawn |
| **layer dock** | Only on the digest, and only with script: a bar fixed along the bottom of the window, full width, frosted like the site bar (`--bg` at 88% over a 24px backdrop blur) with a 1px `--border-strong` at 55% on top (owner, 2026-12-06), its content in the site bar's inner column, height `--s-12`. The page takes the same height as bottom padding, so the dock never covers the last item or a vote, and the root's scroll padding is the dock's height plus the focus ring's reach, so a focused item the browser scrolls into view stops above the dock. On the left, a back control `↑ Features` naming the previous layer (a small secondary button, hidden on the first layer), then the layer shown and its count in the label role, `Topics · 20`, which is how a reader mid-layer knows where they are. On the right, `Skip to 14 Briefs ↓`, a small secondary button naming the next layer and its count, hidden on the last. Skip and back switch layers as a pull does (§4 *Interaction*, *Layers*). On a phone the `Skip to` words are hidden and the button keeps the layer and count |
| **layer edge** | The fade at the edge of a layer that has a neighbour, only with script: a gradient from `--bg` to transparent over the window's bottom `--s-16` while a next layer exists, and over its top `--s-12`, under the site and issue bars, while a previous one exists. It takes no pointer events, so a vote under it still takes its tap. While a reader pulls at the edge (§4 *Interaction*, *Layers*) it deepens by up to `--s-12` and holds a 1px `--accent` line that fills with the pull, beside one line in the label role: `Keep scrolling for 20 Topics`, or `Press ↓ again for 20 Topics` once a key has armed the switch |
| **story image** | A pebble's article image, and a Topics card's (§6 *digest*): `1200 / 630`, `object-fit: cover`, a 1px `--border`, `--r-field` corners in a Features row and the card's own top corners (`--r-card`) on a Topics card (owner, 2026-12-06), on `--surface` while it loads, so a late image moves nothing. A Topics card's image is the card's first child and spans its full width, its negative margins taking back the card's `--s-6` padding, so it keeps only the 1px `--border` along its bottom edge, with `--s-5` below it. At rest it is greyscale at opacity .55, because a full-colour photograph was the loudest thing on the dark page (owner, 2026-10-31); hovering or focusing within its item restores its colour and full opacity, except where a layer switch made by pointer put focus on the item itself, which keeps its ring hidden too (§4 *Interaction*, *Layers*; owner, 2026-10-31). It is decorative (`alt=""`), since the title beside or below it names the article or topic, and loads with `loading="lazy"`, `decoding="async"` and `referrerpolicy="no-referrer"`. An image that fails to load removes its box, and an item with no image has no box at all, never a placeholder. The image is the one the article's feed supplied (`_entry_image` in `adapters/fetch/rss_source.py`, which `workers/rss/src/parse.js` mirrors); the page fetches nothing else. An image URL that two or more articles of one source share in the issue is the site's default picture, not the article's, and is not shown: on 2026-10-30 one news site gave the same logo as the og:image of 29 of its 73 links, and a feed can repeat a picture the same way. A Topics card shows the picture of its first member that has one of its own by that rule, and a card none of whose members has one shows no image (owner, 2026-11-02). Until then only Features showed an image: the 2026-10-31 decision kept Topics as text, and its rule against fetching an article page's og:image still holds, so a topic made mostly of wire reports whose feeds carry no picture, as every CNA section feed is (measured 2026-10-31), usually has none, which the owner accepted. Briefs and the mail show no image |
| **issue bar** | Shared by digest and raw, below the site bar, on `--bg-elev` at 80% with a 1px `--border-strong` at 55% below it, so it reads as the site bar's chrome (owner, 2026-12-06). On the left, the day (data) and the hour (label) the issue's run started, as §6 *Naming an issue* formats them; on the right, the segmented control `Digest` / `All articles`. The two are two views of the same issue |
| **segmented control** | A pill: 1px `--border-strong` outline, `--r-tag`, `--bg-elev` ground, no dividers; each cell is 44px high, `--s-5` left and right, action role, `--text-dim` (owner, 2026-12-06). Selected: `--surface-2` background, `--text`, weight 600, so a selection is a place and not an action (owner, 2026-12-06). Onboarding's controls keep an `--accent` background with `--bg` text for the selected choice, since a choice there is the step's action. Links use `aria-current="page"`, toggle buttons use `aria-pressed` |
| **button** | Height 46px, `--s-6` left and right, action role, `--r-tag` (owner, 2026-12-06). **primary**: `--accent` background, `--bg` text, weight 600, no glow. **secondary**: `--surface-2` at 75% background, `--border-strong` border, `--text-dim` text, text turns `--text` on hover. **danger**: transparent background, `--warn` text and border, `--warn-tint` background on hover. The small size is 34px high, `--s-3` left and right, and still takes taps over 44 × 44 (**tap area**). Pressed (`:active`) lowers opacity to .7 on top of whatever hover state the button already shows, and changes nothing else; .7 stays clear of disabled's .4, so a pressed button never reads as disabled. Disabled is always opacity .4, has no glow, and does not change on hover or press |
| **vote button** | The ↑ and ↓ of a vote group (§4 *Interaction*, *Votes*), on the digest and raw pages: a small secondary button restyled to sit quietly beside the label-role meta text, because a filled, outlined 34px button drew the eye away from the item it votes on (2026-10-29). A `--s-6` circle (`--r-tag`, owner 2026-12-06), its glyph centred with no padding, in `--text-dim` with no background and a transparent border. Hover, on a button neither voted nor failed, gives it the `--border-strong` border, a `--surface-2` background and `--text`; focus is the global `:focus-visible` outline; press and disabled are the button's. Voted (`.done`) shows an `--accent` glyph and border, failed (`.error`) a `--warn` glyph and border on `--warn-tint`, so a cast vote is the one that keeps a border at rest. It still takes taps over 44 × 44 (**tap area**) |
| **tap area** | Every tap target takes taps over at least 44 × 44px, at every width, and a tap lands on exactly one target. A target drawn smaller keeps its drawn size and gets the rest from a transparent `::after`, `position: absolute`, `inset: min(0px, calc((100% - 44px) / 2))`, centred on it: the small button, the site bar's links, and the brand link, whose mark and wordmark are 20px high. Hit areas never cover each other or another target's drawn box, with one exception: the archive's `Digest` link takes taps over its whole headline card or row, and the `All articles` button sits on top of that area because it is positioned and follows `Digest` in the markup. The ↑ and ↓ votes keep their `--s-1` gap and split it at its midpoint, each taking the rest of its 44px outward, and the vote group sits `--s-2` further from what comes before it, so that outward part clears its neighbour: the arrow glyphs fall back to whatever monospace the reader has, so a gap wide enough for two centred areas would hold only for one font's width. The digest's ↗ original link is a 44px-wide box with its glyph centred, because a centred area would reach 18px over the source names and votes on either side. A settings fold's summary takes `--s-1` above it, half the field gap so the control above keeps its taps, and the rest below. A settings tab is itself at least 44px high, because its tab bar scrolls at phone width and clips anything drawn outside it. Text links inside a title or a line of text are exempt, as WCAG 2.5.8 exempts inline targets, and so is a sand card's heading button, which is its heading's text: a tap on any blank part of the card opens the same dialog (**topic dialog**). The page probes' `tap-*` checks measure every target here at 375px, and the digest probe's `archive-*` checks test the `Digest` exception at 375 and 1440px |
| **input / select** | Height 48px, `--s-4` left and right, `--bg-elev` background (`--bg` on a card, whose own ground is lighter), 1px `--border-strong` border, `--r-field`, Geist 16px (owner, 2026-12-06). A select draws its own chevron in `--text-dim`. On focus the border turns `--accent`, even on a field that failed validation; on failed validation the border turns `--warn`, with a notice below. Disabled is opacity .4, as a disabled button is |
| **multi-line input** | `<textarea class="input">`, reusing the input's background, border, radius, font size, and its focus and failed-validation rules; its height comes from `rows`, with `--s-3` padding top and bottom, and it resizes vertically only |
| **field** | From top to bottom: the field name in the label role, help in the small role, the dependency line when one applies, and the control, spaced `--s-2`; a validation notice sits below the control, and so does a line that reports the control's state, such as the detected timezone's. A control an edition caps, the article cap, the votes compared and the three snippet lengths on the hosted edition, says its most the same way, in one small line such as `At most 400.` that is its description too, worded from `limits`; an edition that caps nothing shows none. A reader reads what a setting does before choosing it. Help is always in view and is one or two short sentences: it keeps the facts a reader decides by and leaves the background to the docs, so it is never folded away. A field whose setting does nothing until another holds a value has a **dependency**: while it is unmet, the control is disabled, and one line in the small role, one line below the help, says what it waits for, such as `Clef needs vote similarity on, under Model.` That line is the control's description (`aria-describedby`, beside any refusal notice), since a disabled control leaves the tab order and a screen reader would otherwise never hear why. The page reads the dependency from the values it holds, the other field's unsaved value included, and the line goes and the control returns the moment that field changes, with no reload. A field that only configures another setting's feature, such as the embedder or the votes compared under vote similarity, is hidden while that setting is off instead of disabled, and sits below it (owner, 2026-12-06). A dependency of one option, such as Clef's on vote similarity or on its token, disables that option alone and leaves the rest of the select in reach. A required setting is never locked out of being stored: a disabled control with no stored value shows the value a run takes while the dependency is unmet, such as `Off`, and its category's `Save` stores it, as a detected timezone is stored (§6 *settings*). A field an edition **locks** (ADR-0043) is disabled the same way and for good: one line in the small role below the help says why, worded from `lock_reason.<code>` (`Set by the service's operator.` or `Not included in your plan.`), and is the description of each of its controls; settings of one field locked for one reason share that line, and a locked setting is never marked missing, since it is not the reader's to set. Help is not folded because readers took a `More` fold for finer settings and found an explanation (2026-10-20) |
| **settings fold** | `<details class="more">` that holds finer settings: what it unfolds has at least one control, and its summary names them, such as `Advanced: retry limits`, never a bare `More`. Help is never folded (**field**), and neither is a list that only reports. `tests/test_ui_spec.py` scans the settings and onboarding templates for a fold without a control |
| **category list dots** | Two 6px dots on the right of each item in the settings category list: `--accent` means the category has unsaved changes, `--warn` means the category is missing a required value. Both can show at once, with the missing-value dot on the left |
| **choice list** | Several options for a single choice (for example provider): `--bg-elev` background (`--bg` on a card), 1px `--border` border, `--r-card` (owner, 2026-12-06); each row has `--s-3` top and bottom and `--s-4` left and right, rows divided by a bottom line, `--surface` on hover. The list clips none of its rows, so the first and last take taps into their corners (**tap area**) and round their own outer corners to the list's. The right side shows the state in the label role; a state too long to sit beside the name moves to its own line below it, still on the right, and is never cut off. An unselectable row sets its radio and name to opacity .5, never the state text that says why. On failed validation the border turns `--warn`, with a notice below, as an input's does |
| **checklist** | Several options that can be chosen together: a `fieldset` with its legend in the label role, `--bg-elev` background (`--bg` on a card), 1px `--border` border and `--r-card` (owner, 2026-12-06), and one row per option, the first and last rounding their outer corners to its. Each row is laid out like a choice list's row, with a checkbox in `--accent` and the name in the name role; rows are divided by a bottom line and `--surface` on hover. Every option starts checked, except in onboarding's feed lists, where the reader picks from none (§6 onboarding). The fieldset takes no browser border or padding. An unselectable row sets its checkbox and name to opacity .5 |
| **toggle tile** | Several options that can be chosen together, each a short name the reader picks at a glance rather than reads down a list: onboarding's topics. One press chooses a tile and the next unchooses it. A `role="group"` named by a line in the label role holds one `<button type="button" class="tile">` per option, carrying `aria-pressed`, in a grid of `repeat(auto-fill, minmax(min(100%, 160px), 1fr))`, `148px` below 720px so two tiles still fit at 390px, with `--s-2` gaps. A tile is at least `--s-16` high, with `--s-3` top and bottom, `--s-4` on the left and `--s-8` on the right; `--bg` background on a card, 1px `--border-strong` border, `--r-card` (owner, 2026-12-06), its text left-aligned: the name in the title role at 18px, then a count or state in the label role. A 14px round mark sits `--s-3` in from its top right corner, a 1px `--border-strong` outline while the tile is not pressed and filled `--accent` while it is, so the state never rests on colour alone. Pressed: `--accent` border, `--accent-tint` background, the label in `--accent`. Hover turns an unpressed tile `--surface`; pressing lowers it to opacity .7, as a button's `:active` does. It is a native button, so Tab reaches it and Enter or Space presses it, and it is its own tap target, over 44 × 44 at every width. It replaced a checklist for topics on 2026-10-20: two checklists one above the other read as one long list with no order between them |
| **headline card** | Only for the archive's latest issue. The page's one raised card (owner, 2026-12-06): `--bg-elev` at 90% over `--surface`, a 1px `--border-strong` at 75% border, `--r-card`, `--shadow-card` and `--s-8` padding (`--s-5` below 720px). From top to bottom: an `--accent` `Latest` label with the issue's day (data) and hour (label); the title of the issue's first story, which is its group heading when that story is a group (title role, 22px); the article count (data); the titles of the two topics with the most members (small, joined by ` · `); and two small secondary buttons, `Digest` and `All articles`. A tap anywhere on the card outside `All articles` opens the digest, because `Digest` takes taps over the whole card (**tap area**); hovering or pressing the card hovers or presses the `Digest` button. A field with no data is left out, with no placeholder text |
| **panel** | `--bg-elev` background (`--bg` on a card), 1px `--border` border, `--r-card` (owner, 2026-12-06), its first and last row or head rounding their outer corners to it. An optional head row: `--surface` at 70% background, a bottom line, `--s-3` top and bottom and `--s-5` left and right, the title on the left and a count or action on the right. Adjacent panels are spaced `--s-5`. A panel that holds text and actions rather than rows has a body, `.panel-body`: `--s-5` inside and `--s-5` between what it holds; a part of it under its own name is a `.block`, its name in the label role and its content `--s-2` below. The Account category's panels (§6 *settings*) are the first (owner, 2026-12-02) |
| **account list** | `.account-list`: a list that only reports, in the small role, inside a panel body or a field: indented `--s-6`, as §6 *document*'s lists are, its items `--s-2` apart, a numbered `ol` for steps and a `ul` for the rest. An item may open with its subject in `<strong>`, in `--text` at weight 500, before the rest in `--text-dim`. It is never folded (**settings fold**). It was added for the Account category and the pending page (§6 *account*, owner, 2026-12-02) |
| **topic dialog** | A sand card's members, opened from the card (§6 *digest*; owner, 2026-11-12, settled on a throwaway copy of the 2026-11-12 morning issue, a planning note outside this repo). A native `<dialog>` opened with `showModal()`, one per card, after the cards in their section so hovering it never hovers a card. It is a card raised over the page (owner, 2026-12-06): `--r-step`, `--shadow-card`, `--bg-elev`, a 1px `--border-strong` edge at 75%, at most `--measure-wide` wide and the window's height less `--s-12` above and below, past which it scrolls itself; the page under it does not scroll. Its backdrop is `--bg` at 72%, with no blur. A sticky head, `--s-4` by `--s-6` with a `--border` line below, holds the topic's heading in the heading role (§3), an `h2`, and a small secondary `Close` button. The body, `--s-5` above and `--s-6` at the sides and below, holds the card's whole line in the body role, then a meta row of `N articles` and the topic's vote group, then every member of this issue's sand block as a list carrying `lang=""` (§1): each row is `--s-4` top and bottom with a `--border` line above it, its title link in the title role at 18px (an `h3`), its source names in the label role `--s-1` below, and the member's own stored excerpt, whole (at most 200 characters, §6 *digest*; an issue stored before 2026-11-17 holds 80), in the small role and `--text-dim`, `--s-2` below that and breaking an unbroken run as a Briefs summary does. A member with no stored excerpt shows no excerpt line. It holds nothing else: no pebble, no earlier issue, nothing fetched. Below 720px it is the whole screen with no edge, radius or shadow. It draws in the page's palette (§2 *Palettes*), as every surface does. **Opening:** the card's heading text is a `<button type="button">` inside its `h3`, with `aria-haspopup="dialog"`, so Tab reaches it and Enter or Space opens it; it keeps the heading's look and turns `--accent` on hover, as a title link does. A click on any blank part of the card opens it too; a click on a vote, a link or another control does its own job, and a click that ends a text selection does nothing. Opening puts focus on `Close`. The button also carries `commandfor` and `command="show-modal"`, and `Close` `command="close"`, so a browser that has invoker commands opens and closes it without script; the script cancels those commands and runs its own, with the zoom. **Closing:** Esc, `Close`, a click that begins and ends on the backdrop, or the touch pull below. Every close zooms back into the card, then closes, and focus goes back to the card's heading button. **Zoom:** opening animates the dialog's `transform` from the clicked card's box to its own, a translate and a scale on each axis from `transform-origin: 0 0`, while its opacity goes from 0 to 1 over the first 40% and the backdrop fades with it; closing plays the same frames back into the same card, then calls `close()`. It runs 650ms both ways on `cubic-bezier(.2, .8, .2, 1)`, the hover lift's curve without its overshoot, in the Web Animations API (§2 exception; §4 *Transitions*). Esc reaches it through `cancel`, whose `preventDefault()` holds the close for the zoom; a browser that will not hold it (Chromium, for a second Esc with no activation between) closes at once. A close asked for during the opening reverses it where it is; one asked for while closing is ignored; `close` cancels whatever animation is left. Under `prefers-reduced-motion: reduce` nothing animates: it opens and closes at once. **Touch pull:** as a layer's (§4 *Interaction*, *Layers*, *Pull*), only a touch that starts with the dialog already scrolled to its bottom counts, so the gesture that scrolls it there never closes it; 160px of upward pull closes it, and leaving the bottom or lifting the finger resets it. While pulling, a zero-height sticky row on the dialog's bottom edge shows `Keep pulling to close` in the label role beside a 1px `--border-strong` line that fills `--accent` with the pull, as the layer edge's does. The wheel never closes it. **Votes:** its vote group is the card's, the same `data-story-id` and URLs, and the two move together (§4 *Interaction*, *Votes*). While it is open the layer switcher stands still (§4 *Interaction*, *Layers*). Without script, in a browser without invoker commands, the button does nothing and the members are not reachable from the page; the mail and Discord do not list them (§6 *email*). It replaced the card's `N articles` fold (`<details class="src-fold">`) on 2026-11-12 |
| **source dialog** | A decision on a source cyris made from forwarded mail, opened from its mark on a story card (§6 *digest*; owner, 2026-11-26; ADR-0050). **Mark:** a pill in the card's meta row after its source names, `New source` for a source waiting on the reader and `Stopped` for one the reader stopped, the stopped one in `--warn` text on a `--warn` border and `--warn-tint`. Only story cards carry it. Signed out it is a plain tag. Once the page's probe admits the reader, with the gating that opens the votes, it becomes a `<button type="button">` with `aria-haspopup="dialog"`, whose hover turns its text `--text`, and takes taps over 44px as the small button does (§4 *tap area*). **Dialog:** one native `<dialog>` per page, after the story cards, opened with `showModal()` and filled from the mark that opened it. It is the topic dialog's panel and backdrop at `--measure` wide, never the whole screen, with no zoom and no pull. Its sticky head holds the source's name as the `h2`, carrying `lang=""`, and a small secondary `Close`; its body holds `N items from it in this issue` in the label role, counting every item of the issue that names the source, then one line in the body role saying what its state means (a stopped source's says that mail arriving while it is stopped is deleted and does not come back), then, when every item of the source in this issue arrived forwarded from the reader's own address, one line in the small role saying so, then the decisions its state takes: `Keep` (primary) and `Stop` (danger) for a new source, `Restore` (primary) for a stopped one, and `Stop` for one kept on this page. Opening puts focus on `Close`; Esc, `Close` or a click that begins and ends on the backdrop closes it, and focus goes back to the mark. **Deciding:** a decision closes the dialog and repaints every mark of that source at once (`Kept`, `Stopped`), then posts `{source, decision}` to `/api/vote` behind it. A source's decisions are sent one after another, so they land in the reader's order. A refusal or no answer puts the marks back to the state the door last confirmed, once no later decision of that source is still out, and shows a `notice err` after each card's meta row with the reason and a small secondary `Retry`, which gives focus to the mark before the notice goes. **Correcting:** the probe's answer lists the review each source holds, and a mark it contradicts is repainted, or hidden when the source now holds none; the page adds no mark it was not rendered with. |
| **import dialog** | The hosted wizard's import of sources from the reader's AI tool (§6 *onboarding*; ADR-0076). The source dialog's panel and backdrop, `--s-4` from the window's sides, with a sticky head (the title, a small secondary `Close`) and a sticky foot holding its one notice and its buttons, so neither scrolls away. It shows one screen at a time, named by the head's title, which is the screen's one heading and takes focus as the screen opens. A screen says at most one sentence before what to press, but for the lanes' block on the confirm list and the connect and ask screens' numbered steps, and has at most one primary button; what most readers never need is in one closed fold (`details.more`). The tools offered are data (`TOOLS` in `static/agent_tools.js`, which settings' AI tools category draws from too, with the same drawing of each tool's way to connect), and no other words name one. A tool whose own add dialog a link can open with the URL filled in, Claude on the web, signs in with one primary `Open …` that opens it in a new tab and copies nothing, at most three numbered steps in the tool's own button words, and the URL with a small `Copy URL` for a dialog that did not fill it (owner, 2026-12-11). No line says who may use a tool: that is the tool's rule, which changes outside Cyris (owner, 2026-12-12). The ask screen is three numbered steps: open the tool and start a new conversation; paste the message and send it, the message in its box with, together under it, a primary `Copy the message and open …`, which opens in a new tab the tool's new chat with the message in its box where the tool takes one by link (Claude on the web, whose second step then says to send it and to paste it only into an empty box; owner, 2026-12-19), else the home of the site the tool's connect link opens (`chatSite` in `static/agent_tools.js`), and copies the message as it does, and a secondary `Copy`, which is the primary for a tool with no site to open; and keep this Cyris page open, since what the tool adds shows here to confirm. Under them one small line marked `aria-busy`, a `role="status"`, says the page waits for the tool, after a 6px `--accent` dot that breathes on `pulse` and holds still under reduced motion (owner, 2026-12-18). A foot with nothing in it is not drawn. Opening puts focus on `Close`; Esc or `Close` closes it and focus goes back to what opened it. A click on the backdrop does not close it, because closing clears a token shown once |
| **coach** | The tour's card (§6 *tour*; owner, 2026-12-13, settled on a throwaway prototype). One `<section role="region">` named `Tour`, fixed bottom right `--s-4` from both edges, in the column the page leaves it while a tour runs (§6 *tour*), so it covers nothing a step points at; below 720px a sheet across the window's foot, `--s-2` from its sides, above the layer dock, at most 60% of the window high, and a step scrolls its target above the sheet, with the layer's heading when both fit, and keeps it there through the page's own layout changes until the reader scrolls. It never moves elsewhere. A raised card: `--bg-elev`, a 1px `--border-strong` at 75%, `--r-step` (`--r-step-sm` below 720px), `--shadow-card`, `--s-5` inside (`--s-4` below 720px). From top to bottom: a head with the chapter in the label role, a short `Ch` and its number and name (`Ch 2 · Newsletters`) on one line at 375px in both catalogs (the tour probe's `tour-chapter-label-one-line-*`), in a chapter of several steps the step's `N / M` in the label role with `tabular-nums` (`Done` on the chapter's end card), in `--text` and set right beside `Leave tour`, apart from the chapter's name by a 1px `--border-strong` rule, and a small secondary `Leave tour` on the right; for a step of a chapter, a 1px `--border-strong` line filled `--accent` as far as the chapter has gone; the step's title, an `h2` in the title role at 19px; at most one sentence in the small role; the **task line**, the step's one action, in the small role in `--text` on the `--accent-tint` background, drawn as a notice is but saying what to do rather than what was saved; a note in the small role in `--text`, under it, only when the page has drifted from the step (`Go back to Topics first.`, or the card whose arrows to press); and the actions. A step that asks the reader to do something on the page has no button but `Leave tour`: doing it moves on. A card that only informs has one primary button whose words say where it goes; the end card adds one secondary, a link (§6 *tour*). The welcome card has `Start` alone. A control may sit beside the title on its line: chapter 3's small secondary `Pick another`, back to the tools. In chapter 3's chat the card is as high as it may be from its start, the column's height less the site bar and `--s-4` above and below (below 720px the sheet's most, 60% of the window), so the chat grows inside it and moves nothing on the page; below 720px so is each connecting screen's, and when a new screen is not all in view above the window's foot the card's body scrolls to the window. The window is at least as high as the body, so the body scrolled to it shows the window whole and never a line above it cut in half. A press anywhere on the card cuts what is typing or answering short to its end. The head and the actions stay in view while what is between them scrolls; nothing is cut or ellipsized. Each step moves focus to its title (`tabindex="-1"`), which draws no ring, so a screen reader reads the step and a keyboard reader goes on from there; with focus in the card, a key that scrolls (an arrow, Page Up or Down, Space, Home, End) that the card's body cannot take scrolls the page, so a layer's step is walked by its keys as the page's own are. Focus is never left on the page's body: in chapter 3's chat it stays on what the window's foot offers next, or the card's one way on, and while an answer comes with nothing to press, on the chat's log (the tour probe's `keyboard-walk-*`). A wheel or a touch on the card scrolls the card and never pulls a layer. Esc leaves the tour, except in an open dialog or the next-issue explainer, where it closes that alone. **Motion** (§2, §4 *Interaction*): the card rises in 12px as it fades in, once; a new step's title, sentence and task line rise in 6px as they fade in; the chapter's line fills from where it was over 650ms. Under reduced motion each step is simply there |
| **tour pointer** | How a step points (§6 *tour*; owner, 2026-12-13). A step names, as data in `static/tour.js`, what it explains (one or more: a chapter 3 answer may cite two Topics cards) and the controls that move it on (the vote step both ↑ and ↓, chapter 3's five tools), either left out, and the side its line comes in by; each is the innermost element that is that thing (a title's link, an ↑ button), never the card, row or group round it. A glow on it, a halo rather than a frame: its box 4px outside the element's own box all round, at the element's own corner radius grown by the 4px, so it keeps the element's shape, filled with `--accent` as brightly as its token's light is at that box's edge (10%, the control's 19%), so the light lies evenly on and just round the element and fades outward, with no band where it starts; `--glow-tour-explained` on what the step explains, `--glow-tour-control` on each control that moves it on, each its own glow at its own radius, one element taking the control's when they are one; the control's light is tight, and a control beside another the step lights on its line (↑ and its ↓, 4px apart), or above or below it in its column (chapter 3's tools, `--s-3` apart), has its glow half the space between them out rather than 4px, so the two read as two lights that never overlap, never one round their group. Both tokens are blurred light with no unblurred ring that would read as an outline. One line from the coach's edge into a glow, the first control's when the step names one and else what it explains, leaving the coach outward so it crosses none of its words, in horizontal and vertical runs joined by full quarter circles of 10px, 2.5px wide in `--accent` at 80%, even along its length, ending 12px out from the element's box in an `--accent` dot of 4.5px radius, in the glow's light and clear of the element's text; a target beside the coach and above it is reached up the coach's own column, so the line passes over no article's text; a target with controls beside it on its line (↑ beside its ↓, a Briefs row's title beside its votes) is entered by its bottom or top edge instead, its last run two turns clear of that edge, so the line crosses none of them, and so is a Topics card's title, chapter 1's card to open and each an answer cites, from above, through the cards' top space, so the line never crosses the card beside it in the other column (`static/tour_route.js`). Below 720px the line leaves the coach's left edge where its rounded corner ends, runs straight up that edge's line in the window's left margin and makes one turn into the target, so it passes over no text. A target the sheet still covers, or one outside the page's view (under the site bar, past the dock), gets neither glow nor line. A control in the coach itself (a simulated window's button) is lit where the coach's body shows it, and the line then goes to what the step explains. Below 720px a target at the page's own left edge (the settings page's `Copy`) leaves the margin no room for the turn: the line climbs the margin as before and ends level with the target's middle, beside it, in its light. Both take no pointer events and are `aria-hidden`; they sit above the coach. While a dialog is open only a target in it is lit, the pointer drawn in the dialog above its backdrop, and no line is drawn (the source dialog's `Keep` and `Stop`, §6 *tour*); while the next-issue explainer is open nothing is. A new glow eases in and breathes once over 2.4s; a new line draws out from the coach over 650ms and its dot comes as it arrives; under reduced motion both are simply there. Placed every frame, so they follow scroll, resize and a layer switch |
| **next-issue explainer** | What a vote does, opened by the tour's vote step's ↑ or ↓ (§6 *tour*; owner, 2026-12-13, settled on a throwaway prototype): a modal (`role="dialog"`, `aria-modal`, the page under it `inert`) over a `--bg` scrim at 72%, the topic dialog's panel (`--bg-elev`, a 1px `--border-strong` at 75%, `--r-step`, `--r-step-sm` below 720px, `--shadow-card`) at most 1040px wide, its body scrolling and its buttons kept at its foot over a `--border` line. Its head is `Example` in the label role, its title an `h2` in the title role at 19px, then one sentence in the small role: from the next issue a vote reorders items within their layer, never the first in Features (the Top story, which no vote moves), and vote similarity, a separate setting, can also keep an article out. A state line in the label role says `Without a vote`, then `Next issue`. It shows ↑ and ↓ every time, side by side from 720px up (↓ the wider, its vote similarity case beside its list) and stacked below, each a `--r-card` panel naming its arrow in the label role and saying in the small role what it does, the one pressed with an `--accent` border (the selected item, §1 principle 5) and a plain `You pressed` pill. Each holds a list of the Topics layer, a `--bg` panel of rows in the small role, each row its place in the data role and its title, the related row (one naming the same person, company or organisation) in `--text` with a plain `Related` pill; the replay moves the related row to the top under ↑ and to the bottom under ↓ (each row gliding from its old place over 650ms), the related row then saying where it was (`was #N`) in the label role. Under ↓, a block labelled `↓ with Vote similarity on`, set off by a dashed `--border` line, shows a Topics card losing a very similar article, struck through and dimmed, and becoming a Brief, its layer pill turning from `Topics` to `Briefs`, with one sentence: such an article is kept out for 7 days. As it opens, its body scrolls the pressed case into view, as little as shows it whole, and the replay runs once it is there, so on a phone the ↓ case's move is seen; the related row keeps its `was #N` line's room from the start, so showing it moves nothing. Its one primary button, `Back to this issue`, closes it and ends the chapter; a secondary `Replay` replays. Esc closes it alone; a press on it cuts the replay short to its end. A wheel or a touch on it scrolls it and never pulls a layer. Under reduced motion it opens with the replay's end state and nothing moves. The words come from the catalogs; the invented rows are the demo issue's data (`src/cyris/tour_issue.json`, `next_issue`) |
| **simulated window** | A screen the tour shows that is not Cyris's own page or does nothing (§6 *tour*; the tour's plan, owner, 2026-12-14): chapter 2's Gmail side is its first, chapter 3's AI tool its second. A `--r-card` panel on `--bg` with a 1px `--border-strong`, in the coach under the task line, its bar on `--surface` holding the window's name in the label role and a `Demo screen` pill. Every state of it carries the pill in its own frame. Before its first press, one sentence in the small role says its buttons change nothing in the reader's account (chapter 2), or connect nothing and add nothing (chapter 3, on a tool's form and in its chat before the first question). What it fills in, an address or a search, is in the data role on `--bg-elev` with a 1px `--border-strong`, `--r-field`, and types itself in, a character at a time, before a step goes on; under reduced motion it is simply there. Its one button is a small primary button, the control its step lights; in chapter 3 it sits in the window's foot, on `--bg` over a `--border` line, held at the coach's foot while what is above it scrolls, so what to press is always in view. A tool's own button words are quoted from the catalog, Gmail's in its own English in both catalogs as the settings page's Inbox quotes them (§6 *settings*), and chapter 3's tools' (`Continue`, `Add`, `Detected`, `Connect`, `Add custom MCP server`, `OAuth`, `Add a custom app`, `New Connector`) as the settings page's AI tools steps quote them; Cyris's own sign-in and consent screen is in the words Cyris's screen uses (`oauth.*`), with its secondary `Deny`, which there only says to press `Allow`; no vendor's look is drawn. **Chapter 3's window.** Its bar names the tool alone (`Claude`), or `Cyris · Sign in` on Cyris's own screen, so the name and the pill share one line at 390px. Above it the three named steps of connecting, in the small role on a 2px `--border-strong` line each, the one open now `--accent` and in `--text`, the ones done `--text-dim`, their names wrapping rather than cut. The form's name and URL are fields labelled in the label role; the two linked are two `--r-tag` nodes on `--surface` with an `--accent` edge, joined by a 1px wire that fills `--accent` from the tool to Cyris over 650ms, and a plain `Done in the demo` pill. The chat's bar is held at the card's top while it scrolls; the reader's lines sit right, on `--surface-2` at `--r-card`, a question about an item saying which; each answer opens with the tool's name in the label role and the MCP tool it used in the data role after `Used Cyris:`; a cited item is a button, its title and why, on `--bg-elev` at `--r-card` with a 1px `--border-strong`, pressing it lights that item alone; past articles and proposed feeds are `--r-card` panels on `--bg-elev`. Each line of an answer comes in 900ms after the one before; under reduced motion it is all simply there |
| **way** | One of the routes of equal weight that a press takes at once: the hosted Sources step's three. Buttons of one size, side by side, wrapping onto a next row as the row narrows and one above the other on a phone, every row as high as the tallest (but beside a pending import, §6 *onboarding*): `--bg` background, 1px `--border-strong`, `--r-card`, `--s-5` padding, a name at 18px and one small line saying what happens. Hover is `--surface`. None is primary. One that cannot be taken for now is disabled, at the button's .4 and with no hover or press |
| **list row / table row** | The class name is `.list-row` (`.row` is taken by the digest stats card). `--s-3` top and bottom, `--s-5` left and right, rows divided by a bottom line, `--surface` on hover. Table headers use the label role on `--surface` at 70%. A table sits in its own `overflow-x: auto` container, a `--r-card` panel (owner, 2026-12-06); the interest page's tag table takes the same cells inside its panel |
| **pill** | Geist Mono 12px, `2px 10px`, 1px `--border-strong` border, `--surface-2` background, `--r-tag`. The tour's `Demo` mark is a plain pill (§6 *tour*). The score variant has `--accent` text, an `--accent-dim` border and an `--accent-tint` background, and only a score takes it: a source's lane is a plain pill, because no lane is the positive one (§1) |
| **state text** | The label role's face and size, Geist 500 12px, in normal case. accepted is `--accent`; pending is `--text-dim`; rejected is `--text-dim` |
| **notice** | Save results and errors: the `--accent-tint` background, or for an error `--warn-tint` with its text in `--warn`, and `--r-field` corners, with no bar on any edge (owner, 2026-12-17: the 2px bar bent into a bracket at the rounded corners), small role, `white-space: pre-wrap`, placed beside the button that triggered it. An error message says what happened and how to fix it |
| **destructive confirm** | No `window.confirm`. On the first press, the danger button turns into `Confirm …` in place and takes an `--warn-tint` background; only a second press within 3 seconds acts, otherwise it reverts |
| **section marker** | The label role alone, with no line or accent before it (owner, 2026-12-19) |
| **footer** | `--s-16` above it, then a 1px `--border` and `--s-5` above its text, the same on archive, digest and raw; Geist 12px, normal case, `--text-dim`. It holds generation info, never site navigation. Its one link is the word `Cyris`, pointing to the project's site, so a page that reaches someone who has never heard of cyris says where it came from; the link takes the footer's colour. The mail (§6 *email*) is the one exception: it has no site bar, so its footer also carries the `Archive` · `Settings` links |
| **guided diagram** | The landing page's story, not an app mockup. One canvas drawing stays pinned while six chapters' sentences take turns above it, each with a button in a dock: what comes in, the lanes, the issue in three layers, delivery to the reader or their agent, the reader's votes going back, and the digest evolving. The drawing is streams of light: what comes in is noise, many jittery streams crossing on their way into the logo; what leaves it is calm, two parallel lanes, read and skim, that keep flowing like water under the issue's items, which ride on it. The chapter being read is at full strength and the rest recedes to context, eased with the scroll, never out of sight. Its words are only the names the chapter's text does not give beside it (the sources, the lanes, the layers, the votes), each kept clear of every line and item. The sources are two icons of one size, email and RSS, each named; the platforms a Chinese reader follows writers on are named in a smaller line under the chapter's sentence, never by a logo, and the footer says Cyris is not affiliated with them. Only a platform whose feeds Cloudflare can fetch is named, and English names none, because Substack would stand alone (owner, 2026-12-30). The votes are a dashed, routed line from the reader back to the logo, and the logo answers them: a wave when they first arrive, a beat for each, a ring that stays. It draws only what the pipeline does, with no dates, counts or fictional articles. The text carries the whole story without it: the drawing is `aria-hidden` and has no fake controls. In light it is ink on paper, with the logo on its dark plate (§2). Motion runs on elapsed time and is never rounded to whole pixels. With no script the sentences stand one after another; under reduced motion the drawing follows them, still, at the story's last frame, every part at one moderate level. `website/index.html` is its reference implementation and holds its values (owner, 2026-12-02 and 2026-12-03) |
| **landing page** | `website/index.html`. Dark, with a light preview that is its own page rather than the dark one inverted: paper and a lighter card step, parted by hairlines, the dark lime carrying text and actions (§2 *Palettes*, light-1). English at `/` and Traditional Chinese at `/zh-Hant/`, which `scripts/build_website_zh.py` writes from each string's `data-zh`; the language button is a link between the two. In order: the hero (the logo, the hero line, one sentence, two actions), the guided diagram, *Ways to use it* (three cards, each a drawing, a name, one plain sentence and its link, then a line saying that only hosted Cyris connects to an agent, with a link to `/mcp/`) and the hosted waitlist (a heading, one sentence, the email field, the verification widget, the button and the privacy link). It is a product page: no technical detail unless a line would be false without it. It is the reference for the app's shapes, glow and shadow (owner, 2026-12-06): its cards and panels are rounded and in dark cast a soft shadow, and its buttons are pills, as the app's components now are. What stays its own is its scale: the hero line, the diagram and the cards' sizes. Its buttons take the app's pressed state (owner, 2026-12-03). `website/mcp/index.html`, in both languages the same way, and `website/404.html`, in English alone, take its dark tokens and have no light preview |

### Interaction

- **Focus:** every interactive element has `:focus-visible { outline: 1px solid var(--accent); outline-offset: 2px; }`.
  Only inputs may remove the outline, showing focus by a border colour change instead.
- **Transitions:** only `color`, `background-color`, `border-color` and `opacity` change, plus `filter` on
  the story image alone, over `--t-fast`,
  and `transition: all` is never written. The digest's hover focus is the one exception: it also moves
  `filter`, on its own timings (§2). The landing page is a second
  exception, for that page only: its hero glow drifts, its scroll cue nudges, its chapter sentences
  slide in, and on hover its logo turns and its arrows nudge (`transform`, `opacity`, `filter`), and
  its guided diagram draws on a canvas, all on their own timings, which `website/index.html` holds
  (owner, 2026-12-03). The
  digest and settings rules do not change, and neither does the reduced motion rule below. The digest's
  topic dialog is a third exception (owner, 2026-11-12): its zoom out of a sand card and back moves the
  dialog's `transform` (a translate and a non-uniform scale) and `opacity`, and its `::backdrop`'s
  `opacity`, by script through the Web Animations API, on its own timings (§2), and under reduced motion
  it does not run at all (§4 *topic dialog*). The interest map's star chart is a fourth (owner,
  2026-11-30): its stars and labels fade in and its edges draw themselves (`stroke-dashoffset`) in a
  sweep outward from the centre, by script through the Web Animations API; each halo then breathes
  for as long as the page is open, on the same `pulse`; and its hover recedes the rest of the
  map much further than the digest's hover focus recedes a layer, since a reader follows the lit
  edges to the neighbours and the digest's light step barely shows on a map (the opacity is in
  `interest.html.j2`), on the digest hover focus's opacity timing and release delay (§2). Labels lit
  by a hover change `fill`, and edges `stroke`, over `--t-fast`. Nothing on the map moves: positions are the layout's and stay put. Under reduced motion none of it runs: no
  entrance, no breath, and nothing recedes, as the digest's hover focus recedes nothing. The tour is a
  fifth (owner, 2026-12-13): its coach's entrance and step changes, its pointer, its scroll cue and
  the next-issue explainer's replay (its rows' reordering is a FLIP, each row from its old place to
  its new one) move `transform`, `opacity` and the line's `stroke-dashoffset` by script through the
  Web Animations API, on the timings §2 names, and `static/tour.css` moves nothing; under reduced motion none of it runs
  (§4 *coach*, *tour pointer*). Transform is used only for the triage card's drag and fly-out, on raw
  and on labels, for the digest's topic dialog, for the tour, and on the landing page.
- **Hover** neither moves nor scales, except on the landing page (above); the digest's hover focus
  moves nothing (owner, 2026-12-19). The
  pressed state only lowers opacity, to the button's .7 (§4). A disabled button neither hovers nor
  presses.
- **Hover focus:** on the digest, and only under `@media (hover: hover) and (pointer: fine)`, a reader
  pointing at a pebble, a sand card or a water row sees the rest of its layer recede (owner,
  2026-11-02, settled on a throwaway copy of the 2026-11-01 evening issue over five rounds). The condition is that a direct child is hovered, `.featured-grid:has(> .featured-item:hover) > .featured-item:not(:hover)`
  and its sand and water twins, so a pointer in a gap blurs nothing, and letting go waits 120ms
  (`transition-delay`) so crossing a gap never flashes the layer sharp. The other items blur, grey and dim
  slightly; the one pointed at stays in place on a `--surface` background, with no glow, shadow, lift,
  scale or `--accent` border line (owner, 2026-11-12; the glow, lift and shrink went and the blur
  halved on 2026-12-19). The values and timings live in `digest.html.j2`'s hover
  focus block, and the interest page repeats the timings (§2). Under `prefers-reduced-motion: reduce` the
  rest of the layer does not recede at all (owner, 2026-11-12): no blur, dimming or
  grayscale, because the global rule below cancels the release delay and crossing a gap would flash
  every item sharp. The item pointed at keeps its own styling. Keyboard focus has no hover focus yet;
  it keeps the ring and the story image's colour (§4 *story image*).
- **Reduced motion:** `@media (prefers-reduced-motion: reduce)` cancels transitions, animations and smooth
  scroll globally. The hover focus recedes nothing (see *Hover focus*), and the hovered item's
  background changes at once. The interest map skips its
  entrance, its halos hold still, and a hover only lights the star's neighbours, rings it and opens
  its panel, at once (owner, 2026-11-30). The waiting page's ring holds still. The tour shows each
  step's end state with nothing moving: no entrance, no breath, the line drawn whole.
- **Layers:** the digest shows one layer at a time (§6 *digest*), and a reader crosses into the next
  one only on purpose. These are the rules, settled on throwaway pages on 2026-10-30 and 2026-10-31
  (a planning note outside this repo, versions `b4-keys` and
  `b7-left-wide`):
  - *Pull.* Scrolling down stops where the layer ends. Further wheel or touch movement is a pull,
    shown by the layer edge (§4); 160px of pull switches to the next layer. The pull resets when the
    reader stops for 400ms. The gesture that hits the edge never counts, so a trackpad's momentum
    cannot carry a reader through: a pull starts after 150ms without wheel input, or with a new touch.
    The same holds upward at a layer's top, back to the previous layer.
  - *Keys.* Space, Page Down, the arrow keys, Home and End scroll inside a layer as they always do.
    At an edge a held key, which repeats, never switches. Once a key reaches the edge, the next fresh
    press of a key in that direction switches; a reader who reached the edge by wheel or touch
    first arms it with one press and switches with the second, so one press at an edge never jumps.
    An armed edge disarms after 3 seconds, or when the reader scrolls away from it. Keys do nothing
    in a form field or with Ctrl, Alt or Meta held. `N` switches to the next layer; nothing on the page
    advertises it.
  - *Switch.* The layer left is hidden, not scrolled past. Going forward lands on the next layer's
    `h2` under the bars; going back lands on the previous layer's end, where the reader left it.
    The new layer fades in over 200ms with opacity alone; under reduced motion it appears at once.
    Focus moves to where the reader lands, the nearest point of the new layer (owner, 2026-10-31):
    its `h2` going forward, its last item going back, each with `tabindex="-1"`. The ring shows only
    for a switch made from the keyboard.
  - *Never blocked.* A scrollbar drag, a link to `#` an item in a hidden layer (which switches to
    it first, on load and on a hash change; every pebble, sand block and headline carries an `id`
    for it) and every key inside a layer work as on any page. Find-in-page cannot reach a hidden
    layer; that is accepted, since one layer at a time is the point.
  - *Held by a dialog.* While a topic dialog is open (§4 *topic dialog*) its keys, wheel and touches
    are the dialog's: none of them pulls, arms or switches a layer, and `N` does nothing. The page
    under it does not scroll; the dialog scrolls itself.
- **Votes:** each small ↑ / ↓ vote button is named `More like this` / `Less like this` and carries
  `aria-pressed`, true on the vote this browser cast. While a vote is in flight both buttons of its group
  are disabled, and the request gives up after a fixed timeout; once it settles, focus goes back to the
  button that was pressed, or to the `Triage` switch when the deck has no card left. A vote that does not land puts an error notice right below the row holding its
  buttons, saying why, and a lapsed sign-in says to sign in again; the next vote on that group clears it.
  The triage deck's notice gives the same reason. A topic's vote shows twice, on its sand card and in
  its dialog (§4 *topic dialog*), as two groups over the same URLs: they are one vote, so a vote in
  either disables both while it is in flight and paints both once it settles, and a refused one marks
  and notes both. Focus after it settles follows the rule above, in whichever group was pressed.

## 5. Navigation

```
Archive (/) ──► an issue ─┬─ Digest       ◄── the Discord notification's link lands here
                          └─ All articles (raw) ─┬─ List (default)
                                                 └─ Triage (appears only when authorized)
Settings (/settings): on the site bar, appears only when authorized
     └─ Onboarding (/onboarding): where /settings sends a deployment with no source
Sign in (/login): on the site bar in Settings' place, and only when Access redirects the probe; every other probe outcome hides it, the Worker's own 403 and a failed probe included
Labels (/labels): reached by its URL alone, behind the same sign-in as Settings; not on the site bar
Account confirm (/account/confirm): reached by a mailed account link alone, with no sign-in; not on the site bar
Help (/help), Privacy (/privacy), Terms (/terms): the hosted Worker's document pages, with no sign-in; linked from each other's site bar, every sign-in page, and Help from the settings page's Inbox
Feedback (a `mailto:` to the support address): the hosted edition's alone, on the site bar of every hosted page, just before `Sign out`, and in a section of `/help` (§6 *feedback*)
Tour (/tour): the hosted edition's demo issue (§6 *tour*), reached from the onboarding quiet page; not on the site bar
     └─ Tour settings (/tour/settings): the demo settings page, chapter 2's, reached from chapter 1's end
```

- Every page has the site bar at the top; digest and raw also have the issue bar. Navigation does not go
  in the footer; the footer's project link (§4) leaves the site rather than moving within it.
- A tap anywhere on the archive's headline card or on a row opens that issue's `Digest`, except on its
  `All articles` button, which opens the raw page and shows only when the issue has one.
- There is no separate triage page. Articles are judged in raw's triage view; the deck was retired. `/labels` is not one: it answers a sample drawn to measure the filter, and
  is reached by the URL `docs/operations.md` gives while a sample is being labeled.
- The interest map (`/interest`) is a container page behind sign-in whatever `CYRIS_PRIVATE_ARCHIVE` is, as `/settings` is, with no copy on `pages.dev`, and off for now (§6 *interest*). While it is on, the archive links it in a line under its page head that shows only to a signed-in reader (`.gated`, which the probe reveals unless the answer says `"votes":false`, as a `cyris triage-ui` on D1 does; on its SQLite file it takes votes and reveals the line, ADR-0044).
- There is no previous or next issue. The use case is reading each day's issue on that day.
- On the hosted Worker, while a reader's deletion is pending, every page of the site is the pending
  page (§6 *account*), whose site bar holds `Feedback` and `Sign out` alone: there is nowhere else to go until the
  deletion is cancelled.
- A back link must point to a path that exists. `/triage` is a 404 in production.

## 6. Page layouts

Every page's head links the brand favicon (`favicon.svg`, published at the site root with every
deployment), carries a one-sentence meta description saying what the page holds, and declares
`<meta name="color-scheme" content="light dark">`, and each §2 palette sets its own `color-scheme`, so
scrollbars, select popups and other native controls match the palette. The mail declares its own (§6 *email*).
Geist and Geist Mono come from the page's own site, never a third party
(`src/cyris/entrypoints/static/fonts/README.md`).

**Naming an issue.** A day may hold any number of issues, so a reader knows an issue by the hour its
run started, never by its period (owner, 2026-11-17): the page titles, the issue bar, the archive's card
and rows, the meta descriptions, the mail's subject and brand line, the Discord stats title and a run
alert's subject all say `11/17 0800`, in English and in zh-Hant (`11/17 0800 精選`). One rule everywhere:
the day, a space, then the hour as two digits followed by `00`, with no colon, the start rounded down to
its hour (08:05 is `0800`, 20:59 is `2000`). The day is the CLDR skeleton `Md` and the hour the pattern
`HH'00'`, formatted in the catalog's locale outside any message, from the start the run stored with the
issue, in `general.timezone`; the stored start keeps its full precision, and only the name rounds it. An
issue stored before its start was kept is named by its date alone, `11/17`. The period stays in the file
names and links (`2026-11-17-morning.html`), and none of the issue's surfaces above shows it. /settings
and /onboarding, which are not issue surfaces, still show periods: the schedule's two hours, and the
onboarding notice about its first issue, which names that issue by its date and period.

### archive

Below the page head (label, display, small description), the latest issue is the headline card, and the
remaining issues are split into panels by year and month. A panel's head row has the year and month (data)
on the left and the issue count on the right. Each issue is one row: the day, the hour (label), the
article count (small, only for issues with a record), and two small secondary buttons; at phone width the
two buttons wrap to the next line. Past rows show no topics: a topic title is a sentence rather than a
tag, and of the 91 issues measured on 2026-09-19 only 20 had a topic record.

- The page head's small description opens with one sentence saying what Cyris is, because the archive is
  where the landing page sends a stranger.
- An archive with no issue shows one sentence in the small role where the headline card would be, its
  command in the data role. Like the digest's empty sentence it is not a notice, and it has no box, no
  accent and no spacing of its own (§1).
- Every issue is listed, never truncated, paginated or collapsed, because Pages' recovery rebuilds from
  every issue the index lists.
- An issue is named by the hour its run started, never by its period, and the layout does not assume
  two issues a day (owner, 2026-11-17). A day's issues follow the order in which the schedule fires; rows
  after the first one show their day in `--text-dim`. A row for an issue stored before its start was kept
  leaves the hour empty, so its count and buttons stay in their columns. On a row with no article count,
  the two buttons still line up in the same column.
- The headline card renders from the run's own `DigestContent`, a row's article count from
  `usage_log` and its hour from the stored issue in `digests` (`adapters/store/archive_meta.py`). Why the list is never cut is in
  `docs/architecture.md` §6, *Recovery reads the live site*.

### digest

At the top are the site bar and the issue bar. The masthead has the issue title (`h1`) on the left and the
stats card on the right; the stats column is `min(37vw, 320px)` wide and narrows with the page, so the
wider fallback font before the webfont loads does not run into it. Below 720px it becomes a single
`minmax(0, 1fr)` column. The masthead is always `overflow-x: clip`, so a title widened by the fallback font
is clipped on a phone instead of scrolling the whole page sideways. At 360px the fallback-font title fits
whole at font size `Default` and `Smaller`; only `Larger` clips its right end, until the webfont loads.
That is accepted rather than shrinking the issue title role at phone width. The digest probe's
`title-whole-360` check holds the `Default` case.

The body is four sections in a fixed order: Tracking, then the three layers of ADR-0023, Features
(pebble), Topics (sand) and Briefs (water); the catalog keys keep earlier names (`layer.stories` holds Features, `layer.glance` Briefs). `domain.layers.layer_by_lane` decides each item's layer by
its lane and its member count in this issue alone, never by a score: every `read` or `follow`
article is a pebble, a news topic of two or more articles is sand, and a topic of one article or a kept
headline is water. The mail and Discord take the first three sections in
the same order (§6 *email*). Nothing the run kept is cut from the page: there is no output cap. Empty sections are left
out. Each section is one `<section class="section">`, and its name is printed once, by its section marker
(§4), an `h2`, with no number and no repeated large section title.

**With script, the page shows one layer at a time** (owner, 2026-10-30 and 2026-10-31). The page is
read like the jar of ADR-0023, stones before sand before water, and a reader who stops after one layer
has read a whole thing rather than the top of a long scroll. The masthead and Tracking belong to the
first layer shown; the footer, and anything else after the last layer, belongs to the last. A reader crosses to the next layer by a deliberate pull or key, or by the layer
dock's `Skip`, and goes back the same way (§4 *Interaction*, *Layers*; §4 *layer dock*, *layer edge*).
A switch hides the layer left. Without script every layer shows, stacked, exactly as the markup
orders them, with no dock and no edge, and a sand card's dialog opens only where the browser has
invoker commands (§4 *topic dialog*); the mail and Discord are not affected.

- **Heading levels follow the structure.** `h1` is the issue title; `h2` is the section markers and a
  topic dialog's heading; `h3` is a pebble's title, a sand block's heading, a tracked topic's name and
  a member's title in a topic dialog; `h4` is a Tracking hit. `h3` and
  `h4` are both the title role (§3), with the class `.item-title`: `h3` adds `.lg` for 19px, and `h4`
  and a dialog member's `h3` use 18px. A water row has no heading element.
- **Tracking lists each tracked topic that has a hit this issue, as links only.** A topic is a
  `.thematic-block`: its name as the `h3`, then each hit as an `.article-item` whose `h4` is the
  article's own title link, nearest first, with no summary, no meta row and no vote. A topic with no
  hit is left out, and so is the whole section when none has one. Hits sit outside the issue's article
  count, because a hit is a view of the run's candidates, not a verdict on them. It opens the body
  because a topic is something the reader asked to see.
- **A pebble is one article's row.** `.featured-item`, in the `.featured-grid`: its story image
  (§4) when the article has one, its title link, its own summary (an article the model wrote no
  summary for shows its excerpt, and the issue counts as degraded), its tags, then its meta row. A
  refused vote's notice sits right below the meta row. With an image the item is two columns, the
  image on the left at 280px, its top aligned with the title's, and the text beside it with an `--s-6`
  gap; without one the text takes the full width. Below 720px the image is 112px wide and sits
  beside the title alone, and everything after the title takes the full width, because a summary
  beside the image was too narrow to read at 360px. Features are the read lane's
  summarized articles in the content's order, then the read lane's low-score rows by score, then
  the follow lane.
- **A sand block is one topic of two or more articles.** `.news-cluster`, a card: its story image
  (§4) when a member has one, the topic's heading, one line saying what happened, its tags, then a
  meta row holding the votes alone. The heading is a button, and the card opens its topic dialog
  (§4), which lists every member with its source and excerpt. The card is a flex column, `--r-card`, flat as a resting reading surface (owner, 2026-12-06), on `--bg-elev` at
  90% over `--surface` with a 1px `--border-strong` at 60%, which turns full `--border-strong` on hover, and `--s-6` padding; the heading takes `--s-3`
  below it, the line `--s-4`, and the tags none above and `--s-4` below. The meta row takes
  `margin-top: auto`, so it sits on the card's bottom edge whatever the card holds above it. The line is written for the topic: one or two
  sentences of what happened, in the issue's output language, from one model call per issue
  (`docs/architecture.md` §3.2, *The sand line*). A topic that call leaves without one keeps the
  stand-in, marked untranslated: the first
  member's excerpt of up to 200 characters (owner, 2026-11-17; an uncapped line had run to
  300-5500 characters with bylines and footers, and an issue stored before that day holds 80),
  taken after a wire dateline in brackets at the very
  start of its text, such as `（中央社首爾29日綜合外電報導）`, which would otherwise spend most of
  the line. A dateline carries a day of the month (`29日`), so a short bracket such as `（台電）`
  stays (`src/cyris/service_layer/datelines.json` has the words it ends in). The unopened card shows only the
  first 80 characters of the line, cut as the excerpt is, with a trailing `…` when it ran longer;
  the topic dialog (§4) shows the whole line and each member's whole excerpt. The rule is in
  characters, so no CSS line clamp stands in for it. The mail and Discord show the whole line (§6
  *email*).
- **A water row is one article: its title and the filter's one sentence.** An issue stored before
  the filter assigned topics may hold a topic of one article as a cluster: its row takes the
  cluster's heading and summary in place of the title and the filter's sentence. A row is at least
  44px tall, so a one-line row's vote tap area stops at its
  own edge. Each row is a number, the
  title link and, below the title, the one-sentence summary the filter wrote for that article, in the
  small role's size and colour (§3) under a title in `--text`; its tags follow, and the votes come
  last. The rows were too close to tell apart (owner, 2026-11-02), so they are spaced wider than
  the small role: the list takes `--s-2` above and below, a row `--s-4` top and bottom and `--s-6`
  at the sides, `--s-4` between the number, the text and the votes, and line height 1.6; the
  summary takes `--s-2` above it at line height 1.65, the body role's, and the tags `--s-3` above
  them. The summary
  takes `overflow-wrap: anywhere`: an unbroken run such as a URL breaks inside it rather than widen a
  row whose title column is narrow on a phone. A row with no summary is only the number and the title
  link. When the filter ran without an LLM, by choice under provider `none` or because the configured
  one could not be used, the sentence is the article's plain excerpt, and the row carries `lang=""`
  (§1). The rows are in the vote order. An issue stored with topics of one article as clusters lists
  those first, then the kept headlines, each part in the vote order.
- **Tags take their own row.** An item's tags are pills (§4) in a `.tags` row above its meta row, so
  however many there are, the votes stay where the meta row puts them. A pebble's tags are the ones
  scoring returned for its article this run; an article scored in an earlier run shows none. Sand's
  and water's are their topic's, as the filter gave them.
- **The meta row.** `.meta` is flex, wrapping, spaced `--s-3`, and its font is the label role. A
  pebble's holds its source name, a mark for each of its sources that holds a review (`New source`
  or `Stopped`, §4 *source dialog*), the original link and the vote group, in that order. A sand block's
  holds the vote group alone, and is the one meta row with a rule of its own, `margin-top:
  auto`, which places it and sets nothing else of its look; its topic dialog's holds `N articles` and
  the same vote group. A water row has no meta row; its vote group ends the row. Sand
  and water show no source, host or score outside the topic dialog, and the dialog is the only place a
  sand member's source is named. No item shows a score pill.
- **Every item has exactly one vote group.** A pebble's and a water row's vote is for its article; a
  sand block's one vote is for every member's URL, and its group carries the topic's story id as
  `data-story-id`. A sand block's topic dialog repeats that group, the same story id and URLs, and the
  two are one vote (§4 *Interaction*, *Votes*). The vote group
  stays hidden until the `/api/vote` probe answers authorized, so a reader who cannot vote never sees
  a button that would fail.
- **Features are one article per row** at every width: `.featured-grid` is a single column and one `--r-card` panel with its own 1px `--border`, its
  lines drawn on each row's bottom edge. The rows stay hairline rows, so the layer keeps its density:
  it is not a card per article, and a row has no radius, margin or shadow of its own, except that the row
  under the pointer takes `--r-card` corners on its `--surface` background (owner, 2026-12-06). Articles side by side read badly once
  they carried images (owner, 2026-10-31).
- **Sand cards fill the column as a grid:** `.sand-grid` holds them with
  `repeat(auto-fill, minmax(min(100%, 340px), 1fr))`, an `--s-8` row and `--s-6` column gap and
  `align-items: stretch`, so the 1240px column holds three side by side and a phone one, with no
  column count and no breakpoint, and the cards of one row are one height: a card without an image
  leaves the space above its meta row empty (owner, 2026-11-02). `auto-fill` keeps a lone card a
  column wide rather than stretching it across the page. Each card keeps the prose measure inside it.
  The digest probe's
  `sand-side-by-side-1440` and `sand-stacks-360` hold it.
- The only breakpoint is 720px, all body spacing is on the §2 scale, and the only glow is, on the tour's demo issue alone,
  the tour pointer (§4 *tour pointer*, §6 *tour*).
- **Prose stops at `--measure-wide`.** Every summary and the empty or degraded
  note is at most `--measure-wide` wide, so a line stays readable when the container is 1240px; a card
  narrower than that is unaffected. Headings and meta rows take the full width. It is wider than
  `--measure` because at 640px a full-width card's summary ended halfway across and read as a broken
  line; 760px is about 42 Chinese characters at 18px. `--measure` stays the mail's and `/settings`'
  width.
- **An issue says when it is empty or degraded.** An issue that includes no article opens its body with
  one sentence in the small role: the run kept no article, and
  `All articles` (linked when the raw page exists) lists each one with its verdict. The sentence does
  not repeat how many articles the run received; the stats card beside it says so. It is not a notice,
  because an empty issue is neither a success nor an error (§1). A degraded issue, one where a step went
  on without a configured LLM that could not be used, opens its body with a `--warn` notice saying some
  or all of it is unscored or plain excerpts and that the provider and its key on Settings are what to
  check. An issue made with provider `none` is plain excerpts by choice and shows no notice.

### raw

The page head's label gives the article count and the source count, and below it is the segmented control
`List` / `Triage`, defaulting to `List`. `Triage` reuses the `/api/vote` probe; when not authorized the
whole segmented control is hidden and the page shows only the list. The two views share one set of data,
and switching does not reload.

- **list view:** one panel per source; each row is, in order, the state text, the score (data), the title
  link and the small vote buttons. At phone width the title wraps to the next line.
- **triage view:** one card at a time, whose face is the source (label) and the title (title role, 26px).
  The card is onboarding's step card (owner, 2026-12-06): `--r-step` (`--r-step-sm` below 720px), `--bg-elev` at 90%
  over `--surface`, a 1px `--border-strong` at 75% border and `--shadow-card`, the one raised thing on its view; tilting towards
  up turns the border `--accent`, tilting towards down turns it `--warn`. Swiping left is down, swiping
  right is up, and a tap opens the original in a new tab. The card takes keyboard focus as a link, and
  Enter on it opens the original the same way. While the card or a deck button has focus, ← votes down
  and → votes up as the swipes do, one vote per press; a held key votes once, and a modified arrow is
  left to the browser. Focus stays where it was, or moves to the `Triage` switch once no card is left.
  Below it, a danger `Down` and a primary `Up` button sit side by side, both 56px high, for desktops
  without touch; above it, a label shows `N remaining`. Cards take only articles whose state is still
  pending and that have not been voted on yet; to overturn an article the pipeline has already judged,
  vote in the list view. With no cards left, only `0 remaining` remains.
- A voted article shows its state in both views: the list's state text turns `accepted` for up and
  `rejected` for down. On a later visit, a vote this browser remembers changes only a row rendered
  `pending`, because each run applies the votes cast before it. Votes go through the existing promote Worker, with no new backend.
- The drag and fly-out are the only transform motion on the site, besides labels' card (§4
  *Interaction*), and are cancelled under reduced motion.

### labels

`/labels` answers the latest blind-label draw `cyris labels draw` keeps in D1 (earlier draws stay for the report, ADR-0093), one item at a time. The same
container serves it as serves settings, behind the same sign-in, and it reuses raw's triage card with
these differences, which keep it blind:

- The card's face is the source (label), the title (title role, 26px) and the article's excerpt (small),
  the last two with `lang=""`. Nothing the pipeline decided shows: no state text, score, lane, tags or
  rejection reason, and the server deals the sample in its own order, which is shuffled across verdicts.
- Below the card, a danger `Down`, a secondary `Skip` and a primary `Up` sit side by side, all 56px high.
  Up and down are written to the article as a digest vote; a skip is kept on the sample alone.
- Above it, the page head's label shows `N of M answered · K remaining`. With no item left the card and
  its buttons go, and one small sentence says which command to run next.
- The swipes, the tap and Enter that open the article, the lean colours, the answer-first fly-out and
  reduced motion are raw's triage view's; raw's arrow keys do not answer here. A skip does not fly:
  the next card replaces it. An answer that does not land leaves the card in place with an error
  notice below the buttons saying why.
- The page is 600px wide, raw's deck width, with settings' gutters. The site bar is settings', with no
  item marked current.

### settings

`/settings` is a single page that switches categories by hash. It is not split into several paths, because
the Worker's `PROTECTED` (`workers/app/src/router.js`) matches `/settings` only as the exact path.

The categories' hashes and their order are `SETTINGS_HASHES` in `tests/test_ui_spec.py`; the table lists
them in that order and says what each holds. Inbox, AI tools and Account are the hosted page's alone,
Inbox after Sources, AI tools just before Account and Account the last (owner, 2026-12-02 and
2026-12-11; ADR-0062, ADR-0067): a local or cloud deployment has no newsletter address, no MCP
endpoint and no account, so its page has the other seven.

| Category | Contents |
|---|---|
| Model | LLM provider (a choice list, showing on the right whether the key is ready, with a last option `None — plain excerpts` meaning no LLM is called and only original excerpts are shown), model, a real call to verify before saving; the vote similarity switch, then the embedding provider and model and the number of votes compared against, shown only while the switch is on (owner, 2026-12-07) |
| Digest | The two publishing periods, the time zone (a select, below), the output language (a select, below), the style prompt (multi-line input), the font size (a select: Smaller 0.875 / Default 1 / Larger 1.125; while unset it shows its starting value, Default), the vote order (a select: Off / On), and who judges it (a select: Your topic votes / Clef), whose Clef option depends on vote similarity being on and on a Workers AI token, which `GET /api/settings` reports as `clef_ready` (§4 *field*), whether follow articles are summarized (a select: Off / On), then the vote half-life and the topic lifetime (number inputs, in days) |
| Interface | The language of the deployment's own pages (ADR-0102): one select, `Interface language`, holding the same languages as the output language and a first option `Same as output language`, which is the stored empty value and what an unset key shows. A save that changes the language the page is worded in reloads the page in it. Then `Theme` (§2 *Palettes*): a radio group of five choices, System first and then the palettes in `palettes.json`'s order, each a swatch and its name; a swatch is one `--s-4` square at `--r-control` in a 1px `--border` outline, split on its diagonal with a hard stop: its palette's `bg` top left and `accent` bottom right, and for System dark-1's `bg` and light-1's `bg` (owner, 2026-12-20). Choosing one shows it at once; Save keeps it |
| Pipeline | The hours to look back, the article limit per pass, the score threshold for grouping the Top story, how many characters each of the three steps reads, the reasoning effort (a select: Default / Low / Medium / High) |
| Notifications | Discord webhook, with a stored value shown masked; a danger `Turn off` uses the destructive confirm, and after it the field is cleared and `Notifications are off.` is shown; then Send notifications to and Sender address, shown in full, where an empty Send notifications to means no mail and Save sends a test message before storing the pair |
| Sources | A type filter (All / RSS / Newsletter), `Add source`, and after it a secondary `Import OPML`, shown only where the table can be written and disabled while a source editor is open: it takes an OPML file and adds its feeds as `Add source` would, the notice saying which of how many it is on while both buttons are disabled, the rows are locked as while a save is out and focus waits on the notice, then one notice saying how many were imported and already there and naming the first five that were not, each with why, an unbroken run in it such as a URL breaking anywhere; after a load of the table that fails, or a session that ends partway through, `Import OPML` stays disabled until a load succeeds; table columns are name, type, lane, feed or sender, and tags; an RSS source that `cyris doctor` would warn about (the feed health thresholds in `src/cyris/feed_health_rules.json`) shows one line under its name, in the small role coloured `--warn` because a failing feed is an error (§1), saying why, such as `3 failures in a row · HTTP 503` or `no article in 30 days`, and a healthy one shows nothing; a source cyris made carries a `New source` pill after its name, and a stopped one a `Stopped` label; clicking a row, or pressing Enter or Space on it, expands it for editing in place, with focus on the Name field, and `Cancel` puts focus back on the row, or on `Add source` for a new one; a save, retire, stop or restore that fails puts focus back on its button, a retire that lands puts it on `Add source`, and a stop or a restore that lands puts it on the source's row; the form shows only the fields that type needs; `Retire` uses the destructive confirm, and retires the last source like any other: a table with none is a deployment waiting for onboarding; on a newsletter source it reads `Stop` (`Confirm stop` when armed) and keeps the row, marked `Stopped`, and a stopped row's editor shows a primary `Restore` in its place |
| Inbox | The hosted edition's alone (ADR-0062). Three fields and a line. `Newsletter address`: help saying to forward newsletters to it from the reader's own mailbox and to keep it private, then the address in `--font-mono` and `--text`, breaking anywhere, with a secondary `Copy` and a notice beside it; with no address, one small line saying to write to the support address instead. `Forward newsletters from Gmail`: an **account list** of four small-role steps, numbered, in this order: subscribe to newsletters with the reader's own email, since some newsletter sites refuse this address; in Gmail on a computer open Settings, See all settings, Forwarding and POP/IMAP and press Add a forwarding address with the address above; Gmail's verification message shows under `Waiting mail` within a few minutes, and its confirmation link is opened, or its code entered in Gmail if the message shows one; then a filter on the newsletters' senders, Create filter, Forward it, so that only newsletters are forwarded. Gmail's menu names are Gmail's own English ones in both catalogs, quoted in the Chinese, and nothing else is claimed about Gmail (source: Google's Gmail help, support.google.com/mail/answer/10957, read 2026-12-04). `Waiting mail`: help saying what is listed and that the next issue reads it, so a confirmation is done before then, and how long Gmail's confirmation stays; a secondary `Refresh`; then one **panel** per mail, newest first, `--s-5` apart and no wider than `--measure`: the subject in the head (`(no subject)` when it has none), then in the body `From <sender> · <arrival>` in the small role, the **block**s `Confirmation link` (Gmail's forwarding verification link alone: from Gmail's verification sender, an https link on `google.com` with the `vf-` path, all three in `workers/app/src/hosted_inbox_hints.json`; shown first and only when the mail holds no code, and for no other mail), `Codes in this mail` and `Links in this mail`, each an **account list** shown only when it holds something, and `Text`, the mail's text in the small role keeping its line breaks, with a small line under it when the text was cut. A link opens in a new tab, its words in `--text` with its host beside them in `--font-mono` and `--text-dim`, so words a sender chose cannot pass for another site; in the mail panel every grid, the form's and fields' included, takes one `minmax(0, 1fr)` column and the link items break anywhere, so a long URL wraps inside the panel and never widens it, while other panels' grids keep the shared rules. Nothing of a mail is rendered as markup: no HTML, image or style of it reaches the page. `No mail is waiting.` when there is none. Until the answer arrives, `Loading your inbox…` follows the description and its replay entry; a failure is an error notice at the top of the category. The last line links `/help`. Its head offers the tour's chapter 2 again |
| Tracking | `Add topic` and a table of tracked topics: name, description, threshold and embedding model; a row, its editor, `Cancel`, focus and the locked editor behave as a source's do; the editor holds the name (read-only once saved), the description (multi-line input), the threshold (a number from 0 to 1, with no default) and the embedding model, which a new topic fills with the model the next run embeds with; a topic set for another model shows one line under its name, in the small role coloured `--warn` because the run skips it, saying so; `Remove` uses the destructive confirm. No topic is a valid answer: the table says `No topics yet.` and the category never takes the `--warn` dot |
| AI tools | The hosted edition's alone (ADR-0067, ADR-0076, ADR-0084; owner, 2026-12-11), just before Account. After the heading and its one sentence, `Your AI tool`: one secondary button per tool the import dialog offers (§4 *import dialog*), in its order and with its labels, in a grid of `repeat(auto-fill, minmax(min(100%, 160px), 1fr))` with `--s-2` gaps; the chosen one carries `aria-pressed` and a segmented control's selected look (`--surface-2`, `--text`, weight 600) with a `--text-dim` border, so a choice is a place and not an action. Below it the chosen tool's way to connect, worded and drawn as the dialog's connect screen, by the same code (`toolWay` in `static/agent_tools.js`): its name in the label role (`Connect …`), the dialog's intro line, then for Claude on the web, which signs in by OAuth (owner, 2026-12-11), the primary `Open Claude`, which opens claude.ai's add dialog prefilled with the URL in a new tab and copies nothing, three numbered steps (remove a Cyris connector Claude already has, then `Continue` and `Add` keeping what is marked `Detected`; `Connect` if it shows; sign in to Cyris and `Allow`), and the URL with a small `Copy URL` for a dialog that did not fill it, and no key whatever the key's state; for another tool that signs in by OAuth, the primary link to its site, which copies the URL as it opens it (`Copy the URL and open …`), and its steps, whose URL step says the URL is already copied with the URL and its `Copy` in the step that pastes it, and no key; for a tool that signs in by OAuth once one line in a terminal has added it (Codex, Antigravity, Grok Build; owner, 2026-12-24), no link, and its steps, the first holding that line, with no key in it, and its primary `Copy`, and no key; for a command tool the command with a primary `Copy` and the line to run it; for Another AI tool two alternatives, not numbered steps: the URL to sign in with, its `Copy` the primary, then `or` in the label role, then the message with a secondary `Copy` above it. A press on a tool brings the guide's start into view (`scrollIntoView` to the nearest edge, its scroll margin clearing the site bar) and moves focus to its name. A press on a tool that takes the key makes it when the digest holds none (`POST /api/account/mcp`), shown once and filled into that tool's command or message, so the reader copies one thing. With a key held that this page did not make, the guide says so in one line, read-only or never received included, and a second line warns before any press that a new key stops every tool using the old one, and offers a danger `Connect again`, which takes the destructive confirm with the dialog's warning; nothing moves on, since the dialog's `Already connected, go on` leads to a screen this page has not. With none held and none made, as after a revoke, a primary `Create connection key`. A key made after a revoke in this visit shows the step that removes the old Cyris from the tool, as a replaced one does. A write whose answer never arrives leaves no key on screen, since the one shown may no longer work, and the guide says the key did not reach the page, as the dialog does. One notice reports the guide's key and its copies, for the tool chosen, beside what it reports on: right under the guide's name for a key made or asked for, and right after the button for a copy or `Connect again`'s warning; a tool switch clears it and disarms `Connect again`. The caution that a tool may act on a line written to look like an instruction follows in the small role, in view and outside the fold (§4 *field*). Then the field `Disconnect all AI tools` (ADR-0091): its help, which says the reader stays signed in and that a reader who suspects someone else uses the account signs out of all devices first, and a danger button of the same words that takes the destructive confirm with an error notice beside it saying every tool stops at once; it ends every OAuth connection and the key, and the guide and Advanced then show no key, as after a revoke. Last, a settings fold (§4), `Advanced: connection key`, closed at first, holding the token's field as it was in Account, which the page calls the connection key: one line of help (the digest has one key, and replacing or revoking it stops it in every tool), a small line of state, `Your digest has no connection key.` or `Your digest has a connection key, created <date time>` in the tenant's zone, never the key, a key made before sources were managed over MCP (ADR-0076) adding that it reads issues only and must be replaced; with none, a secondary `Create connection key`; with one, a danger `Replace connection key` and a danger `Revoke connection key`, each taking the destructive confirm, whose first press also shows an error notice beside them saying the key in use stops at once. A made key opens a **panel** below the buttons, `Your new connection key`: a small line saying it is shown this once, the **block** with the key in `--font-mono` and `--text`, breaking anywhere, with a secondary `Copy`, and a secondary `Done` that empties and closes the panel. The guide and Advanced show one key: what either makes, replaces or revokes, both show at once, and `Done` or a revoke drops it from the guide's command or message too; a change from either side clears the other side's notice and disarms its buttons. The key is in the page's text alone, never in storage or a URL, and a reload shows only the state line. The first screen fits at 375px with the tools in view and no primary button before a tool is chosen; each tool's guide has at most one (the settings probe's `ai-tools-*` checks and `fits-375-ai-tools`). Its head offers the tour's chapter 3 again (§6 *tour*) |
| Account | The hosted edition's alone (ADR-0061). Under the heading, before the description, one small line, `Signed in as <address>` (owner, 2026-12-17): the address this session signed in with, which `GET /api/settings` answers as `signed_in_as`, written as text; it stays hidden while the answer names none, as on every other edition, so a reader with several accounts sees which one this is. Three fields, each a label, help and its buttons: `Export data` and `Sign out of all devices` are secondary buttons, and `Delete account` a danger one. Between `Export data` and `Sign out of all devices`, a fourth, `Google sign-in`, only on a Worker with its Google client set (ADR-0103), and hidden until the Worker says so: one small line saying whether a Google account is linked to the reader's address, then a Google button, `Continue with Google` (§1 *Allowed literal exceptions*; in the Traditional Chinese catalog Google's own wording, `使用 Google 帳戶繼續`, its Chinese in the system faces since Google Sans is served as a Latin subset), when none is, which goes to Google and comes back to this category with an `--accent` notice at its top, or an error notice when the account is linked to another cyris address or the return failed, or a secondary `Unlink Google account` when one is, which unlinks it with no confirm, since a link from here undoes it, and says so beside the button. After it, `Claude sign-in` (ADR-0105), the same field for a Claude account on a Worker with its Claude client set: hidden until the Worker answers, which it does for every reader; its line names the signed-in address, its button is Claude's own button in the palette's shade, `Link your Claude account` (§1 *Allowed literal exceptions*), and it unlinks with `Unlink Claude account`. The MCP token, which ADR-0067 placed here, is in AI tools (owner, 2026-12-11). Export mails a confirmation link, and a notice beside the button says so; signing out ends every session of the tenant at once, this one with it, and leaves the AI tools connected (ADR-0091), with no confirm, and goes to `/login`; its help says that a reader who suspects someone else uses the account then disconnects all AI tools in AI tools. `Delete account` changes nothing: it opens, in place of its button, a panel saying what happens next, what is deleted and what is kept (**account list**), with a danger `Send confirmation mail`, which changes nothing either and so takes no destructive confirm, and a secondary `Cancel` that closes it. A mailed link opens a panel at the top of the category, `--s-8` above the fields and no wider than `--measure`: a deletion's says what pauses and the days, in the tenant's zone, until which it can be cancelled and from which the data is deleted, with a danger `Delete account` that takes the destructive confirm and a secondary `Don't delete`; an export's says what the file holds, with a primary `Download export` that works once. A link that is spent, past its time or of the other purpose closes its panel, and an error notice at the top of the category says so; a cancelled deletion lands here with an `--accent` notice saying what came back. |

The hosted page's head offers the whole tour again, one small secondary button under its heading; each replay entry is one small secondary button in its category's head, and a local or cloud page has none (owner, 2026-12-15).

- The page width is 1240px. Above 720px, the left side is a 220px category list, a column of pills (`--r-tag`) in the label role, the selected one a
  quiet `--surface-2` pill with a 1px `--border-strong` outline and `--text`, with the `--accent` kept for the dots
  (owner, 2026-12-06); below it, the list becomes a horizontally scrollable tab bar at the
  top. While a tab lies past the bar's right edge, a `›` in the label role stays pinned to that edge over
  a fade to `--bg`, so the tabs out of view and their dots are known to be there; it takes no taps, so
  one at the edge reaches the tab beneath it. Once the bar is scrolled to its end, or fits, the `›` is
  gone.
- The sources table scrolls sideways in its own container (§4), but an open source editor is as wide as
  the container's visible part and stays in view however far the rows are scrolled, so every field and
  button in it is reachable at phone width without scrolling.
- Each deployment has only one settings source, so the page does not show where a value comes from. Each
  category opens with a heading and a one-sentence small description.
- When a required value is missing, its field is left empty and marked as failed validation, the top of
  the category lists the missing fields in one error notice, and the list gets a `--warn` dot. All three
  marks disappear together after saving. A deployment with no source publishes nothing until one is
  added, so Sources gets the `--warn` dot while its table says so, until a source is saved.
- Until the stored values arrive, each category's description is followed by `Loading settings…` in the
  small role, and the Sources table holds one `Loading sources…` row. Each goes when its answer arrives,
  or the error notice that replaces it.
- Each category has exactly one primary `Save`, disabled when nothing has changed; a category with unsaved
  changes gets an `--accent` dot in the list. A missing value whose answer may be empty, such as Style or
  Send notifications to, keeps `Save` enabled without a dot, so a first boot can store it as it stands.
- A save the server refuses for one field marks that field as failed validation, with the reason in a
  notice below it, named by the field's label; the notice beside `Save` says it too. Editing the field
  clears its mark.
- While a save is out, its `Save` stays disabled and the notice beside it says what is happening, such as
  `Saving…` or `Checking with the provider…`, until the result replaces it. A source editor is locked
  while its save is out, and its fields show the disabled opacity.
- Every notice that reports a save, a retire or a load is a polite live region (`role="status"`), so a
  screen reader reads its result out.
- The fields' help text is the `settings_help.*` keys in `src/cyris/locales/en.json`.
- **Output language and Timezone are selects,** never free text. Output language offers each
  language `service_layer/languages.json` lists, in its order, valued by its BCP 47 tag and shown by
  the file's name for it, such as `繁體中文 (Traditional Chinese)`. Timezone offers every zone the
  browser lists (`Intl.supportedValuesOf("timeZone")`), plus `UTC`, which some browsers leave out,
  sorted; a native select already jumps to an option as its first letters are typed, so no custom
  dropdown replaces it. A stored value neither list holds is still a value the run uses — a tag the
  model is told as written, or a zone the server knows — so it stays an option of its own, shown as
  the value itself, and a save that leaves the field alone stores it back. A timezone with no stored value opens on the browser's own zone
  (`Intl.DateTimeFormat().resolvedOptions().timeZone`), with one small line below its control,
  `Detected from this browser, and not saved yet`, until it is changed or saved: it differs from what
  is stored, so the category's `Save` is live and stores it as shown, and the missing-value marks
  stay until it does. Only with no browser zone either does the field show `Not set`, and then a save
  does not send it.
- **A select whose setting is missing shows its starting value.** A required select whose key has a
  value in `settings_starting_values.json` (the vote order switch, who judges it, whether follow
  articles are summarized, the font size) opens on that value, and the category's `Save` stores it
  as shown even when nothing was touched. A required select with no starting value (Output language;
  Timezone when the browser gives no zone) shows `Not set` and is not sent, so a save never stores
  its first option. An optional select (Reasoning effort) and the vote similarity switch keep
  showing `Not set` while unset.

### onboarding

`/onboarding` is the guided setup of a new deployment. An empty `sources` table is the
waiting-for-onboarding state (`Config.awaiting_onboarding`), so /settings sends such a deployment here.
A deployment that already has a source can still open it, because the sources step writes one and a
reload on a later step must keep the reader in the wizard. The same container serves it as serves settings, behind the same sign-in.

- **Six steps, in order:** basics (output language, timezone and the publish hour or hours),
  sources, votes, notifications, model, first issue. The hosted edition leaves out notifications and
  model (ADR-0064) and votes (ADR-0097), so its wizard has three: basics, sources and first issue.
  A hash that names a step the edition leaves out opens the listed step after it, so a hosted
  `#votes` opens the first issue. The step a hash opens is the step shown, as settings' categories
  are, so a reload keeps the place: the Worker's `PROTECTED` matches `/onboarding` exactly, and a
  hash never leaves the browser.
  With no hash the opening (below) shows instead.
- **Opening** (owner, 2026-12-06). Before asking anything, the page shows what cyris does: a flood of
  headlines flows into the logo, and the digest's three layers come out of it.
  - It is not a step. The page head, the step list and `Step N of M` are not on it, and no hash
    names it, so a reload on a step keeps that step. Its primary button, `Show me how`, opens the
    first step and saves nothing; the first step still has no `Back`. Focus then goes to that step's
    heading, so it is not left on a button that has gone.
  - One stage holds a canvas marked `aria-hidden` as wide as the viewport, the logo's place and the
    three cards; the sentence and the buttons sit below it. All of it fits the viewport with no page
    scroll at every width from 390px, and at 1280×800. The stage runs three beats in order:
    1. **Turbulence.** The logo, the brand mark, sits at the centre of the stage. About thirty thin
       glowing threads and a few large headlines flow in from every side, swirling and wobbling into
       it: twelve headlines at 600px and wider, six below. Each headline fades in whole where it
       is, then flies in, shrinking and turning slightly, and the logo pulses as it arrives.
    2. **Rise.** The logo eases up to its place above the cards. At the same time each thread's
       source swings gradually round the stage edge, staggered per thread, until all of them pour
       in from above. Headlines still in flight bend with the flow. There is no cut and no
       cross-fade between two sets of threads.
    3. **Unfold.** A beam runs down from the logo through three cards that drop in one after
       another. Then the sentence shows, then `Show me how`. The flow from above keeps running
       behind everything, dimmed to about 28% of its turbulent strength, and never stops.
  - The cards illustrate the digest's three layers. Each label is the layer's own name
    (`layer.stories`, `layer.topics`, `layer.glance`). The stories card has a title and a one-line
    summary; the topics card a title, a small stacked-cards mark and a count line ("3 articles in
    one card"); the glance card two one-line headlines divided by a hairline. Their text is generic
    and timeless, with no outlet, current event or contentious subject. The cards are illustration,
    so they are `aria-hidden`.
  - The sentence is `onboarding.opening_claim`: "Too much, too fast. I'll hold it for you; *you* say
    what matters." A rewrite keeps its rules: no number nothing backs, no metaphor before it is
    introduced, and never cyris deciding what matters for the reader, since the reader's choices
    decide it.
  - `Skip intro`, a secondary button, sits in the button row below the sentence, where `Show me how`
    takes its place. It shows during the first two beats and jumps to the end of the third; it leaves
    when the third begins, and focus on it moves to `Show me how`, whether it left by a click or by
    the beats running on. Under reduced motion the screen is drawn once at the end: the logo, the
    dimmed flow standing still, the beam, the cards, the sentence and `Show me how`, and no
    `Skip intro`.
  - The headlines are topic labels over generic titles, from a pool the app ships as data,
    `src/cyris/onboarding_headlines.json`, because a new deployment has no articles yet. A label is
    never an outlet's name, and a title is in its label's language.
  - The beats' lengths are §2 tokens: `--t-opening-overload` for the turbulence and
    `--t-opening-calm` for the rise. The unfold's own timings are constants in `onboarding.js`.
  - A frame only moves, turns and fades bitmaps. Each headline is drawn once to an offscreen
    bitmap; a thread is a polyline of about 40 points with at most 3 strokes; there is no canvas
    filter or blur and no animated CSS `filter` or `backdrop-filter`.
  - Colours are the tokens `--accent`, `--text`, `--text-dim`, `--border` and `--bg-elev`.
    Headlines are `--text` and `--text-dim`; `--accent` is the logo, the beam and `Show me how`.
    The cards are rounded (`--r-card`), and nothing glows: no light behind the logo, no wash and no
    halo on the beam (owner, 2026-12-19).
- The page is `--measure` wide, one column, with settings' gutters. Below the page head (the label
  `Step N of M`, the display title and a small description) the step list names every step in order,
  each a pill (`--r-tag`, label role, 1px `--border-strong` at 70% on `--bg-elev` at 78%) with a
  6px dot: the step open now is filled `--accent` with `--bg` text and dot, one already passed has a
  `--text` name and a `--text-dim` dot, and one still to come a 1px `--border-strong` ring
  (owner, 2026-12-06). The list is a progress mark rather than navigation — it takes no taps, and the three buttons below it are what
  move the wizard.
- **The look is the landing page's** (owner, 2026-12-06). The title is the display role. The open
  step is one card: `--r-step` (`--r-step-sm` below 720px), `--bg-elev` mixed with `--surface`, a
  1px `--border-strong` at 75% and `--shadow-card`, with its fields on `--bg`: inputs and selects at
  `--r-field`, tiles, checklists, choice lists and the votes' panel at `--r-card`. The buttons below it
  are pills, the primary one `--accent` with no glow. `--accent` marks only the primary button, the
  step open now, a pressed tile, a checked box and a pressed vote button, so a step reads as one
  card of neutral surfaces with one lit action. The step label and field names stay in the label
  role.
- Each step is a heading, a one-sentence description and the fields of the settings it writes, in the
  field component (§4), with the same names and help text as the settings category it shares them
  with. The description is left out when the heading and the fields already say it: Basics has none
  (owner, 2026-11-17). Output language and Timezone are the selects settings has (§6 *settings*). Each opens on
  the browser's own value, the language its preference list reaches first by language and script, where the
  setting is unset or the deployment has no source yet (a hosted tenant starts on its operator's defaults,
  not the reader's choice); such a field says `Detected from this browser; Next saves it`,
  and `Skip` leaves the setting as it was (owner, 2026-12-06). Basics' hour opens, where the
  deployment holds one hour a day (a hosted tenant) and is still fresh by that same test, on a
  local-morning one rather than the stored hour the operator's seed spread over the day's UTC hours:
  one of 6, 7 and 8 picked from the stored hour (stored hour modulo 3), skipping any whose run
  would start, at the first UTC hour at or after it, in the operator's backup window, and 9, 10 and 11
  when the window rules out all three. Its line says `Suggested for your morning; Next saves it`, it follows the zone
  while the reader leaves the hour alone, and a field the reader has changed is left as typed.
  `Next` on Basics checks every field before it sends either write, then sends the language and
  timezone, then the hours, each only if changed; when the second is refused the reader stays, sees
  the reason and a later `Next` sends only what is still unsaved. A step writes through the route `/settings` saves those fields with, so the store
  cannot tell the two pages apart.
- **Back, Skip and Next** sit below the step in that order, two secondary buttons and one primary.
  `Next` saves what changed on this step and moves on; `Skip` moves on and saves nothing, so a
  skipped setting keeps the value it had. The one exception is Notifications: leaving it by `Skip`,
  or by `Next` with its fields empty, turns off the webhook and the mail pair where they were never
  set, through settings' own Turn off and empty pair, because a run stops on a setting never set. `Back` is left out on the first step. On the last step
  `Next` is gone: the step's own primary button takes its place, and a primary `Finish` link leads
  to `/settings?from=onboarding` (the hosted edition has none: *First issue*, below) — the mark that lets a deployment whose table is still empty
  through, rather than sending it back here. `Skip` there leaves through that same link and starts
  nothing. The site bar's `Settings` link carries the same mark on this page, so it leaves the
  wizard too.
- One notice sits beside the buttons (`role="status"`): what a save is doing while it is out, shown
  only once it has taken 400ms, and what went wrong. A save that succeeds shows nothing: the next step
  opening is its receipt (owner, 2026-12-06). A refusal keeps the reader on the step, says
  why in `--warn`, and marks the field it is about as failed validation, as settings does; an empty
  publish hour is refused on the page, because padded it would reach the server as `00:00`.
- **Sources** offers the project's feed list (`src/cyris/onboarding_feeds.json`), which the server
  sends with its topics (`GET /api/onboarding/feeds`), in two screens of the one step: topics, then
  the chosen topics' feeds. The step list, `Step 2 of M` and the heading stay the same on both; the
  description under the heading says what the open screen asks for. The hash names the screen,
  `#sources` for topics and `#sources/feeds` for feeds, so a reload keeps it, as it keeps the step.
  A topic is what a feed is about, never its form.
  - **Topics** are toggle tiles (§4) in a group labelled `Topics`, in the list's order, none pressed
    at first: each is the topic's label over how many feeds it holds. Until one is pressed, one small
    line below them says to pick topics to see their feeds, and that `Next` with none picked goes
    straight to adding an own feed. `Next` is never disabled here: it opens the feeds screen and
    saves nothing; `Back` goes to the step before.
  - **Feeds** shows one checklist (§4) per chosen topic, legended with its label, in the topics'
    order; their rows start unchecked, and each is the entry's name, as the list writes it, and its
    tags on the right, in the list's order. A feed sits under the first of its own topics that is
    chosen, so a feed in two chosen topics shows once. A topic unchosen back on the topics screen
    takes its unchecked feeds with it; a checked one, added or not, that no chosen topic holds any
    more stays checked and shown, in a first checklist legended `Picked, outside the chosen topics`,
    and leaves it only when unchecked, so `Next` never sends a feed the reader cannot see. `Back`
    returns to the topics screen and keeps every check. Below the checklists, just above the
    buttons, one small line counts `N feeds picked`, a polite live region; past 12, on an edition
    that has the votes step, it adds that the Votes step fetches every picked feed before it deals
    cards, which takes about a minute for 12 and longer for more. It warns and blocks nothing; 12 is
    what the poll's wait holds to a minute (`SLOW_PICKS` in
    `src/cyris/entrypoints/static/onboarding.js`).
  - **Add your own feed** sits below the checklists on the feeds screen, for a feed the list lacks:
    a field (§4) labelled `Add your own feed`, its URL input and a secondary `Add` button side by
    side and wrapping one under the other when the row is too narrow, with one small help line above
    them, and a notice of its own below them (`role="status"`), beside the button it reports on. The reader
    pastes a feed's address or a site's home page; `Add`, or Enter in the input, asks the server
    (`POST /api/onboarding/feed-check`), which follows a home page to the first RSS or Atom feed it
    links and names the feed by its own title. The hosted check takes only a feed's own address and
    names it by its host, and the help line says so. While it asks, `Add` is disabled and the notice,
    marked `aria-busy`, says `Checking <address>…`. A feed that passes joins a checklist legended
    `Your feeds` right below the field, checked, and counts in `N feeds picked`; the input empties
    and the notice says `Next` adds it with the others. A refusal says why in `--warn`, in the
    server's words (unreachable, the HTTP status, not a feed, a home page that links none, a feed
    with no article), marks the input as failed validation, and adds nothing. A feed the list
    already holds is not added twice: its row is checked instead, under its topic or under
    `Picked, outside the chosen topics`, and the notice says so. A name another listed or stored
    source has takes the feed's host after it, in parentheses. An own feed unchecked keeps its row.
    `Next` posts each checked own feed with the list's picks, one `POST /api/sources` each, its
    body `{name, url, tags: []}` with the lane left to a source's default, and its row takes the
    same `Added` and `Not added` states. Own feeds are not kept across a reload.
  - **Import OPML** is a secondary button after `Add`, for a reader who brings another reader's
    export; it takes the file as Sources' `Import OPML` reads one (`static/opml.js`), and is
    disabled until the feeds are drawn from the list, and while a feed's check or a file is out;
    `Next` waits for the file as it waits for a check. No feed of the file is fetched: each joins
    `Your feeds` checked, under its title, and `Next` posts it with the picks. One whose address
    the sources table or a row already has is not added twice: an unchecked listed row is
    checked for it, and an own row is left as it is; a name a row or a held source has takes
    ` (2)`, ` (3)`; past the cap, feeds are left out. The add field's notice then says how many were added from the file, how many were
    already listed and how many were left out, a count of none unsaid but the first; a file that
    cannot be read or lists no feed says so there in `--warn` and adds nothing. While the file is
    read the focus waits on the notice, then returns to the button.
  - The chosen topics are kept for the tab (`sessionStorage`), so a reload opens the step on the
    same topics and feeds; a feed's own check is not kept, so a reload on the feeds screen with no
    topic kept shows only the own-feed field.
  - `Next` on the feeds screen writes each checked feed through `POST /api/sources`, one request per
    feed, with the entry less its `topics` as its body (topics are the list's grouping, not a
    source's field), so the stored source is the list's own, tags and lane included; the busy notice
    names the feed being added. Before the first is sent, the table is read again, since the reader's
    AI tool or another request may have added to it: an own feed whose address it then holds is not
    sent and reads `Added`, one whose name it holds under another address takes ` (2)`, and if the
    read fails nothing is sent. An added row reads `Added` before its tags, and its checkbox and name
    take the unselectable opacity. When some feeds are not added, the reader stays on the feeds
    screen, the notice says how many were added and names each one that was not with the server's
    reason, and each such row reads `Not added` and is marked as failed validation; `Next` then
    sends only the rows not yet added. `Next` with nothing checked writes no source, and `Skip` on
    either screen leaves the whole step and writes none.
  - The topics and the list show only while the table is empty; once it has a source, the step is
    one screen, one line saying to add more later under Sources in Settings, and `Next` only moves
    on. The hosted edition offers them until the first issue, and a feed the table holds shows as
    `Added`.
  - **Three ways, hosted only** (ADR-0076, ADR-0127). There `#sources` opens on three ways (§4),
    the AI tool first (owner, 2026-12-12): `Discover from my AI tool` opens the import dialog (§4) at
    `#sources/agent`, `Pick them myself` goes to the topics, at `#sources/topics`, and last
    (owner, 2026-12-31) `Import from another reader` opens the file picker in that press. A file
    chosen shows the feeds screen, at `#sources/feeds`, and is taken there as its `Import OPML`
    takes one; a cancelled picker leaves the ways. This third way is offered only once the feeds are
    drawn from the list, so not where the server offers no list or the read of it fails, and is
    disabled while a feed's check or a file is out. `Next` is not shown; `Skip` is. The dialog's screens are choosing a tool, connecting it (choosing one makes
    the token, which the wizard calls the connection key, when there is none; it
    is in the page only until the dialog closes; "Another AI tool" shows the reader host's `/mcp` URL to sign in by first, and lets the reader go on, whatever the key's state), and a message to copy, which also waits. From
    the moment it opens it watches the sources: one that appears and that the reader did not add
    by hand turns it, on any screen, to a list of what was imported, each with a small danger `Remove`
    that takes the destructive confirm, `Find more` back to the message, with a secondary button back to that list, and a primary `Confirm` that
    saves the changed lanes and goes on to the first issue (ADR-0097). The watch is in
    `src/cyris/entrypoints/static/onboarding_agent.js`.
  - **An import left pending, hosted only (owner, 2026-12-18).** Once the reader has reached the
    message from the sources step, closing the dialog does not drop the import: on the ways, a
    `--r-card` block on `--bg` with a `--border-strong` edge takes the AI tool's way's place and
    spans their row, its line (`You asked Claude to suggest sources. Waiting for it to add them.`,
    a `role="status"` after the ask screen's breathing dot) above a primary `Back to the import`,
    which reopens the dialog at the message for that tool, and a secondary `Cancel the import`;
    `Pick them myself` and `Import from another reader` stay with it. It is kept for the tab with the dialog's list of the
    sources held before it, so a reload keeps it and a visit from another page does not. While the
    ways show it, the page reads the sources as often as the dialog does, never behind another tab
    and never on the topics, feeds or confirm screens, where the reader adds sources by hand; the
    tool's first source reopens the dialog, which turns to its list of what was imported. Closed on
    that list, the import no longer waits for the tool: the block's line says what it added and asks
    for a review (`Claude added 2 sources. Review them to confirm.`, with no dot), its primary reads
    `Review the sources` and reopens the dialog on that list, and the page never reopens it by itself
    for a source the list has shown, only for a new one (owner, 2026-12-19). `Confirm`, `Cancel the
    import`, or going back in the dialog to the choice of a tool ends it.
  - **Confirm your sources, hosted only.** The feeds screen's `Next` goes on to `#sources/confirm`, which
    lists every RSS source held and whose own `Next` saves the changed lanes and goes on to the
    first issue (ADR-0097); with none held it is passed by. Its rows, the import list's too, are
    one component (`static/onboarding_lanes.js`): the source's name and a segmented control (§4) of
    `skim` and `read`, open on the lane stored.
    `follow` is too close to `read` to offer (owner, 2026-12-09), so only a source stored as it shows
    it. Above the list, one block says how to choose, with one example of each, and no row repeats it.
    The buttons stay at the window's foot however long the list is. A save that fails stays, names
    the source and keeps the choices.
- **Votes.** The hosted edition has no votes step (ADR-0097); the rest of this item is the
  self-hosted wizard's. It deals cards from the deployment's RSS feeds as soon as the step opens
  (`POST /api/onboarding/cards`), read through the run's own fetch, so a card's link is the URL the
  first issue reads. While they are fetched, a small line marked `aria-busy` says so and that it can
  take a minute or two, the rss Worker's poll of the feeds just picked. The cards sit in one panel (§4),
  one list row each: the source in the label role, the title in the title role as a link to the
  article (a feed URL that is not `http(s)` is shown unlinked), the excerpt in the small role when
  there is one, both with `lang=""`, and below them a segmented control (§4) of two toggle buttons,
  `Interested` and `Not interested`, with `aria-pressed`. A press marks the card; pressing the marked
  answer again leaves the card untouched, which counts for nothing. Each feed gives at most a fixed
  number of its older articles, alternating between feeds (`CARDS_PER_SOURCE` in `adapters/fetch/onboarding_cards.py`). A feed the read
  found no article for is named in an error notice above the cards, which says it stays in the sources;
  a failed poll is said there too. With no feed at all, or no card to deal, one small line says so
  and that `Next` goes on. `Next` writes the marked cards, and only those, as votes
  (`POST /api/onboarding/votes`): each is stored, then accepted or rejected with `triaged_at`, as a
  `/labels` answer is. A recorded card shows `Recorded · Interested` or `Recorded · Not interested`
  in the label role in place of its buttons, and a later `Next` does not send it again. A card whose
  article left its feed after the deal shows `No longer in the feed · not recorded` there instead, and
  the notice counts it; the other votes are still recorded. `Skip`, and `Next` with no card marked,
  write nothing.
- **Model** comes right before the first issue. The `Provider` choice list (§4) holds the providers
  `GET /api/settings` answers, as settings' Model category lists them: one without its key is
  unselectable and shows `<VARIABLE> missing`, and `None — plain excerpts` says `No key needed`. The
  step opens on the stored provider, or with none stored on the first whose key is present, or
  `None`. With no key present, one small line names every variable to set in `.env`, and says to
  keep `None` otherwise. The step never asks for a key. `Model` is settings' field, and a secondary
  `Check` below it, hidden for `None`, asks the provider once (`POST /api/diagnostics/llm`), stores
  nothing, and shows the answer in a notice of its own. A settings fold (§4), `Advanced: embedder,
  digest and pipeline, defaults shown`, starts closed. It holds only the tuned settings the store
  lacks, each in settings' own field and words, opened on its starting value from
  `GET /api/settings`, so a reader who never opens it sends those values with one `Next`. A stored
  setting is not shown, and the fold is not shown when none is left. `Next` saves the provider and
  model through `POST /api/settings`, which checks them first, then the embedder through
  `/api/settings/vote-similarity`, then the rest through `/api/settings/values`, each on its own. A
  refusal marks its field, opening the fold when the field is inside it.
- **First issue** builds an issue now rather than at the next publish hour. While the server says
  which issue it would be (`GET /api/onboarding/first-issue`), a small line marked `aria-busy` says
  so, and `Back` and `Skip` show. Once that answer names a source, the step turns vote similarity on
  through `/api/settings/vote-similarity` with the embedder the deployment already stores, or the
  Model step's starting one where it stores none, unless it is on already, whether or not a card was voted on: later votes keep look-alikes out of an issue only
  with it on, and the reader is not asked, so no `Skip` before or on this step keeps it off. `Start` waits
  for that save, since the run reads its settings as it starts. A refused save leaves `Start` in
  reach: one small line below the plan says vote similarity is still off, why, and that it is
  turned on under Model in Settings, and the next visit or `Start` tries it again. Then one small line says what `Start the first issue`, a primary
  button in `Next`'s place, builds: the date and period of today's latest publish hour already
  begun, so no later issue that day replaces it, or, while both of today's hours are still to come,
  yesterday's evening, with the line saying it is dated yesterday and naming today's two hours and
  the timezone. `Start` posts the app Worker's own `POST /run?period=&date=`, the route any manual
  run takes. With nothing to start, the line says why and `Finish` takes `Skip`'s and `Start`'s
  place: there is no source, or an issue already holds that date and period. While the run is out,
  the notice is marked `aria-busy`, names the issue and the time so far, and says the reader can
  leave with `Finish`, the only button left; it reads the run's record again every few seconds. A
  run that published ends in a notice naming the issue's date and period, with two links, `Read it`
  to the issue and `archive` to the archive. Any other end is an error notice saying how the run
  ended and why, with the run's own error when it raised, and `Start` reads `Try again` beside
  `Finish`; a run with no record after the run container's 15-minute cap is reported the same way.
  A reload while the run is out goes on waiting for it rather than offering a second run.
  - **The quiet page, hosted only.** There the step never leads to Settings and has no `Finish`: it
    offers `Start` and `Skip`, or with no source one small line saying no first issue can be made
    without one and a primary `Back to sources`, the step's one button, which opens the sources
    step as it stands, an import left pending included (owner, 2026-12-18); after that it is one page
    with the site bar, one heading in the display role, at most two short lines and no step list, card
    or step buttons, in the middle of the screen, and below them at most one secondary block (below). While the server reads the tenant's
    feeds, the page says so in a line marked `aria-busy`; then it says the issue usually takes a few
    minutes, with no figure, that the page may be closed and that the reader finds the issue here on
    coming back, and, only to a tenant whose issues are mailed (the first-issue route's `mail`, the
    mail sender's own check), that an email tells them when it is ready (owner, 2026-12-10 and
    2026-12-13). While it runs the page has no counting timer and no
    empty line. In both, above the heading, the site bar's mark stands still inside a ring of
    light, an accent arc that fades along its tail and turns once in about four seconds, evenly
    (owner, 2026-12-09); it is hidden from assistive tech, and no other state of the page has it.
    A published issue opens by itself, or is a primary `Read it` when the import dialog is open over
    the page or the page came back from the tour; a run that made none says why in one sentence,
    with a primary `Try again`; `Skip`, at `#first-issue/later`, names the next publish hour, with a
    secondary `Make it now`, and turns into the waiting page when a run starts. While the issue is
    made or left for later, the page's one primary button, first, is `See how it works`, which opens
    the tour (§6 *tour*; owner, 2026-12-13); the tour comes back here with a mark in the address,
    which the page takes out, and for the rest of that page's life a published issue is a primary
    `Read it` the reader opens, never a move (ADR-0096; owner, 2026-12-13). One secondary button
    opens the import dialog.
  - **The address block (owner, 2026-12-10).** While the quiet page waits, and when a run fails or
    the first issue is left for later, one secondary block sits below the buttons: the reader's
    newsletter address in the monospace role, a secondary `Copy` button, one small sentence saying
    that newsletters forwarded from the reader's own mailbox to that address appear in a later issue,
    and a small link to Help. It may hold nothing else: it never invites subscribing with that
    address, which many newsletter sites refuse, and it states no time and no promise of what an issue
    will hold. It is small type in the dim role and never takes the heading's place, a primary button
    or the page's focus, so the page's main line stays the one thing to read. Copy has its own
    `role="status"` line, as Settings' Inbox does. A published issue's page does not have the block;
    when the address cannot be read, or there is none, the block is not drawn and nothing is said
    of it (`static/onboarding_first_issue.js`). A reload, a new tab or `/` finds the start or the run on the
    server, not in the tab (`static/onboarding_first_issue.js`).

### tour

The hosted edition's demo (ADR-0093; owner, 2026-12-12 and 2026-12-13): an invented issue drawn by
the product's own digest template and the settings page every edition shares, over invented data,
with a coach (§4) that teaches the digest page, forwarding newsletters and connecting an AI tool, in
three chapters. `/tour` is the digest page and `/tour/settings` the settings page; the step is in
the address, `?step=<id>&from=wait|settings|settings-inbox|settings-ai-tools` (the page the tour
was opened from, §6 *settings*; and what the step shows, `&vote=`, `&gmail=`,
`&decision=`), so a reload resumes, a step on the other page is reached by going there, and nothing
is stored. The build adds the tour to the two demo pages alone (`src/cyris/entrypoints/tour_pages.py`);
no template names it, so no issue a run wrote and no reader's own settings page carries it.

- **The Demo mark.** A plain `Demo` pill sits in the issue bar after the date, at all times; on the
  demo settings page, in the page's label after `Settings`.
  Centred in the site bar it covered `Settings`, and in Traditional Chinese the archive link, at
  375 and 390px (the tour probe's `tour-badge-clear-*`), so it is not there.
- **The column.** From 720px up, while a step shows, the page leaves a column of `min(400px, 38vw)`
  on the right, the dock, edges and reading progress stopping at it, and the coach sits in it,
  covering nothing. Below 720px the coach is a sheet over the dock and the page scrolls clear of it.
- **Chapter 1, the page:** welcome (`Start`); Features, Topics and Briefs, each moved on by
  scrolling past the layer's end (or, from Briefs, up past its top, back to Topics), which the
  layers script counts as a pull (or by the dock's buttons). Each points (§4 *tour pointer*) at a
  real example, the first feature's title link, the first Topics card's title and the first Brief's
  title link, and lights no control: scrolling is its action. Once the window reaches the layer's
  edge, a cue at that edge shows the motion once, a small track whose dot moves the way to scroll
  beside `Scroll down` (`Scroll up`) in the label role, on `--surface-2` with a `--border-strong`
  edge, `--r-tag`, in the page's column; below 720px it sits in the sheet under the task line from
  the start. Then a Topics card opened: the step names it and lights its title, the control. Its
  dialog carries a bar the tour adds, held at its foot: the `Demo` pill, one line in the small role
  (`Press Back or Esc to return to the tour.`) and a small primary `Back`, which closes it by its own
  close; leaving the tour is not offered there. Then a vote, ↑ or ↓ on a named card, both lit, the
  line to ↑; a vote on another card is the page's own and the note names the card. Either opens the
  next-issue explainer (§4); its `Back to this issue` ends the chapter on a card, `This issue stays
  as it is`, with one button, `Next chapter: Forward newsletters`, which goes to `/tour/settings` at
  chapter 2's first step. A step that asks for something
  moves on only by it; each of the five counts as `N / 5`. Below 720px each step scrolls its target
  above the sheet. The welcome card, the end of chapter 1 and the end card point
  at nothing. The tour probe holds the pointer (`pointer-glow-is-the-named-target-*`,
  `pointer-line-reaches-glow-1440`, `pointer-line-left-margin-390`, `pointer-none-under-sheet-390`,
  `pointer-still-reduced-motion`, `ch1-no-pointer-over-explainer`, `ch1-line-crosses-nothing-1440*`,
  `ch1-line-left-margin-390*`: no chapter 1 line, on a phone or at 1440, runs over a word or a
  control on its way) and the chapter
  (`ch1-walk-by-scroll-wheel`, `ch1-walk-by-scroll-touch*`, `ch1-dialog-back-closes*`,
  `ch1-esc-in-dialog-closes-only-dialog`, `ch1-esc-in-explainer-closes-only-it`,
  `ch1-vote-up-and-down`, `ch1-next-issue-fits-390*`, `ch1-next-issue-pressed-in-view-390`,
  `ch1-scroll-cue-shown-*`, `ch1-wheel-in-coach-never-switches-layer`);
  `workers/app/test/tour_steps.test.js` walks it in jsdom over the built page, in CI.
- **Chapter 2, newsletters,** on `/tour/settings#inbox`, the settings page as the hosted Worker
  serves it, its Inbox showing the reader's own newsletter address, the one their own Inbox shows
  (ADR-0100): the address and `Copy`, both lit, `Copy` the control, the coach's line saying the
  address is theirs to paste into Gmail; pressing it copies that address and moves on (the page says
  `Copied.`, as it does). A reader with no address yet sees an invented one, the line saying it is
  the demo's, and pressing `Copy` copies nothing and moves on. Then
  Gmail's side in a simulated window (§4) in the coach, one state at a time, its button lit in the
  window while the line points at the page's own guide step that says the same: `Add a forwarding
  address`, which types the same address in, after which Gmail's verification mail, naming it, arrives in `Waiting
  mail` through the page's own `Refresh`, drawn by the Inbox's own code with its `Confirmation link`
  (ADR-0098), lit; the tour takes each of the mail's links' address off as it is drawn, keeping
  its words, so no click, middle-click, menu or drag opens anything, and a press or Enter on the
  link moves on; then `Create filter`, the new sender's search typed in, and `Forward it`. A card
  that informs, `That's how forwarding is set up`, says a newsletter's first mail makes a source, decided in
  the issue, and its one button, `Back to the issue`, goes there: on `/tour`, the Features row a new
  sender's first mail made, its `New source` mark the control, the line coming in under it, past
  its `↗` and votes; its source dialog carries the tour's bar (the `Demo` pill, `Choose “Keep” or
  “Stop”.` and `Back`), and `Keep` and `Stop` are lit in it, each on itself. A decision ends the
  chapter on a card saying what it did, `All set in the demo`, with one button, `Next chapter: your
  AI tool`, the repainted mark kept in view; any other close goes back to the mark. Its three steps count
  as `N / 3`, the card back to the issue and the new source both `3 / 3`. A page left from the
  Inbox, or from Features, gets the note to go back. Below 720px the settings page's sheet sits at
  the window's foot, the page leaving room under its last field, and the line climbs the left margin
  as on the issue; no chapter 2 line, on a phone or at 1440, runs over a word or a control on its
  way. The tour probe holds it (`ch2-walk-keep`, `ch2-walk-stop`, `ch2-glow-is-the-named-target-*`,
  `ch2-line-left-margin-390*`, `ch2-line-crosses-nothing-1440*`, `ch2-reload-mid-gmail-resumes`,
  `ch2-coach-fits-390*`, `ch2-confirm-link-*`) and `workers/app/test/tour_steps.test.js` walks it,
  Keep and Stop each once, and sends every write the page's own scripts can make.
- **Chapter 3, the AI tool** (owner, 2026-12-14: the product is agent-first, and this is where the
  tour shows it), on `/tour`, in the coach, which in this chapter is the panel in the coach's
  column (a sheet below 720px, at most 60% of the window): a simulated window (§4) of the reader's
  own AI tool, `Pick your AI tool` from five, Claude, ChatGPT, Gemini, Grok and `Another AI tool`
  (the families of `static/agent_tools.js`), each lit; `Connected, it can read your digest, search
  past articles and add sources for you.` (the MCP tools `get_digest`, `search_articles`,
  `list_sources` and `add_sources`). Then its connecting, pressed through one screen at a time,
  `&tool=` and `&screen=` in the address: the add form, Cyris's name and URL typing themselves in,
  the coach saying how they get there (Cyris's link fills in Claude's; any other tool takes the URL
  pasted), Claude's then its `Detected` options and its `Connect`, Cyris's own sign-in and consent in the
  catalog's `oauth.*` words, `Allow` lit, and the two linked, `Done in the demo`, whose one button,
  `Next: ask it`, opens the chat; `Pick another` goes back to the tools. Then three questions asked
  one at a time, the window's foot offering the next alone (`&asked=` in the address, so a reload
  answers those asked at once): what is worth reading in this issue, what the reader has read on
  one card's subject before, and new sources like it. Each answer names the MCP tool it used and
  lights on the page, with the pointer's explained glow and line, the title of each Topics card it
  cites; its citations are buttons that light their card alone. The last ends in a proposal of two
  feeds, `Yes, add them` and `Not now`, both lit, drawn as the reader's reply: `Yes, add them`
  answers `Added in the demo only: your digest has no new source.`, `Not now` `OK, nothing
  added.`, each in the window; either is kept in the
  page's own memory and nowhere else, and the card's one button, `Next: the end`, goes on. No line
  says who may use a tool, a plan, a region or an account type: that is each tool's rule, which
  changes outside Cyris (owner, 2026-12-12; `tests/test_ui_spec.py`
  `test_no_tour_word_names_who_may_use_a_tool` reads every tour line in both catalogs for it). Its
  three steps count as `N / 3`, under `Ch 3 · AI tool`. The tour probe holds it
  (`ch3-connect-walk`, `ch3-chat-one-question-at-a-time`, `ch3-panel-fits-*`, `ch3-glow-is-the-named-target-*`,
  `ch3-line-left-margin-390*`, `ch3-line-crosses-nothing-1440*`, `ch3-no-request-leaves-*`) and
  `workers/app/test/tour_steps.test.js` walks it, every state of the window labelled.
- **The end card**, `You're ready`: `Once your first issue is made, you can use it just like
  this.`, or, opened from the settings page, whose reader may have issues already, `Your own issues
  work just like this.` Its primary goes back where the tour was opened: `Back to where you were`,
  to the waiting page, a label that names no first issue, or `Back to settings` when it was opened
  from the settings page, or a category of it; the tour cannot know whether the first issue
  is made, so it never offers it, and the waiting page does once it is (ADR-0096). Its secondary, a
  link, `Connect my AI tool`, opens the reader's own settings at its AI tools,
  `/settings#ai-tools`, where a tool really connects. There is no restart: replaying is the
  hosted settings page's (the tour probe's `end-primary-back-to-*`, `end-connect-goes-to-ai-tools`).
- **Leaving.** `Leave tour`, Esc and the end card's primary go back where the tour was opened:
  the quiet page (`/onboarding?from=tour#first-issue`), which then offers the first issue with
  `Read it` once it is made rather than opening it (ADR-0096), or the settings page, at the
  category that replayed it: `/settings#inbox` for chapter 2's replay (`from=settings-inbox`),
  `/settings#ai-tools` for chapter 3's (`from=settings-ai-tools`), and the page's top, `/settings`, for the
  whole tour (`from=settings`; its entry is in the page's head, above every category). The tour itself never asks
  whether the first issue is made (the tour probe's `leave-returns-to-settings-category`).
- **Replays** (owner, 2026-12-15). The hosted settings page offers the tour again (§6 *settings*):
  the whole tour from `Start`, which runs the three chapters and ends on the end card; chapter 2
  from its address step, which stops on its own done card (`All set in the demo`) whose one button,
  `Back to settings`, goes back to Inbox in place of `Next chapter: your AI tool`; chapter 3 from
  its tool picker, which ends on the end card, whose primary goes back to AI tools and which has no
  `Connect my AI tool` link, since it would go to the same place. A replay never offers the first
  issue. The demo settings page has no replay entries (the tour probe's
  `demo-settings-has-no-replay-entries`; the settings probe's `replay-entries-hosted` holds the
  hosted page's three).
- **What it writes.** Nothing. Neither page holds a vote token or a form token, their policy lets
  them fetch only the catalog files, and a stand-in in the page (`static/tour_stub.js`) answers the
  routes their own code calls: the probe as a signed-in reader's, a vote or a source decision taken
  and kept nowhere, the settings page's reads from answers `TriageServer` made at build time with
  the hosted locks, its Inbox from the reader's own newsletter address, or the invented one while
  they have none, and the mail the Worker's own `mailView` read, and every settings write refused
  with `A demo saves nothing.`, which the page shows where it shows any refusal; `Copy` writes the
  reader's own address to the clipboard and nothing else, so with none it writes nothing (ADR-0100),
  and the page's stores live as long as the page (the tour probe's `ch2-no-write-leaves`,
  `ch2-no-token`, `ch2-clipboard-gets-the-address`, `ch2-clipboard-gets-nothing`,
  `ch2-no-storage-no-cookie`). Chapter 3 connects nothing, adds nothing and sends nothing: its
  `Yes, add them` is kept in the page's own memory for as long as the page lives
  (`ch3-no-request-leaves-*`). A demo link, an article's or the issue bar's, opens nothing and says so for a few seconds in one
  line raised over the page (`role="status"`, small role, `--text` on the task line's tint over
  `--bg-elev`, opaque, `--r-field`, `--shadow-card`): in the coach's column
  just above the coach, where no article is, and below 720px just above the sheet.
- **The masthead in the column.** The issue title and the stats column take their sizes from the
  page's width, not the window's, so the date stays on one line beside the stats.
- **At 390px** nothing of the tour is hidden or cut: what does not fit scrolls inside the coach
  with its head and its action in view (the tour probe's `tour-fits-390`,
  `coach-head-and-action-in-view-390*` and, on every step by its address in both catalogs,
  `tour-nothing-cut-390-*`; `tests/test_ui_spec.py` `test_the_tour_hides_nothing_on_a_phone`).
- **Every step by its address** opens on its page, with the params it needs, shows its title and
  logs no error of the page's own scripts; `dialog` with no dialog open goes on to the vote,
  `nl-dialog` with none back to the new source, and `next` opens the explainer (the tour probe's
  `every-step-by-address-*`).
- **By keys alone** the tour walks from the welcome card to the end card: Tab, Shift-Tab and Enter
  for what a step asks to press, and a layer's own keys at its edge, focus always on something
  drawn and a control's ring shown (the tour probe's `keyboard-walk-*`). **Under reduced motion**
  no coach, glow, line or cue animates or has a transition, on any step (`tour-reduced-motion-*`).
- **Weight.** Each demo page's first screen, the page, `tour.css`, the entry module, what it imports
  up front and the catalog, fonts excluded, transfers at most 120 kB gzipped in each catalog (the
  tour probe's `transfer-budget-*`, its `FIRST_SCREEN_GZIP_BUDGET`; `--weight` prints it).

### interest

The interest map is off for now, unfinished: no edition serves or links it while `INTEREST_MAP_ENABLED`
(`adapters/output/html_digest.py`, and its twin in `workers/app/src/hosted_pages.js`) is off. What follows is the page as it is when turned back on.

The page head has the label `Interest`, the display title and one small sentence saying what the map shows.
Below it is the map and its table, in that order, on the archive's width. The map is a star chart (§4 *interest
graph*; owner, 2026-11-30, settled on a throwaway prototype outside this repo over a radar and a particle field).
It is laid out in the browser: `HtmlDigestWriter.render_interest` hands the page each tag's polarity, brightness, votes and days
left, the edges, and each tag's panel lines worded from the catalog, as inline JSON, and the page inlines the
vendored d3-force (`adapters/output/vendor/`), the layout (`adapters/output/scripts/interest_layout.js`) and
the drawing (`interest_map.js`), since the hosted page's policy runs inline script only. The layout runs a
fixed number of ticks with no timer, so one graph always lands on the same positions in one browser engine;
it keeps every circle clear of every other and inside the frame by the margins the layout criteria set, and
keeps tags that co-occur close. It lays the labels out with the stars: each label's box, estimated from Geist
Mono's advance and the label's letter spacing at the page's type scale rather than measured, so the answer
needs no page and does not change when the web font arrives, pushes against every other label and star while
the forces run, and a last pass moves apart whatever still overlaps; no label leaves the frame. A tag wider
than a fixed number of glyphs (`MAX_LABEL_GLYPHS` in `interest_layout.js`) is drawn cut with an ellipsis,
since a reader's tags have no length limit and the map holds up to `MAX_INTEREST_NODES` of them (`domain/interest_graph.py`); the panel and the table give it
whole (owner, 2026-11-30). The circles come first: the last pass always ends moving circles alone, so a graph
more crowded than the labels' pass can part keeps a label overlap, never two circles too close.
`tests/test_interest_layout.py` holds the criteria and their numbers on synthetic graphs, long-tagged ones
among them, at every type scale. The tags are in the page's order and the frame scales to the page width, as
before. Without script the map stays hidden and the table is the map. The small role under the map says what
the colour and brightness mean: 'Lit = suppressed now; dimmer = less time left; half colour = not suppressed.'
The data role gives `As of <generated_at>`, the instant the container drew the page. The small
role never says no suppression is active while one is: when holds are active but none lights a tag on the map
(its downvote has no tag, or its tags fell outside the map), it says 'Suppressions are active, but none is near a
tag on this map.' instead, and only with no active suppression at all does it say 'No suppression is active.'

- **Empty:** with no voted article that carries a tag, one sentence in the small role, 'No voted article carries a
  tag yet.', its command `cyris run` in the data role. No box, no accent and no SVG, as the archive's empty state (archive).

### account

The hosted Worker's two pages outside the settings page (ADR-0061; owner, 2026-12-02), rendered by
`workers/app/src/hosted_account.js` with the built `style.css` inline, so they load nothing but the
Worker's own fonts. Each has the site bar with one link, the brand unlinked, and a page head with
`Account` in the label role over the display title; the content is one column no wider than
`--measure`.

- **Pending:** the only page a reader whose deletion is pending sees, at every page of the site, in
  the tenant's catalog. The title is `Account paused`, with no `--accent` em, since nothing on it is a
  positive result (§1 principle 5). Then one line in the body role naming the day the deletion was
  asked for and the day it is due, as dates (`YYYY-MM-DD`, in the sentence's own role) and never
  hours, which the tick decides; a field `Paused` with an **account list** of what is paused; a field `Cancel
  deletion` whose help says what a cancel gives back, then a primary `Cancel deletion` (a form, so it
  works with no script) and a secondary `Sign out`; and one small line on how long the backups keep
  the data, linking the privacy policy. The site bar's links are `Feedback` and `Sign out`.
- **Link:** what a mailed account link opens in a browser with no session, in the catalog the link
  names. The title is `Your account`; the panel is the one the settings page shows for that link,
  with the grace period as a count of days, since the tenant and its zone are known only once the
  press is sent, and the answer then names the day. A page opened without a link says to open it
  again or ask for a new one. The site bar's one link is `Sign in`.
- **Sign in (`/login`):** the Worker's own page, with its own small sheet and no site bar, since it loads nothing from
  another site (bar the bot check's widget, below, while it is on). One raised card (`--r-step`, `--shadow-card`, owner 2026-12-06) of the step card's ground holds the
  title, a field in the label role over a `--r-field` input, and a primary pill button.
  With the Google client set, the two ways to sign in are peers (owner, 2026-12-17): the site's button (`Mail me a
  sign-in link`, `Sign in with Cyris` on the link's page) drops the primary look for the Google button's Dark colours and
  outline at 40px and 8px radius, and the two stack, each the card's width, so the page has no primary button. Each
  button's logo sits 10px before its words and the pair is centred, as on Claude's button, which allows no other
  layout; the site's button carries the ring mark at 20px, in `--accent` (owner, 2026-12-17).
  Its faces are the system's, except Google Sans in the Google button alone (§1 *Allowed literal exceptions*): a
  page with that button has `font-src 'self'` and `img-src 'self'`, for the font and the G, which this Worker
  serves to anyone (`/static/fonts/GoogleSans-Medium-Latin.woff2`, `/static/google-g.png`, `/static/google-g-light.png`); no policy lets a page
  load from Google's origins but the form's destination. When the Worker has its Google client, `Continue with Google`
  is a Google button under the form, and under `Sign in with Cyris` on the link's page. With its Claude client set
  too, `Continue with Claude` is Claude's button in the palette's shade (§1 *Allowed literal exceptions*) under the Google one, 12px
  below it and the card's width, on every response that draws the sign-in buttons. The peer styling and each
  provider's origin in `form-action` follow the buttons a response draws, so a Worker with no Claude client, and
  no Google, leaves the page as it was, and the site's own button still takes the peer look when only Claude is drawn.
  With the Worker's two Turnstile settings set, every response that draws the email form also draws Cloudflare's
  widget inside it (action `login`, implicit rendering, so no inline script), 16px above the button, and its policy
  adds `https://challenges.cloudflare.com` to `script-src` and `frame-src`; with either unset the page is as it was.
- **Authorize (`/authorize`):** the OAuth consent page (`workers/app/src/hosted_oauth.js`, ADR-0084), the sign-in page's
  card and sheet, in the tenant's catalog since its reader is signed in. The title asks whether to connect the tool; then
  lines in the body role, each a `p`, name who publishes it, where access goes (with a line of warning when that is the
  reader's own computer), what it can do (what an MCP token that manages sources can) and cannot do, the address signed
  in, and how long it lasts. `Allow` is the primary
  button and `Deny` beside it the secondary one (§4 *button*); the two wrap on a phone. A refusal is the same card with a title that says the tool could not connect and one line saying why.

### feedback

The hosted edition's reader feedback entry (owner, 2026-12-04), added by the hosted Worker
(`workers/app/src/hosted_feedback.js`) and not by the templates the editions share, so a self-hosted
page has none. It is a link in the label role, worded `site.feedback`, in the site bar of every page the
Worker serves a signed-in reader (§4 *site bar*), just before `Sign out`, and in a short `Send feedback`
section of `/help`, after Contact, in each language's own block.

The link is `mailto:` the support address (`contacts.support` in `hosted_legal.json`), with a subject
and a body in the reader's UI language, the catalog the tenant's interface language reaches (its output language while that is empty, ADR-0102): the
`feedback.*` keys in `src/cyris/locales/en.json`, in the order `feedbackTemplate` in
`workers/app/src/hosted_feedback.js` lays them out. The account address is filled with the signed-in
member's, the page's address with the page the link was on, with no query or fragment, and the time with
the moment the Worker served the page, written by `feedbackWhen` in the reader's language in the tenant's
schedule time zone when the page knows it, else UTC, with the zone's name beside it; the description of the
problem comes last, with room under it to write. A page that knows no member, a document page read with no
session, leaves the account address blank and writes the time in UTC. Every value is percent-encoded
(RFC 6068), line breaks as `%0D%0A`.

### document

A page that is only text to read: the hosted Worker's help page, privacy policy and terms (`/help`,
`/privacy`, `/terms`, `workers/app/src/hosted_legal.js`), which anyone may read before signing in. It is a
reading surface on the archive's width (`.page`, 960px), and loads nothing but itself: no script, no web font (the font stacks fall
back to the system's), no image.

- **Site bar:** decided by sign-in state alone (owner, 2026-12-04). A reader with no session gets the brand linking
  to `/login` and, on the right, `Help` · `Privacy` · `Terms` · `Feedback` · `Sign in`. A reader with a live session
  gets the brand linking to the archive and `Help` · `Privacy` · `Terms` · `Archive` · `Settings` · `Feedback` ·
  `Sign out`: the settings page's links in its order, with the document links kept in front, since the settings
  page has none and these pages link each other. `Sign out` is `a.signout-link` to `/logout`, as on every page; the
  page runs no script, so none of the links is hidden and no `Sign in` shows. The current page is marked as §4
  *site bar* marks it. At phone width the links scroll sideways inside the bar rather than overflow it. Every label, `Feedback` and the mail it opens included, is worded
  in the reader's language (owner, 2026-12-04): the catalog the language of the session's tenant reaches when the
  request has a live session, else the one the `Accept-Language` header reaches (ADR-0027), else English. A signed-in
  reader's mail holds their account address; with no session it is left blank (§6 *feedback*). The page is sent
  `Cache-Control: no-store` and `Vary: Cookie, Accept-Language`, since the same URL answers each reader in their own
  language. The page's `<html lang>` is that catalog's tag.
- **Page head:** the display title in the authoritative language, then the title's translation in the
  heading role, a small line with the date the text last changed in both languages, a notice (§4) saying in
  both that the authoritative text prevails, and one link per language version, a pill in the action role (`--r-tag`, owner 2026-12-06), which jumps
  to that block. The help page is no legal text, so its head has no date line and no notice (ADR-0062).
- **Blocks:** one `<article class="doc">` per language, the authoritative one first, each carrying its own
  `lang` (§1 principle 7); the page's `<html lang>` is the reader's catalog's tag (*Site bar* above). Each opens with a section marker (§4)
  naming its language and the title in the heading role, then the text in the body role, stopped at
  `--measure`, with section titles in the heading role in `--text` and lists indented `--s-6`. A second block
  starts after `--s-16`, a 1px `--border` and `--s-12`. Inline links are `--text`, underlined, and turn
  `--accent` on hover; each contact address is a `mailto:` link.
- Both languages are on the one body because the reader may not be signed in, so there may be no tenant language to
  follow, and the authoritative text must be in view wherever its translation is (owner, 2026-11-24). Only the
  site bar and the head's labels follow the reader.

### email

The mail a run sends is its own document, not the digest page: mail clients run no script, and Gmail
drops CSS custom properties and `prefers-color-scheme`. `templates/email.html.j2` renders the §2 tokens in
by value, from `_tokens.css.j2` and the §2 palette light-1 (`adapters/output/palettes.json`).

- **Light is the default and dark follows the reader.** light-1 applies first; under
  `@media (prefers-color-scheme: dark)` the §2 colours replace it, and the head declares
  `color-scheme: light dark` so Apple Mail does not re-tint either. Gmail ignores the media query and
  inverts the light message itself, which stays legible; an inverted dark one would not.
- **The ring mark in CSS.** The brand line's mark is a 16px circle in `--accent`, a 4px border round a
  dot: Gmail strips inline SVG, and an image would load from a host that may ask for a sign-in. A
  client that drops the gradient shows the ring without its dot.
- **One column.** `--measure` wide, `--s-4` gutters, no breakpoint. The sections are the page's, in its
  order and under its names (§6 *digest*), without its last: Tracking, Features and Topics, from
  `layer_by_lane`, an empty one left out. The Briefs layer is left to the page, to keep a
  notification short (owner, 2026-11-16), and `Read online` is how a reader reaches it, with one
  exception: when Tracking, Features and Topics are all empty and Briefs is not, the mail lists
  Briefs after where Topics would be, under the same marker, each item its title link and its
  summary, with no tag pill or source (owner, 2026-11-17; a zh-Hant run that day kept 8 articles,
  all Briefs, and its mail held two buttons and no article). Any of the three non-empty, and the
  mail still lists no Briefs. `Layers.mail_water` is that one test. There is no lead panel; every item is separated by a
  `--border` hairline.
- **Each block says what it says on the page, unfolded.** A Tracking topic is its name and each hit's
  title link. A pebble is its title link and its summary, with no story image: a
  mail client may block a remote image, and one it loads tells the image's host who opened the
  mail. The mail shows its layers at once, as the page does without script. A sand block is its
  heading and its line, whole, with no story image for the same reason and no member's title link
  (owner, 2026-11-17): the mail and Discord never cut a line, and a reader who wants the articles takes
  `Read online`, where the topic dialog lists them (§4 *topic dialog*). The mail and Discord name no
  source anywhere, to keep a notification short (owner, 2026-11-16); the page names them (§6 *digest*). No item shows a score pill, as on the page. A legacy news paragraph takes the layers its units take on the page, so a unit that is water there is not sent, unless Briefs is all the issue has. The
  plain-text part holds the same blocks, each item a `- title — link` line with its text indented
  below it.
- **Discord follows the same order.** The notification is one embed per non-empty section, titled as
  the mail's, then the stats; a section longer than one embed's 4096 UTF-8 bytes continues in embeds of
  the same title. A topic is its heading and its line, as in the mail. Discord refuses a message over
  6000 UTF-8 bytes or 10 embeds whole, so the embeds are cut from the end: Topics are cut first and
  Features last. The cut falls between items, never inside one: a line is shown whole or its item is left
  out, with every item after it, and the section ends in the marker `… more in the online edition`. An
  item that alone is over an embed's 4096 bytes, or over the room the message has left, leaves its
  section holding the marker alone. `Read online` in the stats embed, which is never cut, is where the
  rest is.
- **No script, no vote, absolute links only.** The issue links to its page, its raw page when one was
  published, the archive and Settings, all on the digest link's own host; a failed publish shows a
  `--warn` notice instead. The footer's project link (§4) is the one link off that host. A published
  issue repeats its primary `Read online` button after the last section, above the footer, so a reader
  who reached the end need not scroll back; the footer's generation line ends with the run's estimated
  cost, `cost $0.0000`, left out when no call was made or the model has no known price, as Discord's
  stats do.
- **Empty and degraded as on the page.** The empty sentence and the degraded notice (§6 *digest*) come
  after the buttons, the empty sentence in the small role. The mail's sentence says only that nothing is
  in the issue: the stats line and the `All articles` button above it already give the count and the
  link. The plain-text mail has no button, so its sentence carries the raw page's URL.
- **Type at the baseline.** Nothing serves the mail, so `digest.type_scale` does not reach it. Web fonts
  come from a Google Fonts link; Apple Mail loads them, Gmail falls back to each stack. The issue
  title is the §3 issue-title role at 56px: Geist 500, letter spacing −0.03em, in `--font-sans` by value.

### sign-in mail

The hosted Worker's sign-in mail, the operator's invitation and the notice that a Google or a Claude
account was linked to an address (`workers/app/src/hosted_sign_in_mail.js`) take the run's mail look, with three differences, because a first mail goes to readers who do not yet
know the sender:

- **Layout in inline styles alone.** Each element carries its layout and its light colours in `style`.
  The one `<style>` holds only the dark recolouring under `prefers-color-scheme: dark`, so a client that
  drops it still shows the whole light mail. The light colours are §2's light-1
  (`palettes.json`, imported), and the dark ones and the spacing are `const TOKENS`, which
  `tests/test_hosted_settings_policy.py` holds to `_tokens.css.j2`.
- **No web font, and mail-safe fallbacks.** It loads nothing from another site: no font, image or
  script. `--font-sans` and `--font-mono` are followed by `'Segoe UI', Helvetica, Arial` and by
  `Menlo, Consolas` before their generic families, so Outlook on Windows, which has no `system-ui`,
  does not fall back to a serif.
- **Brand line, heading, body, button, notice, footer.** The brand line is the run mail's, ring included. The heading
  is the §3 heading role and the sentences are the body role. The mail's button is a 46px pill, its lead card and notice take `--r-card` and `--r-field`, and each value is
  written literally from `_tokens.css.j2` at render; a client that drops `border-radius`, Outlook for Windows, shows
  the squares the mail had (owner, 2026-12-06). The primary button (§4) is a real link,
  with the URL under it in the small role for a client that draws no button. The invitation's beta
  sentence is a notice in `--accent`, not `--warn`, because it is news and not an error. The footer
  holds the Privacy policy and Terms of service links, and the invitation's holds Help before them.
  The Google and the Claude notice have no button, since they ask for nothing unless the reader did not
  link the account: the heading, the UTC time, then a sentence whose settings page and support address
  are links (ADR-0103, ADR-0105).

## 7. Where styles live

- The digest is standalone HTML deployed to Pages and cannot link an external stylesheet, so its styles
  live in the `templates/_*.css.j2` partials `CSS_PARTIALS` in `tests/css_rules.py` lists: `_tokens.css.j2`
  holds §2, §4's shared components are in `_components.css.j2`, the footer in `_footer.css.j2` and
  the vote button in `_promote.css.j2`; a component only one page uses is styled in that page's template.
- The site bar and issue bar markup lives in `_site_bar.html.j2` and `_issue_bar.html.j2`.
- `static/style.css` mirrors `_tokens.css.j2` and `_components.css.j2` for settings (§2).

## 8. Checklist before changing the UI

- [ ] Colours, spacing, radii and durations all come from §2 tokens, or are exceptions §2 lists
- [ ] Every `font-size` is multiplied by `--type-scale`, and its role matches §3
- [ ] Every radius is a shape token (§1 principle 3), and a shadow or glow is only a raised card's or one §1 principle 2 names
- [ ] The components used already exist in §4; a new component was written into §4 first
- [ ] Interactive elements have `:focus-visible`, and no transition is written as `all`
- [ ] At 400px width the page does not scroll sideways, and tables scroll in their own container
- [ ] Every new tap target takes taps over 44 × 44 at 375px without covering a neighbour (§4 *tap area*)
- [ ] Help is in view, one or two sentences; a dependency disables its control with a line saying why; a fold holds settings and names them (§4 *field*, *settings fold*)
- [ ] Navigation is in the site bar, and back links point to paths that exist
- [ ] A screen that only simulates says so in its own frame (§4 *simulated window*)
