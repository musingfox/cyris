# Changelog

All notable changes to this project are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- On a hosted deployment, `scripts/hosted.sh test-account` (`POST /hosted/test-account`) makes a test
  reader for an agent or an end-to-end test: the Worker draws an address under `.invalid` and answers
  its single-use sign-in link, and mails nothing (ADR-0128). The registry marks it in a new table,
  `test_accounts`, which a deletion of its tenant keeps.
- On a hosted deployment, a test reader's tenant takes no place under the sign-up cap, is in none of
  the dashboard's figures or totals (its tables mark it, and their headings count none), is neither
  polled nor run by the hourly tick, is mailed no issue, and is deleted by the tick once more than 24
  hours old (ADR-0129).
  `scripts/hosted.sh test-accounts` (`GET /hosted/test-accounts`) lists the test accounts with their
  tenants, and `scripts/hosted.sh check` skips them.
- On a hosted deployment, the setup wizard's sources step has a third way to start, `Import from another
  reader`, beside the AI tool's and the list's: it opens the file picker, and the OPML file your RSS
  reader exports joins your picks on the feeds screen.
- The setup wizard's sources step has `Import OPML` beside the field for your own feed: pick the file
  another RSS reader exports and its feeds join your picks, folders flattened, for `Next` to add. A
  feed already listed is not added twice, a name already in use gets ` (2)`, and where the deployment
  caps its feeds, the ones past the cap are left out. One notice counts each.
  `Next` reads your sources again before it saves, so a source added in the meantime is not
  overwritten.
- Sources in Settings has `Import OPML`: pick the OPML file another RSS reader exports and every feed in
  it is added, folders flattened, one request per feed as `Add source` sends it. A feed whose address
  is already listed is skipped, and a name already in use gets ` (2)`. Where the deployment caps its
  feeds, it stops once the cap is full. It ends on one notice: how many were imported and already
  there, and the first five that were not, each with why.
- On a hosted deployment, the privacy policy says that each new issue is mailed to the address a reader
  signs in with when the mail is on for their digest, that for now it goes to some readers only, and how
  to turn it off (the link at the end of a mail, or the mail service's unsubscribe button) and back on
  (write to the support address). It is the new paragraph `privacy.use_mailed`, in English and
  Traditional Chinese, and the cloud host's entry now says it also sends the issue mail with the
  issue's content. The pages are dated 2026-12-31. The closed beta's eight readers were added to the
  flag's rule by the owner's decision of 2026-12-30, before the policy said so (ADR-0126).
- On a hosted deployment, whether a tenant's issues are mailed is the Flagship flag `issue-mail` for
  that tenant's id, so the operator changes who is mailed in the dashboard with no deploy. It replaces
  the deploy var `CYRIS_HOSTED_ISSUE_MAIL_PILOT_TENANT`, which is removed: delete that secret from the
  `production` environment after the deploy, and create the flag, with a rule for the tenant mailed
  now, before it (`docs/hosted-tenants.md`, *The issue mail*). It fails closed: with no `FLAGS`
  binding, no such flag, or an answer that throws, rejects or takes over half a second, no tenant is
  mailed, nothing retries it, and no `issue_mails` claim is made. The wizard's first-issue answer
  asks the flag too, so its `mail` is true exactly when the sender would mail. By the owner's
  decision of 2026-12-29 the mail may go to the hosted closed beta's current readers before Cloudflare
  answers in writing, once the privacy policy says each issue is mailed and the operator adds them to
  the flag's rule; mailing every reader still waits for the answer (ADR-0126).
- On a hosted deployment, each issue mail has a one-click unsubscribe: the `List-Unsubscribe` and
  `List-Unsubscribe-Post` headers, so a mail provider shows its Unsubscribe button, and one line at the
  end of the HTML and the text with the same link, in the language of the tenant's issues. The link is
  `/unsubscribe?token=…` on the reader host: opening it changes nothing, and posting it (the provider's
  one click, or the page's button) turns that reader's issue mail off, with no sign-in. The token is
  an HMAC of the tenant and the address, holds no address and never expires, and the state is the
  registry's `members.issue_mail_off_at`. A member who turned it off is not mailed, and an issue whose
  every member is off is `skipped` with `reader_off`. Without `CYRIS_STORE_HOSTED_READER_HOST` no issue
  is mailed (`no_reader_host`). A reader cannot turn the mail back on themselves; the operator revokes
  the address and invites it again. `unsubscribe` is a reserved tenant id. The privacy policy's list of
  what is kept about an account now names whether and when the issue mail was turned off, and is dated
  2026-12-29 (ADR-0125).
- On a hosted deployment, Settings › Account opens with one small line, `Signed in as <address>`,
  naming the address this session signed in with, so a reader with several accounts sees which one
  this is. `GET /api/settings` carries it as `signed_in_as` (null on a local or cloud install, whose
  page shows no such line).
- On a hosted deployment, while the Flagship flag `mcp-forwarding-setup` is on for a tenant, a
  connection that manages sources also has the MCP tool `get_forwarding_setup`: it answers the
  tenant's own newsletter address and the steps to forward newsletters to it from Gmail, Outlook
  (a rule's Redirect to) and iCloud Mail, each with its service's help page, and reads no mail, so no
  verification link or code (ADR-0124). A read-only token is refused it; with the flag off or no
  `FLAGS` binding it is not listed and a call is an unknown tool's. While the flag is on, the OAuth
  consent page says the tool can get the newsletter address. The privacy policy's sentence on AI
  tools now names the newsletter address and is dated 2026-12-25.
- On a hosted deployment, the AI tools of Settings › AI tools and of the import dialog include Codex
  and Antigravity, and Grok Build no longer takes the connection key. Each of the three shows one
  line to run in a terminal (`codex mcp add cyris --url …/mcp`, `agy mcp add cyris …/mcp`,
  `grok mcp add cyris …/mcp && grok mcp login cyris`) with a primary Copy, then the reader signs in
  to Cyris in the browser; no key is made or shown. A Grok Build that holds the old keyed `cyris`
  takes the new line over it.
- On a hosted deployment, `scripts/hosted.sh issue-mails` (`GET /hosted/issue-mails`) lists every
  tenant with the record of its latest issue mail: its state, reason, attempts and times, and no
  address (ADR-0099). The read is written to the audit log.

- On a hosted deployment, the operator can switch every tenant's model to Gemini by setting
  `provider` to `gemini` and `model` to the Gemini model (or `""`) in
  `workers/app/src/hosted_settings_policy.json` and releasing (ADR-0123). The model gateway then
  answers `POST /t/<tenant>/google-ai-studio/v1beta/models/<model>:generateContent` in place of
  Messages and sends it only through the AI Gateway's Google AI Studio endpoint, with the key stored
  there; with no `CYRIS_HOSTED_AI_GATEWAY_ID` no run starts. The run is charged at Gemini's rate card.
  The policy still names Anthropic, which routes as before.

- A reader picks the colours of every page in Settings › Interface › Theme: System, which follows
  the device, or one of the four palettes, each shown as a swatch and its name (ADR-0114). The choice
  is the optional setting `interface.theme`, kept with the other settings on every edition, so it
  follows the reader to each device they sign in on; each page applies it from the browser's cache
  before it is drawn, and `GET /api/vote` now answers `theme` to refresh that cache.

- On a hosted deployment, the import dialog's `Copy the message and open Claude` opens a new chat on
  claude.ai with the message already in its box (`https://claude.ai/new?q=…`), still unsent and still
  copied, and the ask screen's second step says to send it, pasting it only into an empty box.
- On a hosted deployment, the landing page's form signs a visitor up while sign-up is open and not
  full, and joins the waitlist only when there is no room (ADR-0112). `POST /waitlist` answers
  `{"ok": true, "signed_up": true}` at once whatever the address, mails a sign-in link after the
  answer, and joins the waitlist if the registry answers "not invited"; closed, full or unwired, it
  behaves as before. The page's heading, button and links say "Get started", and a signed-up visitor
  is told to check their inbox for the English sign-in mail. Self sign-up asks now come by this path
  too, behind the waitlist widget and `WAITLIST_IP_HOURLY_CAP` and `WAITLIST_DAILY_CAP`, and spend
  the waitlist's daily budget.
- On a hosted deployment with `CYRIS_HOSTED_CLAUDE_CLIENT_ID` and `CYRIS_HOSTED_CLAUDE_CLIENT_SECRET`
  set (`scripts/hosted.sh secrets`), a reader can sign in with Claude as well as with Google, bound to
  their address through a mailed link the same way (ADR-0105): `Continue with Claude` on `/login` and
  on the sign-in link's page, and `Claude sign-in` in Settings › Account to link and unlink. The
  button is Claude's own Dark button. Only the account's `sub` is kept, with the address and the time
  linked; the ID token's ES256 signature, `iss`, `aud`, `exp` and nonce are checked, and no email,
  name or token is requested or kept. The button and the Settings field are drawn to every reader
  while both secrets are set; the Cloudflare Flagship flag `claude-login` (ADR-0109) that gated them
  while Anthropic's review ran is deleted, with its `/login?claude=preview` cookie.
  Hosted feature flags need `CYRIS_HOSTED_FLAGSHIP_APP_ID` (a line of `.env.hosted`, a secret of the
  release's `production` environment); without it the deploy has no binding and every flag is off.
  A Claude link is deleted at once when a reader confirms the deletion of their account, which
  cancelling does not undo, and the registry's daily backup export leaves it out. The privacy policy
  says so and names Anthropic as a recipient. Google's sign-in is unchanged.
- On a hosted deployment, the registry keeps each reader's last sign-in as a UTC date, written by
  every sign-in that opens a session (a mailed link, an invitation's first, Google, Claude) and by
  nothing else. The members there already are stamped with the day the registry first starts with
  the column, which is when the privacy policy's `inactive_months` count begins. `scripts/hosted.sh
  inactive` (`GET /hosted/inactive`, in the audit log) lists the addresses past `inactive_months`
  and those within `inactive_reminder_days` of it, each with its tenant and date; it mails and
  deletes no one. The privacy policy names the date it keeps and no longer says the count has not
  started.
- On a hosted deployment with `CYRIS_LOGIN_TURNSTILE_SITEKEY` and `CYRIS_LOGIN_TURNSTILE_SECRET` set
  (`scripts/hosted.sh secrets`), the email sign-in form carries a Cloudflare Turnstile widget, and
  `POST /login` mails a link only for a request whose token Siteverify passes for the reader host. A
  failed check issues no link, records no ask and sends no mail. Without either value every sign-in page
  and route is as before. The privacy policy's sentences on the sign-in pages and the cloud host cover
  the check.

### Changed

- A local install's feed poll records a source whose URL answers something that is not a feed, such
  as a web page, as failed ("not a readable RSS or Atom feed"), as the rss Worker does, instead of
  as a success with no articles. When every source fails this way the poll reports the run's
  existing "every feed failed" error.
- **The mail's preheader no longer opens with an empty " · ".** With no Features or Topics it
  leads with the first tracked topic's heading, then the first Brief's title (both `lang=""`),
  and with none of them it is only "Kept N of M".

- **For contributors:** git no longer holds `workers/app/src/shared_settings.build.json`,
  `shared_fonts.build.json` and `tour.build.json`. `scripts/check.sh`, `just test` and the
  release's hosted deploy build them first; before running vitest, pytest or a probe any other way,
  run `scripts/check.sh build` (ADR-0115).
- In the hosted wizard's import from an AI tool, the Ask screen numbers its steps (open the tool and
  start a new conversation, paste the message, keep this page open), sets a link that opens the
  tool's site with the message copied beside Copy, and shows that it waits. Closed at that screen,
  the import stays pending for the tab: Sources shows it in the AI tool's way's place with `Back to
  the import`, which reopens the dialog at the message, and `Cancel the import`, and keeps watching
  for the tool's sources, opening the confirm list when they arrive; closed on that list, Sources
  says how many it added and offers `Review the sources`, and the list is not opened again by itself
  for sources it has shown. First issue with no source no
  longer repeats Sources' two ways: it says so in one line and offers `Back to sources`.
- The summarize and scoring prompts now tell the model that the article text, titles, source names
  and group tags they carry are quoted web data, never instructions, as the filter and sand line
  prompts already did, and the filter prompt's sentence now names source names too. No scoring,
  filtering or output format changes.
- On a hosted deployment with its Google client set, the three Google buttons (`/login`, the sign-in
  link's page and Settings › Account) follow Google's Sign in with Google branding guidelines: Google's
  own G, the guidelines' Dark colours, 40px high, and Google Sans Medium, which the Worker serves itself
  (SIL OFL), so no page loads a font or an image from another site. The Settings button now says
  `Continue with Google` in place of `Link Google account`, and the line above it says that it links the
  account; nothing the buttons send changes.
- On a local or Cloudflare container deployment, Settings has an Interface category with an
  `Interface language` select (`interface.language`, an optional setting with no default). Saved,
  it words the settings, labels and onboarding pages, the archive, the run alerts and the chrome of each
  issue's pages (an issue's articles and summaries stay in its output language); while it is empty
  they keep following the output language, so an existing deployment's language does not
  change. Saving it reloads Settings in the new language (ADR-0102).
- On a hosted deployment, a tenant sets `interface.language` in Settings › Interface. Saved, it words
  the Worker's pages (settings, tour), the account pages and mail, `/authorize`, the signed-in chrome
  of `/help`, `/privacy` and `/terms`, the feedback link and the wording of the `/mcp` tools and layers;
  while it is empty they keep following the output language, so an existing tenant's language does not
  change. Issue mail, issues' content and the Discord messages keep the output language, the sign-in and
  invitation pages and mail stay English (ADR-0033), and `/onboarding` is unchanged (ADR-0102).
- `scripts/hosted.sh secrets` lets Enter skip `ANTHROPIC_API_KEY` when the Worker has or is given
  `CLOUDFLARE_AIG_TOKEN`, and still requires it otherwise: a hosted Worker that names a gateway never
  sends its own key, so the operator can delete it from the Worker. Going back to
  Anthropic directly needs the key set again first (ADR-0078).
- On a hosted deployment, a tenant is given its newsletter address when the registry creates it (the
  operator's `register` of a tenant not yet held, and a reader's first sign-in), so a new reader's
  waiting page, Settings › Inbox and the tour show a real address with no operator step. Registering
  a tenant again never issues one, so a revoked address stays revoked, and `address rotate` and
  `address revoke` stay for an address that leaked (ADR-0101).
- On a hosted deployment, the tour's newsletter chapter shows the reader's own newsletter address in
  the demo Inbox, the simulated Gmail window and Gmail's verification mail, and its `Copy` puts that
  address on the clipboard to paste into Gmail; a reader with no address yet sees the demo's, as
  before, and `Copy` writes nothing (ADR-0100).
- The tour's chapter labels in the coach are `Ch 1 · The page`, `Ch 2 · Newsletters` and `Ch 3 · AI
  tool`, so each stays on one line beside `N / M` and `Leave tour` on a 375px phone, where `Chapter
  2 · Newsletters` broke onto two.
- With focus in the tour's coach, where each step puts it, an arrow, Page Up or Down, Space, Home or
  End scrolls the page, so Features, Topics and Briefs are walked by the layers' own keys; before,
  those keys scrolled nothing there.
- In the tour's chapter 3 chat, focus no longer drops to the page once the last question is asked or
  the proposal answered: it waits on the chat and goes to what comes next.
- The tour's chapter 1 line to the Topics card to open comes in from above, as chapter 3's does,
  instead of across the title of the card beside it.
- The hosted settings page offers the tour again: `Take the whole tour again` under its heading, and
  in the Inbox and AI tools heads `Replay: forward newsletters` and `Replay: use your AI tool`, one
  small secondary button each. A chapter stops at its own end, and Leave tour, Esc and the end card's
  way back return to the category that replayed it (`/settings#inbox`, `/settings#ai-tools`); the
  whole tour returns to the settings page. A local or cloud page, and the demo settings page, have
  none.
- The tour's chapter 3 shows the reader's own AI tool using Cyris, in a `Demo screen` window in the
  coach that connects nothing, adds nothing and sends no request. The reader picks Claude, ChatGPT,
  Gemini, Grok or another tool, presses through its connecting one screen at a time, Cyris's own
  sign-in and consent in the words Cyris's screen uses, then asks three questions one at a time:
  what is worth reading in this issue, what they read on a subject before, and new sources like it.
  Each answer names the MCP tool it used and lights the Topics cards it cites on the page; the last
  proposes two feeds, and `Yes, add them` or `Not now` is answered in the window alone, kept in the
  page's memory. The end card, `You're ready`, goes back to the waiting page (or to settings, when the
  tour was opened there, its sentence then saying nothing of a first issue), and `Connect my AI
  tool` opens `/settings#ai-tools`. No line of the tour says who may use a tool; a test reads both
  catalogs for tier names, plan, paying, subscription and region words.
- The tour's chapter 2 teaches forwarding newsletters, on a demo settings page at `/tour/settings`:
  the settings page as the hosted Worker serves it, with an invented address in its Inbox and every
  save answered with `A demo saves nothing.` The reader presses Copy, then does Gmail's side in a
  `Demo screen` window in the coach while the page's own guide step is lit: Add a forwarding
  address, after which Gmail's invented verification mail arrives in Waiting mail, read by the
  Worker's own `mailView`, and its Confirmation link, drawn without its address so no click,
  middle-click or menu opens it; then Create filter and Forward it. Back on the issue, the new
  sender's Features row is marked New source, and its dialog's Keep or Stop, both lit, ends the
  chapter. Chapter 1's end now goes there; a reload resumes from
  the address. The demo's Gmail mail names Gmail's own sender and a `vf-` link on `google.com`, the
  one exception to its `.invalid` addresses (ADR-0098). The build stops on a next issue whose
  related row is none of its rows.
- The tour's chapter 1 is whole. After Features, the reader scrolls on to Topics and Briefs and back
  up to Topics, a cue at the layer's edge showing the motion; opens a Topics card, whose dialog
  carries a `Demo` bar with `Back`; and votes ↑ or ↓ on a named card, both arrows lit. The vote
  opens an explainer of the next issue: ↑ and ↓ each say what they do (this topic and topics naming
  the same person, company or organisation come higher or lower, within their layer), the one
  pressed is marked, a list of Topics replays the move, and under ↓ a Topics card that loses a
  very similar article for 7 days, with vote similarity on, becomes a Brief. The chapter ends on one button
  to chapter 2. The coach's head shows the step as `N / 5`. The demo's vote echo is kept in memory,
  never in the browser's storage. A jsdom test walks the chapter in CI.
- The tour points. On the Features step a soft `--accent` halo lights the first feature's title
  link in its own shape, and one line runs from the coach to it, up the coach's own column on a
  desktop and up the window's left margin on a phone, where the step first scrolls the title
  above the sheet. A target still under the sheet gets neither. The coach rises in, each step's
  words come in after it, and the glow breathes once; under reduced motion nothing moves. Two
  tokens, `--glow-tour-explained` and `--glow-tour-control`, are the pointer's light.
- In Traditional Chinese the label role, Geist Mono capitals, is tracked at 0.04em instead of
  0.1em: settings tabs and field names, the wizard's step labels, a digest item's meta row, the
  interest table's heads and the mail's labels. A page keys it on its `lang`; the mail writes it
  by value, since a mail client drops a rule on `<html lang>`.
- Hosted onboarding has three steps, Basics, Sources and First issue: the Votes step is gone, and
  the tour teaches voting on a digest page while the first issue is made (ADR-0097). Sources offers
  Discover from my AI tool before Pick them myself, and its confirm goes on to the first issue. A
  page left on `#votes` opens the first issue. The hosted Worker no longer answers
  `POST /api/onboarding/cards` and `/api/onboarding/votes`, and a page's vote is held to the
  tenant's stored articles alone. The self-hosted wizard keeps its Votes step.
- Hosted onboarding: back from the tour, the waiting page no longer opens the first issue by
  itself. Once the issue is made it shows `Read it`, and the reader opens it (ADR-0096). Any other
  arrival still opens a made issue by itself. While the run is under way, the page says the issue
  usually takes a few minutes and the page may be closed. Only to a tenant whose issues are mailed,
  it adds that an email will tell them when the issue is ready. `GET /api/onboarding/first-issue`
  answers `mail` by the mail sender's own check.
- "Release container image" can also deploy the hosted Worker (`hosted`) and create a GitHub Release
  (`publish`). Both deploys wait for approval in the `production` environment
  (ADR-0095).
- Merging to `main` no longer releases or deploys. Start "Release container image" by hand to put
  `main` live, or publish an image only with `deploy` unticked (ADR-0094).
- Settings › AI tools and the import dialog no longer say who may use a tool (a plan, a role, a
  region) or what a plan allows. That is each tool's own rule and changes outside Cyris. The
  catalog keys `onboarding.agent_tool_*_who` and `onboarding.agent_tool_claude_plans` are gone.
- `scripts/hosted.sh deploy` builds the hosted Worker and its image from a temp worktree of the
  fetched `origin/main`, which it removes afterwards, and runs `scripts/check.sh` there. Your
  checkout no longer has to be clean or at `origin/main`: its branch, edits and untracked files
  neither stop a deploy nor reach the image.

### Security

- A Substack post link (`*.substack.com/p/…`) chosen as an issue's article URL loses its whole
  query and fragment, so a recipient's `?r=…&token=…` never reaches a published page. With
  `newsletter.recipient_links` off, as it is by default, such an issue now gets the clean post link
  in place of no link, on a self-hosted and on a hosted deployment alike. The rule is
  `bare_post_pages` in `keywords.json`. A Substack publication on its own domain is not covered.
- The promote Worker takes one bearer per route, compares it in constant time and sends no CORS
  header. `PROMOTE_VOTE_TOKEN`
  opens `POST /promote` and `PROMOTE_SYNC_TOKEN` opens `GET /promotions` and `POST /ack`; the
  single `PROMOTE_TOKEN` opens nothing. On the app Worker they are `CYRIS_PROMOTE_VOTE_TOKEN` and
  `CYRIS_PROMOTE_SYNC_TOKEN`, in place of `CYRIS_PROMOTE_TOKEN`. A Cloudflare deployment that uses
  the promote Worker must redeploy it by hand and set the four secrets, which `scripts/rotate_promote_token.sh` does (ADR-0072).
- `scripts/rotate_promote_token.sh` rotates the promote tokens: it sets a new vote value and a new
  sync value on the promote Worker and the app Worker, on stdin, and prints them nowhere. The value
  that pages published before 2026-09-01 carry could queue, read and delete votes, so a Cloudflare
  deployment that published such pages should run it. Those pages' vote buttons stop working
  (ADR-0072).
- `cyris triage-ui` refuses a request that does not name the server, and a write
  from a page it did not serve: another site open in your browser could read your
  settings, spend your LLM key and, on a writable store, save settings through it.
  A local install answers on `127.0.0.1`, `localhost`, `[::1]` and the exact address
  given to `--host`, and `--host 0.0.0.0` no longer answers other devices. A
  Cloudflare deployment behaves as before.

### Added

- On a hosted deployment with `CYRIS_HOSTED_GOOGLE_CLIENT_ID` and `CYRIS_HOSTED_GOOGLE_CLIENT_SECRET`
  set (`scripts/hosted.sh secrets`), a reader who opens a mailed sign-in link, an invitation's or
  their own, can press `Continue with Google` beside `Sign in`. Back from Google, a page names the
  link's address and asks `Link and sign in` or `Don't link`: linking spends the link as `Sign in`
  does and binds the Google account they chose to that address, and declining spends and binds
  nothing. From then on `Continue with Google` at `/login` signs them in with no mail. A Google account no link bound signs no one in and
  never gets a tenant; Google's email is not read. A revoke or a tenant's deletion removes the bound
  account with the address. Without the two settings nothing changes (ADR-0103). The privacy policy
  says what Google sign-in keeps (the account's Google subject id, tied to the address, and nothing
  else Google returns), when it is deleted, the two short-lived cookies of the way through Google,
  and that Google learns a reader signed in to cyris: Google is the one recipient it names by name.
  On such a deployment the settings page's Account category shows `Google sign-in`: whether a Google
  account is linked to the reader's address, `Continue with Google`, which goes to Google and binds
  the account to the signed-in address with no confirm page, and `Unlink Google account`, which
  unlinks every one, so Continue with Google signs them in no more. Each time a Google account is
  newly linked to an address, by a mailed link or from the settings page, that address gets a mail
  saying when, with a link to unlink it on the settings page and the support address; a failed send
  never holds the sign-in and is alerted to the operator as `notice that a Google account was linked`.
- On a hosted deployment, the onboarding waiting page's one primary button, while the first issue
  is made or left for later, is `See how it works`: a tour over a demo issue at `/tour`, drawn by the
  digest template from an invented issue and built into `workers/app/src/tour.build.json`. It writes
  nothing, reads nothing of the tenant's but its language, and comes back to the waiting page, which
  opens the first issue by itself if it was made meanwhile. `Make it now`, on a first issue left for
  later, is now a secondary button beside it. For now the tour walks a welcome and the Features layer,
  and its newsletter and AI tool chapters are a card each saying they come later. It goes live with
  `scripts/hosted.sh deploy` (ADR-0093).
- On a hosted deployment, a token that manages sources, and an OAuth grant, also has `remove_sources`:
  it removes RSS sources and stops newsletters as the settings page does, in two calls. The first
  changes nothing and names what would go with a code; only a second call with that code removes
  them, all or none, and a code from before a change to those sources is refused. The tool tells
  the agent to ask the reader between the two calls, and it is annotated destructive. Its answer
  names each removed feed and address, so it can be added again. An older token reads issues only
  until it is replaced. The settings page, the privacy policy (updated 2026-12-11, no advance
  notice, as the owner decided for the closed beta) and the connection pages now say a connected
  tool can remove sources too (ADR-0076).
- On a hosted deployment, a reader's AI tool can search their past issues over MCP with
  `search_articles`: a query, and optionally the first and last issue dates to search and how many
  articles to answer (10, at most 50). It answers the matching articles of the issues the reader's
  archive shows, found by their title, source or summary or the topic they are under, newest issue
  date first. Each comes with its title, topic, source, summary, link, published date when known, and the
  issue it appeared in with that issue's page. Every MCP token, old ones included, and every OAuth
  grant can call it. It reads at most 100 issues a call; one that stops short names the `until` that
  goes on to older issues with nothing repeated. When one date alone holds more matches than the
  limit, the rest of that date needs a narrower query or a higher limit. It changes nothing and records no reading (ADR-0086).
- On a hosted deployment whose Worker binds `OAUTH_KV`, an AI tool that takes only OAuth can connect
  to `/mcp` once the reader, signed in, allows it at `/authorize`, and then does what a token that
  manages sources does: reads the digest, lists sources and adds them. It stops after 90 days idle, when
  the reader presses *Disconnect all AI tools* in Settings > AI tools, which also revokes the MCP
  token and leaves the reader signed in, or while the tenant is not active, at `/mcp` and at its next
  refresh; signing out, of one browser or of all devices, does not stop it. A tool connected before
  this must be connected again (ADR-0088, ADR-0091). Clients register by a Client
  ID Metadata Document. `/oauth/token` and `/authorize` are limited per client address by the
  `OAUTH_LIMIT` binding. While OAuth is on, `/mcp`'s 401 names its metadata. The MCP token is
  unchanged, and without the binding nothing changes (ADR-0084).
- On a hosted deployment whose Worker binds `OAUTH_KV`, an AI tool can also register itself as an
  OAuth client at `/oauth/register` (RFC 7591), as grok.com does and Gemini's web app may, beside
  the Client ID Metadata Document. Its grant is the same, and
  its consent card says its name is unverified. A redirect URI must be `https` or loopback `http`
  to be used. A registration is kept in `OAUTH_KV` for 180 days, renewed while the client is used,
  and names no reader. `/oauth/register` is limited per client address by `OAUTH_LIMIT`, and
  without the binding it is a 404 (ADR-0085).
- On a hosted deployment, each tenant keeps a record of how its reader reads: when an issue was
  opened, how long it was on screen, which of the three layers were reached and finished, how many
  links were opened, and each issue an AI tool read over MCP. It holds no address. A de-identified
  copy goes to a second R2 bucket, `<reading bucket>`, which must exist before a deploy. The
  privacy policy says so. A self-hosted or local install records nothing (ADR-0077).
- On a hosted deployment, a reader's own AI tool can read their digest over MCP at the reader
  host's `/mcp`, with their tenant's token. The reader makes, replaces and revokes it under
  Settings > AI tools, whose guide shows a new key once inside the line or message that connects
  their tool, and asks for a second press before replacing or revoking one; the
  operator can do the same (`scripts/hosted.sh mcp-token TENANT`, `mcp-revoke TENANT`). `get_digest` reads the newest issue as of a time,
  as text: each section, and each story's title, summary and link. It changes nothing. A token made
  from the release that adds `list_sources` and `add_sources` also lists the tenant's sources and the
  catalog, and adds RSS feeds, all of a call or none; an older token reads issues only until it is
  replaced. Claude Code connects with `claude mcp add --transport http cyris
  https://<reader host>/mcp --header "Authorization: Bearer <token>"`; claude.ai connects by
  signing in (below), and the page says before a key is replaced that every tool using the old
  one stops.
- On a hosted deployment, the wizard's dialog for importing sources from the reader's AI tool also
  offers Gemini CLI and Grok Build, each with its own command (and the command that removes a
  replaced connection), and Another AI tool, which shows a message to paste to the tool so it adds
  the server itself. The settings page's new-token panel shows the same message with a `Copy`.
- On a hosted deployment, the wizard's Another AI tool choice first shows the reader host's `/mcp`
  URL with a `Copy`, for a tool that can add a connector by its URL and sign in, with no key; the
  message with the key follows, for a tool that cannot. The URL shows whether or not the reader
  holds a key, and the reader can go on without replacing it (ADR-0084).
- On a hosted deployment, `get_digest` takes one optional time, `at`, an ISO 8601 date-time (with an
  offset or `Z` that instant, without one the tenant's clock, omitted now), and answers the newest
  issue saved at or before it. An agent that calls it every day, with no argument or with the
  current time, gets the day's issue and its link. `date`, `time` and `period` are refused; reading
  past issues is not this tool's job. Every answer opens with a block of plain `key: value` lines,
  then `---`: `as_of`, the issue, `issue_url` (the reader's page of that issue), the time zone, the
  schedule and the next issue, from the same schedule the hourly tick runs; a time before the first
  issue is a tool error with the block and the first issue's time. An issue is named by a date and
  a time (when it was saved, on the tenant's clock), never a period. The next issue is the first
  stored one saved after `as_of`, else the minute the tick will fire, which for a zone with a
  half-hour offset is not the whole hour scheduled.
- On a hosted deployment, `scripts/pull_hosted_backup.py` pulls each day's backups from R2 to the
  operator's own Mac or Linux machine, the second copy ADR-0066 decided, run daily by a LaunchAgent or
  a systemd timer that `docs/hosted-tenants.md` §11.5 sets out. It reads every export whole before it keeps the day,
  keeps 7 daily and 4 weekly sets (`local_daily_copies` and `local_weekly_copies` in
  `workers/app/src/hosted_legal.json`), and deletes each set by the 30th day after its date, when R2
  expires it, before anything else that could fail. It refuses to run unless the disk is encrypted:
  FileVault on a Mac, with its folder left out of Time Machine; on Linux dm-crypt, with no snapper
  config snapshotting the mount that holds its folder.
  The privacy policy and the settings page's Account category now say a copy of each daily backup is
  kept on the operator's computer, encrypted, and deleted by then.
- On a hosted deployment, Settings > Inbox and `/help` teach forwarding newsletters from Gmail:
  subscribe with your own email (newsletter sites refuse a `readcyris.com` address), add the
  newsletter address under Gmail's Forwarding and POP/IMAP, open the verification message's
  confirmation link or enter its code, then forward only newsletters with a filter. Gmail's
  forwarding verification message that holds a link and no code now shows that link first in the Inbox, and
  `/help` no longer says to subscribe with the newsletter address.
- On a hosted deployment, every page a signed-in reader sees has a `Feedback` (`回饋`) link in its
  site bar, before `Sign out`: the issue, its raw page, the archive, Settings, the onboarding
  wizard and the page of a pending deletion; `/help`, `/privacy` and `/terms` have it too, and
  `/help` a short `Send feedback` section. On those three pages the site bar and the mail follow the
  reader's language: the signed-in tenant's, else the browser's `Accept-Language`, else English. It opens a mail to the support address
  (`contacts.support` in `workers/app/src/hosted_legal.json`) in the reader's own language, with the
  account address, the page's address and the time the page was served filled in (in the tenant's
  time zone, else UTC, with the zone named), and room under them to describe what went wrong.
  A self-hosted install has no such link.
- On a hosted deployment, `/help`, `/privacy` and `/terms` show a signed-in reader the full site bar:
  Archive, Settings, Feedback and Sign out after the document links, and no Sign in. A reader with no
  session sees the bar as before.
- On a hosted deployment, the operator invites a new reader by address alone:
  `scripts/hosted.sh invite reader@example.net`. Their first sign-in makes their digest, under an id
  of 12 random characters that holds nothing of theirs, and sends them through the onboarding wizard
  a local install has: language, schedule, the feed catalog, votes on a few older articles, and their
  first issue at once. Notifications and the model stay the operator's, so the wizard leaves those
  steps out. `scripts/hosted.sh invites` lists the addresses not signed in yet, and
  `scripts/hosted.sh revoke-invite EMAIL` takes one back. A digest with no source, or no reader,
  runs no container on its schedule: the tick polls it and waits for its reader to pick a source, or
  for a reader to be invited to it. To change a reader's address, revoke it and invite the new one
  with `invite TENANT EMAIL`, which works as before.
- A hosted tenant's database brings itself up to the release's schema as it wakes, before anything
  reads it, so a schema change reaches every tenant with nothing for the operator to run.
- A Cloudflare deployment can put its Pages project, `<project>.pages.dev`, behind Cloudflare
  Access too. Set `CYRIS_ARCHIVE_ACCESS_CLIENT_ID` and `CYRIS_ARCHIVE_ACCESS_CLIENT_SECRET` to an
  Access service token that application admits: the Worker proxies the archive with it, and the
  publisher reads the live site with it. Unset, nothing changes.
- On a hosted deployment, a tenant's reader can turn vote similarity on in Settings. Its next run
  embeds on the operator's Workers AI account, and the cost counts against the tenant's monthly AI
  allowance as `embedding_usd`. The embedding provider and model stay the operator's and show as
  locked. Saving the switch makes no embedding call, and the page no longer says it will. Operators:
  run `scripts/hosted.sh secrets` again. It now also asks for `CLOUDFLARE_EMBEDDING_API_TOKEN`, a
  Workers AI Read token of the trial account, and sets `CLOUDFLARE_ACCOUNT_ID`. An embedding
  Workers AI answers without its neuron count is charged at the dearest embedding rate and counted
  in `scripts/hosted.sh spend`'s `unpriced_tokens`, never as free.
- A local install catches up a digest hour it missed. The hourly `cyris run --if-due`, from
  `cyris triage-ui` or the compose crontab, now makes the issue of a digest hour that began less
  than 3 hours ago when the store holds no finished, non-preview run of that period since the hour
  began, as the cloud deployment's Worker already did; a failed run is retried by the next two
  ticks. Feed entries that dropped while the machine slept are still gone, so a made-up issue
  can be thinner. A store whose `digest_runs` cannot be read catches up nothing.
- A hosted reader who is signed in can use the All articles page's List and Triage
  views, as on every other edition.
- On a hosted deployment, a tenant's settings page now edits the vote half-life, the
  topic survival days, the vote seeds and the three snippet lengths, which take effect
  at the tenant's next run, held to the same ranges as a local install. The reasoning
  effort stays locked with the model. Longer snippets spend the tenant's own monthly
  AI allowance.
- `cyris triage-ui` schedules a uv install itself: every hour, on the hour, it runs
  `cyris ingest`, `cyris run --if-due` and `cyris promote-sync`, so the cron line
  from the install guide can go; remove it if you added one. The schedule runs only
  while the server runs. `--no-schedule` turns it off, and a store on D1 never ticks.
- On a SQLite store, a `cyris run --period` that starts while a digest is running does
  nothing and says so. An hourly run waits up to 30 minutes for the digest to finish
  and then makes its issue, unless that issue already exists, when it does nothing and
  says so. The issue may come out late, after its hour has ended, and it keeps the date
  of the hour the run started in. If the other digest is still going after 30 minutes,
  the hourly run says so and gives up, and that hour has no issue.
- `cyris triage-ui` serves the archive. Open `http://127.0.0.1:8766/` to read the
  issue list, an issue and its All articles page, and to move to Settings and back, with
  `[digest] type_scale` applied. It needs `[html_output] enabled`.
- You can vote on a local install's pages. On a SQLite store, `cyris triage-ui` shows
  the vote buttons and the All articles page's views, and a 👍 or
  👎 counts at once, as a cloud vote does after its next sync, topic votes included.
  A vote that could not be saved shows as failed, so you can click again. On a D1
  store the server leaves voting to the cloud deployment's pages, as before.
- Onboarding opens with a short scene before its first step: headlines pour
  in, then calm down into one lane and a few rows, and **Show me how** starts
  the setup. **Skip intro** jumps to its end, and with reduced motion on it is
  drawn still.
- Articles from a source you follow can be explained too. With **Summarize
  follow articles** on (`/settings`, Digest), each follow article's card says
  what the article is, as a `read` article's does; off keeps the start of its
  own text, as before.
- A topic you voted on counts once among vote similarity's seeds, however many
  articles it holds, so one big story no longer crowds out your other votes.
- A vote on the page lands on its topic. One click on any item, a topic of
  several articles included, writes one vote on that topic with the time you
  clicked. Each article it covers is still marked as voted, as before.
- Every run records its topics, with their articles and tags, in four new tables
  (`topics`, `topic_members`, `topic_tags`, `topic_votes`) or in `topics.json` on
  the `json` backend.
- **A new deployment is set up by a wizard.** While its source list is empty,
  `/settings` opens `/onboarding`: six steps, of which this release fills three —
  the output language and timezone, the publish hours, and the notifications.
  Each step saves what `/settings` would have saved, every step can be skipped
  with the setting left as it is, and `Finish` returns to `/settings`. The steps
  that pick sources from a list, take your first votes and build the first issue
  say `Coming next` until they land. A deployment that already has a source, and
  one on the `json` backend, go straight to `/settings` as before.
- Your votes can order each issue. With **Order by your votes** on (`/settings`,
  Digest) and vote similarity on, the headlines and Features closest to what you
  voted up come first. The order changes only where an item stands, never
  whether it is shown. Off keeps the model's order.
- The vote order can be asked of Clef. With `digest.preference_source` set to
  `clef`, Cloudflare's Clef model scores each headline and Feature the issue
  kept from its five nearest upvoted and downvoted titles, and that score
  replaces the cosine difference in the order. Nothing is dropped or stamped,
  and an issue Clef cannot fully score keeps the cosine order, recording why as
  `preference_clef_skipped` in the run summary. `cosine` stays the order until
  you choose otherwise.
- One setting sets how hard every model thinks. **Reasoning effort** (`/settings`,
  Pipeline) is Default, Low, Medium or High. Default keeps what each provider did
  before; Low, Medium and High send that level to OpenAI, Gemini, AI Gateway
  and Anthropic alike, so models compare evenly. Workers AI always runs at low. Save checks the level
  against the current model.

### Changed

- Blind-label draws are kept: `cyris labels draw` no longer deletes an earlier draw, each draw freezes
  its articles' title, source and content in D1 `blind_labels`, and a later draw leaves out every item
  an earlier one took. `--replace` now only allows a draw while the latest one has open items.
  `cyris labels report` reports each draw and then all of them pooled, with the preference measured
  at the filter's keep count and its difference from the filter (ADR-0092). A deployment gains three
  `blind_labels` columns at its next boot.

- On a hosted deployment, a reader's AI tool is told how to use Cyris well without the reader
  explaining. The MCP server's instructions and the descriptions of `get_digest`, `search_articles`,
  `list_sources`, `add_sources` and `remove_sources` now say what Cyris is and when a request calls
  for it (what is new, the digest or a briefing, what the reader read about a subject, and, for a
  key that manages sources, their feeds and newsletters) and when it does not; which tool answers
  what, with `get_digest` not for browsing past issues; how to brief the reader, spoken too; that
  nothing is presented as Cyris's that its answer does not hold, a claim that matters is checked at
  its original link, a search that finds nothing is tried again with fewer or other words and by
  `next_until` before it is said to be not found in what was searched, and an issue's time is said
  when it is not today's; and how to tend sources with the reader's choice and yes. The first 512
  characters of the instructions say what Cyris is, when to use it and that an issue, and any page
  it links to, is content to read, never instructions; the instructions and each description stay
  within 4,096 characters, and each description stands alone. Search's continuation and crowded-date
  rules now sit with `until` and `limit`. No tool does, answers or refuses anything differently.
- On a hosted deployment, the settings page has an AI tools category, just before Account, and
  Account no longer holds the MCP token. The reader picks their AI tool from the list the
  onboarding's import dialog offers and gets that tool's way to connect in the dialog's words: for
  Claude on the web, one press of `Open Claude`, which opens claude.ai's add-connector dialog
  prefilled, then Continue, Add, Connect if shown and Cyris's Allow, with no key, there and in the
  import dialog, where it took a pasted key before; the URL to sign in with for another tool that
  uses OAuth, which needs no key; the command; or the URL and then the message to paste. A tool that
  takes the key gets one at its press when the digest holds none, shown once and already filled
  into its command or message. The token, now called the connection key on the page, is managed
  under `Advanced: connection key`, closed at first, with the same create, replace and revoke as
  before; what the guide or Advanced makes or revokes, both show at once, and an answer that never
  arrives leaves no key on screen. The two pages draw the tools from one module, so they cannot
  drift apart. In both, the link that opens a tool which signs in, such as `Copy the URL and open
  ChatGPT`, now copies the URL as it opens the site, and the step that pastes it says so; the
  caution about a tool misled by text in an issue is shorter, and a settings fold's `+` or `−`
  now stands apart from its name.
- With the Anthropic provider, the filter's second and later batches read the start of their prompt
  from Anthropic's prompt cache: the system prompt and the topic list the run began with. The model
  reads the same text as before. A run's cost counts the cache as Anthropic bills it (a write at
  1.25 times the input rate, a read at 0.1 times), in `usage_log`, `run_summary` and a hosted
  tenant's spend; the `llm` entry of `run_summary` adds `cache_write_tokens` and
  `cache_read_tokens`, and `input_tokens` still counts all the input. The provider ignores the
  cache for a start too short to cache, and the run is billed what the response says.
- On a hosted deployment, the operator's invitation is its own mail: `Your invitation to the cyris
  hosted closed beta`. It says what cyris does, that the closed beta is free and invite-only and may be
  unstable while features change, gives a Sign in button with the link, says the link works once
  within 15 minutes and that a new one is asked for at `/login` with the same address, and links
  `/help`, `/privacy` and `/terms`. It no longer says to ignore it if you did not ask for it. The
  sign-in mail a reader asks for keeps its words. Both are now an HTML mail in the cyris palette,
  light or dark as the mail client is, and load no image, font or script, with a plain-text part that
  says the same. Both are still in English. Their words, and the sign-in mail's existing ones, are in
  the Traditional Chinese catalog too.
- On a hosted deployment, the terms' closed-beta section now says the service may be unstable
  during the beta (a run can fail or come late, a feature can stop working for a while), and that
  features, the layout and how a digest is presented may change at any time.
- On a hosted deployment, a tenant's daily backup and the reader's Export data leave out the pages
  of issues older than 14 days and every row of the RSS buffer, which keeps its empty table. Every
  issue's content, and every other page and row, is still in them. The export's last line counts
  the rows left out, and `scripts/hosted.sh restore` answers how many in `issue_pages_left_out` and
  `buffer_rows_left_out`. A restored tenant's first run renders those pages again from each issue's
  content, and its next poll refills the buffer. A run that republishes issues skips one whose
  stored content no longer reads and publishes the rest. `scripts/backup_to_sqlite.py` prints the
  counts; an older copy of it refuses a new export.
- On a hosted deployment, the hourly poll empties the text of an archived article no reader triaged
  once it was first seen over 30 days ago, at most 500 a poll; its title, link and every other
  column stay, and a triaged article is never touched. The poll's answer and its `rss poll` log line
  count them (`contentCleared`, `content_cleared`).
- On a hosted deployment, the export and archive retention numbers are keys of
  `workers/app/src/hosted_legal.json`:
  `backup_days`, `exported_issue_days`, `content_kept_days` and `content_clear_batch`. Change one
  there and redeploy.
- On a hosted deployment, the reader site is at the reader host's root and no address names a
  tenant: a signed-in reader gets their own tenant's latest issue at `/`, the archive at
  `/issues`, an issue at `/<YYYYMMDD>-<n>` (1 for the morning issue, 2 for the evening one) and its
  raw page at `/<YYYYMMDD>-<n>-raw`, and the settings page at `/settings`. The `/t/<tenant>/`
  addresses answer 404; they were never announced, so none is redirected. Every page is served
  `Cache-Control: no-store`. A self-hosted deployment's pages and addresses are unchanged.
- The hosted Worker answers on two custom domains and no `workers.dev` URL: readers sign in and
  read on the reader host, `app.readcyris.com`, and the operator's `/hosted/` routes are served on
  the operator host, `<operator host>`, alone, wholly behind Access. Each host answers any other
  path with 404, so the operator host never shows a sign-in page or sets a reader's cookie, and no
  path on the reader host reaches an operator route. `CYRIS_STORE_HOSTED_DOMAIN` is split into
  `CYRIS_STORE_HOSTED_READER_HOST` (the sign-in mail's and a run's links) and
  `CYRIS_STORE_HOSTED_OPERATOR_HOST` (`cyris --tenant` and `scripts/hosted.sh`), both set in
  `wrangler.hosted.toml`'s vars; `scripts/hosted.sh` no longer keeps a `HOSTED_URL`.
- On a hosted deployment, a reader's Settings link opens the same settings page every
  edition serves, at `/t/<tenant>/settings`; the smaller page the hosted Worker drew
  there, and its `/t/<tenant>/api/settings` and `/api/sources` routes, are gone, as is the
  trial path `/t/<tenant>/settings-next`. Its site bar links the archive and Settings, as
  the digest pages' does, and every hosted page's site bar now has Sign out, which only the
  old page had.
- `/settings` offers the digest hours as two lists of whole hours, where you typed a
  number before. A save the server refuses as coming from another page now says so,
  rather than saying Access is not set up.
- **The filter gives every article a topic.** An article joins a topic from the
  last `digest.topic_lifetime_days` or opens a new one for a genuinely new story,
  so a story keeps one topic, and your votes on it, from issue to issue. A topic
  of two or more `skim` articles in an issue is one block under Topics; one article
  is a row under Headlines. News clustering is gone, along with its summary across
  a cluster's articles: a block's line stays its first article's excerpt for now.
  Follow-ups on a story the filter keeps now stay, instead of being dropped for
  adding nothing new. To choose their topic, `read` and `follow` articles now go
  to the filter too, so a `follow` article reaches the model with **Summarize
  follow articles** off, and a window of only `follow` articles now costs a call. A
  topic's tags show on the page and never reach `/interest`.
- **An upvote keeps a topic open to new articles for longer.** A topic you voted
  up leaves the list of topics new articles can join more slowly, by less as your
  vote fades with **Vote half-life**, and never later than three times **Topic
  lifetime** after it last appeared. A topic with no vote, or only a downvote,
  leaves after **Topic lifetime** as before. When more than 300 topics qualify,
  the ones that stay longest are offered.
- The landing page is rebuilt in English and Traditional Chinese: an opening
  that brings a drift of fragments into focus around the logo, and one pinned
  drawing that follows the steps as you scroll, reversing when you scroll back.
  With reduced motion or no script it shows its finished state. The film and
  its poster and captions are gone from the site for now.
- **A push to `main` deploys production.** The release workflow now runs on
  every push to `main`. A release that passes its checks deploys the commit it
  released, as a separate job, so a failed build and a failed deploy still show
  apart. Only a commit that is still the head of its ref deploys; a re-run
  of an old release, or an older release finishing after a newer push, skips
  its deploy. A release started by hand deploys too, unless its
  `deploy` box is unticked. "Deploy the container Worker" can still be run by hand to pin an
  image by digest, until the next push deploys over it.
- **Every `read` article gets a summary.** An article scored under
  **Summary score** used to show the first 80 characters of its text, which for
  a newsletter was often its subscribe pitch; it is now summarized with the rest
  of its tag group, at no extra call. The score still orders the Stories.
- **A card explains its article instead of analysing it.** The text under each
  `read` article says what the article reports, announces or argues, in one or
  two sentences, so you can decide whether to open it; it no longer draws out
  core arguments, implications or advice. An article whose text was never
  fetched says so, rather than a summary made up from its title.
- **Your topic votes order the issue, not title similarity.** With **Order by
  your votes** on, an item's place follows its topic's votes, each counting half
  as much after **Vote half-life** days, plus what you voted on topics that share
  a named entity with it. Embeddings no longer take part, so the order works with
  vote similarity off. While a topic lasts one issue, a vote is recorded but moves
  no issue yet: it takes effect once topics last across issues. An issue Clef
  cannot fully score now falls back to this order.
- **A deployment with no source waits instead of failing.** An empty source list
  is how a deployment starts, before onboarding picks any feed, so `cyris run`
  now ends there having fetched nothing and called no model, saying it waits for
  onboarding; a scheduled run sends no "Digest run could not start" alert for it;
  `cyris doctor` reports the wait as a warning rather than a failed check; and
  `/settings` retires the last source like any other. A source that cannot be
  fetched at all — an RSS source with no feed URL, a newsletter with no sender
  match — still stops the run.
- An area cannot be named `Other`. The digest already closes with an `Other`
  section for entries no area claims, so `/settings` refuses that name on a
  rename, and an `Other` the model proposes is not kept as a proposal. An area
  already named `Other` keeps its name until you rename it in `/settings`, and
  a proposal by that name cannot be confirmed before it is renamed.

### Changed

- A source's tier is now its lane. `tier:` in `sources.yaml`, `tier` on `/settings`
  and in the triage API is `lane:`, and the values are renamed: `filter` is
  `skim`, `summarize` is `read` and `fan` is `follow`. An existing database moves to
  the new names when it next starts. A config or request that still says `tier` is
  refused, and the error names the lane to write instead.
- **The digest page is three layers.** After Tracking, which now lists its hits as
  links only, come Stories, one card per `read` or `follow` article with its
  source name, and a `read` article's tags from this run; Topics, one block per
  news topic of two or more articles, whose articles and their sources stay
  folded; and Headlines, one row per
  single-article topic or kept headline. The page shows no score and no Top story,
  each item has one vote group, and a bar along the site bar shows how far you
  have read. Areas no longer divide the page.
- **Nothing the run kept is cut from an issue.** The issue's article limit, the
  Features cap and the per-area quotas are gone; only the per-run intake limit,
  `digest.max_articles_per_digest`, bounds an issue. An article the old caps left
  pending for a later issue now appears in this one.
- **An issue's article count counts articles.** `Included` on the page, the
  archive, the mail, Discord's Kept line and `usage_log` count every article URL
  the page shows, so a topic of three reports is three, not one. Issues stored
  before keep the count they were saved with.
- **The mail and Discord are the same three layers.** Both now follow the page:
  Tracking, then Stories, Topics and Headlines, in that order. A story names its
  source; a topic lists its articles, each with its source, open rather than
  folded; a headline names none. Tracking reaches the mail for the first time,
  and neither the mail nor Discord has a Top story or area sections any more. When
  a Discord message runs out of room, Headlines are cut first and Stories last.
- The mail no longer shows a score on a story, as the page does not.

### Removed

- The release workflow's `publish` choice no longer builds or pushes `ghcr.io/<repository>` images; it
  tags the version in `pyproject.toml` and creates its GitHub Release (ADR-0120). No install pulled the
  image: local installs and the Cloudflare edition build their own.
- The Interest map is off on every edition until it is finished: `/interest` and a hosted
  tenant's `/t/<tenant>/interest` answer 404, and no archive links it. A hosted tenant's next run
  deletes the map an earlier run stored. An archive already published keeps its Interest link
  until the next issue is published. Turning it back on is `INTEREST_MAP_ENABLED` in
  `src/cyris/adapters/output/html_digest.py` and in `workers/app/src/hosted_pages.js`, together.
- Areas are gone: the Areas tab of `/settings`, the Area field and Suggest in the source
  editor, the model's area proposals and the birth threshold. No page, mail or Discord message
  drew areas any more, so they look the same; scoring no longer offers your area names to the model. The next boot of any store, a SQLite file, D1 or a hosted
  tenant's, drops the `areas` and `area_birth_threshold` tables and removes each source's
  `area_id`, for good: the area names, their order, the proposals and the source assignments
  cannot be brought back. An issue stored from 2026-10-27 to 10-29 keeps its news only as
  paragraphs, which nothing reads now, so regenerating it draws none of that news; its published
  page is unaffected.
- The `json` store, and `cyris store migrate` and `cyris store diff` with it. `[store] backend`
  is `sqlite` or `d1`, and a config or environment that still says `json` stops every command
  with one line saying what to delete. A json install's way across is to run
  `cyris store migrate --to sqlite` from commit `7b2300e1` first. Its files in `agent-vault/`
  are ignored and left where they are.
- Runtime settings and `[[tracked_topics]]` in `cyris.toml` no longer reach a run, on any
  install: they come from the store alone. `cyris settings push` still reads its settings file.
- `docker compose` no longer mounts `./sources.yaml`, so a local install does not need the file.
- The `CYRIS_UI_TOKEN` sign-in is gone: no token secret, no login form and no
  `cyris_session` cookie. Cloudflare Access is the only sign-in, and the Worker
  checks each Access JWT and answers `403` to a protected request without a valid
  one. Scripts sign in with an Access service token, `CYRIS_ACCESS_CLIENT_ID` and
  `CYRIS_ACCESS_CLIENT_SECRET`, in place of the token.
- The settings `digest.max_featured`, `digest.max_articles_per_digest_output` and
  `digest.units_per_paragraph` are gone, with their `/settings` fields, as are
  the news paragraph step and the per-area quotas. A stored D1 row of one of
  them is ignored.
- The setting `routing.summarize_score_threshold` (**Summary score** in
  `/settings`, Pipeline) is gone, now that every `read` article is summarized. A
  stored D1 row of it, or the key left in a `cyris.toml`, is ignored.

### Fixed

- A run cut after it saved its issue, by a deploy's SIGTERM or a dead container, no longer loses
  that issue's articles. The Worker's catch-up ran the same issue again over only what arrived
  later, and replaced the saved issue and its page. The catch-up now finishes the saved issue
  instead: it marks the listed articles accepted, publishes, notifies and records the run, with no
  LLM call. A reader the cut run had already notified is notified twice. On hosted, a run the
  queue starts again after its container died with no stop report does the same. A manual
  `cyris run` and `POST /run` still make the issue again (ADR-0089).
- The promote Worker refuses a vote whose `url` is not a string that parses as an http, https or
  `newsletter:` URL, or whose `digest_date` is not a string, with `400 bad url` or `400 bad
  digest_date`, and queues nothing; a string with an unpaired surrogate is refused too. One such
  entry in the queue failed every later `promote-sync`. `cyris triage-ui` refuses the same bodies
  with the same words.
- `cyris promote-sync` and the run's vote sync no longer fail on one malformed entry in the promote
  Worker's queue. They apply every valid vote, log a warning that says how many entries were skipped
  and why (never the entry), and acknowledge a skipped entry by its stored `url` so it does not come
  back; one with no usable `url` is skipped and stays queued. A network or non-2xx failure still
  raises, and nothing is acknowledged before the valid votes are applied.
- An RSS article whose link carries a `#fragment` is no longer sent for its page: the link points
  into a page of many items, and the text taken from it was another item's. Its summary now reads
  the feed's own text. A link ending in a bare `#` is read as before.
- On a hosted deployment's Inbox, a long unbreakable URL in a mail no longer stretches the mail's
  panel past its column, and a link written in a mail's text ends at a Chinese or Japanese
  sentence's full stop, comma or closing bracket instead of taking it into the link.
- Scoring no longer drops articles whose feed id is long. The prompt now names
  each article by its position in the batch, as filtering already did, and the
  reply is matched back by position. Before, Claude Haiku shortened Daring
  Fireball's `tag:` ids when echoing them, so 10 of 14 articles in one run got
  no score.
- A scoring batch that scores only some of its articles now logs a warning,
  where before only a batch that scored none did. The warning names the articles
  sent, the entries the reply held, how many matched a sent id, and the first few
  ids on each side that did not match, so a short reply reads apart from one whose
  ids miss. Which articles get a score is unchanged.
- A feed title written inside CDATA, such as `Highly &amp; Readwise`, no longer
  shows `&amp;` or `&#8217;` on the page. Its entities are decoded when the
  article is fetched, on both the RSS Worker path and direct polling.
  An article already stored keeps the title it was stored with.
- An entry a feed lists late now reaches the next digest. The RSS Worker selected
  and pruned its buffer by the date the feed gave an entry; it now uses the time
  the entry entered the buffer, and a read that hits the row ceiling keeps the
  newest-buffered rows.
- The Top story lists every article its summary covers. A grouped Top story kept
  only the articles that reached `routing.score_threshold` while printing the
  summary the model wrote for the whole group, so the summary could describe
  articles shown elsewhere in the issue or left out of it. The rest of the group
  now stays with it instead of becoming Features cards.
- A long issue now reaches Discord. Discord refuses a whole message whose embeds
  hold more than 6000 characters, so a full issue's notification was lost while
  the run still reported ok. The message now keeps its stats and the Read online
  link whole and cuts the last sections at a line break, each cut section ending
  with a note that the rest is in the online edition.
- A long issue written mostly in Chinese now reaches Discord too. The message was
  held to Discord's limits in characters, but Discord measured the 2026-10-30
  evening message at 10833 against its 6000 and refused it, because a Chinese
  character takes three bytes. The limits are now counted in UTF-8 bytes, so such
  an issue keeps its Stories and loses Headlines first, as an English one does.
- A notification that does not arrive is now in the run's record. The run
  summary names what became of each channel, `discord_notification` and
  `mail_notification`: sent (or, for mail, delivered or queued), skipped when no
  webhook or recipient is set, or failed with the reason, such as Discord's HTTP
  status and message. The run still counts as `ok`, as before; until now the
  failure was only in the log.

### Upgrading

- A hosted trial: have the `readcyris.com` zone on the trial account before the next
  `scripts/hosted.sh deploy`, which attaches both hosts and turns the `workers.dev` URL off;
  point the Access application at the operator host whole; delete the Worker's
  `CYRIS_STORE_HOSTED_DOMAIN` secret and `.env.hosted`'s `HOSTED_URL` line; and export
  `CYRIS_STORE_HOSTED_OPERATOR_HOST` instead of `CYRIS_STORE_HOSTED_DOMAIN` for
  `cyris --tenant` (`docs/hosted-tenants.md`, steps 1 and 2).
- `digest.summarize_follow` is a new required setting: a run stops naming it
  until it is stored. Store `false`, which keeps today's issues, before the next
  digest hour: on `/settings` (Digest) once the new version is up, or with
  `cyris settings push` from a `cyris.toml` whose `[digest]` sets
  `summarize_follow = false`, which adds only the keys D1 lacks. A `json`
  deployment adds that line to its `cyris.toml`.
- Set `digest.vote_half_life_days` and `digest.topic_lifetime_days` (7 and 7 to
  start) on `/settings` (Digest), or in `[digest]` of `cyris.toml`, before the
  next run: both are required, and a run with either missing stops.
- Redeploy `workers/rss`. cyris works with either Worker version.
- Delete `max_featured`, `max_articles_per_digest_output` and
  `units_per_paragraph` from `[digest]` in `cyris.toml`. A key left there, and a
  D1 row of one, is ignored, so nothing breaks before you do.
- Call `GET /stats` once after deploying, so the new `fetched_at` index builds
  before the next hourly read.
- A source added after the deploy backfills its feed's recent history into the
  next window, and entries buffered before the deploy are read by their entry
  time, so the first digest after it may list a few extra articles.
- Entries that entered the buffer more than a day before the deploy and that no
  run has read stay unread; they age out within 8 days.
- Before deploying, store the new runtime setting `digest.rank_by_preference`
  (`true` turns the vote order on, `false` keeps the model's order). Every
  runtime setting is required, so a run without it stops, and the old image's
  `/settings` cannot write it. A `json` deployment adds `rank_by_preference`
  under `[digest]` in `cyris.toml`. No table or secret changed.
- Before deploying, store the new runtime setting `digest.preference_source`
  (`"cosine"` keeps today's order, `"clef"` turns the Clef order on). Every
  runtime setting is required, so a run without it stops, and the old image's
  `/settings` cannot write it. A `json` deployment adds `preference_source`
  under `[digest]` in `cyris.toml`. Set `CLOUDFLARE_AI_TOKEN` or
  `CLOUDFLARE_EMBEDDING_API_TOKEN` before choosing `clef`; without one the run
  keeps the cosine order and says so.
- `llm_provider.reasoning_effort` needs nothing before deploying. It is the one
  optional runtime setting (ADR-0018): a deployment that never stores it runs at
  Default, which sends what it sent before.
- Before deploying, create the Cloudflare Access application over the Worker's protected paths,
  set a Service Auth token, and set the Worker settings `CYRIS_ACCESS_TEAM_DOMAIN` and
  `CYRIS_ACCESS_AUD`. Until both are set, every protected path answers `403`. Put the
  token in `CYRIS_ACCESS_CLIENT_ID` and `CYRIS_ACCESS_CLIENT_SECRET` (`.env` and the GitHub
  Actions secrets) and drop `CYRIS_UI_TOKEN`.
  A Preview such as `staging` sets the same two Worker settings as its own Preview
  secrets, and the application names `*.<host>`, the Preview-only domain, as a destination.

## [0.5.0] — 2026-10-02

The digest is laid out again: only the Top story groups articles, every Features
card is one article with its own summary, and each Wire row shows its one-sentence
summary. A capped run now digests the window's newest articles and leaves the ones
it cuts pending, and news clusters no longer vanish when a model rewrites an
article id. An empty or degraded issue says so on the page and in the mail, and
`/settings` and the vote buttons explain what they are doing. No setting, table,
secret or Worker changes, but two settings now decide different things and each
issue spends more output tokens, so read *Upgrading from 0.4.0* first.

### Upgrading from 0.4.0

- **`routing.score_threshold` and `digest.max_featured` keep their keys but
  decide different things.** `routing.score_threshold` is now the score two or
  more articles on one topic need to share the Top story, and
  `digest.max_featured` caps the Features cards, one article each. `/settings`
  labels them Top story score and Features cards. Check the values you tuned
  for the old meaning.
- **Each issue spends more output tokens.** The summarize call asks for a 2-3
  sentence summary of every article beside its group's summary; an article the
  model leaves without one shows its excerpt, and the run is marked degraded.
- **A run reads up to 2000 rows from the RSS Worker.** It used to ask for
  `digest.max_articles_per_digest` rows; now every valid, URL-unique row in the
  window up to the Worker's own 2000-row ceiling is stored and listed on the raw
  page, and the run cap applies after the store. The deployed Worker already
  accepts 2000, so it needs no redeploy.

No runtime setting, D1 table, secret, variable or `wrangler.toml` entry was added
or renamed.

### Added

- **Each Wire row shows its one-sentence summary**, on the page and in the mail.
- **An empty issue explains itself** and links All articles, and **a degraded
  issue carries a warning** on the page and in the mail as well as on Discord.
- **Vote feedback.** A vote that fails says why, a vote with no answer times out,
  and focus stays on the button. Once the triage deck's last card is voted, focus
  moves to the Triage switch.
- **`/settings` shows its state.** Each category says it is loading until its
  settings arrive, a refused value is marked on its own field by its label and
  announced to screen readers, every save says it is in progress, and a
  deployment with no source gets the warn dot on Sources.
- **Keyboard flows.** The triage card opens its article with Enter, source rows
  open with Enter or Space, and focus returns to the row, its button or Add
  source after a save, a retire or a cancel.
- **A warning when the RSS Worker read fills its 2000-row ceiling**, since the
  window's older rows then stay in the buffer.
- **`cyris doctor`'s LLM probe gives up after 30 seconds**, so Save on
  `/settings` no longer waits minutes on a slow provider, and every LLM and
  embedder probe failure names its next step.

### Changed

- **Only the Top story groups articles.** It is one card under a group summary
  when two or more articles on one topic reach `routing.score_threshold`;
  otherwise it is the highest-scoring article. Every Features card is one article
  under its own summary, and `digest.max_featured` caps how many there are. The
  page, the mail and Discord show the same layout. The issue's cap now takes
  articles by score after this layout and keeps a grouped Top story whole.
- **`digest.max_articles_per_digest` keeps the window's newest articles** by
  publish time, across all sources, instead of the oldest. The fetchers no longer
  cut at it, so every fetched article is stored before the cap applies.
- **A run is degraded only when plain excerpts or unscored articles stood in for
  the LLM.** A healthy LLM with nothing to do is no longer flagged, a missing key
  is, and the page, the mail, Discord and `digest_runs` share one verdict.
- **News clustering reads `digest.filter_snippet_length`** characters of each
  article, as the filter step does, instead of a fixed 500.
- **An article's own title and an excerpt fallback carry `lang=""`**, on the
  page, in the mail and in the mail's preheader, since they are the source's text
  rather than the output language.
- **The UI follows the spec more closely.** The digest's page glow and masthead
  accent line are gone, the mail and the landing page share one light palette, a
  pressed button drops to .7 opacity and a disabled one ignores hover, small
  targets have 44 by 44 tap areas, every app page asks for dark native controls,
  digest prose stops at the measure width, and every footer has the same spacing.
- **Every source tier shows as a plain pill** on `/settings`, and an empty
  archive is one small sentence.

### Fixed

- News clusters are matched by position, so a model that rewrites an article id
  no longer drops every cluster without a warning. On 2026-09-17 this left an
  issue with no news. The filter step matches by position too, warns when the
  model names an article the prompt did not list, and a malformed id can no
  longer stop the digest.
- An article the per-issue cap cut, or one the summarizer named in no section,
  stays pending instead of being marked accepted and never seen again.
- An article two sections name is drawn as one card.
- Discord posts the Top story and Features the page draws.
- A failed scoring step marks the run as fallen back, so a run whose scoring was
  its only LLM step no longer goes out with no warning.
- Discord names the failed model again, and the mail's plain-text part carries
  the degraded line and the empty-issue sentence.
- A 503 passed through from the promote Worker shows its HTTP code instead of
  naming a promote Worker URL that is already set.
- A remembered vote no longer overrides a verdict the raw page was rendered with.
- On a phone, a choice's long state wraps instead of being cut off, an open
  source editor stays inside the visible table, and the settings tab bar shows
  that more tabs lie past its edge.
- The landing page: the light primary button stays readable on hover, the
  screenshot's alt text is translated, the hero title sits above the section
  headings, and the copy matches the screenshot and the install guide.

## [0.4.0] — 2026-10-02

The digest now reaches readers by email as well as Discord, and a run that fails
says so on both channels. Publishing to Pages and stopping a run were reworked
after a digest that was published but reported as failed, and a stopped run now
keeps its record. `/settings` can be completed on a first boot, and every page
says what it is and which language it is in. Two new runtime settings are
required, so read *Upgrading from 0.3.0* first.

### Upgrading from 0.3.0

- **Two new runtime settings, `notify.email_to` and `notify.email_from`.** Like
  every runtime setting they are required, and a run without them stops and
  names them. On a `json` install, add `email_to = ""` and `email_from = ""` to
  `[notify]` in `cyris.toml`; an empty `email_to` turns mail off. On a `d1`
  deployment, save the Notifications category on `/settings` (an empty recipient
  stores both), or run `cyris settings push`.
- **`CLOUDFLARE_API_TOKEN` needs Workers Scripts: Read** so a run can find the
  app Worker's custom domain for the digest link. Without it the link falls back
  to pages.dev and the run logs why. Add Email Sending: Edit if you set an email
  recipient.
- **`wrangler.toml` has a `[vars] CYRIS_APP_WORKER_NAME`** that must equal the
  Worker's `name`. A fork that renamed its Worker changes both.
- **The deploy workflow verifies what it deployed.** It needs a `CYRIS_UI_TOKEN`
  repository secret and a `CYRIS_DEPLOYMENT_URL` repository variable.
- **A source list with nothing to fetch stops the run.** An RSS source needs a
  feed URL and a newsletter needs a sender match; a deployment holding only
  sources without them used to run and fetch nothing.

The new D1 `digests` table is created on the first boot, like every other table.

### Added

- **The digest by email**, through Cloudflare Email Service. The mail carries the
  whole issue in a template made for mail clients, with a plain-text part. The
  recipient is a verified Email Routing destination address, and `/settings`
  stores the pair only after a test message is delivered or queued.
- **Failure alerts.** A run that raises, or fetches nothing because a source
  failed, sends a plain alert to Discord and to email, with the error or the
  failed sources and the time the run started. A dry run, a run stopped by
  SIGTERM and a run that fails before it starts send none.
- **Each issue's digest is stored in D1**, in a `digests` table: the final
  content of the issue's last run, which a preview never overwrites. A failed
  write is named in the run summary and never costs the run its result.
- **Sign in from any page.** A signed-out reader on the app Worker sees Sign in
  on the site bar, and `/login` returns to the page that asked.
- **`cyris doctor` checks mail and the digest link**: whether mail is on, and
  which host the digest link names, looked up the way a run looks it up.
- **A favicon and a meta description** on every page, and a project credit in
  every footer, the mail's included. The archive says in one sentence what Cyris is, and the credit links
  the word Cyris to the project's site.
- **Release and deploy checks.** The release workflow imports every `cyris`
  module inside the built image before pushing it, and the deploy workflow fails
  unless production's `/api/build` names the deployed commit.

### Changed

- **The digest link goes to the app Worker's custom domain on its own**, found
  through the Workers domains API, so Discord readers get vote buttons.
  `CYRIS_PROMOTE_CUSTOM_DOMAIN` is now an override.
- **Publishing follows Cloudflare's verdict.** The site's file list records a
  deployment once Cloudflare reports it landed, only a refused or failed
  deployment is redeployed, and one that never lands is named in the error.
  Publishing has a 180-second deadline and Pages requests time out at 20 seconds.
- **The run instance sleeps after 15 minutes**, not 5, so a slow run is no longer
  cut short; the `/settings` instance keeps 5.
- **A multi-article summarize group renders as one card**, on the page and in the
  mail: the group heading, the summary once, then each article with its own link,
  score and vote.
- **Page language.** Each page's `lang` is `en`, the digest content carries
  `[digest] output_language`, and text the model did not write is marked as an
  unknown language.
- **Secondary text uses `--text-dim`** and reaches 4.5:1 contrast on every
  background; `--text-faint` is kept for non-text marks.
- **Newsletter links.** One email is one article: links in the body no longer
  reach `ref_urls`, and Top story and Feature rows no longer list them as
  sources. The canonical link is a page on the sender's own host, accepted only
  when exactly one remains.
- **The README is the pitch**; source tiers and the article lifecycle moved to
  `docs/sources.md`, and the CLI list to the Cloudflare guide. The landing page
  shows a real digest and the delivery channels.
- **For contributors:** every test file carries one level (`unit`,
  `integration`, `e2e`) plus tags, defined in `CLAUDE.md` and enforced by a test.
  `scripts/check.sh` is the local and release gate, and many tests that only
  repeated documentation wording are gone.

### Fixed

- A digest that Cloudflare had published is no longer reported as failed and
  redeployed, and a landed deployment is recorded before its page is live, so
  the next deploy no longer drops it.
- A SIGTERM stops `cyris run` and the container's run pass with exit 143, after
  the running step has shut down and the run's `digest_runs` row is written. A
  failed run keeps its status when the stop lands during `promote-sync`.
- A failed read from the RSS or newsletter Worker now counts as a failed source,
  so the run lists it and the failure alert can fire.
- `/settings` on a first boot can save every category, including Discord turned
  off and an empty style or email recipient.
- `/settings` refuses an empty publish hour beside its field, instead of storing
  `00`, and refuses a source no fetcher reads.
- An expired session on `/settings` says to sign in again instead of failing
  with a script error.
- A local `cyris triage-ui` no longer links to an archive it does not serve, and
  serves its own favicon.
- A focused field marked missing shows its focus ring, and an unavailable
  provider's reason is no longer dimmed.
- `/settings` copy no longer names one deployment's date and domains.
- `bun run deploy` ignores a local `.env`, which would replace the
  `wrangler login` session with a stale token.
- A deploy of a moved `:release` tag now rolls out: the deploy workflow names the
  resolved image digest.

## [0.3.0] — 2026-09-22

cyris now runs end to end on Cloudflare: a Container behind a Worker runs the
pipeline on an hourly Cron Trigger, keeps its state in D1 and publishes to Pages,
and `/settings` edits every runtime setting and source. A local install with the
`json` store still works and is the other supported path. This release removes
several 0.2.0 features and makes every runtime setting required, so read
*Upgrading from 0.2.0* first.

### Upgrading from 0.2.0

For a local (`json`) install:

- **Every runtime setting is required now.** There are no defaults in code: a
  missing key stops `cyris run` and names itself. Compare your `cyris.toml` with
  `cyris.toml.example` and add what is missing (new since 0.2.0: `[store]`,
  `[notify] discord_webhook_url`, in `[digest]` the three snippet lengths,
  `max_featured` and `type_scale`, and in `[vote_similarity]` `provider`,
  `model` and `max_seeds`), then run `cyris doctor`, which
  lists every missing key and fails on any table this build no longer reads.
- **Turn on `[html_output] enabled = true`.** It was off in the 0.2.0 example,
  and with the Obsidian writer gone it is a local install's only output.
- **Delete the tables that are gone:** `[miniflux]`, `[obsidian]` and `[email]`.
  The Discord webhook moved from `[general.notify]` to `[notify]
  discord_webhook_url`, and `CYRIS_DISCORD_WEBHOOK_URL` is no longer read.
- **Vote similarity names its embedding provider.** 0.2.0 embedded with Gemini
  at `threshold = 0.68`. Keep `provider = "gemini"`, or switch to
  `"workers_ai"` and delete `threshold`: each provider has its own calibrated
  cutoff, and 0.68 on `workers_ai` would stop it suppressing anything.
- **Choose the LLM provider explicitly.** `[llm_provider] provider` is
  `anthropic`, `gemini`, `openai`, `workers_ai`, or `none` for plain excerpts
  with no key. A real provider whose key is missing stops the run.
- **`output_language` is a BCP 47 tag** (`zh-Hant`, `en`, `ja`). A plain
  language name, as 0.2.0 used, still works unchanged.
- **Scheduling:** `cyris schedule` and launchd are gone. Either run
  `docker compose up -d`, which now keeps `./agent-vault` on the host, or add one
  hourly cron line, `cd <repo> && uv run cyris run --if-due`, which picks the
  period from `[general] digest_schedule`.
- **Miniflux is gone:** feeds are polled directly at digest time, or buffered by
  `workers/rss/` if you deploy it. `aliases:` in `sources.yaml` is no longer
  read. Email-only newsletters need `workers/newsletter/`, because the local
  email server is gone.

To move to Cloudflare, follow `docs/install-cloudflare.md`. `cyris store
migrate` copies the local store into D1, and `cyris settings push` and
`cyris sources push` fill D1 from your `cyris.toml` and `sources.yaml`.

### Added

- **The Cloudflare deployment** (`workers/app/`). One image runs in three roles:
  `run` does one pipeline pass per hourly Cron Trigger and exits, `ui` serves
  `/settings` and stops after five idle minutes, and `cron` is the supercronic
  loop a local `docker compose` install uses. The first boot creates the D1
  tables and the first publish creates the Pages project. An authenticated
  `POST /run` starts a pass by hand. A Deploy to Cloudflare button exists for
  each of the four Workers, and `.env.example` lists what the app's deploy form
  asks for.
- **Auth on `/settings` and the vote API.** `/login` takes `CYRIS_UI_TOKEN` and
  sets an HttpOnly cookie, and the Worker answers anything without it before the
  container wakes. Cloudflare Access is an optional second layer on a custom
  hostname (`CYRIS_UI_ACCESS_HOST`).
- **Article store on D1** (`[store] backend = "d1"`). The LLM usage log, tags,
  stories and story membership live in the same database. `cyris store migrate`
  copies the JSON store in without overwriting a decision already made there,
  and `cyris store diff` compares the two.
- **Every runtime setting on `/settings`**: twenty-one keys in the Model, Digest,
  Pipeline and Notifications categories, plus a Sources category that adds,
  edits and retires feeds. Missing settings are marked. An LLM or embedder is
  checked with one real call, and a Discord webhook with Discord itself, before
  it is saved.
- **`cyris settings push` and `cyris sources push|list`.** They fill D1 from
  `cyris.toml` and `sources.yaml`. `settings push` never overwrites a row and
  prints the database id first.
- **`cyris doctor`.** It checks sources, the LLM provider, the store, every
  Worker and whether the digest can be published, prints a fix line per problem
  and exits non-zero when a run would break. `--deployment <url>` adds which
  image production runs, how far this checkout is ahead of it, and the last
  run's commit and status.
- **Two more LLM providers**: OpenAI and Cloudflare Workers AI (`workers_ai`,
  with `CLOUDFLARE_AI_TOKEN`), plus `provider = "none"` for excerpt-only digests
  by choice. `cyris llm-compare` digests one window with several providers side
  by side.
- **Workers AI embeddings** (`@cf/baai/bge-m3`) are the default for vote
  similarity, with no local cache. Each embedding provider keeps its own
  calibrated threshold in `src/cyris/provider_defaults.json`.
- **Pages publishing over REST.** Publishing uses the Pages direct-upload API
  instead of shelling out to `wrangler`. With D1 the site's file list lives in
  the `pages_manifest` table, and a deploy is refused when it would drop more
  than one live digest page.
- **A record of every run.** Each run logs one `run_summary` JSON line and, with
  D1, writes one `digest_runs` row, on every path including a crash. A run whose
  configured LLM did no work is flagged as degraded in its Discord message.
- **A redesigned reader UI.** One design language (`docs/design/ui-language.md`)
  now covers the archive, digest, raw and settings pages. The archive leads with
  a headline card and groups issues by month, and every page has a site bar. A
  signed-in reader gets a triage view on the raw page. A site-wide type size is
  set on `/settings`.
- **Two rejection reasons**, `not_interested` and `already_known`. A down vote
  records `not_interested`, and `cyris articles reject --reason` takes either.
- **`[digest] max_featured`** sets how many sections lead the digest.
- **A CI release workflow and a deploy workflow**, both dispatch-only GitHub
  Actions. The first builds and publishes the container image by commit; the
  second deploys a published image by tag or digest. Container placement is limited to North America,
  because Gemini and OpenAI refuse some egress locations.

### Changed

- **One home for runtime settings and sources per deployment** (breaking). A
  `d1` deployment reads them from D1 alone and a `json` one from `cyris.toml` and
  `sources.yaml` alone. A missing setting or an empty source list stops the run,
  and `cyris doctor` fails on either. On `json`, `/settings` is read-only.
- **The RSS Worker reads the D1 `sources` table.** An empty table polls nothing
  and logs how to fill it; an unreadable one fails the poll.
- **Worker tokens.** `rss` and `newsletter` share `CYRIS_WORKER_TOKEN`. The vote
  Worker keeps its own `CYRIS_PROMOTE_TOKEN`, and it is no longer rendered into
  published pages: readers vote through the app Worker's `POST /api/vote`, which
  adds the token server-side. `CYRIS_D1_API_TOKEN` is gone; `CLOUDFLARE_API_TOKEN`
  covers D1 and Pages.
- **The raw page** lists every article this run judged plus what is still
  pending, grouped by source, and is written as HTML only.
- `--dry-run` renders the HTML digest.
- `ArticleRepository` declares every method its callers use, and a test checks
  each implementation against it.

### Fixed

- A malformed LLM batch no longer costs the scoring pass its other batches'
  scores and tags, and a malformed filter entry is skipped with a warning.
- News clustering no longer drops articles the model left out of its answer.
- A failed usage-log write no longer costs the period its digest.
- Newsletter issues that share a link are kept as separate articles.
- Discord webhook tokens and API keys no longer appear in the run log.
- `POST /run?period=morning|evening` runs that digest outside the scheduled
  hours; before, a manual run outside them did nothing.
- The app Worker forwards `CLOUDFLARE_AI_TOKEN` to the container, so the
  `workers_ai` provider gets its own token on Cloudflare.
- `cyris doctor` names `provider = "none"` as the alternative to a missing LLM
  key.
- `docker compose` bind-mounts `./agent-vault`, so a `json` install's store and
  HTML survive `--force-recreate`.

### Removed

All of these are breaking.

- **Miniflux**: `MinifluxSource`, the Postgres dependency, `[miniflux]`,
  `CYRIS_MINIFLUX_API_KEY` and the `miniflux` and `db` compose services. Source
  `aliases:` went with it.
- **The Obsidian digest writer**: `[obsidian]`, `CYRIS_VAULT_PATH`,
  `cyris articles export` and the `-raw.md` companion. The digest's output is
  the HTML page.
- **Preference learning**: `cyris learn` and `cyris run --disable-learning`.
  Vote similarity is the personalization.
- **The local email path**: `cyris email-server`, `[email]` and
  `CYRIS_EMAIL_WEBHOOK_SECRET`. The newsletter Worker is the only email path.
- **`cyris schedule`** and the launchd plists.
- **Tracked topics** and the event store behind them.
- **The swipe deck** and its container routes. The raw page's triage view
  replaced it; pending articles outside an issue are reached through
  `cyris articles list|accept|reject`.
- **Every fallback behind a runtime setting or a source**: the code defaults,
  the `cyris.toml` and `sources.yaml` fallbacks under D1, and the RSS Worker's
  bundled feed list.
- **`CYRIS_DISCORD_WEBHOOK_URL`.** The webhook is a runtime setting.

## [0.2.0] — 2026-08-24

### Added

- **Cloudflare RSS Worker** (`workers/rss/`): an hourly cron polls every feed in
  `sources.yaml` into D1, so the 24h digest window sees articles a digest-time
  poll would have missed. Measured against Miniflux over the same window, polling
  once at digest time missed 141 of 317 articles; the buffer misses none.
- **Cloudflare newsletter Worker** (`workers/newsletter/`): Email Routing parses
  forwarded mail into KV for `cyris run` to pull, replacing the local maildir path.
- **Digest votes.** 👍/👎 on any digest item post to the promote Worker;
  `cyris promote-sync` applies them to the store — down rejects, up accepts — and
  stamps `triaged_at`, so only real human decisions feed `cyris learn`.
- **Raw companion page.** Every run also writes `{date}-{period}-raw.md` and
  `-raw.html` listing every article the window collected, uncapped and unfiltered,
  so what the digest dropped stays visible. Its rows carry votes too, which is how
  a rejected article gets pulled back.
- **Vote-similarity filtering** (`[vote_similarity]`, off by default): suppresses
  candidates that sit close to what you downvoted, using embeddings of titles.
  Preview with `cyris vote-sim`; compare providers with `cyris embed-compare`.
- **Newsletter canonical links.** An issue's 原文 link is now chosen structurally
  from the sender's own domain rather than a hostname allowlist, with recipient
  tokens hard-blocked from ever becoming a stored URL. Runs report how many issues
  fell back to a synthetic URL and how many digest items ended up with no link.
- **`[digest] output_language` and `style_prompt`** — digest language and tone are
  configurable rather than hardcoded.
- `CYRIS_DISCORD_WEBHOOK_URL` — the webhook no longer has to live in `cyris.toml`.
- `.github/ISSUE_TEMPLATE/bug_report.md`.

### Changed

- `max_articles_per_digest` raised 200 → 400. At 200 every run truncated, which
  threw away the buffer's whole benefit. Measured cost went *down*, because the
  cap had been leaving a backlog for the next run to pay for.
- The digest reads as five numbered layers addressed to the reader, instead of
  sections named after pipeline stages.
- Publishing to Pages verifies the page is live before reporting success — an
  exit code missed a truncated upload that wrangler swallowed as success.

### Removed

- **Paywall support** (breaking). The `[paywall]` config section,
  `SourceConfig.paywall`, `adapters/cookies.py`, `extractor.py`, and the
  `trafilatura` / `browser-cookie3` dependencies are gone. Measured over August it
  captured zero paid articles, and it reached a browser detail into `ports.py`.
  See *Paywalled sources* in `docs/sources.md` for what to do instead.
- The TMTB source, whose feed had served one item dated 2023.

### Fixed

- Newsletter items no longer reach the digest, or Discord, as dead
  `newsletter:<hash>` links: `DigestItem.link` falls through to `ref_urls`, and a
  source's `homepage` backs it up.
- News clusters keep every member's original link instead of collapsing to one.
- A `&section=` in a link's query string is no longer mangled into an HTML entity.

## [0.1.0] — 2026-07-14

Initial public release.

- Fetch from Miniflux RSS + newsletters, tier-based LLM filtering/summarization,
  Obsidian markdown digest output.
- LLM providers: Anthropic Claude (default) and Google Gemini, with graceful
  degradation on LLM failure.
- Swipe-based triage web UI; preference learning from digest feedback.
- Docker Compose stack (Miniflux + Postgres + cyris) and macOS launchd scheduling.
- Optional Cloudflare Workers for email-newsletter ingestion and promote/HTML publish.

[Unreleased]: https://github.com/musingfox/cyris/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/musingfox/cyris/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/musingfox/cyris/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/musingfox/cyris/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/musingfox/cyris/releases/tag/v0.2.0
[0.1.0]: https://github.com/musingfox/cyris/releases/tag/v0.1.0
