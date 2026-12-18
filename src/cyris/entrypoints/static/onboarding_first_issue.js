// The hosted wizard's last step. A run waits in the registry's queue and reaches the page through
// GET /api/onboarding/first-issue alone, so a reload, a new tab and a visit to / all find it. Once
// there is nothing to choose, the step becomes one quiet page (#o-wait): a run under way, a run that
// made no issue, an issue ready to read, or a first issue left to the next publish hour, which the
// hash #first-issue/later names. Beside the wait, but not in an issue's done state, it shows the
// reader's newsletter address from GET /api/inbox, and leaves the block out when that gives none.
// While the issue is made or left for later, its primary opens the tour over a demo issue (/tour,
// ADR-0093). A published issue opens by itself, but on a page the tour came back to, which shows
// Read it and leaves the opening to the reader (ADR-0096). While a run is under way the note says
// the page may be closed, and, to a tenant whose issues are mailed, that an email tells of the issue.
// Only the hosted page has it; on any other this module does nothing.
import { t } from "./i18n.js";
import { read } from "./onboarding_agent.js";

const $ = (id) => document.getElementById(id);

const ROUTE = "/api/onboarding/first-issue";
// The reader's newsletter address, the Settings Inbox's own route.
const INBOX = "/api/inbox";
// grade A: the local wizard's wait for a run reads as often.
const POLL_MS = 5000;
// How long a start whose answer was lost may still turn out to have been taken.
// grade A: three reads; past that the request never arrived, and the reader can press again.
const LOST_MS = 15000;
const STEP = "first-issue";
export const LATER = `${STEP}/later`;
const QUIET = ["starting", "running", "failed", "later", "done"];
const WAITING = ["starting", "running"];
// What a run begun elsewhere, by the tick or another tab, can still change.
const WATCHED = [...WAITING, "failed", "later"];
// When the page offers the tour (ADR-0093): while there is time to spend before the issue.
const TOURED = [...WAITING, "later"];
// The mark the tour's way back puts in the address (static/tour.js `BACK.wait`), `?from=tour`.
const FROM = "from";
const FROM_TOUR = "tour";

// `expired` is the error a lapsed session reads as; `startRun(period, date)` posts the run and
// `beforeRun()` is what the step turns on first; `ends` words a run's other ends by status;
// `show(kind, text)` is the wizard's own notice, and `chrome` selects what a quiet page has none of.
export function hostedFirstIssue({expired, startRun, beforeRun, ends, show, chrome}) {
  if (!$("o-wait")) return null;
  let state = "loading";
  // What the quiet page says of a failure, or of when the first issue comes; and where its link goes.
  let line = "";
  let issue = "/";
  // Why a run under way is no longer read, while its session is over.
  let lapsed = "";
  let reading = false;
  // A start being posted; and one whose answer was lost, when and what that would say.
  let posting = false;
  let lost = null;
  let left = false;
  // The newsletter address the quiet page shows beside the wait; "" while it is unread or unavailable.
  let address = "";
  let addressAsked = false;
  // Whether the route says the tenant's issues are mailed: only then does the note say so.
  let mail = false;
  // Come back from the tour, for the page's whole life: the mark is read once and taken out of the
  // address, so a reload is an ordinary arrival and nothing is stored (ADR-0096).
  const query = new URLSearchParams(location.search);
  const toured = query.get(FROM) === FROM_TOUR;
  if (toured) {
    query.delete(FROM);
    const rest = query.toString();
    history.replaceState(history.state, "", `${location.pathname}${rest ? `?${rest}` : ""}${location.hash}`);
  }

  const under = () => location.hash.slice(1).replace(/\/agent$/, "");
  const here = () => [STEP, LATER].includes(under());
  const heading = () => ({
    failed: t("onboarding.wait_failed"),
    later: t("onboarding.wait_later"),
    done: t("onboarding.wait_done"),
  })[state] ?? t("onboarding.wait_making");

  // Read once, for the waiting page's secondary block. Any failure, or no address, leaves the block
  // out of the page with nothing said of it.
  async function loadAddress() {
    if (addressAsked) return;
    addressAsked = true;
    try {
      const response = await fetch(INBOX);
      if (!response.ok) return;
      const {address: held} = await response.json();
      address = typeof held === "string" ? held : "";
      $("o-wait-address").textContent = address;
      draw();
    } catch {
      address = "";
    }
  }

  async function copyAddress() {
    const result = $("o-wait-copy-result");
    try {
      await navigator.clipboard.writeText(address);
      result.className = "notice";
      result.textContent = t("inbox.copied");
    } catch {
      result.className = "notice err";
      result.textContent = t("inbox.copy_failed");
    }
    result.hidden = false;
  }

  function draw() {
    if (!here()) return;
    const quiet = QUIET.includes(state);
    document.querySelectorAll(chrome).forEach((el) => { el.hidden = quiet; });
    document.querySelector(`.step[data-step="${STEP}"]`).hidden = quiet;
    $("o-wait").hidden = !quiet;
    $("o-issue-loading").hidden = state !== "loading";
    // With no source, the step's own Back to sources is its one way on.
    $("o-back").hidden = state === "empty";
    $("o-skip").hidden = !["loading", "ready"].includes(state);
    $("o-start").hidden = state !== "ready";
    $("o-finish").hidden = true;
    $("o-more").hidden = state !== "empty";
    $("o-issue-choice").hidden = state === "empty";
    if (!quiet) return;
    loadAddress();
    $("o-wait-inbox").hidden = !address || state === "done";
    const waiting = WAITING.includes(state);
    if ($("o-wait-heading").textContent !== heading()) $("o-wait-heading").textContent = heading();
    // A run under way has no line: what the note says is all there is to tell.
    $("o-wait-line").textContent = waiting ? "" : line;
    $("o-wait-line").hidden = waiting || state === "done";
    $("o-wait-mark").hidden = $("o-wait-note").hidden = !waiting;
    $("o-wait-note").toggleAttribute("aria-busy", false);
    if (state === "starting") $("o-wait-note").setAttribute("aria-busy", "true");
    $("o-wait-note").textContent = state === "starting" ? t("onboarding.wait_reading")
      : lapsed || (mail ? t("onboarding.wait_close_mail") : t("onboarding.wait_close"));
    // While the issue is made or left for later, the tour is the page's one primary; a failed run's
    // Try again is, and Make it now stands beside the tour as a secondary.
    $("o-wait-tour").hidden = !TOURED.includes(state);
    $("o-wait-go").hidden = !["failed", "later"].includes(state);
    $("o-wait-go").textContent = state === "later" ? t("onboarding.wait_now") : t("onboarding.try_again");
    $("o-wait-go").classList.toggle("primary", state !== "later");
    $("o-wait-go").classList.toggle("secondary", state === "later");
    $("o-wait-read").hidden = state !== "done";
    $("o-wait-read").href = issue;
  }

  function turn(next) {
    const moved = state !== next;
    state = next;
    draw();
    // The button pressed is gone with the page it was on, and the new heading is what there is to say.
    if (moved && here() && QUIET.includes(state) && !$("o-agent").open) $("o-wait-heading").focus();
  }

  function fail(why) {
    line = why;
    turn("failed");
  }

  // The tenant's next publish hour, in its own zone.
  function nextHour({hours, timezone}) {
    const now = new Intl.DateTimeFormat("en-GB", {timeZone: timezone, hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).format(new Date());
    return hours.find((hour) => hour > now) ?? hours[0];
  }

  function made(url) {
    issue = new URL(url ?? "/", location.href).href;
    const ours = new URL(issue).origin === location.origin;
    // An import under way is not taken from under the reader: closing it leaves the link. Nor is a
    // reader the tour brought back: the page offers Read it, and they open the issue.
    if (ours && here() && !$("o-agent").open && !left && !toured) {
      left = true;
      location.replace(issue);
    } else turn("done");
  }

  const live = ({queue, start}) => Boolean(queue?.live || start?.live);

  // Draws what the route answered.
  function settle(data) {
    const {run, queue, start} = data;
    mail = data.mail === true;
    if (data.made && (run?.status === "ok" || !queue?.live)) return made(run?.status === "ok" ? run.digest_url : null);
    if (live(data)) {
      lost = null;
      return turn(queue?.live ? "running" : "starting");
    }
    if (lost) return giveUp();
    if (state === "failed") return;
    if (!data.sources) return turn("empty");
    // A run this page watched says why it ended; one that ended before is past once the reader
    // chose to leave the issue for later.
    if (WAITING.includes(state) || under() !== LATER) {
      if (start?.error) return fail(start.error);
      if (queue) {
        const row = run && Date.parse(run.finished_at) >= Date.parse(queue.queued_at) ? run : null;
        return fail(ends[row?.status] ?? ends.error);
      }
    }
    if (data.unpublished) return fail(ends.publish_failed);
    beforeRun();
    if (under() !== LATER) return turn("ready");
    line = t("onboarding.wait_next", {time: nextHour(data)});
    turn("later");
  }

  // The lost start is waited for until LOST_MS have passed.
  function giveUp() {
    if (Date.now() - lost.at < LOST_MS) return;
    const {why} = lost;
    lost = null;
    fail(why);
  }

  async function poll() {
    if (reading || posting) return;
    reading = true;
    try {
      const data = await read(ROUTE, expired);
      lapsed = "";
      if (!posting && (here() || WAITING.includes(state))) settle(data);
    } catch (err) {
      // While there is a run to wait for, a failed read is read again.
      if (posting) return;
      if (lost) giveUp();
      else if (QUIET.includes(state)) {
        if (err === expired) {
          lapsed = err.message;
          draw();
        }
      } else if (here()) {
        turn("closed");
        show("err", err.message);
      }
    } finally {
      reading = false;
    }
  }

  // The route is read first, for the key of the time the run starts at; a run begun elsewhere, or an
  // issue made, is what the page then shows. The server reads the feeds and queues the run after it
  // has answered.
  async function start() {
    if (posting) return;
    posting = true;
    lost = null;
    turn("starting");
    if (under() === LATER) history.replaceState(null, "", `#${STEP}`);
    let failure = null;
    let sent = false;
    try {
      const data = await read(ROUTE, expired);
      if (!data.made && !live(data) && data.sources) {
        await beforeRun();
        sent = true;
        await startRun(data.period, data.date);
      }
    } catch (err) {
      failure = err;
    }
    // What the server holds wins over how the start was answered: a start cut off may have been taken.
    const data = await read(ROUTE, expired).catch(() => null);
    posting = false;
    if (failure && !(data && (data.made || live(data)))) {
      const why = failure.reason ?? failure.message;
      if (!sent || failure.reason || failure === expired) return fail(why);
      lost = {at: Date.now(), why};
    } else if (data) settle(data);
  }

  $("o-start").addEventListener("click", start);
  $("o-wait-go").addEventListener("click", start);
  $("o-wait-copy").addEventListener("click", copyAddress);
  const watch = () => { if (WATCHED.includes(state) && !document.hidden) poll(); };
  setInterval(watch, POLL_MS);
  document.addEventListener("visibilitychange", watch);
  addEventListener("focus", watch);

  return {
    // The hash is the step's: what it holds is read again, unless a run's end is being waited on or told.
    enter() {
      if (["loading", "ready", "empty", "closed", "later"].includes(state)) {
        state = "loading";
        poll();
      }
      draw();
    },
    leave() { $("o-wait").hidden = true; },
    quiet: () => !$("o-wait").hidden,
    // Opens the step over any other while a run is out, as the page is opened.
    async find(open) {
      const data = await read(ROUTE, expired).catch(() => null);
      if (data && live(data) && !data.made && !here()) open();
    },
  };
}
