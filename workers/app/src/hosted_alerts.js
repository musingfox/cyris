// The operator's alert channel for every hosted tenant's run. A tenant's run container posts each
// alert, raw error included, to `http://ops.cyris/t/<tenant>/alert`; its own Durable Object
// intercepts that host before start() and hands it to OperatorAlertGateway with `props.tenant`
// set to its name, as it does `db.cyris` (tenant_db.js). The Worker sends its own alerts, about a
// run that could not start or stopped without reporting, and the registry's run queue about a run
// it failed or lost, and a new waitlist entry (hosted_waitlist.js), through `alertOperator` too. Either way
// the tenant is named in front of the alert and it is posted to the operator's Discord webhook, a
// secret of this Worker that no container holds.
// docs/decisions/0035-a-hosted-runs-alerts-go-to-the-operator-through-the-hosted-worker.md.

import { WorkerEntrypoint } from "cloudflare:workers";
import WORDING from "./hosted_alerts.json";
import { LOCATION_HINT } from "./tenant_db.js";

// The host a run container posts its alerts to. `OPERATOR_ORIGIN` in src/cyris/adapters/hosted.py
// names the same host; tests/test_hosted_config.py holds the two together.
// grade A: a name the tenant's run object intercepts, so it is not a setting (ADR-0035).
export const OPS_HOST = "ops.cyris";

// The operator's Discord webhook, set with `scripts/hosted.sh secrets`.
export const OPERATOR_WEBHOOK = "CYRIS_HOSTED_OPERATOR_WEBHOOK";

// The alert kinds that end a run (`AlertKind` in src/cyris/service_layer/alerts.py). A run that
// sent one has told the operator why it ended, so its stop needs no alert of the Worker's; a
// vote-similarity warning ends nothing and is not among them.
export const ENDING_KINDS = new Set(["run_failed", "could_not_start", "fetched_nothing"]);

// How long one post to the webhook may take before it is given up as not sent. Discord answers a
// webhook in well under a second. A run container's own post to the gateway gives up after 10 s
// (`OPERATOR_TIMEOUT_SECONDS` in src/cyris/adapters/hosted.py), and the gateway answers it only once
// this post ends, so this is under that; and a stopped container's report to the run queue waits
// on its object's alert (hosted_container.js), so this is what keeps that report far inside the
// queue's 20-minute lease (`RUN_LEASE_MS` in run_queue.js). tests/test_hosted_config.py holds both.
// grade A: Discord answers in well under a second, and this stays under the run's 10 s for its own
// alert post (ADR-0035).
export const ALERT_TIMEOUT_MS = 5_000;

// Discord refuses a message's content over 2,000 characters.
const DISCORD_CONTENT_MAX = 2000;
const SUBJECT_MAX = 200;
const FENCE = "```";

const answer = (status, body) => Response.json(body, { status });

// At most `max` UTF-16 units of `text`, never splitting a character.
function cut(text, max) {
  let out = "";
  for (const ch of text) {
    if (out.length + ch.length > max) break;
    out += ch;
  }
  return out;
}

// The subject is one line of plain text: a line break would let it forge a second
// `[<tenant>]` line, and Markdown would let it draw a masked link.
const plainLine = (text) =>
  cut(
    String(text)
      .replace(/[\r\n\u2028\u2029]+/g, " ")
      .replace(/[\\*_~`|>[\]()<]/g, "\\$&"),
    SUBJECT_MAX,
  );

// What the operator reads: the tenant the Worker bound the alert to, the subject on that line, and
// the body, the raw error, in a code block, so nothing in it renders and no line of it can pass
// for another alert's first line. The tenant comes from the Worker, never from the alert's text.
export function operatorMessage(tenant, { subject, body }) {
  const head = `[${tenant}] ${plainLine(subject)}`;
  // A backtick run in the body cannot close the block early.
  const text = String(body).replaceAll("`", "`\u200b");
  const room = DISCORD_CONTENT_MAX - head.length - `\n${FENCE}\n\n${FENCE}`.length;
  return `${head}\n${FENCE}\n${cut(text, Math.max(0, room))}\n${FENCE}`;
}

// The Worker's own alert of `kind` (hosted_alerts.json words it) with `detail` as its body.
export const workerAlert = (kind, detail) => ({ subject: WORDING[kind], body: detail });

// The operator's notice that `count` entries are on the waitlist now. The address and the note are
// from outside parties and this goes to Discord, so neither is in it: `hosted.sh waitlist` has them.
export const waitlistAlert = (count) => workerAlert("waitlist_joined", `${WORDING.waitlist_count_label} ${count}`);

// The Worker's own alert about a failure of `stage`: the stage, the error's class and, for a
// migration, the step, never the error's message, which can quote a feed's URL or a row. The
// message is in the Worker's logs under the tenant.
export function failureAlert(kind, stage, error, step = null) {
  const lines = [`${WORDING.stage_label} ${stage}`, `${WORDING.error_label} ${error?.name ?? "Error"}`];
  if (step) lines.push(`${WORDING.step_label} ${step}`);
  lines.push(WORDING.see_logs);
  return workerAlert(kind, lines.join("\n"));
}

// How long an alert of a failed reader's mail, by kind, cause and tenant, is posted once. /login is
// public and the tick retries a reminder every hour, so a persistent fault would otherwise post to
// the operator's webhook on every anonymous POST and every tick. Held per isolate, so a fresh
// isolate posts again, which is at worst one alert more.
// grade A: an hour keeps a standing fault to a post an hour, the pace the tick's own alerts keep,
// and a fault fixed and broken again within it is still in the Worker's logs.
export const MAIL_ALERT_WINDOW_MS = 60 * 60 * 1000;

// `allow(key)` is true the first time `key` is asked in a window of `windowMs`, false after, until
// the window passes; the window counts from the post it allowed, so a persistent fault posts once
// per window. `reset()` forgets every key.
export function createThrottle(windowMs, now = () => Date.now()) {
  const posted = new Map();
  return {
    allow(key) {
      const at = now();
      for (const [held, since] of posted) if (at - since >= windowMs) posted.delete(held);
      if (posted.has(key)) return false;
      posted.set(key, at);
      return true;
    },
    reset: () => posted.clear(),
  };
}

// The one throttle of reader's-mail alerts in this isolate (hosted.js `mailAlert`).
export const mailAlertThrottle = createThrottle(MAIL_ALERT_WINDOW_MS);

// The Worker's own alert that a reader's mail of `kind` (a key of `mail_kinds` in hosted_alerts.json)
// was not sent, for `cause`, `unset` or `send_failed`. The kind and the cause only: the recipient,
// the link and its token are not in it, and the binding's code is in the Worker's logs.
export const mailFailureAlert = (kind, cause) =>
  workerAlert(
    "mail_failed",
    [`${WORDING.mail_kind_label} ${WORDING.mail_kinds[kind]}`, `${WORDING.mail_cause_label} ${WORDING.mail_causes[cause]}`, WORDING.mail_see_logs].join("\n"),
  );

// What the operator's alert names for a mail's `tenant`: its id, or a label while no tenant is known
// (an address invited with no tenant yet, or a send that never reached the registry).
export const mailTenant = (tenant) => tenant ?? WORDING.mail_no_tenant;

// What `work(signal)` answers, or a throw once `ms` have passed: `signal` aborts then, and the
// answer is not waited for even if `work` ignores it.
async function within(ms, work) {
  const controller = new AbortController();
  let timer;
  const expired = new Promise((_, reject) => {
    timer = setTimeout(() => {
      const error = new Error(`no answer within ${ms} ms`);
      controller.abort(error);
      reject(error);
    }, ms);
  });
  try {
    return await Promise.race([work(controller.signal), expired]);
  } finally {
    clearTimeout(timer);
  }
}

// Post one alert about `tenant` to the operator's webhook, and leave one line in the Worker's logs,
// sent or not, within ALERT_TIMEOUT_MS. Never throws, so a caller's own failure stands. Answers
// `{ sent, status }`, the status the gateway answers its container with. The registry's run queue
// calls this for a run it failed or lost (tenant_registry.js), as the gateway and the run object do.
export async function alertOperator(env, tenant, alert) {
  const webhook = env[OPERATOR_WEBHOOK];
  const notSent = (reason, status) => {
    console.log("operator alert not sent", { tenant, subject: alert.subject, reason });
    return { sent: false, status };
  };
  if (!webhook) return notSent(`${OPERATOR_WEBHOOK} is not set`, 503);
  let response;
  try {
    response = await within(ALERT_TIMEOUT_MS, async (signal) => {
      const answered = await fetch(webhook, {
        method: "POST",
        headers: { "content-type": "application/json" },
        // No mention in an error's text may ping anyone.
        body: JSON.stringify({ content: operatorMessage(tenant, alert), allowed_mentions: { parse: [] } }),
        signal,
      });
      await answered.body?.cancel();
      return answered;
    });
  } catch (error) {
    // The webhook's URL is its credential: no error text that could quote it is logged as is.
    return notSent(String(error?.message ?? error).replaceAll(webhook, "<webhook>"), 502);
  }
  // Not retried, and a 429 is not paced: a dropped alert keeps this line (ADR-0035).
  if (!response.ok) return notSent(`HTTP ${response.status}`, 502);
  console.log("operator alert sent", { tenant, subject: alert.subject });
  return { sent: true, status: 202 };
}

export class OperatorAlertGateway extends WorkerEntrypoint {
  async fetch(request) {
    const parts = new URL(request.url).pathname.split("/").filter(Boolean);
    if (request.method !== "POST" || parts.length !== 3 || parts[0] !== "t" || parts[2] !== "alert") {
      return answer(403, { error: "this gateway answers only POST /t/<tenant>/alert" });
    }
    // A gateway registered without a tenant is a wiring fault, never a gateway for every tenant.
    const tenant = this.ctx.props?.tenant;
    if (!tenant || parts[1] !== tenant) return answer(403, { error: `tenant ${parts[1]} is not this run's` });
    let alert;
    try {
      alert = await request.json();
    } catch (error) {
      return answer(400, { error: `the body is not JSON: ${error}` });
    }
    if (typeof alert?.subject !== "string" || typeof alert?.body !== "string") {
      return answer(400, { error: "the body must be {subject, body}" });
    }
    // Before the webhook: the run has reported why it ended whether or not the post lands, since
    // the Worker's own alert about its stop would go to the same webhook.
    if (ENDING_KINDS.has(alert.kind)) await this.#recordEnding(tenant, alert.kind);
    const { sent, status } = await alertOperator(this.env, tenant, alert);
    return sent ? answer(status, { sent }) : answer(status, { error: "the operator's alert was not sent" });
  }

  // Tells the tenant's run object that this start reported its end (TenantContainer.alertReported).
  async #recordEnding(tenant, kind) {
    try {
      await this.env.TENANT_RUN.getByName(tenant, { locationHint: LOCATION_HINT }).alertReported(kind);
    } catch (error) {
      console.log("operator alert not recorded", { tenant, kind, reason: String(error?.message ?? error) });
    }
  }
}
