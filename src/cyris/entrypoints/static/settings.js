import { t } from "./i18n.js";
import { mailCard } from "./inbox.js";
import { TOOLS, refusedOutright, toolButtons, toolWay } from "./agent_tools.js";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[<>&"]/g, (c) => `&#${c.charCodeAt(0)};`);
// A list of names in the page's language: "A, B" and "A, B and C".
const list = (items) => items.reduce((head, item) => t("settings.list_more", {head, item}));
const listJoin = (items) => items.length < 2 ? items.join("")
  : t("settings.list_last", {head: list(items.slice(0, -1)), last: items.at(-1)});
let state = null;

// Inbox, AI tools and Account are the hosted edition's alone (ADR-0062, ADR-0067, ADR-0061): a page
// without them has no such category.
const TABS = ["model", "digest", "interface", "pipeline", "notifications", "sources", "inbox", "tracking", "ai-tools", "account"]
  .filter((tab) => document.querySelector(`.settings-nav a[data-tab="${tab}"]`));
const SETTINGS_NOTICES = ["model-result", "digest-result", "interface-result", "pipeline-result", "notify-result"];

// A mailed account link, `#<purpose>.<token>`, which the hosted Worker hands this page when the
// browser holds a session, `#cancelled`, where a cancelled deletion lands, and the three a Google
// link from this page comes back to, and the four a Claude link does (hosted_login.js
// `settingsLink`), each with its notice: each opens Account, and leaves the address bar and the history at `#account`, so no token stays there.
const ACCOUNT_LINK = /^(delete|export)\.([A-Za-z0-9_-]{43})$/;
const ARRIVALS = {
  cancelled: () => ["ok", t("account.cancelled")],
  "google-linked": () => ["ok", t("account.google_linked_now")],
  "google-elsewhere": () => ["err", t("account.google_bound_elsewhere")],
  "google-failed": () => ["err", t("account.google_link_failed")],
  "claude-linked": () => ["ok", t("account.claude_linked_now")],
  "claude-elsewhere": () => ["err", t("account.claude_bound_elsewhere")],
  "claude-failed": () => ["err", t("account.claude_link_failed")],
  "claude-pending": () => ["err", t("account.claude_deletion_pending")],
};
let arrived = null;

// The category lives in the hash, not the path: the Worker guards /settings by
// exact match, and a hash never leaves the browser.
function route() {
  let hash = location.hash.slice(1);
  if (TABS.includes("account") && (ACCOUNT_LINK.test(hash) || Object.hasOwn(ARRIVALS, hash))) {
    arrived = hash;
    history.replaceState(null, "", `${location.pathname}#account`);
    hash = "account";
  }
  const tab = TABS.includes(hash) ? hash : "model";
  document.querySelectorAll(".tab").forEach((panel) => {
    panel.hidden = panel.dataset.tab !== tab;
  });
  document.querySelectorAll(".settings-nav a").forEach((link) => {
    if (link.dataset.tab === tab) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  window.scrollTo(0, 0);
  const active = document.querySelector(".settings-nav a[aria-current]");
  const gutter = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--s-4"));
  active.parentElement.scrollLeft = active.offsetLeft - gutter;
}

addEventListener("hashchange", route);
route();

// A category's Save is live only while its form differs from what was last
// loaded or saved, or holds a missing setting it can save as it stands; the
// category list marks a form that differs with a dot.
const clean = new Map();
// A form whose save is in flight keeps its Save disabled and its notice.
const saving = new Set();
// Keyed by field, so a save can tell which part of its form changed.
const snapshot = (form) => Object.fromEntries([...form.querySelectorAll("input, select, textarea")]
  .map((input) => input.type === "radio"
    ? [`${input.name}=${input.value}`, input.checked]
    : [input.id, input.value]));
const saveButton = (form) => form.querySelector('button[type="submit"]');
const navLink = (form) => document.querySelector(`.settings-nav a[data-tab="${form.dataset.tab}"]`);

// The Model form saves in two parts, each through its own route.
const LLM_PART = (field) => field.startsWith("provider=") || field === "model-input";
const VOTE_PART = (field) => !LLM_PART(field);
const partChanged = (form, part) => {
  const now = snapshot(form), stored = clean.get(form) || now;
  return Object.keys(now).some((field) => part(field) && now[field] !== stored[field]);
};

function refresh(form) {
  const dirty = clean.has(form)
    && JSON.stringify(snapshot(form)) !== JSON.stringify(clean.get(form));
  // With no provider chosen, there is nothing a model could be checked against.
  const blocked = form.dataset.tab === "model" && partChanged(form, LLM_PART) && !chosen();
  const pending = clean.has(form) && unsavedIn(form).length > 0;
  saveButton(form).disabled = !(dirty || pending) || blocked || saving.has(form);
  navLink(form).classList.toggle("dirty", dirty);
}

function markClean(form, values = snapshot(form)) {
  clean.set(form, values);
  refresh(form);
}

// An edit makes the last result stale, so it goes; a deployment that cannot
// save never tracks, and its explanation stays.
function edited(form) {
  if (clean.has(form) && !saving.has(form)) form.querySelector(".actions-line .notice").hidden = true;
  refresh(form);
}

document.querySelectorAll("form.tab").forEach((form) => {
  form.addEventListener("input", (e) => { unrefuseEdited(e.target); edited(form); });
  form.addEventListener("change", (e) => { unrefuseEdited(e.target); edited(form); });
});

// Each runtime setting's field, from the server's registry: the category it sits
// in, the label a notice names it by, the controls marked while it is not set, and
// the route that saves it.
let FIELDS = {};
// The settings saved through /api/settings/values, by the id of their control.
let PLAIN = {};
const keysSavedBy = (route) => Object.keys(FIELDS).filter((key) => FIELDS[key].route === route);
// A missing setting the page already answers, an empty field such as Style or Email
// to, or a select showing its starting value, such as Summarize follow articles: on a
// first boot nothing has changed, yet it can be saved as it stands. Not the webhook, whose
// off is its own action, nor a model, which is saved with its provider.
const SENT_AS_SHOWN = ["plain", "email"];
const unsavedIn = (form) => state.sent_as_shown.filter((key) => state.missing.includes(key)
  && SENT_AS_SHOWN.includes(FIELDS[key].route) && form.contains($(FIELDS[key].controls[0])));

// A control's own placeholder, which a missing value covers with "Not set".
document.querySelectorAll("[placeholder]").forEach((el) => {
  el.dataset.placeholder = el.placeholder;
});

// A key this edition keeps the reader from changing, with its reason (ADR-0043).
const isLocked = (key) => Object.hasOwn(state.locked, key);

// Whether `el` is a control of a setting this deployment's home lacks.
const isMissing = (el) => Object.entries(FIELDS)
  .some(([key, field]) => field.controls.includes(el.id) && state.missing.includes(key));

function applyPlaceholder(el) {
  if (!("placeholder" in el)) return;
  el.placeholder = isMissing(el) ? t("settings.not_set") : el.dataset.placeholder || "";
}

// A missing required key's field, its category's notice and its dot stay until a
// save stores it. A missing optional key (the registry's `optional`) holds nothing
// back, so it keeps only its "Not set" placeholder.
function markMissing() {
  const missing = new Set(state.missing);
  // A stored zone is no longer only the detected one.
  if (!missing.has("general.timezone")) $("timezone-detected").hidden = true;
  const byTab = {};
  for (const [key, field] of Object.entries(FIELDS)) {
    const unset = missing.has(key) && !field.optional;
    field.controls.forEach((id) => {
      const el = $(id);
      if (unset) el.setAttribute("aria-invalid", "true");
      else if (!el.classList.contains("invalid")) el.removeAttribute("aria-invalid");
      applyPlaceholder(el);
    });
    byTab[field.tab] = byTab[field.tab] || [];
    if (unset && !byTab[field.tab].includes(field.label)) byTab[field.tab].push(field.label);
  }
  for (const [tab, labels] of Object.entries(byTab)) {
    const notice = $(`${tab}-missing`);
    notice.textContent = !labels.length ? "" : t("settings.missing_notice", {labels: list(labels)});
    notice.hidden = !labels.length;
    document.querySelector(`.settings-nav a[data-tab="${tab}"]`)
      .classList.toggle("missing", labels.length > 0);
  }
}

function markSet(keys) {
  state.missing = state.missing.filter((key) => !keys.includes(key));
  markMissing();
}

// The output languages, each stored as its BCP 47 tag and shown by the name
// languages.json gives it, in that file's order. A stored tag the list lacks is
// still a language the model is told to write in, so it stays an option of its
// own, shown as the tag, and a save that leaves the field alone keeps it. A select
// with a `data-blank` label leads with an empty option of that name: "not set", which
// stays whatever a save does (the interface language, ADR-0102).
function fillLanguages(select, languages, stored) {
  const options = languages.map(({tag, name}) => new Option(name, tag));
  if (select.dataset.blank != null) {
    const blank = new Option(select.dataset.blank, "");
    blank.dataset.keep = "";
    options.unshift(blank);
  }
  if (stored != null && !languages.some(({tag}) => tag === stored)) {
    options.push(new Option(stored, stored));
  }
  select.replaceChildren(...options);
}

// The zone this browser reads its own clock in, or "" when it will not say.
function browserZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch {
    return "";
  }
}

// Every zone this browser knows, UTC, which some leave out, and the stored zone
// and this browser's own when the list lacks them, so a save that leaves the
// field alone keeps what was stored.
function fillTimezones(select, stored) {
  const known = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  const zones = new Set([...known, "UTC", stored, browserZone()].filter(Boolean));
  select.replaceChildren(...[...zones].sort().map((zone) => new Option(zone, zone)));
}

// A timezone with no stored value opens on this browser's own, marked as
// detected rather than stored; the form's Save then stores it.
function detectTimezone(form) {
  const zone = browserZone();
  if (state.values["general.timezone"] != null || !zone || isLocked("general.timezone")) return;
  $("timezone").value = zone;
  $("timezone-detected").hidden = false;
  refresh(form);
}

// A zone the reader picked is no longer the detected one.
$("timezone").addEventListener("change", () => { $("timezone-detected").hidden = true; });

// Theme's radios hold the pick, and #theme the value the Interface form saves. A pick shows on this
// page at once; only a save keeps it, for every page (cyrisTheme, _theme_script.html.j2).
const THEMES = [...document.querySelectorAll('input[name="theme"]')];
function showTheme(theme) {
  if (theme === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
}
THEMES.forEach((radio) => radio.addEventListener("change", () => {
  $("theme").value = radio.value;
  showTheme(radio.value);
}));

function render() {
  const values = state.values;
  FIELDS = state.fields;
  PLAIN = Object.fromEntries(keysSavedBy("plain").map((key) => [FIELDS[key].controls[0], key]));
  // A locked key is not the reader's to set, so it is never marked missing nor sent as shown.
  state.missing = state.missing.filter((key) => !isLocked(key));
  // The hosted Account category's first line names the address this session signed in with; the
  // address is written as text, and the line stays hidden while the answer names none.
  const signedIn = $("account-signed-in");
  if (signedIn) {
    signedIn.textContent = state.signed_in_as ? t("account.signed_in_as", {email: state.signed_in_as}) : "";
    signedIn.hidden = !state.signed_in_as;
  }
  $("providers").innerHTML = state.providers.map((p) => `
    <label class="choice${p.configured ? "" : " unavailable"}">
      <input type="radio" name="provider" value="${esc(p.name)}"
             ${p.name === values["llm_provider.provider"] && p.configured ? "checked" : ""}
             ${p.configured ? "" : "disabled"}>
      <span class="name">${esc(p.name === "none" ? t("provider.none") : p.name)}</span>
      ${p.name === "none" ? `<span class="label">${esc(t("settings.no_key_needed"))}</span>`
        : p.configured ? `<span class="label">${esc(t("settings.key_ready"))}</span>`
        : `<span class="label key-missing">${esc(t("settings.key_missing", {variable: p.env_var}))}</span>`}
    </label>`).join("");
  $("model-input").value = values["llm_provider.model"] ?? "";
  updateHint();
  $("providers").addEventListener("change", updateHint);
  // A missing key does not disable an embedder: with vote similarity off,
  // choosing one needs no call.
  $("embedding-providers").innerHTML = state.embedding_providers.map((p) => `
    <label class="choice">
      <input type="radio" name="embedding-provider" value="${esc(p.name)}"
             ${p.name === values["vote_similarity.provider"] ? "checked" : ""}>
      <span class="name">${esc(p.name)}</span>
      ${p.configured
        ? `<span class="label">${esc(t("settings.key_ready"))}</span>`
        : `<span class="label key-missing">${esc(t("settings.key_missing", {variable: p.env_var}))}</span>`}
    </label>`).join("");
  $("embedding-model-input").value = values["vote_similarity.model"] ?? "";
  updateEmbeddingHint();
  $("embedding-providers").addEventListener("change", updateEmbeddingHint);
  const enabled = values["vote_similarity.enabled"];
  if (enabled == null) $("vote-enabled").prepend(new Option(t("settings.not_set"), "", true, true));
  else $("vote-enabled").value = String(enabled);
  if (values["vote_similarity.max_seeds"] != null) {
    $("vote-seeds").value = values["vote_similarity.max_seeds"];
  }
  // An hour past the fewest the edition's schedule holds may be no digest at all, and offers
  // that; any other hour the schedule does not hold says "Not set", as a select with no value does.
  const times = values["general.digest_schedule"] || [];
  HOURS.forEach((select, i) => {
    if (!neededHours().includes(select)) select.prepend(new Option(t("settings_option.schedule_none"), ""));
    if (times[i]) select.value = String(parseInt(times[i], 10));
    else if (neededHours().includes(select)) select.prepend(new Option(t("settings.not_set"), "", true, true));
    else select.value = "";
  });
  showMaxima();
  fillLanguages($("output-language"), state.languages, values["digest.output_language"]);
  fillLanguages($("interface-language"), state.languages, values["interface.language"]);
  fillTimezones($("timezone"), values["general.timezone"]);
  // A select would otherwise show its first option for a missing value. A missing
  // one shows its starting value, which a save stores; with no starting value it
  // says "Not set" and is not sent.
  for (const [id, key] of Object.entries(PLAIN)) {
    if (values[key] != null) $(id).value = values[key];
    else if ($(id).tagName !== "SELECT" || $(id).dataset.blank != null) continue;
    else if (key in state.starting) $(id).value = String(state.starting[key]);
    else $(id).prepend(new Option(t("settings.not_set"), "", true, true));
  }
  // A theme that is not one of the radios, or none, is the system's, as on every page.
  const theme = THEMES.find((radio) => radio.value === values["interface.theme"]) ?? THEMES[0];
  theme.checked = true;
  $("theme").value = theme.value;
  cyrisTheme(theme.value);
  if (values["notify.discord_webhook_url"]) {
    $("discord-webhook").value = values["notify.discord_webhook_url"];
  }
  $("email-to").value = values["notify.email_to"] ?? "";
  $("email-from").value = values["notify.email_from"] ?? "";
  showNotifyState();
  markMissing();
  if (state.writable) {
    document.querySelectorAll("form.tab").forEach((form) => markClean(form));
    detectTimezone($("digest-form"));
  } else {
    SETTINGS_NOTICES.forEach((id) => {
      show("err", t("settings.no_settings_store"), id);
    });
  }
  updateDependencies();
  markPlanHours();
  markLocked();
}

// Each key the edition caps, `limits.max_articles_per_digest_max` and `limits.max_values`, bounds its
// control and says its most in words, in the small role below it, which is the control's
// description. An edition with no caps answers null for each, and its page shows no maximum.
function showMaxima() {
  const caps = {
    "digest.max_articles_per_digest": state.limits.max_articles_per_digest_max,
    ...state.limits.max_values,
  };
  for (const [key, cap] of Object.entries(caps)) {
    if (cap == null) continue;
    const control = $(FIELDS[key].controls[0]);
    control.max = String(cap);
    const line = document.createElement("p");
    line.className = "small";
    line.id = `${control.id}-max`;
    line.textContent = t("settings.max_value", {max: cap});
    control.after(line);
    describe(control, line.id, true);
  }
}

// The hours the reader's plan holds: an hour past `limits.digest_times_max` is disabled, with the
// plan-limit line as a locked key's, and no save sends it. Of those, the first
// `limits.digest_times_min` need an hour; a later one left at no digest is not sent.
const planHours = () => HOURS.slice(0, state.limits.digest_times_max);
const neededHours = () =>
  HOURS.slice(0, Math.min(state.limits.digest_times_min, state.limits.digest_times_max));

function markPlanHours() {
  for (const select of HOURS.filter((hour) => !planHours().includes(hour))) {
    const line = document.createElement("p");
    line.className = "small";
    line.id = `${select.id}-locked`;
    line.dataset.lock = "plan-limit";
    line.textContent = t("lock_reason.plan-limit");
    select.before(line);
    select.disabled = true;
    describe(select, line.id, true);
  }
}

// Each locked key's controls are disabled, with one line in the small role below the help saying
// why, which is each control's description, as a dependency's line is (ui-language.md §4 field).
// Keys of one field locked for one reason share its line.
function markLocked() {
  for (const [key, {reason}] of Object.entries(state.locked)) {
    const controls = FIELDS[key].controls.map($);
    const field = controls[0].closest(".form > .field");
    let line = field.querySelector(`[data-lock="${reason}"]`);
    if (!line) {
      line = document.createElement("p");
      line.className = "small";
      line.id = `${controls[0].id}-locked`;
      line.dataset.lock = reason;
      line.textContent = t(`lock_reason.${reason}`);
      field.insertBefore(line, [...field.children].find((child) => child.contains(controls[0])));
    }
    for (const control of controls) {
      // A radio group's control is its container: each of its choices is disabled.
      const inputs = control.matches("input, select, textarea") ? [control] : control.querySelectorAll("input");
      inputs.forEach((input) => {
        input.disabled = true;
        describe(input, line.id, true);
      });
    }
  }
}

function chosen() {
  const el = document.querySelector('input[name=provider]:checked');
  return el && state.providers.find((p) => p.name === el.value);
}

function updateHint() {
  const p = chosen();
  // None calls no model, so there is no model to name.
  const none = p && p.name === "none";
  $("model-input").disabled = !!none || isLocked("llm_provider.model");
  if (none) $("model-input").value = "";
  $("model-input").dataset.placeholder = p && !none
    ? p.default_model : "";
  applyPlaceholder($("model-input"));
  // A locked choice makes no call, so it promises none; its lock line says why.
  const locked = isLocked("llm_provider.provider") || isLocked("llm_provider.model");
  $("model-hint").hidden = locked;
  $("model-hint").textContent = locked ? "" : !p ? t("settings.model_hint_pick")
    : none ? t("settings.model_hint_none")
    : t("settings.model_hint_call");
}

// An embedder the edition locks is its operator's: saving vote similarity calls it for no
// reader, so no line promises a call (ADR-0049); its lock line says why.
const embedderLocked = () => isLocked("vote_similarity.provider") && isLocked("vote_similarity.model");

function updateEmbeddingHint() {
  const el = document.querySelector("input[name=embedding-provider]:checked");
  const p = el && state.embedding_providers.find((x) => x.name === el.value);
  $("embedding-model-input").dataset.placeholder = p ? p.default_model : "";
  applyPlaceholder($("embedding-model-input"));
  $("embedding-model-hint").hidden = embedderLocked();
}

// A setting that does nothing until another holds a value is disabled until then,
// with a line saying what it waits for (ui-language.md §4 field). Clef's option
// waits for two things: vote similarity, whose nearest votes it reads, as the Vote
// similarity select stands, unsaved or not; and its token, which only the server's
// environment can change. A locked select says only why it is locked.
function updateDependencies() {
  const votes = $("vote-enabled").value === "true";
  // These fields serve only vote similarity, so they show only while it is on.
  for (const id of ["embedding-provider-field", "embedding-model-field", "vote-seeds-field"]) $(id).hidden = !votes;
  const source = $("preference-source");
  const open = !isLocked("digest.preference_source");
  source.querySelector('option[value="clef"]').disabled = !votes || !state.clef_ready;
  $("clef-needs-votes").hidden = votes || !open;
  describe(source, "clef-needs-votes", !votes && open);
  $("clef-needs").hidden = !!state.clef_ready || !open;
  describe(source, "clef-needs", !state.clef_ready && open);
}

$("vote-enabled").addEventListener("change", () => { if (state) updateDependencies(); });

// A "busy" notice says what a save is doing while it is out; its result replaces it.
function show(kind, text, target) {
  const el = typeof target === "string" ? $(target) : target;
  el.className = kind === "err" ? "notice err" : "notice";
  if (kind === "busy") el.setAttribute("aria-busy", "true");
  else el.removeAttribute("aria-busy");
  el.textContent = text;
  el.hidden = false;
}

// The notice below a field, shared by the controls of one row.
function fieldNotice(control) {
  const anchor = control.closest(".field-row") || control;
  let notice = anchor.nextElementSibling;
  if (!notice || !notice.hasAttribute("data-field-error")) {
    notice = document.createElement("div");
    notice.setAttribute("data-field-error", "");
    anchor.after(notice);
  }
  return notice;
}

// A refusal pinned to one field is marked there too, until it is edited; a
// screen reader hears it as the field's description.
function refuse(controls, text) {
  const notice = fieldNotice(controls[0]);
  notice.id ||= `${controls[0].id}-error`;
  controls.forEach((el) => {
    el.classList.add("invalid");
    el.setAttribute("aria-invalid", "true");
    describe(el, notice.id, true);
  });
  show("err", text, notice);
}

function refuseSetting(err) {
  if (FIELDS[err.field]) refuse(FIELDS[err.field].controls.map($), err.message);
}

// aria-describedby names every line that describes a control: its refusal, and the
// reason it is disabled, which come and go apart.
function describe(el, id, on) {
  const ids = new Set((el.getAttribute("aria-describedby") || "").split(" ").filter(Boolean));
  if (on) ids.add(id);
  else ids.delete(id);
  if (ids.size) el.setAttribute("aria-describedby", [...ids].join(" "));
  else el.removeAttribute("aria-describedby");
}

// A setting still missing keeps the aria-invalid its missing mark gives it.
function clearRefusal(el) {
  el.classList.remove("invalid");
  for (const id of (el.getAttribute("aria-describedby") || "").split(" ")) {
    if (document.getElementById(id)?.hasAttribute("data-field-error")) describe(el, id, false);
  }
  if (!isMissing(el)) el.removeAttribute("aria-invalid");
}

function unrefuse(scope) {
  scope.querySelectorAll(".invalid").forEach(clearRefusal);
  scope.querySelectorAll("[data-field-error]").forEach((notice) => { notice.hidden = true; });
}

function unrefuseEdited(control) {
  const marked = control.closest(".invalid");
  if (!marked) return;
  clearRefusal(marked);
  const anchor = marked.closest(".field-row") || marked;
  if (!anchor.querySelector(".invalid")) fieldNotice(marked).hidden = true;
}

// One Save, two routes: the LLM part is checked against its provider, the vote
// part against its embedder when it is on. Only a changed part is sent; a part
// that saved becomes clean, one that failed stays dirty.
$("model-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = $("model-form");
  const stored = {...clean.get(form)}, sent = snapshot(form);
  const keep = (part) => Object.keys(sent).filter(part).forEach((f) => { stored[f] = sent[f]; });
  const lines = [];
  let failed = false;
  saving.add(form);
  refresh(form);
  unrefuse(form);
  if (partChanged(form, LLM_PART)) {
    const p = chosen();
    show("busy", t("settings.checking_provider"), "model-result");
    try {
      if (!p) throw new Error(t("settings.pick_provider_first"));
      const data = await post("/api/settings", {provider: p.name, model: sent["model-input"].trim()});
      state.values["llm_provider.provider"] = data.provider;
      state.values["llm_provider.model"] = data.model;
      markSet(keysSavedBy("llm"));
      keep(LLM_PART);
      lines.push(`${data.detail}\n${data.note}`);
    } catch (err) {
      failed = true;
      refuseSetting(err);
      lines.push(err.message);
    }
  }
  if (Object.keys(sent).some((f) => VOTE_PART(f) && sent[f] !== stored[f])) {
    const embedder = document.querySelector("input[name=embedding-provider]:checked");
    const seeds = sent["vote-seeds"];
    const body = {
      enabled: {true: true, false: false}[sent["vote-enabled"]] ?? null,
      provider: embedder ? embedder.value : null,
      model: sent["embedding-model-input"].trim(),
      max_seeds: seeds === "" ? null : Number(seeds),
    };
    show("busy", body.enabled && !embedderLocked() ? t("settings.checking_embedder") : t("settings.saving"), "model-result");
    try {
      const data = await post("/api/settings/vote-similarity", body);
      Object.assign(state.values, data.values);
      $("vote-enabled").querySelector('option[value=""]')?.remove();
      markSet(keysSavedBy("vote"));
      keep(VOTE_PART);
      lines.push(`${data.detail}\n${data.note}`);
    } catch (err) {
      failed = true;
      refuseSetting(err);
      lines.push(err.message);
    }
  }
  saving.delete(form);
  markClean(form, stored);
  show(failed ? "err" : "ok", lines.join("\n"), "model-result");
});

// A refusal of the request itself, before any setting is read: shown as it stands.
const refusal = (text) => Object.assign(new Error(text), {refusal: true});
// Access answers a reader it does not admit with a redirect the page cannot follow
// (opaqueredirect). Reloading /settings then serves the sign-in again.
const SESSION_EXPIRED = refusal(t("settings.session_expired"));
// The hosted Worker answers an ended session 401 where Access redirects. Only the sources table and
// an import into it read it so.
const signedOut = (answer) => answer.status === 401;
// The app Worker answers 403 with no `ok` when Cloudflare Access has not been configured here.
const ACCESS_NOT_SET_UP = refusal(t("settings.access_not_set_up"));
// A server answers a write from no page of its own 403 with `reason` `cross_origin`.
const CROSS_ORIGIN = refusal(t("settings.cross_origin"));

// A 403 says why in its body: a write from another page, in this page's words; any other the
// server's own refusal, as it words it; Access's names no `ok`, and means it is not set up here.
async function refusalOf(res) {
  if (res.type === "opaqueredirect") return SESSION_EXPIRED;
  if (res.status !== 403) return null;
  const data = await res.clone().json().catch(() => ({}));
  if (data.reason === "cross_origin") return CROSS_ORIGIN;
  if (data.ok === false && typeof data.error === "string" && data.error) return refusal(data.error);
  return ACCESS_NOT_SET_UP;
}

async function parseAnswer(res) {
  const refused = await refusalOf(res);
  if (refused) throw refused;
  return res.json();
}

// Rejects with what the reader needs: the server's own explanation when it
// gives one, otherwise what happened and what to do next.
// A write names `same-origin`, so under the hosted Worker's `Referrer-Policy: no-referrer` it
// sends a Referer to this origin and nowhere else; no route reads one. The Origin a write needs
// is sent either way: a fetch is in `cors` mode, which no referrer policy nulls.
// The hosted Worker puts its session's form token in the page and refuses a write without it
// (ADR-0060); the local server puts none in and reads none.
async function post(url, body, method = "POST") {
  const formToken = document.querySelector('meta[name="cyris-form-token"]')?.content;
  let res;
  try {
    res = await fetch(url, {
      method,
      headers: {"Content-Type": "application/json", ...(formToken ? {"X-Cyris-Form-Token": formToken} : {})},
      body: body ? JSON.stringify(body) : undefined,
      redirect: "manual",
      referrerPolicy: "same-origin",
    });
  } catch (err) {
    throw new Error(t("settings.unreachable", {error: err.message}));
  }
  const refused = await refusalOf(res);
  if (refused) throw refused;
  const data = await res.json().catch(() => ({}));
  if (data.ok) return data;
  const err = new Error(data.error || t("settings.answered_without_reason", {status: String(res.status)}));
  // The setting or source field the refusal is about, for the page to mark.
  err.field = data.field;
  err.status = res.status;
  err.data = data;
  throw err;
}

const plainValue = (input) => {
  if (input.type === "number") return input.value === "" ? null : Number(input.value);
  // The type size is stored as a number, which a select only holds as text.
  if (input.id === "type-scale") return input.value === "" ? null : Number(input.value);
  // A switch is stored as a boolean; its select holds "true" or "false".
  if (input.id === "rank-by-preference" || input.id === "summarize-follow") {
    return {true: true, false: false}[input.value] ?? null;
  }
  // The style prompt is the reader's own words, spaces included.
  return input.id === "style-prompt" ? input.value : input.value.trim();
};

// A theme by the name its choice shows, never its stored identifier.
const themeName = (theme) =>
  THEMES.find((radio) => radio.value === theme)?.closest("label").querySelector(".name").textContent ?? theme;

const shownValue = (value) => {
  if (value === "") return t("settings.value_empty");
  const text = String(value);
  return text.length > 40 ? `${text.slice(0, 40)}…` : text;
};

// A save's line a reload carries over, shown in the notice it was meant for. It rides the
// history entry, which a reload keeps, so the page stores nothing.
function reloadWith(notice, line) {
  history.replaceState({pending: {notice, line}}, "");
  location.reload();
}

function showPending() {
  const pending = history.state?.pending;
  if (!pending) return;
  history.replaceState(null, "");
  show("ok", pending.line, pending.notice);
}

// Every changed plain field of `form`, and every one it can save as it stands, in
// one request, all or nothing. A field
// that saved takes its sent value in `stored`; the result is one notice line.
async function savePlain(form, stored) {
  const ids = Object.keys(PLAIN).filter((id) => form.contains($(id))
    && ($(id).value !== stored[id] || unsavedIn(form).includes(PLAIN[id])));
  if (!ids.length) return null;
  const sent = Object.fromEntries(ids.map((id) => [id, $(id).value]));
  const values = Object.fromEntries(ids.map((id) => [PLAIN[id], plainValue($(id))]));
  try {
    const data = await post("/api/settings/values", {values});
    Object.assign(stored, sent);
    Object.assign(state.values, data.values);
    markSet(Object.keys(data.values));
    ids.forEach((id) => $(id).querySelector('option[value=""]:not([data-keep])')?.remove());
    // The Worker sizes the next page it serves; this one follows at once.
    const scale = data.values["digest.type_scale"];
    if (scale != null) document.documentElement.style.setProperty("--type-scale", String(scale));
    // This browser keeps the saved theme for the next page it opens.
    const theme = data.values["interface.theme"];
    if (theme != null) cyrisTheme(theme);
    const parts = ids.map((id) => t("settings.saved_value",
      {label: FIELDS[PLAIN[id]].label, value: id === "theme" ? themeName(theme) : shownValue(data.values[PLAIN[id]])}));
    // The server words the page in the language just saved (ADR-0102); a page worded in
    // another reloads, as onboarding does.
    const relanguage = data.ui_lang != null && data.ui_lang !== document.documentElement.lang;
    return {ok: true, relanguage, line: t("settings.saved_values", {values: list(parts), note: data.note})};
  } catch (err) {
    refuseSetting(err);
    const labels = ids.map((id) => FIELDS[PLAIN[id]].label);
    return {ok: false, line: t("settings.not_saved", {labels: list(labels), error: err.message || String(err)})};
  }
}

const HOURS = [$("morning"), $("evening")];

// An empty hour the schedule needs is refused here: padded, it would reach the server as 00:00.
// Returns the reason shown beside the hours, or null when each it needs is filled.
function emptyHours() {
  const empty = neededHours().filter((input) => input.value === "");
  if (!empty.length) return null;
  const names = listJoin(empty.map((input) => input.labels[0].textContent));
  const reason = t("settings.hours_need", {names, count: empty.length});
  refuse(empty, reason);
  return reason;
}

// One Save, two endpoints: only a changed part is sent, the hours first, and
// both are tried. A part that saved becomes clean; one that failed stays dirty.
$("digest-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = $("digest-form");
  const [morning, evening] = HOURS.map((input) => input.value);
  const stored = {...clean.get(form)};
  const lines = [];
  let failed = false;
  saving.add(form);
  refresh(form);
  unrefuse(form);
  show("busy", t("settings.saving"), "digest-result");
  const hoursChanged = morning !== stored.morning || evening !== stored.evening;
  const empty = hoursChanged && emptyHours();
  if (empty) {
    failed = true;
    lines.push(t("settings.hours_not_saved", {error: empty}));
  } else if (hoursChanged) {
    const times = planHours().filter((hour) => hour.value !== "")
      .map((hour) => `${hour.value.padStart(2, "0")}:00`);
    try {
      const data = await post("/api/settings/schedule", {times});
      const [savedMorning, savedEvening] = data.times;
      lines.push(savedEvening === undefined
        ? t("settings.hour_saved", {morning: savedMorning, note: data.note})
        : t("settings.hours_saved", {morning: savedMorning, evening: savedEvening, note: data.note}));
      neededHours().forEach((hour) => hour.querySelector('option[value=""]')?.remove());
      Object.assign(stored, {morning, evening});
      markSet(keysSavedBy("schedule"));
    } catch (err) {
      failed = true;
      refuseSetting(err);
      lines.push(t("settings.hours_not_saved", {error: err.message || String(err)}));
    }
  }
  const plain = await savePlain(form, stored);
  if (plain) {
    failed = failed || !plain.ok;
    lines.push(plain.line);
  }
  saving.delete(form);
  markClean(form, stored);
  show(failed ? "err" : "ok", lines.join("\n"), "digest-result");
  // The output language words the interface while no interface language is set.
  if (plain?.relanguage) reloadWith("digest-result", lines.join("\n"));
});

$("interface-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = $("interface-form");
  const stored = {...clean.get(form)};
  saving.add(form);
  refresh(form);
  unrefuse(form);
  show("busy", t("settings.saving"), "interface-result");
  const plain = await savePlain(form, stored);
  saving.delete(form);
  markClean(form, stored);
  if (plain) show(plain.ok ? "ok" : "err", plain.line, "interface-result");
  if (plain?.relanguage) reloadWith("interface-result", plain.line);
});

$("pipeline-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = $("pipeline-form");
  const stored = {...clean.get(form)};
  saving.add(form);
  refresh(form);
  unrefuse(form);
  show("busy", t("settings.saving"), "pipeline-result");
  const plain = await savePlain(form, stored);
  saving.delete(form);
  markClean(form, stored);
  if (plain) show(plain.ok ? "ok" : "err", plain.line, "pipeline-result");
});

// The Notifications form saves in three parts: the webhook, the mail addresses, which a test
// message checks, and the reader's other addresses, a plain setting.
const DISCORD_PART = (field) => field === "discord-webhook";
const EMAIL_PART = (field) => field === "email-to" || field === "email-from";

$("notify-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = $("notify-form"), field = $("discord-webhook");
  const stored = {...clean.get(form)}, sent = snapshot(form);
  const changed = (part) => Object.keys(sent).some((f) => part(f) && sent[f] !== stored[f]);
  const keep = (part) => Object.keys(sent).filter(part).forEach((f) => { stored[f] = sent[f]; });
  const lines = [];
  let failed = false;
  saving.add(form);
  refresh(form);
  unrefuse(form);
  if (changed(DISCORD_PART)) {
    const url = sent["discord-webhook"];
    show("busy", t("settings.checking_discord"), "notify-result");
    try {
      const data = await post("/api/settings/notify", {discord_webhook_url: url});
      state.values["notify.discord_webhook_url"] = data.discord_webhook_url;
      // The stored value comes back masked; an edit typed meanwhile is kept.
      if (field.value === url) field.value = data.discord_webhook_url;
      markSet(keysSavedBy("notify"));
      showNotifyState();
      stored["discord-webhook"] = data.discord_webhook_url;
      lines.push(`${data.detail} ${data.note}`);
    } catch (err) {
      failed = true;
      refuseSetting(err);
      lines.push(err.message);
    }
  }
  if (changed(EMAIL_PART) || unsavedIn(form).length) {
    show("busy", t("settings.sending_test"), "notify-result");
    try {
      const data = await post("/api/settings/email",
        {email_to: sent["email-to"], email_from: sent["email-from"]});
      state.values["notify.email_to"] = data["notify.email_to"];
      state.values["notify.email_from"] = data["notify.email_from"];
      markSet(keysSavedBy("email"));
      keep(EMAIL_PART);
      lines.push(data.detail ? `${data.detail} ${data.note}` : data.note);
    } catch (err) {
      failed = true;
      refuseSetting(err);
      lines.push(err.message);
    }
  }
  const plain = await savePlain(form, stored);
  if (plain) {
    failed = failed || !plain.ok;
    lines.push(plain.line);
  }
  saving.delete(form);
  markClean(form, stored);
  show(failed ? "err" : "ok", lines.join("\n"), "notify-result");
});

// "" is off by choice; a missing webhook is neither on nor off yet.
function showNotifyState() {
  const webhook = state.values["notify.discord_webhook_url"];
  $("notify-state").hidden = webhook !== "";
  $("notify-off").hidden = !(webhook !== "" && state.writable && !isLocked("notify.discord_webhook_url"));
}

// The spec's destructive confirm, as Retire does it: the stored URL cannot be
// read back, so turning it off is not undone by pressing Save again.
let notifyOffTimer;
const disarmNotifyOff = () => {
  clearTimeout(notifyOffTimer);
  $("notify-off").classList.remove("armed");
  $("notify-off").textContent = t("settings.turn_off");
};

$("notify-off").addEventListener("click", async () => {
  const button = $("notify-off"), form = $("notify-form");
  if (!button.classList.contains("armed")) {
    button.classList.add("armed");
    button.textContent = t("settings.confirm_turn_off");
    notifyOffTimer = setTimeout(disarmNotifyOff, 3000);
    return;
  }
  disarmNotifyOff();
  button.disabled = true;
  show("busy", t("settings.turning_off"), "notify-result");
  try {
    const data = await post("/api/settings/notify", {off: true});
    state.values["notify.discord_webhook_url"] = data.discord_webhook_url;
    $("discord-webhook").value = data.discord_webhook_url;
    markSet(keysSavedBy("notify"));
    showNotifyState();
    // Only the webhook is saved; unsaved mail edits stay dirty.
    markClean(form, {...clean.get(form), "discord-webhook": data.discord_webhook_url});
    show("ok", data.note, "notify-result");
  } catch (err) {
    show("err", err.message, "notify-result");
  } finally {
    button.disabled = false;
  }
});

let sources = [];
let sourcesWritable = false;
let filter = "all";
// Which editor is open: null for none, "" for a new source, else its name.
let openName = null;
// The deployment's cap on feeds, null for none.
let maxSources = null;
let importing = false;
// Whether the table shows what is stored: not after a load that failed, or an import that stopped
// partway. An import over a stale table could rewrite the source it does not show.
let sourcesCurrent = false;
// What a new source opens with, and what an imported one is sent with.
const NEW_SOURCE = {name: "", type: "rss", lane: "skim", tags: []};

const EMPTY = {
  all: t("settings.no_sources"),
  rss: t("settings.no_rss_sources"),
  newsletter: t("settings.no_newsletter_sources"),
};

const NO_SOURCE_TABLE = t("settings.no_source_table");

const rowOf = (name) => document.querySelector(`tr.src-row[data-name="${CSS.escape(name)}"]`);

const sourcesNav = () => document.querySelector('.settings-nav a[data-tab="sources"]');

// A source cyris made waits for the reader's Keep or Stop on a digest card; a stopped one stays
// listed, declined, so its sender's mail makes no source again (ADR-0050).
const reviewMark = (s) => {
  if (s.review === "new") return ` <span class="pill">${esc(t("settings.source_new"))}</span>`;
  if (s.review === "declined") return ` <span class="label">${esc(t("settings.source_declined"))}</span>`;
  return "";
};

// Only what `cyris doctor` would warn about: a feed failing now and then shows nothing.
const feedProblem = (s) => s.health?.problems?.length
  ? `<span class="small feed-problem">${esc(s.health.problems.join(" · "))}</span>`
  : "";

function renderSources() {
  const rows = sources.filter((s) => filter === "all" || s.type === filter);
  $("src-body").innerHTML = rows.length
    ? rows.map((s) => `
      <tr class="src-row" data-name="${esc(s.name)}" tabindex="0">
        <td class="name">${esc(s.name)}${reviewMark(s)}${feedProblem(s)}</td>
        <td><span class="label">${esc(t(`source_type.${s.type}`))}</span></td>
        <td><span class="pill">${esc(t(`lane.${s.lane}`))}</span></td>
        <td class="target">${esc(s.url || s.email_match || "—")}</td>
        <td class="small">${esc((s.tags || []).join(", ") || "—")}</td>
      </tr>`).join("")
    : `<tr><td colspan="5" class="small">${esc(EMPTY[sources.length ? filter : "all"])}</td></tr>`;
  sourcesNav().classList.remove("dirty");
  if (openName !== null) openEditor(openName);
  syncImportButton();
}

// Shut while an editor is open, so an import never discards unsaved typing and no row
// action runs beside it.
function syncImportButton() {
  $("import-opml").disabled = importing || openName !== null || !sourcesCurrent;
}

function editorValues(ed) {
  return JSON.stringify([...ed.querySelectorAll("input, select")].map((i) => i.value)
    .concat(ed.querySelector('[data-type][aria-pressed="true"]').dataset.type));
}

function openEditor(name) {
  const adding = name === "";
  const s = adding ? NEW_SOURCE : sources.find((x) => x.name === name);
  const anchor = adding ? null : rowOf(name);
  if (!adding && !(s && anchor)) {
    openName = null;
    return null;
  }
  const ed = $("editor-tpl").content.firstElementChild.cloneNode(true);
  const q = (selector) => ed.querySelector(selector);
  if (anchor) {
    anchor.after(ed);
    anchor.classList.add("open");
  } else {
    $("src-body").prepend(ed);
  }
  q(".editor-title").textContent = adding ? t("settings.new_source") : t("settings.editing", {name: s.name});
  q("#e-name").value = s.name;
  q("#e-name").readOnly = !adding;
  q("#e-lane").value = s.lane;
  q("#e-url").value = s.url || "";
  q("#e-email").value = s.email_match || "";
  q("#e-home").value = s.homepage || "";
  q("#e-tags").value = (s.tags || []).join(", ");
  const save = q('[data-act="save"]'), retire = q('[data-act="retire"]'), restore = q('[data-act="restore"]');
  // A newsletter source is stopped rather than deleted, and a stopped one restored: with no row,
  // its sender's next mail would make it again (ADR-0050).
  const stops = !adding && s.type === "newsletter";
  const retireText = () => (stops ? t("settings.stop_source") : t("settings.retire"));
  const setType = (type) => {
    ed.querySelectorAll("[data-type]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.type === type));
    });
    ed.querySelectorAll("[data-for]").forEach((field) => {
      field.hidden = field.dataset.for !== type;
    });
  };
  setType(s.type);
  const initial = editorValues(ed);
  const refreshEditor = () => {
    const dirty = editorValues(ed) !== initial;
    save.disabled = ed.inert || !sourcesWritable || !dirty || !q("#e-name").value.trim();
    sourcesNav().classList.toggle("dirty", dirty && sourcesWritable);
  };
  ed.querySelectorAll("[data-type]").forEach((b) => {
    b.addEventListener("click", () => { setType(b.dataset.type); refreshEditor(); });
  });
  const editorEdited = () => {
    if (sourcesWritable) ed.querySelectorAll(".notice").forEach((n) => { n.hidden = true; });
    ed.querySelectorAll(".invalid").forEach(clearRefusal);
    refreshEditor();
  };
  ed.addEventListener("input", editorEdited);
  ed.addEventListener("change", editorEdited);
  refreshEditor();
  retire.hidden = adding || s.review === "declined";
  retire.textContent = retireText();
  restore.hidden = !(stops && s.review === "declined");
  if (!sourcesWritable) {
    // Rows still open so their values stay readable; nothing in them writes.
    retire.disabled = true;
    restore.disabled = true;
    show("err", NO_SOURCE_TABLE, save.parentElement.querySelector(".notice"));
  }
  q('[data-act="cancel"]').addEventListener("click", () => {
    openName = null;
    renderSources();
    (adding ? $("add-source") : rowOf(name)).focus();
  });
  save.addEventListener("click", () => saveSource(ed, save));
  // The spec's destructive confirm: the first press arms the button in place,
  // and only a second press within three seconds retires.
  let armTimer;
  const disarm = () => {
    clearTimeout(armTimer);
    retire.classList.remove("armed");
    retire.textContent = retireText();
  };
  retire.addEventListener("click", async () => {
    if (!retire.classList.contains("armed")) {
      retire.classList.add("armed");
      retire.textContent = stops ? t("settings.confirm_stop") : t("settings.confirm_retire");
      armTimer = setTimeout(disarm, 3000);
      return;
    }
    disarm();
    const data = await writeSource(`/api/sources/${encodeURIComponent(s.name)}`, "DELETE", null,
                                   retire, stops ? t("settings.stopping") : t("settings.retiring"));
    if (!data) {
      returnFocus(retire);
      return;
    }
    openName = null;
    await loadSources();
    const fields = {name: s.name, note: data.note};
    show("ok", data.review === "declined" ? t("settings.source_stopped", fields) : t("settings.source_retired", fields),
         "sources-notice");
    returnFocus(rowOf(s.name) ?? $("add-source"));
  });
  restore.addEventListener("click", async () => {
    const data = await writeSource(`/api/sources/${encodeURIComponent(s.name)}/review`, "POST",
                                   {decision: "restore"}, restore, t("settings.restoring"));
    if (!data) {
      returnFocus(restore);
      return;
    }
    openName = null;
    await loadSources();
    show("ok", t("settings.source_restored", {name: s.name}), "sources-notice");
    returnFocus(rowOf(s.name) ?? $("add-source"));
  });
  q("#e-name").focus();
  return ed;
}

// The places a cap counts: the feeds, a stopped one not among them (ADR-0050).
const placesUsed = () => sources.filter((s) => s.type === "rss" && s.review !== "declined").length;

function loaded(d) {
  sources = d.sources;
  sourcesWritable = d.writable;
  maxSources = d.max_sources;
  sourcesCurrent = true;
  $("add-source").disabled = !d.writable;
  $("import-opml").hidden = !d.writable;
  // A deployment that caps its sources (the hosted one) says how many are used, as the cap
  // counts; one with no cap answers null and shows nothing.
  const cap = $("sources-cap");
  cap.hidden = d.max_sources == null;
  if (d.max_sources != null) cap.textContent = t("settings.sources_used", {count: placesUsed(), max: d.max_sources});
  if (!d.writable) show("err", NO_SOURCE_TABLE, "sources-notice");
  // No source publishes no issue, so the category is marked like a missing
  // setting; unlike one, the next run waits instead of stopping.
  sourcesNav().classList.toggle("missing", !sources.length);
  renderSources();
}

function pressFilter(value) {
  filter = value;
  document.querySelectorAll("[data-filter]").forEach((b) => {
    b.setAttribute("aria-pressed", String(b.dataset.filter === value));
  });
}

document.querySelectorAll("[data-filter]").forEach((button) => {
  button.addEventListener("click", () => {
    pressFilter(button.dataset.filter);
    openName = null;
    renderSources();
  });
});

$("src-body").addEventListener("click", (e) => {
  const row = e.target.closest("tr.src-row");
  if (!row) return;
  const name = row.dataset.name;
  openName = openName === name ? null : name;
  renderSources();
  if (openName === null) rowOf(name).focus();
});

$("add-source").addEventListener("click", () => {
  openName = "";
  renderSources();
});

$("src-body").addEventListener("keydown", (e) => {
  if ((e.key === "Enter" || e.key === " ") && e.target.matches("tr.src-row")) {
    // Space would otherwise scroll the page.
    e.preventDefault();
    e.target.click();
  }
});

// Disabling the focused button, or locking the editor around it, drops focus to
// the body; give it back, unless the reader has moved on meanwhile.
function returnFocus(control) {
  if (!document.activeElement || document.activeElement === document.body) control.focus();
}

// Resolves to the response on success, or null once the failure is shown
// beside the pressed button.
async function writeSource(url, method, body, button, doing) {
  const notice = button.parentElement.querySelector(".notice");
  button.disabled = true;
  show("busy", doing, notice);
  try {
    return await post(url, body, method);
  } catch (err) {
    show("err", err.message, notice);
    const control = err.field && button.closest("tr.editor").querySelector(`[name="${err.field}"]`);
    if (control) refuse([control], err.message);
  }
  button.disabled = false;
  return null;
}

async function saveSource(ed, button) {
  const q = (selector) => ed.querySelector(selector);
  const name = q("#e-name").value.trim();
  const type = q('[data-type][aria-pressed="true"]').dataset.type;
  // Only the fields this type shows: a stale URL on a newsletter, or a sender
  // on a feed, would be stored with nothing on the page to reveal it.
  const shown = (selector) =>
    q(selector).closest("[data-for]").dataset.for === type ? q(selector).value.trim() || null : null;
  // Locked while the save is out: a success rebuilds the editor from what was
  // stored, which would drop anything typed meanwhile.
  ed.inert = true;
  const data = await writeSource("/api/sources", "POST", {
    name,
    type,
    lane: q("#e-lane").value,
    url: shown("#e-url"),
    email_match: shown("#e-email"),
    homepage: shown("#e-home"),
    tags: q("#e-tags").value.split(",").map((tag) => tag.trim()).filter(Boolean),
  }, button, t("settings.saving"));
  if (!data) {
    ed.inert = false;
    returnFocus(button);
    return;
  }
  // A source saved out of the active filter would lose its row, and the result
  // beside its Save with it.
  if (filter !== "all" && filter !== type) pressFilter("all");
  openName = data.name;
  await loadSources();
  const reopened = document.querySelector("tr.editor");
  show("ok", t("settings.item_saved", {name: data.name, note: data.note}),
       reopened ? reopened.querySelector(".notice") : "sources-notice");
}

// Answers whether the table loaded; a failure is already on the page.
const loadSources = () =>
  fetch("/api/sources", {redirect: "manual"})
    .then((res) => signedOut(res) ? Promise.reject(SESSION_EXPIRED) : parseAnswer(res))
    .then(loaded)
    .then(() => true)
    .catch((e) => {
      sourcesCurrent = false;
      syncImportButton();
      $("src-body").querySelector("[data-loading]")?.remove();
      $("add-source").disabled = true;
      show("err", e.refusal ? e.message
        : t("settings.load_sources_failed", {error: String(e)}), "sources-notice");
      return false;
    });

loadSources();

// One address as a key two spellings of it share, as `addressKey` in hosted_settings_rules.js and
// `_same_address` in feed_check.py read it. What does not parse as a URL is its own key: the
// local server stores it as written.
function addressKey(raw) {
  try {
    const url = new URL(raw);
    return `${url.protocol}//${url.host.toLowerCase()}${url.pathname.replace(/\/$/, "")}${url.search}`;
  } catch {
    return raw;
  }
}

const BYTE_ORDER_MARKS = [["utf-8", [0xef, 0xbb, 0xbf]], ["utf-16le", [0xff, 0xfe]], ["utf-16be", [0xfe, 0xff]]];
const XML_ENCODING = /^<\?xml\s[^>]*?\sencoding\s*=\s*["']([^"']*)["']/;

// The text of an XML file, decoded as its byte order mark or else its declaration says, as UTF-8
// when neither does. Throws for an encoding TextDecoder does not know, and for bytes not in it.
async function xmlText(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const marked = BYTE_ORDER_MARKS.find(([, mark]) => mark.every((byte, i) => bytes[i] === byte));
  const declaration = new TextDecoder("latin1").decode(bytes.subarray(0, bytes.indexOf(0x3e) + 1));
  const encoding = marked?.[0] ?? declaration.match(XML_ENCODING)?.[1] ?? "utf-8";
  return new TextDecoder(encoding, {fatal: true}).decode(bytes);
}

// The feeds of an OPML file in file order, its folders flattened; null for a file that is not XML.
function opmlFeeds(text) {
  const doc = new DOMParser().parseFromString(text, "text/xml");
  if (doc.getElementsByTagName("parsererror").length) return null;
  return [...doc.getElementsByTagName("outline")]
    .filter((outline) => outline.hasAttribute("xmlUrl"))
    .map((outline) => {
      const url = outline.getAttribute("xmlUrl").trim();
      const name = ["title", "text"].map((key) => outline.getAttribute(key)?.trim()).find(Boolean) || url;
      return {name, url};
    });
}

// The feeds to send, each under a name no source holds, since a save under a held name would
// rewrite that source; and how many the table or the file itself already lists.
function importPlan(feeds) {
  const addresses = new Set(sources.filter((s) => s.url).map((s) => addressKey(s.url)));
  const names = new Set(sources.map((s) => s.name.toLowerCase()));
  const send = [];
  for (const {name, url} of feeds) {
    const address = addressKey(url);
    if (addresses.has(address)) continue;
    addresses.add(address);
    let free = name;
    for (let n = 2; names.has(free.toLowerCase()); n++) free = `${name} (${n})`;
    names.add(free.toLowerCase());
    send.push({name: free, url});
  }
  return {send, there: feeds.length - send.length};
}

// Sends each feed as Add source would, one at a time. Answers how many the server accepted and a
// line for each it did not, or null once the session has expired.
async function sendFeeds(send) {
  let places = maxSources == null ? Infinity : maxSources - placesUsed();
  let imported = 0;
  const left = [];
  for (const [i, {name, url}] of send.entries()) {
    let reason = t("settings.import_digest_full");
    if (places > 0) {
      show("busy", t("settings.import_progress", {n: i + 1, total: send.length, name}), "sources-notice");
      try {
        await post("/api/sources", {
          name, type: NEW_SOURCE.type, lane: NEW_SOURCE.lane, url: url || null,
          email_match: null, homepage: null, tags: NEW_SOURCE.tags,
        });
        imported += 1;
        places -= 1;
        continue;
      } catch (err) {
        if (err === SESSION_EXPIRED || signedOut(err)) return null;
        reason = err.message;
      }
    }
    left.push(t("settings.import_line", {name, reason}));
  }
  return {imported, left};
}

// grade A: the notice sits above the table, so it names few enough feeds to keep the table in view.
const IMPORT_LINES = 5;

function lockSources(on) {
  importing = on;
  $("src-body").inert = on;
  $("add-source").disabled = on || !sourcesWritable;
  syncImportButton();
}

// The feeds of the picked file; null for one that cannot be read as XML.
const readFeeds = (file) => xmlText(file).then(opmlFeeds).catch(() => null);

// Unlocks, says how the import ended unless a notice already does, and gives the focus back.
function endImport(kind, text) {
  const notice = $("sources-notice");
  lockSources(false);
  if (text) show(kind, text, notice);
  // Unless the reader has moved on meanwhile.
  if (document.activeElement === notice) $("import-opml").focus();
  else returnFocus($("import-opml"));
}

async function importFile(file) {
  const notice = $("sources-notice");
  // Locked before the read, so no editor opens while a large file is read. The notice takes the
  // focus the disabled button would drop to the body.
  show("busy", t("settings.import_reading"), notice);
  notice.focus();
  lockSources(true);
  const feeds = await readFeeds(file);
  if (!feeds?.length) {
    endImport("err", feeds ? t("settings.import_no_feeds") : t("settings.import_not_xml"));
    return;
  }
  const {send, there} = importPlan(feeds);
  const sent = await sendFeeds(send);
  if (!sent) {
    // What was saved before the session ended is not in the table.
    sourcesCurrent = false;
    endImport("err", SESSION_EXPIRED.message);
    return;
  }
  if (!await loadSources()) {
    // The load's own message stays, and Add source stays shut as after any failed load.
    endImport();
    $("add-source").disabled = true;
    return;
  }
  const {imported, left} = sent;
  const lines = [t("settings.import_done", {imported, there})];
  if (left.length) lines.push(t("settings.import_not_imported"), ...left.slice(0, IMPORT_LINES));
  if (left.length > IMPORT_LINES) lines.push(t("settings.import_more", {count: left.length - IMPORT_LINES}));
  endImport(left.length ? "err" : "ok", lines.join("\n"));
}

$("import-opml").addEventListener("click", () => $("opml-file").click());
$("opml-file").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  // Cleared, so the same file picked again is a change again.
  e.target.value = "";
  if (file) await importFile(file);
});

// Tracked topics: the same table and in-place editor as sources. An empty list
// is a valid answer, so Tracking never takes the missing dot.
let topics = [];
let topicsWritable = false;
// The model the next run embeds with: a new topic starts from it, and a topic
// set for another one is marked, because the run skips it.
let topicModel = "";
// Which editor is open: null for none, "" for a new topic, else its name.
let openTopic = null;

const NO_TOPIC_TABLE = t("settings.no_topic_table");

const topicRow = (name) => $("topic-body").querySelector(`tr.src-row[data-name="${CSS.escape(name)}"]`);

const trackingNav = () => document.querySelector('.settings-nav a[data-tab="tracking"]');

const topicProblem = (topic) => topicModel && topic.model !== topicModel
  ? `<span class="small feed-problem">${
    esc(t("settings.topic_other_model", {model: topic.model, current: topicModel}))}</span>`
  : "";

function renderTopics() {
  $("topic-body").innerHTML = topics.length
    ? topics.map((topic) => `
      <tr class="src-row" data-name="${esc(topic.name)}" tabindex="0">
        <td class="name">${esc(topic.name)}${topicProblem(topic)}</td>
        <td class="small">${esc(topic.description)}</td>
        <td class="target">${esc(topic.threshold)}</td>
        <td class="target">${esc(topic.model)}</td>
      </tr>`).join("")
    : `<tr><td colspan="4" class="small">${esc(t("settings.no_topics"))}</td></tr>`;
  trackingNav().classList.remove("dirty");
  if (openTopic !== null) openTopicEditor(openTopic);
}

function openTopicEditor(name) {
  const adding = name === "";
  const topic = adding
    ? {name: "", description: "", threshold: "", model: topicModel}
    : topics.find((x) => x.name === name);
  const anchor = adding ? null : topicRow(name);
  if (!adding && !(topic && anchor)) {
    openTopic = null;
    return null;
  }
  const ed = $("topic-editor-tpl").content.firstElementChild.cloneNode(true);
  const q = (selector) => ed.querySelector(selector);
  if (anchor) {
    anchor.after(ed);
    anchor.classList.add("open");
  } else {
    $("topic-body").prepend(ed);
  }
  q(".editor-title").textContent = adding ? t("settings.new_topic") : t("settings.editing", {name: topic.name});
  q("#t-name").value = topic.name;
  q("#t-name").readOnly = !adding;
  q("#t-description").value = topic.description;
  q("#t-threshold").value = topic.threshold;
  q("#t-model").value = topic.model;
  const save = q('[data-act="save"]'), remove = q('[data-act="remove"]');
  const values = () => JSON.stringify([...ed.querySelectorAll("input, textarea")].map((i) => i.value));
  const initial = values();
  const refreshEditor = () => {
    const dirty = values() !== initial;
    save.disabled = ed.inert || !topicsWritable || !dirty || !q("#t-name").value.trim();
    trackingNav().classList.toggle("dirty", dirty && topicsWritable);
  };
  const editorEdited = () => {
    if (topicsWritable) ed.querySelectorAll(".notice").forEach((n) => { n.hidden = true; });
    ed.querySelectorAll(".invalid").forEach(clearRefusal);
    refreshEditor();
  };
  ed.addEventListener("input", editorEdited);
  ed.addEventListener("change", editorEdited);
  refreshEditor();
  remove.hidden = adding;
  if (!topicsWritable) {
    remove.disabled = true;
    show("err", NO_TOPIC_TABLE, save.parentElement.querySelector(".notice"));
  }
  q('[data-act="cancel"]').addEventListener("click", () => {
    openTopic = null;
    renderTopics();
    (adding ? $("add-topic") : topicRow(name)).focus();
  });
  save.addEventListener("click", () => saveTopic(ed, save));
  // The spec's destructive confirm, as Retire does it.
  let armTimer;
  const disarm = () => {
    clearTimeout(armTimer);
    remove.classList.remove("armed");
    remove.textContent = t("settings.remove");
  };
  remove.addEventListener("click", async () => {
    if (!remove.classList.contains("armed")) {
      remove.classList.add("armed");
      remove.textContent = t("settings.confirm_remove");
      armTimer = setTimeout(disarm, 3000);
      return;
    }
    disarm();
    const data = await writeSource(`/api/topics/${encodeURIComponent(topic.name)}`, "DELETE", null,
                                   remove, t("settings.removing"));
    if (!data) {
      returnFocus(remove);
      return;
    }
    openTopic = null;
    await loadTopics();
    show("ok", t("settings.topic_removed", {name: topic.name, note: data.note}), "topics-notice");
    returnFocus($("add-topic"));
  });
  q("#t-name").focus();
  return ed;
}

async function saveTopic(ed, button) {
  const q = (selector) => ed.querySelector(selector);
  const threshold = q("#t-threshold").value;
  // Locked while the save is out, as a source editor is.
  ed.inert = true;
  const data = await writeSource("/api/topics", "POST", {
    name: q("#t-name").value.trim(),
    description: q("#t-description").value.trim(),
    // No number is not 0: the server refuses it rather than store a threshold nobody set.
    threshold: threshold === "" ? null : Number(threshold),
    model: q("#t-model").value.trim(),
  }, button, t("settings.saving"));
  if (!data) {
    ed.inert = false;
    returnFocus(button);
    return;
  }
  openTopic = data.name;
  await loadTopics();
  const reopened = $("topic-body").querySelector("tr.editor");
  show("ok", t("settings.item_saved", {name: data.name, note: data.note}),
       reopened ? reopened.querySelector(".notice") : "topics-notice");
}

$("topic-body").addEventListener("click", (e) => {
  const row = e.target.closest("tr.src-row");
  if (!row) return;
  const name = row.dataset.name;
  openTopic = openTopic === name ? null : name;
  renderTopics();
  if (openTopic === null) topicRow(name).focus();
});

$("topic-body").addEventListener("keydown", (e) => {
  if ((e.key === "Enter" || e.key === " ") && e.target.matches("tr.src-row")) {
    // Space would otherwise scroll the page.
    e.preventDefault();
    e.target.click();
  }
});

$("add-topic").addEventListener("click", () => {
  openTopic = "";
  renderTopics();
});

const loadTopics = () =>
  fetch("/api/topics", {redirect: "manual"})
    .then(parseAnswer)
    .then((d) => {
      topics = d.topics;
      topicsWritable = d.writable;
      topicModel = d.embedding_model;
      $("add-topic").disabled = !d.writable;
      if (!d.writable) show("err", NO_TOPIC_TABLE, "topics-notice");
      renderTopics();
    })
    .catch((e) => {
      $("topic-body").querySelector("[data-loading]")?.remove();
      $("add-topic").disabled = true;
      show("err", e.refusal ? e.message
        : t("settings.load_topics_failed", {error: String(e)}), "topics-notice");
    });

loadTopics();

// Inbox (ADR-0062): the tenant's newsletter address and the mail waiting at it, each mail a card
// inbox.js fills with text alone, so nothing of a mail runs here.
const inboxTab = document.querySelector('.tab[data-tab="inbox"]');
if (inboxTab) {
  const words = {
    from: (sender, when) => t("inbox.from", {sender, when}),
    noSubject: t("inbox.no_subject"),
    lang: document.documentElement.lang,
  };
  const loadInbox = async () => {
    $("inbox-refresh").disabled = true;
    try {
      const answer = await fetch("/api/inbox", {redirect: "manual"}).then(parseAnswer);
      $("inbox-notice").hidden = true;
      $("inbox-address").textContent = answer.address ?? "";
      $("inbox-address-line").hidden = !answer.address;
      $("inbox-no-address").hidden = Boolean(answer.address);
      const cards = answer.messages.map((mail) => mailCard(document, $("mail-tpl"), mail, words));
      $("inbox-mail").replaceChildren(...cards);
      $("inbox-empty").hidden = cards.length > 0;
    } catch (e) {
      show("err", e.refusal ? e.message : t("inbox.load_failed", {error: String(e)}), "inbox-notice");
    } finally {
      $("inbox-loading").hidden = true;
      $("inbox-refresh").disabled = false;
    }
  };
  $("inbox-refresh").addEventListener("click", loadInbox);
  $("inbox-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("inbox-address").textContent);
      show("ok", t("inbox.copied"), "inbox-copy-result");
    } catch {
      show("err", t("inbox.copy_failed"), "inbox-copy-result");
    }
  });
  loadInbox();
}

// AI tools (ADR-0067, ADR-0076, ADR-0084): the reader picks their tool and is shown its way to
// connect, drawn as the wizard's import dialog draws it (agent_tools.js). A tool that takes the
// connection key gets one at its press when the digest holds none; one that signs in takes none.
// Advanced holds the key itself: whether the digest has one and when it was made, never the key,
// except in the one answer that made it, and Create, Replace and Revoke, which take the spec's
// destructive confirm with a line saying the key in use stops at once. The guide and Advanced show
// one key, so what either makes or revokes both show at once, and the other side's notice, which
// spoke of the key before, goes. That key is in the page's text and nowhere else, no storage and no
// URL, and `Done`, a revoke, a reload or leaving the page drops it.
const agentTab = document.querySelector('.tab[data-tab="ai-tools"]');
if (agentTab) {
  const way = toolWay(agentTab, (name) => $(`agent-${name}`));
  // What the server last said of the key, null for none, or undefined while unread, and why its
  // last read failed; the tenant's zone, which each answer of /api/account/mcp names; and the key
  // this page made, with the endpoint, line and replacement its answer named, until it is dropped.
  let held;
  let unread = null;
  let zone = "";
  let made = null;
  let tool = null;
  let issuing = false;
  let reading = null;
  // Whether a key was asked for, or revoked, and the answer never came: what the page showed may
  // no longer work, so it shows none, as the dialog does. And whether this visit revoked a key: a
  // tool connected with it must drop it before taking the next, whatever that answer says.
  let lost = false;
  let revoked = false;
  const signsIn = () => tool?.connects === "oauth";
  const buttons = toolButtons(choose);
  const SIDES = {
    guide: {notices: ["agent-result"], buttons: ["agent-replace"]},
    advanced: {notices: ["mcp-result", "mcp-copy-result"], buttons: ["mcp-replace", "mcp-revoke"]},
    disconnect: {notices: ["disconnect-result"], buttons: ["disconnect-tools"]},
  };

  // The time is written in the tenant's zone, which each answer of /api/account/mcp names
  // itself, so it never waits on /api/settings, whichever of the two answers first; the
  // browser's zone only for a tenant with none.
  const madeAt = (stamp, tenantZone) => {
    const where = tenantZone || browserZone() || "UTC";
    try {
      return new Intl.DateTimeFormat("en-CA", {timeZone: where, year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).format(new Date(stamp)).replace(",", "");
    } catch {
      return String(stamp).slice(0, 16).replace("T", " ");
    }
  };

  function drawAdvanced() {
    // A token from before sources were managed over MCP reads issues only, and says so.
    const date = held && madeAt(held.created_at, zone);
    if (held !== undefined) {
      $("mcp-state").textContent = !held ? t("mcp_token.none")
        : held.manages_sources ? t("mcp_token.held", {date}) : t("mcp_token.held_read_only", {date});
    }
    $("mcp-create").hidden = held !== null;
    $("mcp-replace").hidden = !held;
    $("mcp-revoke").hidden = !held;
    $("mcp-token").textContent = made?.token ?? "";
    $("mcp-issued").hidden = !made;
  }

  // A reader whose digest holds a key this page did not make sees that, and `Connect again`;
  // nothing here moves on, as the dialog's `Already connected, go on` does.
  function drawGuide() {
    $("agent-guide").hidden = !tool;
    buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(TOOLS[i] === tool)));
    if (!tool) return;
    const endpoint = made?.endpoint ?? null;
    $("agent-title").textContent = t("onboarding.agent_connect", {tool: tool.name});
    $("agent-issued").hidden = !(endpoint || signsIn());
    $("agent-ask").hidden = Boolean(endpoint) || signsIn();
    $("agent-held").hidden = $("agent-stops").hidden = !held;
    $("agent-held").textContent = !held ? "" : lost ? t("onboarding.agent_key_lost")
      : held.manages_sources ? t("settings.ai_tools_held", {tool: tool.name}) : t("onboarding.agent_read_only");
    $("agent-create").hidden = held !== null;
    $("agent-replace").hidden = !held;
    $("agent-retry").hidden = held !== undefined || !unread;
    way(tool, {endpoint, key: made?.token ?? "", served: made?.command ?? "", replaced: Boolean(made?.replaced)});
  }

  const draw = () => {
    drawAdvanced();
    drawGuide();
  };

  const armed = new Map();
  const disarm = (button) => {
    const was = armed.get(button);
    if (!was) return;
    clearTimeout(was.timer);
    armed.delete(button);
    button.classList.remove("armed");
    button.textContent = was.words;
    $(was.notice).hidden = true;
  };
  // The first press arms the button for 3 seconds and says what the second does, which acts.
  const confirmed = (button, confirmWords, warning, notice) => {
    if (armed.has(button)) {
      disarm(button);
      return true;
    }
    armed.set(button, {words: button.textContent, notice, timer: setTimeout(() => disarm(button), 3000)});
    button.classList.add("armed");
    button.textContent = confirmWords;
    show("err", warning, notice);
    return false;
  };

  // One side's notices and armed buttons go once what they spoke of has changed.
  const hush = (side) => {
    SIDES[side].buttons.forEach((id) => disarm($(id)));
    SIDES[side].notices.forEach((id) => { $(id).hidden = true; });
  };
  // The key changed from `side`: every side shows it, and the other sides' words about it go.
  const changed = (side) => {
    Object.keys(SIDES).filter((other) => other !== side).forEach(hush);
    $("mcp-copy-result").hidden = true;
    draw();
  };

  const read = () => reading ??= fetch("/api/account/mcp", {redirect: "manual"})
    .then(parseAnswer)
    .then((answer) => {
      held = answer.token ?? null;
      zone = answer.time_zone ?? zone;
      unread = null;
    })
    .catch((e) => {
      unread = e.refusal ? e.message : t("onboarding.agent_key_load_failed", {error: String(e)});
      if (held === undefined) $("mcp-state").textContent = "";
      show("err", unread, "mcp-result");
    })
    .finally(() => {
      reading = null;
      draw();
    });

  // The guide's one notice sits beside what it reports on (ui-language.md §4 notice): under the
  // guide's heading for its key, which the press that made it moves focus to, or after a button.
  const beside = (el) => el.after($("agent-result"));

  // A long guide starts below the tools on a phone: the guide's start comes into view.
  const reveal = () => $("agent-guide").scrollIntoView({block: "nearest"});

  // `then` runs once the key is on the page, as the press that made it wants.
  async function issue(button, replace, side, then = () => {}) {
    if (issuing) return;
    issuing = true;
    const notice = SIDES[side].notices[0], chosen = tool;
    // A notice of the guide speaks of the tool it was pressed for, and of no other.
    const mine = () => side !== "guide" || tool === chosen;
    button.disabled = true;
    if (side === "guide") beside($("agent-title"));
    show("busy", t("onboarding.agent_key_creating"), notice);
    try {
      const answer = await post("/api/account/mcp", {replace});
      made = {token: answer.token, endpoint: answer.endpoint, command: answer.command, replaced: answer.replaced || revoked};
      held = {created_at: answer.created_at, manages_sources: true};
      zone = answer.time_zone ?? zone;
      lost = revoked = false;
      changed(side);
      if (mine()) show("ok", answer.note, notice);
      then();
    } catch (err) {
      // An answer that never came may hide a key made, and a replaced one that no longer works.
      if (!refusedOutright(err)) {
        lost = true;
        made = null;
        changed(side);
      }
      const reason = err.data?.reason;
      if (mine()) {
        show("err", side !== "guide" ? err.message : reason === "mcp_held" ? t("onboarding.agent_key_taken")
          : reason === "mcp_inactive" ? t("onboarding.agent_key_inactive") : err.message, notice);
      }
      // The read says what the digest holds now.
      read();
    } finally {
      issuing = false;
      button.disabled = false;
    }
  }

  // The reader's press on a tool that takes the key is what makes it, when there is none yet.
  async function choose(chosen) {
    tool = chosen;
    hush("guide");
    draw();
    reveal();
    $("agent-title").focus({preventScroll: true});
    if (signsIn()) return;
    if (held === undefined) {
      beside($("agent-title"));
      show("busy", t("onboarding.agent_key_loading"), "agent-result");
      await read();
      if (tool !== chosen) return;
      if (held === undefined) {
        show("err", unread, "agent-result");
        return;
      }
      $("agent-result").hidden = true;
    }
    if (held === null && !made) await issue($("agent-create"), false, "guide");
    if (tool === chosen) reveal();
  }

  async function copy(id, notice, button = null) {
    if (button) beside(button);
    try {
      await navigator.clipboard.writeText($(id).textContent);
      show("ok", t("mcp_token.copied"), notice);
      return true;
    } catch {
      show("err", t("mcp_token.copy_failed"), notice);
      return false;
    }
  }

  $("agent-tools").replaceChildren(...buttons);
  agentTab.querySelectorAll("#agent-guide [data-copy]").forEach((button) =>
    button.addEventListener("click", () => copy(button.dataset.copy, "agent-result", button)));
  // The link opens its page in a new tab by itself, so the copy never costs the press that opens it;
  // a link that fills the URL in copies nothing.
  $("agent-site").addEventListener("click", () => { if (!tool?.page) copy("agent-url", "agent-result", $("agent-site")); });
  $("agent-create").addEventListener("click", () =>
    issue($("agent-create"), false, "guide", () => returnFocus($("agent-title"))));
  $("agent-replace").addEventListener("click", () => {
    const button = $("agent-replace");
    beside(button);
    if (!confirmed(button, t("onboarding.agent_reconnect_confirm"), t("onboarding.agent_reconnect_warning"), "agent-result")) return;
    issue(button, true, "guide", () => returnFocus($("agent-title")));
  });
  $("agent-retry").addEventListener("click", () => choose(tool));

  const focusIssued = () => $("mcp-issued").focus();
  $("mcp-create").addEventListener("click", () => issue($("mcp-create"), false, "advanced", focusIssued));
  $("mcp-replace").addEventListener("click", () => {
    const button = $("mcp-replace");
    if (!confirmed(button, t("mcp_token.confirm_replace"), t("mcp_token.replace_warning"), "mcp-result")) return;
    issue(button, true, "advanced", focusIssued);
  });
  $("mcp-revoke").addEventListener("click", async () => {
    const button = $("mcp-revoke");
    if (!confirmed(button, t("mcp_token.confirm_revoke"), t("mcp_token.revoke_warning"), "mcp-result")) return;
    button.disabled = true;
    show("busy", t("mcp_token.revoking"), "mcp-result");
    try {
      const done = await post("/api/account/mcp", null, "DELETE");
      made = null;
      held = null;
      lost = false;
      revoked = true;
      changed("advanced");
      show("ok", done.note, "mcp-result");
      $("mcp-create").focus();
    } catch (err) {
      // The revoke may have landed: the key shown may no longer work.
      if (!refusedOutright(err)) {
        made = null;
        revoked = true;
        changed("advanced");
      }
      show("err", err.message, "mcp-result");
      read();
    } finally {
      button.disabled = false;
    }
  });
  // Every OAuth connection ends with the key, and the reader stays signed in (ADR-0091).
  $("disconnect-tools").addEventListener("click", async () => {
    const button = $("disconnect-tools");
    // One key write at a time: a key made while the disconnect is out could outlive it unseen.
    if (issuing) return;
    if (!confirmed(button, t("settings.ai_tools_disconnect_confirm"), t("settings.ai_tools_disconnect_warning"), "disconnect-result")) return;
    issuing = true;
    button.disabled = true;
    show("busy", t("settings.ai_tools_disconnecting"), "disconnect-result");
    // A tool connected with the key it ends must drop it before taking the next.
    const dropKey = () => {
      if (held || made) revoked = true;
      made = null;
    };
    try {
      const done = await post("/api/account/disconnect-tools");
      dropKey();
      held = null;
      lost = false;
      changed("disconnect");
      show("ok", done.note, "disconnect-result");
    } catch (err) {
      // The disconnect may have landed: the key shown may no longer work.
      if (!refusedOutright(err)) {
        dropKey();
        changed("disconnect");
      }
      show("err", err.message, "disconnect-result");
      read();
    } finally {
      issuing = false;
      button.disabled = false;
    }
  });
  $("mcp-copy-token").addEventListener("click", () => copy("mcp-token", "mcp-copy-result"));
  $("mcp-done").addEventListener("click", () => {
    made = null;
    changed("advanced");
    (held ? $("mcp-replace") : $("mcp-create")).focus();
  });
  read();
}

// Account (ADR-0061): an export and a deletion, each confirmed by a mailed link, and a sign-out
// of every device. A link's panel spends its token only on a press: a mail scanner that opened
// the link spent nothing.
const accountTab = document.querySelector('.tab[data-tab="account"]');
if (accountTab) {
  const graceDays = Number(accountTab.dataset.graceDays);
  const backupMost = accountTab.dataset.backupMost;
  let link = null;

  const askLink = async (purpose, button, notice) => {
    button.disabled = true;
    show("busy", t("account.sending"), notice);
    try {
      show("ok", (await post("/api/account/link", {purpose})).note, notice);
    } catch (err) {
      show("err", err.message, notice);
    } finally {
      button.disabled = false;
    }
  };
  $("export-ask").addEventListener("click", () => askLink("export", $("export-ask"), "export-result"));
  $("delete-ask").addEventListener("click", () => askLink("delete", $("delete-ask"), "delete-result"));

  // Delete account only opens the panel that says what a deletion does; nothing changes yet.
  const openDelete = (open) => {
    $("delete-panel").hidden = !open;
    $("delete-open-line").hidden = open;
    $("delete-open").setAttribute("aria-expanded", String(open));
    (open ? $("delete-panel") : $("delete-open")).focus();
  };
  $("delete-open").addEventListener("click", () => openDelete(true));
  $("delete-close").addEventListener("click", () => {
    $("delete-result").hidden = true;
    openDelete(false);
  });

  // Google and Claude sign-in (ADR-0103, ADR-0105): each field is shown only when the Worker answers
  // its route, which it does only with that provider's client set (and, for Claude, only to a browser
  // its link field is drawn to, or one with an account linked); a 404, as the tour's stand-in answers
  // too, leaves the field hidden. Linking goes to the provider, by this script since the page's policy
  // lets no form leave it, and comes back to this category with a notice; unlinking ends every
  // sign-in of that provider for this address. `words` are the provider's messages, each a literal
  // key of the catalog; the Worker's answer for Claude names the signed-in address, which its
  // messages show beside the button so the reader sees which account a link is for.
  const wireSignIn = (name, words) => {
    const route = `/api/account/${name}`;
    let address;
    const drawn = (linked) => {
      $(`${name}-field`).hidden = false;
      $(`${name}-state`).textContent = linked ? words.linked(address) : words.none(address);
      $(`${name}-link`).hidden = linked;
      $(`${name}-unlink`).hidden = !linked;
    };
    fetch(route, {redirect: "manual"}).then(async (res) => {
      if (res.status === 404) return;
      try {
        const answer = await parseAnswer(res);
        if (!answer.ok) throw refusal(answer.error);
        address = answer.address;
        drawn(answer.linked);
      } catch (e) {
        $(`${name}-field`).hidden = false;
        show("err", e.refusal ? e.message : words.loadFailed(String(e)), `${name}-result`);
      }
    }, () => {});
    $(`${name}-link`).addEventListener("click", async () => {
      const button = $(`${name}-link`);
      button.disabled = true;
      show("busy", words.linking(), `${name}-result`);
      try {
        location.assign((await post(`${route}/link`)).url);
      } catch (err) {
        show("err", err.message, `${name}-result`);
        button.disabled = false;
      }
    });
    $(`${name}-unlink`).addEventListener("click", async () => {
      const button = $(`${name}-unlink`);
      button.disabled = true;
      show("busy", words.unlinking(), `${name}-result`);
      try {
        const done = await post(`${route}/unlink`);
        drawn(false);
        show("ok", done.note, `${name}-result`);
        $(`${name}-link`).focus();
      } catch (err) {
        show("err", err.message, `${name}-result`);
      } finally {
        button.disabled = false;
      }
    });
  };
  wireSignIn("google", {
    linked: () => t("account.google_linked"),
    none: () => t("account.google_none"),
    loadFailed: (error) => t("account.google_load_failed", {error}),
    linking: () => t("account.google_linking"),
    unlinking: () => t("account.google_unlinking"),
  });
  wireSignIn("claude", {
    linked: (address) => t("account.claude_linked", {address}),
    none: (address) => t("account.claude_none", {address}),
    loadFailed: (error) => t("account.claude_load_failed", {error}),
    linking: () => t("account.claude_linking"),
    unlinking: () => t("account.claude_unlinking"),
  });

  // Every session of this tenant ends, this one with it, so the page goes to the sign-in.
  $("sign-out-all").addEventListener("click", async () => {
    const button = $("sign-out-all");
    button.disabled = true;
    show("busy", t("account.signing_out"), "sign-out-result");
    try {
      await post("/api/account/sign-out");
      location.assign("/login");
    } catch (err) {
      show("err", err.message, "sign-out-result");
      button.disabled = false;
    }
  });

  // The day a deletion confirmed now is due, in the tenant's zone once it is known, else this
  // browser's: the deletion is that day or later, so the panel's two lines hold either way.
  const dueDay = () => {
    const due = new Date(Date.now() + graceDays * 24 * 60 * 60 * 1000);
    const zone = (state && state.values["general.timezone"]) || browserZone() || "UTC";
    try {
      return new Intl.DateTimeFormat("en-CA", {timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit"}).format(due);
    } catch {
      return due.toISOString().slice(0, 10);
    }
  };

  const closeLink = () => {
    link = null;
    $("delete-link-panel").hidden = true;
    $("export-link-panel").hidden = true;
  };
  // A link that is spent, past its time or of the other purpose: its panel goes, and the
  // category says so at its top.
  const linkFailed = (text) => {
    closeLink();
    show("err", text, "account-notice");
  };

  function openArrived() {
    if (!arrived) return;
    const hash = arrived;
    arrived = null;
    closeLink();
    if (Object.hasOwn(ARRIVALS, hash)) {
      const [kind, text] = ARRIVALS[hash]();
      show(kind, text, "account-notice");
      return;
    }
    const [, purpose, token] = ACCOUNT_LINK.exec(hash);
    link = {purpose, token};
    $("account-notice").hidden = true;
    $(`${purpose}-link-panel`).hidden = false;
    if (purpose === "delete") {
      const date = dueDay();
      $("confirm-until").textContent = t("account.confirm_until", {date});
      $("confirm-from").textContent = t("account.confirm_from", {date, most: backupMost});
    }
  }
  addEventListener("hashchange", openArrived);
  openArrived();

  // The press that spends a link: its token, and no session or form token, is what the Worker
  // takes, worded in this page's catalog.
  const spend = (purpose) => fetch(`/account/${purpose}?lang=${encodeURIComponent(document.documentElement.lang)}`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({token: link.token}),
    redirect: "manual",
    referrerPolicy: "same-origin",
  });
  const refusedWith = async (res) => (await res.json().catch(() => ({}))).error
    || t("settings.answered_without_reason", {status: String(res.status)});

  // The spec's destructive confirm: the first press arms Delete account for 3 seconds.
  let armTimer;
  const disarm = () => {
    clearTimeout(armTimer);
    $("delete-confirm").classList.remove("armed");
    $("delete-confirm").textContent = t("account.delete");
  };
  $("delete-confirm").addEventListener("click", async () => {
    const button = $("delete-confirm");
    if (!button.classList.contains("armed")) {
      button.classList.add("armed");
      button.textContent = t("account.confirm_delete");
      armTimer = setTimeout(disarm, 3000);
      return;
    }
    disarm();
    button.disabled = true;
    show("busy", t("account.confirming"), "delete-confirm-result");
    let res;
    try {
      res = await spend("delete");
    } catch (err) {
      show("err", t("settings.unreachable", {error: err.message}), "delete-confirm-result");
      button.disabled = false;
      return;
    }
    if (!res.ok) {
      button.disabled = false;
      linkFailed(await refusedWith(res));
      return;
    }
    const data = await res.json();
    // This browser's own tenant now shows only the page that cancels the deletion.
    if (data.reload) location.assign("/");
    else show("ok", data.note, "delete-confirm-result");
  });
  $("delete-keep").addEventListener("click", () => {
    disarm();
    closeLink();
    $("delete-open").focus();
  });

  // The export downloads once: the press spends the link, and the file is saved from the answer.
  $("export-download").addEventListener("click", async () => {
    const button = $("export-download");
    button.disabled = true;
    show("busy", t("account.downloading"), "export-download-result");
    let res;
    try {
      res = await spend("export");
    } catch (err) {
      show("err", t("settings.unreachable", {error: err.message}), "export-download-result");
      button.disabled = false;
      return;
    }
    if (!res.ok) {
      button.disabled = false;
      linkFailed(await refusedWith(res));
      return;
    }
    const save = document.createElement("a");
    save.href = URL.createObjectURL(await res.blob());
    save.download = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "cyris-export.jsonl.gz";
    save.click();
    show("ok", t("account.downloaded"), "export-download-result");
  });
}

fetch("/api/settings", {redirect: "manual"})
  .then(parseAnswer)
  .then((d) => { state = d; render(); showPending(); })
  .catch((e) => {
    // Every Save stays disabled: tracking only starts once the values are known.
    const text = e.refusal ? e.message
      : t("settings.load_settings_failed", {error: String(e)});
    SETTINGS_NOTICES.forEach((id) => show("err", text, id));
  })
  .finally(() => document.querySelectorAll("form.tab [data-loading]").forEach((el) => el.remove()));
