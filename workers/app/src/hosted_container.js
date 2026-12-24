// A hosted tenant's run container: one Durable Object per tenant, named by the tenant's id,
// whose container reaches that tenant's database and nothing else.
// docs/decisions/0028-one-sqlite-durable-object-per-hosted-tenant.md.

import { DurableObject } from "cloudflare:workers";
import { Lifecycle, NO_INSTANCE } from "./container.js";
import { OPS_HOST, alertOperator, workerAlert } from "./hosted_alerts.js";
import { PAGES_HOST } from "./hosted_article_pages.js";
import { RUN_NO_INTERNET_FLAG, flagOn } from "./hosted_flags.js";
import { READER_HOST } from "./hosted_hosts.js";
import { sendIssueMail } from "./hosted_issue_mail.js";
import { MODEL_HOST, missingModelKey, missingModelKeyFix } from "./hosted_model.js";
import { SPEND_HOST } from "./hosted_spend.js";
import { DONE } from "./run_queue.js";
import { DB_HOST, TENANT } from "./tenant_db.js";
import { tenantRegistry } from "./tenant_registry.js";
import { ACTIVE } from "./tenant_status.js";

// As index.js's run instance: the run exits when its pass ends, so this only caps a hung one.
// The run queue's lease (`RUN_LEASE_MS` in run_queue.js) outlasts it.
export const RUN_INACTIVITY_TIMEOUT_MS = 900_000;

// Tenants share the container application's max_instances, and a start made while every
// instance is held is refused for about 10 s after a destroy() (ADR-0028). The backoff is the
// probe's; 90 s outlasts that release several times over and keeps one tenant's failed start
// from holding a manual run's request for minutes.
// grade A: 90 s outlasts the instance release the probe measured several times over (ADR-0028).
export const START_RETRY = { maxWaitMs: 90_000, backoffMs: [1_000, 2_000, 4_000, 8_000, 10_000] };

// The run object's storage key for the alert kind a run reported its end with (ADR-0035): set by
// OperatorAlertGateway, cleared before every start, read when the container stops abnormally.
export const REPORTED = "reported";

// Its key for the alert the object sent itself about a start's abnormal stop: the run that start
// ran, set once the alert is done, cleared before every start. With REPORTED, what `endTold`
// answers the run queue, whose lease end would otherwise tell the operator again of a stop whose
// report never reached it. It names its run because a stop's alert can end after the next start.
export const TOLD = "told";

// Its key for the run of the registry's queue this start runs, `{ id, attempt }` (`startRun`): set
// before every start, read by a restarted object that adopts the container. A stop is reported
// with the run its start ran, so a report heard late ends that run and never a later one.
export const RUN = "run";

// What a run container started with no internet of its own is told (ADR-0118): its article pages
// go through its page gateway, and the entrypoint's egress probe is not sent. `NO_INTERNET_ENV_VAR`
// in src/cyris/adapters/fetch/article_page.py names the same variable; tests/test_hosted_config.py
// holds the two together.
export const NO_INTERNET_ENV = "CYRIS_RUN_NO_INTERNET";

// Whether `a` and `b` name the same run of the queue, and the same start of it.
const sameRun = (a, b) => Boolean(a && b && a.id === b.id && a.attempt === b.attempt);

// The environment a tenant's run container starts with. The tenant id comes from the object's
// own name, and `members` are the addresses on its invite list, the reader's own: mail the
// tenant's address gets from one is a forward, read for the sender it quotes (ADR-0050). Pages
// publishing is off whatever the image defaults to: a hosted run stores its pages in the tenant's
// own object (bootstrap wires that whatever this says). Without the reader host a run would have
// no link to give, so it is not started.
// It holds no secret of the Worker's: no model key and no Cloudflare token. Its model and embedding
// calls go through the model gateway, which adds the Worker's own (hosted_model.js, ADR-0055), and
// without what a model call is sent with (the model's key, or the AI Gateway's token and account
// when one is named, and under a Gemini policy the gateway itself, ADR-0123) every one of them
// would be refused, so it is not started either.
export function hostedContainerEnv(env, tenant, members = []) {
  if (!env[READER_HOST]) throw new Error(`${READER_HOST} is not set; set it in wrangler.hosted.toml's vars`);
  for (const name of missingModelKey(env)) throw new Error(`${name} is not set; ${missingModelKeyFix(name)}`);
  return {
    CYRIS_ROLE: "run",
    CYRIS_STORE_BACKEND: "d1",
    CYRIS_STORE_TENANT_ID: tenant,
    CYRIS_STORE_MEMBER_ADDRESSES: members.join(","),
    [READER_HOST]: env[READER_HOST],
    CYRIS_PROMOTE_PUBLISH_ENABLED: "false",
  };
}

export class TenantContainer extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    // The object's name is the tenant (hosted.js addresses it as TENANT_RUN.getByName(tenant)),
    // so nothing a caller passes can point this container at another tenant's database.
    this.tenant = ctx.id.name;
    this.lifecycle = new Lifecycle(ctx, RUN_INACTIVITY_TIMEOUT_MS, {
      // Every gateway answers only this tenant; registered before every start(). The second
      // carries the run's alerts to the operator (hosted_alerts.js), the third its AI allowance
      // and spend to the registry (hosted_spend.js), the fourth its model and embedding calls,
      // keyed by the Worker (hosted_model.js). A start with no internet of its own adds a fifth, its
      // article pages (hosted_article_pages.js, ADR-0118). A new start has reported nothing yet, so
      // the last one's record goes first.
      intercept: async (run, { enableInternet }) => {
        await ctx.storage.delete(REPORTED);
        await ctx.storage.delete(TOLD);
        if (run) await ctx.storage.put(RUN, run);
        else await ctx.storage.delete(RUN);
        const props = { tenant: this.tenant };
        await ctx.container.interceptOutboundHttp(DB_HOST, ctx.exports.TenantDbGateway({ props }));
        await ctx.container.interceptOutboundHttp(OPS_HOST, ctx.exports.OperatorAlertGateway({ props }));
        await ctx.container.interceptOutboundHttp(SPEND_HOST, ctx.exports.SpendGateway({ props }));
        await ctx.container.interceptOutboundHttp(MODEL_HOST, ctx.exports.ModelGateway({ props: await this.#modelProps() }));
        if (!enableInternet) await ctx.container.interceptOutboundHttp(PAGES_HOST, ctx.exports.ArticlePageGateway({ props }));
      },
      startRetry: START_RETRY,
      // The run queue's slot is held until the registry hears the container stop (run_queue.js):
      // a start that looked granted and then stopped with NO_INSTANCE goes back in the queue. The
      // report names the run its start ran, which alone it can end. A run it records as done has
      // its issue mailed to the tenant's readers once the report is in, so the mail never holds
      // the slot or the run's record, and its outcome is only logged (ADR-0081).
      onStop: async (stopped, run) => {
        const ended = await tenantRegistry(this.env).runEnded(this.tenant, { ...stopped, run });
        if (ended?.state === DONE) await sendIssueMail(this.env, this.tenant, ended);
      },
      // Every tenant's container lines share one stream, as its run's own lines do.
      logFields: { tenant: this.tenant },
      // Before onStop (container.js): the stop report can free this tenant for its next queued
      // start, whose intercept clears the record this reads. Its alert is bounded by
      // ALERT_TIMEOUT_MS, so the report waits on the webhook no longer than that.
      onAbnormalStop: (error, run) => this.#stoppedUnreported(error, run),
    });
    if (ctx.container.running) {
      void ctx.blockConcurrencyWhile(async () => this.lifecycle.adopt(await ctx.storage.get(RUN)));
    }
  }

  // One run of this tenant's digest: `period` names it, as POST /run?period= does, and `date`,
  // checked by the caller, names the issue's date. The registry's run queue, the one caller,
  // names both, so a run that waited past its hour still makes its issue (ADR-0032), and `run`,
  // `{ id, attempt }`, the row and start this is, which its stop report names. `catchUp`, set only
  // for the queue's catch-up of a digest hour with no ok run, tells the run to finish an issue a
  // cut run saved rather than make it again (CYRIS_RUN_CATCH_UP, docker/entrypoint.sh).
  // Only an active tenant of the registry is started, whoever asks: the queue asks the registry
  // first, and this asks again so no other path can start an unregistered one.
  // A start that throws is rethrown, and is the run queue's to tell: the queue holds every start it
  // makes, puts a no-instance start back in the queue and tells the operator once it ends the run
  // (run_queue.js), so the 90 s give-up of a start it will try again alerts nobody. This object
  // tells the operator itself only when the registry cannot say it holds the start, as when it
  // cannot be read, since then nothing else will. A tenant the registry does not hold as active is
  // a refusal, not a failed run, and alerts nobody.
  async startRun({ period, date, run, catchUp = false } = {}) {
    if (!TENANT.test(this.tenant ?? "")) throw new Error(`not a tenant's run container: ${this.tenant}`);
    let registered;
    let members;
    try {
      registered = await tenantRegistry(this.env).tenant(this.tenant);
      members = (await tenantRegistry(this.env).members(this.tenant)).map((member) => member.email);
    } catch (error) {
      await this.#couldNotStart(error, period, date);
      throw error;
    }
    if (registered?.status !== ACTIVE) {
      const status = registered?.status ?? "unregistered";
      throw new Error(`tenant ${this.tenant} is not an active registered tenant: ${status}`);
    }
    try {
      const envVars = hostedContainerEnv(this.env, this.tenant, members);
      if (period) envVars.CYRIS_RUN_PERIOD = period;
      if (date) envVars.CYRIS_RUN_DATE = date;
      if (catchUp) envVars.CYRIS_RUN_CATCH_UP = "1";
      // Asked at every start, so the flag's audience reaches the next run with no deploy (ADR-0118).
      // flagOn never throws, and answers false whenever it cannot say true: the container as it was.
      const closed = await flagOn(this.env, RUN_NO_INTERNET_FLAG, { tenantId: this.tenant });
      if (closed) envVars[NO_INTERNET_ENV] = "1";
      const named = run ? { id: run.id, attempt: run.attempt } : undefined;
      return { started: await this.lifecycle.start(envVars, named, { enableInternet: !closed }), tenant: this.tenant };
    } catch (error) {
      await this.#couldNotStart(error, period, date);
      throw error;
    }
  }

  // RPC from OperatorAlertGateway: this start's run sent an alert that ends it (ENDING_KINDS).
  async alertReported(kind) {
    await this.ctx.storage.put(REPORTED, kind);
  }

  // RPC from the registry, when a held run's lease runs out with no stop report: whether the
  // operator has heard how `run`'s start, `{ id, attempt }`, ended, from the run's own alert while
  // that start is still this object's last, or from the object's alert about that start's stop.
  async endTold(run) {
    const last = sameRun(await this.ctx.storage.get(RUN), run);
    if (last && (await this.ctx.storage.get(REPORTED))) return true;
    return sameRun(await this.ctx.storage.get(TOLD), run);
  }

  // The model gateway's props for this start: this tenant, and `spent` when its month is already
  // spent as the start is made, so a container that ignores its own ledger's answer still gets no
  // call keyed (ADR-0055). Read once per start, as the run reads its ledger (ADR-0038): a run that
  // passes its allowance part-way keeps its calls and finishes. A registry that cannot say leaves
  // the gateway open, as the ledger fails open, and the run's own ledger then tells the operator.
  async #modelProps() {
    try {
      const month = await tenantRegistry(this.env).budget(this.tenant);
      return month?.spent ? { tenant: this.tenant, spent: true } : { tenant: this.tenant };
    } catch (error) {
      console.log("ai allowance unread; model gateway open", { tenant: this.tenant, reason: String(error?.message ?? error) });
      return { tenant: this.tenant };
    }
  }

  async #couldNotStart(error, period, date) {
    if (await this.#queueHolds()) return;
    const run = [period && `period=${period}`, date && `date=${date}`].filter(Boolean).join(" ");
    const detail = `${run ? `${run}\n` : ""}${String(error?.message ?? error)}`;
    await alertOperator(this.env, this.tenant, workerAlert("start_failed", detail));
  }

  // Whether the registry's run queue holds this tenant's start, and so tells the operator how it
  // ends; false when the registry cannot say, so the operator is told here rather than not at all.
  async #queueHolds() {
    try {
      return Boolean(await tenantRegistry(this.env).heldRun(this.tenant));
    } catch {
      return false;
    }
  }

  // A container that exited non-zero or was killed (OOM, SIGKILL, the inactivity cap's SIGTERM)
  // tells the operator, unless its run already sent an alert that ends it: that alert said why,
  // and this one would only repeat it. A stop with no container instance, of a run the queue
  // holds, is the queue's: its stop report puts the run back in the queue. Never throws: it runs
  // in the monitor's waitUntil. `run` is the run the stopped start ran, which TOLD names.
  async #stoppedUnreported(error, run) {
    try {
      const reported = await this.ctx.storage.get(REPORTED);
      if (reported) return;
      if (NO_INSTANCE.test(String(error)) && (await this.#queueHolds())) return;
      const detail = `exitCode=${error?.exitCode ?? "unknown"} ${String(error?.message ?? error)}`;
      await alertOperator(this.env, this.tenant, workerAlert("stopped", detail));
      if (run) await this.ctx.storage.put(TOLD, run);
    } catch (failure) {
      console.log("operator alert not sent", { tenant: this.tenant, reason: String(failure?.message ?? failure) });
    }
  }
}
