// The hosted Worker, `cyris-hosted` (wrangler.hosted.toml): many tenants' digests,
// each run against the tenant's own SQLite Durable Object. A separate deployment from the
// default Worker in index.js, which shares no binding, class or route with it.
// docs/decisions/0028-one-sqlite-durable-object-per-hosted-tenant.md.
//
// It serves the operator's routes behind Access, each tenant's pages to that tenant's signed-in
// readers, and the sign-in that mails them a link (hosted_router.js, hosted_site.js,
// hosted_login.js, ADR-0033), or with Google or Claude once a mailed link bound it (ADR-0103,
// ADR-0105), whose first
// use by an address invited with no tenant makes that reader's tenant and sends them through the
// onboarding wizard (hosted_onboarding.js, ADR-0064),
// and runs the hourly tick for every tenant: each tenant's RSS poll
// into its own buffer (tenant_buffer.js), then its run, queued in the registry, when one is due
// by the registry's schedule (run_queue.js). Its email() handler takes each tenant's newsletters
// at the tenant's random address into the tenant's own object (hosted_inbound.js). A run's alerts
// reach the operator through OperatorAlertGateway (hosted_alerts.js), its AI spend reaches the
// registry through SpendGateway (hosted_spend.js), and its model and embedding calls reach the
// provider through ModelGateway (hosted_model.js), which adds the Worker's key, so its container
// holds none (ADR-0055). The tenant list is the operator's registry (tenant_registry.js). A reader
// exports their data, signs out everywhere and asks for their own deletion, which the tick does
// once its grace period is up (hosted_account.js, ADR-0061). A reader's own AI tool reads their
// digest at the reader host's /mcp with the tenant's MCP token, which the operator issues
// (hosted_mcp.js, ADR-0067), and a tool that takes only OAuth does the same there by a grant its
// reader approved while signed in (hosted_oauth.js, ADR-0084).
import { env } from "cloudflare:workers";
import HOSTED_SCHEMA_SQL from "../../../src/cyris/adapters/store/hosted_schema.sql";
import SCHEMA_SQL from "../../../src/cyris/adapters/store/schema.sql";
import FEED_CATALOG from "../../../src/cyris/onboarding_feeds.json";
import STARTING_VALUES from "../../../src/cyris/settings_starting_values.json";
import { accessKeys } from "./access_keys.js";
import { alertOperator, failureAlert, mailAlertThrottle, mailFailureAlert, mailTenant, waitlistAlert } from "./hosted_alerts.js";
import WORDING from "./hosted_alerts.json";
import { createAccountLinks, createMailer, deletionMail, finishErase, pendingPage, settleDeletion, settleTestAccount } from "./hosted_account.js";
import { injectFeedback } from "./hosted_feedback.js";
import { MCP_FORWARDING_FLAG, flagOn } from "./hosted_flags.js";
import { inboxAddress } from "./hosted_inbox.js";
import { READER_HOST, ownHosts } from "./hosted_hosts.js";
import { backupAll, backupHours, dailyBackup, lastExport, restoreExport } from "./hosted_backup.js";
import { checkIssues } from "./hosted_issues.js";
import { dailyReadingCopy } from "./hosted_reading_export.js";
import { CLAUDE, GOOGLE } from "./hosted_identity.js";
import { claudeClient, claudeLinkStart, createLinkedMail, createSignIn, googleClient, googleLinkStart, loginTurnstile, waitlistUrl } from "./hosted_login.js";
import SEED from "./hosted_seed.json";
import { receiveInbound } from "./hosted_inbound.js";
import { heldSecrets } from "./hosted_model.js";
import { awaitingOnboarding, handleOnboarding } from "./hosted_onboarding.js";
import { receivesIssueMail } from "./hosted_issue_mail.js";
import { handleTour } from "./hosted_tour.js";
import { handleHostedRequest } from "./hosted_router.js";
import { MCP_LIMIT } from "./hosted_mcp.js";
import { OAUTH_LIMIT, OAUTH_RESOURCE_PATHS, grantTenant, oauthServer } from "./hosted_oauth.js";
import { CATALOGS } from "./hosted_settings.js";
import { COUNTED_SOURCES, interfaceCatalogTag } from "./hosted_settings_rules.js";
import { handleSharedSettings } from "./hosted_shared_settings.js";
import { createSitePage } from "./hosted_site.js";
import { addNewsletterSource, seedSchedule, seedTenant, startSettings, tenantReport, writeSchedule } from "./hosted_seed.js";
import { HOSTED_INBOUND_DOMAIN, HOSTED_LANDING_HOST, HOSTED_WORKER_NAME } from "./router.js";
import { ANALYTICS_TOKEN, workerTraffic } from "./cf_analytics.js";
import { CATCH_UP, registrySchedule } from "./run_queue.js";
import { HOSTED_TIMES, planTick } from "./schedule.js";
import { answerQuery, tenantDb, tenantRows } from "./tenant_db.js";
import { failedStep } from "./tenant_migrations.js";
import { tenantRegistry } from "./tenant_registry.js";
import { ACTIVE, DELETED, PENDING_DELETION } from "./tenant_status.js";

export { OperatorAlertGateway } from "./hosted_alerts.js";
export { ArticlePageGateway } from "./hosted_article_pages.js";
export { TenantContainer } from "./hosted_container.js";
export { ModelGateway } from "./hosted_model.js";
export { SpendGateway } from "./hosted_spend.js";
export { TenantDb, TenantDbGateway } from "./tenant_db.js";
export { TenantRegistry } from "./tenant_registry.js";

// The UTC hours a seeded tenant's default digest hour is spread over: all but the backup's.
export const HOURS_A_RUN_MAY_START = Array.from({ length: 24 }, (_, hour) => hour).filter((hour) => !backupHours().includes(hour));

// The registry's schedule copied into the tenant's own settings (hosted_seed.js), when it has one.
async function copySchedule(tenant) {
  const schedule = registrySchedule(await tenantRegistry(env).tenant(tenant));
  return schedule ? writeSchedule({ db: tenantDb(env, tenant), schedule }) : false;
}

// Empties a deleted tenant's own object and marks it so in the registry: until the mark is set,
// the tick erases it again (`finishErase`, ADR-0061). Answers the tables it held.
async function eraseTenant(tenant) {
  const { tables } = await tenantDb(env, tenant).erase();
  await tenantRegistry(env).tenantErased(tenant);
  return tables;
}

// The registry first: once it holds the tenant as deleted, no run, poll, mail or reader reaches
// its object, which is then emptied. R2 is left alone (ADR-0059). The operator's delete route
// deletes this way; the tick's end of a reader's grace period (ADR-0061) empties the object the
// same way once the registry has decided and deleted.
async function deleteTenant(tenant) {
  const answer = await tenantRegistry(env).deleteTenant(tenant);
  if (answer.refused) return answer;
  const tables = await eraseTenant(tenant);
  return { ...answer, tables, last_export: await lastExport(env, tenant) };
}

// The catalog `tenant`'s interface language reaches (ADR-0102): its `interface.language`, and while
// that is empty or unsaved its `digest.output_language`, as the container's `_ui_language` words its
// pages. It words the account pages and mails, /authorize, the signed-in chrome of /help, /privacy
// and /terms, the settings and tour pages and the /mcp tools and layers; an issue's mail and content
// keep the issue's own language, and the sign-in and invitation pages stay English (ADR-0033).
// English for a tenant whose settings cannot be read.
async function tenantInterfaceLanguage(tenant) {
  const stored = await Promise.resolve()
    .then(() => tenantDb(env, tenant).settings(["interface.language", "digest.output_language"]))
    .catch(() => null);
  return interfaceCatalogTag(stored, Object.keys(CATALOGS));
}

// The IANA zone of `tenant`'s schedule, which the feedback mail's time is written in, or null for a
// tenant with none or a registry that cannot be read (the mail then says UTC).
async function tenantTimeZone(tenant) {
  const row = await Promise.resolve()
    .then(() => tenantRegistry(env).tenant(tenant))
    .catch(() => null);
  return row?.timezone || null;
}

// The settings a new tenant starts with, [key, value] pairs (hosted_seed.js `startSettings`).
const START_SETTINGS = Object.entries(startSettings(STARTING_VALUES, SEED));

// A reader's tenant, set up at each sign-in as its onboarding needs it: both schemas, its steps
// recorded and its starting settings, each written only where the tenant holds none, and, when the
// registry holds no schedule for it, the seed's one hour spread by its id, in UTC (`seedSchedule`,
// ADR-0042), so onboarding's zone and hours each have the other to keep. A tenant the first sign-in
// made gets them once; any later sign-in, or one of the operator's seeded tenants, keeps what it has
// (TenantDb.provision, ADR-0064). The tick queues no run for it while it has no source. A setup that
// fails is logged, and the reader's next sign-in tries again; the sign-in itself still goes through.
async function setUpTenant({ tenant, created }) {
  if (created) console.log("tenant made at its reader's first sign-in", { tenant });
  try {
    await tenantDb(env, tenant).provision(START_SETTINGS);
    if (!registrySchedule(await tenantRegistry(env).tenant(tenant))) {
      const answer = await tenantRegistry(env).setSchedule(tenant, seedSchedule(SEED, tenant, HOURS_A_RUN_MAY_START));
      if (answer.refused) throw new Error(answer.refused);
    }
    await copySchedule(tenant);
  } catch (error) {
    console.error("tenant not set up:", { tenant, error: String(error?.message ?? error) });
  }
}

// The account mails go through the Email Service binding, from the sign-in's sender, with links
// on the reader host (hosted_account.js). A mail that fails is told to the operator, the post handed
// to `defer`, the invocation's waitUntil or the tick's own list of what it waits on.
const accountMailer = (defer) =>
  createMailer({
    mail: env.MAIL,
    from: env.CYRIS_HOSTED_MAIL_FROM,
    domain: env[READER_HOST],
    alert: mailAlert(defer),
  });

// `alert(kind, tenant, cause)` for createSignIn and createMailer: one alert through `alertOperator`,
// which never throws, handed to `defer` so it does not delay the mail's answer. The same kind,
// cause and tenant post once per MAIL_ALERT_WINDOW_MS (hosted_alerts.js): `/login` is public and
// the tick retries a failed reminder, so a standing fault would otherwise post on every one.
const mailAlert = (defer) => (kind, tenant, cause) => {
  if (!mailAlertThrottle.allow(JSON.stringify([kind, cause, tenant ?? null]))) return;
  defer(alertOperator(env, mailTenant(tenant), mailFailureAlert(kind, cause)));
};

// One poll of `tenant`'s buffer through `call`, which counts it, and what it did; a failed one is
// logged, told to the operator and answers its error. A poll refused for a migration step that
// failed is told as that step (tenant_db.js), which every poll after it is refused for too, so
// the operator hears of it each hour until it runs (ADR-0070).
async function pollTenant(tenant, call = (what) => what) {
  try {
    const polled = await call(tenantDb(env, tenant).pollRss({ ownHosts: ownHosts(env) }));
    console.log("rss poll", { tenant, ...pollMeasure(polled) });
    return { tenant, ...polled };
  } catch (error) {
    console.log("rss poll failed", { tenant, error: String(error?.message ?? error) });
    const step = failedStep(error);
    await alertOperator(env, tenant, step ? failureAlert("migration_failed", "migration", error, step) : failureAlert("poll_failed", "poll", error));
    return { tenant, error: String(error?.message ?? error) };
  }
}

// One tenant's poll in counts: its feeds, the feed requests it made, what they held, what it wrote.
const pollMeasure = (polled) => ({
  feeds: polled.feeds,
  fetches: polled.fetches,
  entries: polled.entries,
  fresh: polled.fresh,
  written: polled.written,
  failed_feeds: polled.failures.length,
  skipped_feeds: polled.skipped ?? 0,
  content_cleared: polled.contentCleared ?? 0,
});

// The tick's own measurement, one log line for the operator to read beside the invocation's CPU
// time in Workers Logs (docs/hosted-tenants.md): how many tenants it polled and how many polls
// failed; `queued`, the runs it queued; `object_calls`, the Durable Object calls the tick made itself (the registry, each
// tenant's poll, its digest_runs read and its queued run), which are the tick's own subrequests if
// Cloudflare counts them as such; `feed_fetches`, the feed requests the tenants' polls made, each
// in that tenant's object's invocation; and its wall time.
function tickMeasure(tick, tenants) {
  const polled = tick.polls.filter((poll) => !poll.error);
  const sum = (key) => polled.reduce((total, poll) => total + poll[key], 0);
  return {
    tenants: tenants.length,
    polled: polled.length,
    failed_polls: tick.polls.length - polled.length,
    queued: tick.queued,
    feeds: sum("feeds"),
    feed_fetches: sum("fetches"),
    max_tenant_fetches: Math.max(0, ...polled.map((poll) => poll.fetches)),
    written: sum("written"),
    object_calls: tick.calls,
    wall_ms: Date.now() - tick.started,
  };
}

// One memo of each tenant's type size per isolate, as module scope holds it.
const sitePage = createSitePage(env);

const hosted = {
  async fetch(request, _env, ctx) {
    const registry = () => tenantRegistry(env);
    // The schedule a reader saves goes through the registry, as the operator's does, never as a
    // settings row of the tenant's; it names no run cap, so the operator's is kept.
    const readerSchedule = (tenant) => async (schedule) => {
      const answer = await registry().setSchedule(tenant, schedule);
      if (!answer.refused) await copySchedule(tenant);
      return answer;
    };
    // The reader's newsletter address as their Inbox reads it, written on the inbound domain
    // router.js grades; unset, the inbox names no address (ADR-0062). The tour's demo Inbox reads
    // the same (ADR-0100).
    const inbox = (tenant) => ({ address: () => registry().inboundAddress(tenant), domain: env[HOSTED_INBOUND_DOMAIN] });
    // Whether the MCP forwarding tool, and its line on the consent card, are open to the tenant
    // (ADR-0124): Flagship's answer for its id, false with no Flagship binding.
    const forwarding = (tenant) => flagOn(env, MCP_FORWARDING_FLAG, { tenantId: tenant });
    // OAuth for /mcp, null without the OAUTH_KV binding, which leaves every route as it was
    // (ADR-0084). Whether a grant still opens its tenant is the registry's, read on every request.
    const oauth = oauthServer(env);
    const oauthGrant = oauth && {
      challenge: oauth.challenge,
      grant: (token) =>
        grantTenant(token, {
          validate: (presented) => oauth.authorization.validateToken(oauth.resource, presented, env),
          connection: (tenant, stamp) => registry().connectionStatus(tenant, stamp),
        }),
    };
    // The sign-in mail goes through the Email Service binding, from the operator's sender, with
    // links on the reader host: never the request's own Host.
    const signIn = createSignIn({
      issue: (email, codeHash, options) => registry().issueSignIn(email, codeHash, options),
      mail: env.MAIL,
      from: env.CYRIS_HOSTED_MAIL_FROM,
      domain: env[READER_HOST],
      authorize: oauth !== null,
      alert: mailAlert((post) => ctx.waitUntil(post)),
    });
    const send = accountMailer((post) => ctx.waitUntil(post));
    // Google on the reader host, only while both of the Worker's Google secrets are set (ADR-0103).
    // The settings page's Google and Claude rows and the sign-in's two providers are one flow, run
    // once for each client (hosted_login.js).
    const google = googleClient(env, { domain: env[READER_HOST], fetch: (...args) => fetch(...args) });
    // Claude likewise, with its own two secrets (ADR-0105).
    const claude = claudeClient(env, { domain: env[READER_HOST], fetch: (...args) => fetch(...args) });
    // The email form's bot check, only while both of the Worker's two settings for it are set (hosted_login.js).
    const turnstile = loginTurnstile(env, { domain: env[READER_HOST], fetch: (...args) => fetch(...args) });
    const askLink = createAccountLinks({
      issue: (tenant, email, purpose, codeHash) => registry().issueAccountLink(tenant, email, purpose, codeHash),
      send,
    });
    // A session's account writes on its settings page: a link mailed to its own address, in its
    // tenant's catalog, the sign-out of all devices, and the disconnect of every AI tool.
    const account = (tenant, session) => ({
      ask: async (purpose) => askLink(tenant, session.email, purpose, await tenantInterfaceLanguage(tenant)),
      signOutAll: () => registry().signOutEverywhere(tenant),
      disconnectTools: () => registry().disconnectTools(tenant),
    });
    return handleHostedRequest(request, env, {
      accessKeys: accessKeys(env.CYRIS_ACCESS_TEAM_DOMAIN),
      recordAccess: (access) => registry().recordAccess(access),
      audit: (tenant) => registry().audit(tenant),
      register: (tenant, status) => tenantRegistry(env).register(tenant, { status }),
      tenant: (tenant) => tenantRegistry(env).tenant(tenant),
      // The seed writes the registry's schedule when it has one. A tenant it has none for is
      // given the seed's (`seedSchedule`: one hour spread by its id, in UTC), in the registry and
      // then its copy, so a tenant seeded is ticked from then on without all of them sharing an
      // hour (ADR-0042); the operator's schedule route replaces it.
      seed: async (tenant) => {
        const held = registrySchedule(await registry().tenant(tenant));
        const schedule = held ?? seedSchedule(SEED, tenant, HOURS_A_RUN_MAY_START);
        const seeded = await seedTenant({
          db: tenantDb(env, tenant),
          tenant,
          schemaSql: SCHEMA_SQL,
          hostedSchemaSql: HOSTED_SCHEMA_SQL,
          startingValues: STARTING_VALUES,
          seed: SEED,
          catalog: FEED_CATALOG,
          schedule,
        });
        if (!held) {
          const answer = await registry().setSchedule(tenant, schedule);
          if (answer.refused) return { ...seeded, refused: answer.refused };
        }
        await copySchedule(tenant);
        return { ...seeded, schedule: registrySchedule(await registry().tenant(tenant)) };
      },
      schedule: async (tenant, schedule) => {
        const answer = await tenantRegistry(env).setSchedule(tenant, schedule);
        if (answer.refused) return answer;
        return { tenant: answer.tenant, settings: await copySchedule(tenant) };
      },
      report: async (tenant) => ({
        ...(await tenantReport({ db: tenantDb(env, tenant), tenant })),
        runs: await tenantRegistry(env).runs(tenant),
        spend: await tenantRegistry(env).budget(tenant),
      }),
      setBudget: (tenant, usd) => registry().setBudget(tenant, usd),
      spend: (month) => registry().spend({ month }),
      tenantCount: () => registry().tenantCount(),
      query: (tenant, request) => answerQuery(tenantDb(env, tenant), request),
      queueRun: (tenant, issue) => tenantRegistry(env).queueRun(tenant, issue),
      poll: (tenant) => pollTenant(tenant),
      inboundAddress: (tenant) => tenantRegistry(env).inboundAddress(tenant),
      rotateAddress: (tenant) => tenantRegistry(env).rotateInboundAddress(tenant),
      revokeAddress: (tenant) => tenantRegistry(env).revokeInboundAddress(tenant),
      addNewsletterSource: (tenant, params) => addNewsletterSource({ db: tenantDb(env, tenant), params }),
      page: sitePage,
      // A provider's key is ready on the shared page when the operator set it on this Worker, whose
      // model gateway adds it to a run's calls; no container is handed it (ADR-0055).
      sharedSettings: (request, tenant, path, { voteToken, formToken, session, sessionHash = "" } = {}) =>
        handleSharedSettings(request, {
          path,
          backupHours: backupHours(),
          voteToken,
          formToken,
          account: session ? account(tenant, session) : null,
          inbox: inbox(tenant),
          // The reader's own MCP token (ADR-0067): issued only to an active tenant, while its
          // session is live, and replacing one only when the page asked to.
          // The session's Google row: whether an account signs its address in, the way to Google to
          // link one, and its unlinking, all for the session's own address (ADR-0103).
          google:
            google && session ?
              {
                linked: () => registry().identityLinked(sessionHash, GOOGLE),
                start: () => googleLinkStart(google, formToken),
                unlink: () => registry().unlinkIdentities(sessionHash, GOOGLE),
              }
            : null,
          // The same for Claude (ADR-0105).
          claude:
            claude && session ?
              {
                linked: () => registry().identityLinked(sessionHash, CLAUDE),
                start: () => claudeLinkStart(claude, formToken),
                unlink: () => registry().unlinkIdentities(sessionHash, CLAUDE),
                address: session.email,
              }
            : null,
          mcpTokens: {
            held: () => registry().mcpToken(tenant),
            issue: (tokenHash, { replace }) => registry().issueMcpToken(tenant, tokenHash, { activeOnly: true, replace, sessionHash }),
            revoke: () => registry().revokeMcpToken(tenant),
            timeZone: async () => (await registry().tenant(tenant))?.timezone || null,
            log: (what, fields) => console.log(what, { tenant, ...fields }),
          },
          signedInAs: session?.email ?? null,
          pending: session?.status === PENDING_DELETION,
          db: tenantDb(env, tenant),
          registryRow: () => registry().tenant(tenant),
          setSchedule: readerSchedule(tenant),
          secrets: new Set(heldSecrets(env)),
          ownHosts: ownHosts(env),
        }),
      // The onboarding wizard and its routes, over the session's tenant (ADR-0064).
      onboarding: (request, tenant, path, { voteToken, formToken, session } = {}) =>
        handleOnboarding(request, {
          path,
          db: tenantDb(env, tenant),
          tenant,
          registryRow: () => registry().tenant(tenant),
          runs: () => registry().runs(tenant),
          mail: () => receivesIssueMail(env, tenant),
          voteToken,
          formToken,
          pending: session?.status === PENDING_DELETION,
          ownHosts: ownHosts(env),
        }),
      // The tour's demo issue and demo settings page, worded in the session's tenant's catalog
      // (ADR-0093), the settings page's Inbox with the reader's own address (ADR-0100).
      tour: (request, tenant, { session } = {}) =>
        handleTour(request, { db: tenantDb(env, tenant), inbox: inbox(tenant), pending: session?.status === PENDING_DELETION }),
      awaitingOnboarding: async (tenant) => awaitingOnboarding(await tenantDb(env, tenant).sourceList()),
      invite: (tenant, email) => registry().invite(tenant, email),
      inviteAddress: (email) => registry().inviteAddress(email),
      pendingInvites: () => registry().pendingInvites(),
      inactiveMembers: () => registry().inactiveMembers(),
      issueMailReport: () => registry().issueMailReport(),
      revokeInvite: (email) => registry().revokeInvite(email),
      issueTestSignIn: (codeHash) => registry().issueTestSignIn(codeHash),
      testAccounts: () => registry().testAccounts(),
      signUp: () => registry().signUp(),
      setSignUpCap: (cap) => registry().setSignUpCap(cap),
      deniedSignUps: () => registry().deniedSignUps(),
      allowSignUp: (email) => registry().allowSignUp(email),
      revoke: (tenant, email) => registry().revoke(tenant, email),
      members: (tenant) => registry().members(tenant),
      signIn,
      session: (sessionHash) => registry().session(sessionHash),
      voteToken: (sessionHash) => registry().voteToken(sessionHash),
      voteSession: (token) => registry().voteSession(token),
      unsubscribe: (token) => registry().unsubscribe(token),
      voteTokenExpired: (token) => registry().voteTokenExpired(token),
      recordVote: (tenant, vote) => tenantDb(env, tenant).recordVote(vote),
      recordRead: (tenant, read) => tenantDb(env, tenant).recordRead(read),
      sourceReviews: (tenant) => tenantDb(env, tenant).sourceReviews(),
      reviewSource: (tenant, name, review) => tenantDb(env, tenant).setSourceReview(name, review),
      restore: (tenant, { date, from }) => restoreExport(env, { date, from, into: tenant }),
      deletion: async (tenant) => ({
        ...(await registry().deletion(tenant)),
        tables: await tenantDb(env, tenant).tables(),
        last_export: await lastExport(env, tenant),
      }),
      deleteTenant,
      issueMcpToken: (tenant, tokenHash) => registry().issueMcpToken(tenant, tokenHash),
      revokeMcpToken: (tenant) => registry().revokeMcpToken(tenant),
      // The MCP endpoint (ADR-0067): the token's tenant from the registry, then reads of that
      // tenant's object alone, its language and one issue or a search of its issues (ADR-0086), and
      // of the registry its schedule and nothing else of its row (ADR-0068); no container, no model,
      // and two writes: a source added or removed by a token that manages sources (ADR-0076), and the
      // reading row of an issue get_digest answers (ADR-0077). Its calls are limited per tenant by the
      // MCP_LIMIT binding (wrangler.hosted.toml), which counts per Cloudflare location; a Worker
      // without the binding, as in a test, is not limited. While the forwarding flag is on for the
      // tenant, a token that manages sources also reads the tenant's newsletter address, as its
      // Inbox reads it (ADR-0124).
      mcp: {
        tenantFor: (tokenHash) => registry().mcpTenant(tokenHash),
        oauth: oauthGrant,
        // The tenant's own sources and the one write a token that manages them makes (ADR-0076).
        sources: {
          list: (tenant) => tenantDb(env, tenant).sourceList(),
          add: (tenant, items, cap) => tenantDb(env, tenant).addSources(items, cap),
          remove: (tenant, rows) => tenantDb(env, tenant).removeSources(rows),
          ownHosts: () => ownHosts(env),
        },
        limit: async (tenant) => (env[MCP_LIMIT] ? (await env[MCP_LIMIT].limit({ key: tenant })).success : true),
        language: tenantInterfaceLanguage,
        issue: (tenant, which) => tenantDb(env, tenant).digestIssue(which),
        search: (tenant, asked) => tenantDb(env, tenant).searchArticles(asked),
        read: (tenant, issue) => tenantDb(env, tenant).recordMcpReading(issue),
        schedule: async (tenant) => registrySchedule(await registry().tenant(tenant)),
        forwarding,
        address: (tenant) => inboxAddress(inbox(tenant)),
        log: (what, fields) => console.log(what, fields),
      },
      oauth: oauth && {
        serve: (request) => (OAUTH_RESOURCE_PATHS.has(new URL(request.url).pathname) ? oauth.metadata : oauth.authorization).fetch(request, env, ctx),
        api: oauth.authorization.getOAuthApi(env),
        connect: (sessionHash) => registry().connectionStamp(sessionHash),
        // The OAUTH_LIMIT binding (wrangler.hosted.toml), counted per Cloudflare location; a Worker
        // without it, as in a test, is not limited.
        limit: async (key) => (env[OAUTH_LIMIT] ? (await env[OAUTH_LIMIT].limit({ key })).success : true),
        language: tenantInterfaceLanguage,
        forwarding,
        log: (what, fields) => console.log(what, fields),
      },
      // The feedback link in the site bar of a page a signed-in reader gets, in the catalog the
      // tenant's own language reaches, and the time it was served in the tenant's time zone
      // (hosted_feedback.js).
      timeZone: tenantTimeZone,
      feedback: async (response, { tenant, email, url, at }) =>
        injectFeedback(response, { tag: await tenantInterfaceLanguage(tenant), email, url, at, timeZone: await tenantTimeZone(tenant) }),
      pendingPage: async (request, tenant, formToken) =>
        pendingPage({ tag: await tenantInterfaceLanguage(tenant), row: await registry().tenant(tenant), formToken }),
      account: {
        redeem: (codeHash, purpose) => registry().redeemAccountLink(codeHash, purpose),
        exportDump: (tenant) => tenantDb(env, tenant).exportDump(),
        language: tenantInterfaceLanguage,
        // The mail that the grace period has started goes to the address that confirmed it.
        deletionStarted: async ({ tenant, email, row }) => {
          const tag = await tenantInterfaceLanguage(tenant);
          return send((domain) => deletionMail({ to: email, tag, domain, row }), { kind: "deletion_pending", tenant });
        },
        waitUntil: (promise) => ctx.waitUntil(promise),
        cancel: (tenant) => registry().cancelDeletion(tenant),
      },
      backup: () => backupAll(env),
      overview: () => registry().overview(),
      traffic: () =>
        workerTraffic({
          accountId: env.CLOUDFLARE_ACCOUNT_ID,
          token: env[ANALYTICS_TOKEN],
          scriptName: env[HOSTED_WORKER_NAME],
          now: new Date(),
          fetch: (...args) => fetch(...args),
        }),
      waitlist: {
        recordAttempt: (ipHash) => registry().recordWaitlistAttempt(ipHash),
        join: (entry) => registry().joinWaitlist(entry),
        // The landing form signs a visitor up while sign-up has room (ADR-0112).
        signUp: () => registry().signUp(),
        signIn,
        notify: (count) => alertOperator(env, WORDING.waitlist_no_tenant, waitlistAlert(count)),
        waitUntil: (promise) => ctx.waitUntil(promise),
      },
      waitlistEntries: () => registry().waitlistEntries(),
      removeWaitlist: (email) => registry().removeWaitlist(email),
      login: {
        signIn,
        waitUntil: (promise) => ctx.waitUntil(promise),
        // The link's tenant, made now for an address invited with no tenant, is set up before the
        // reader is sent on to it; so is the tenant of a sign-in by Google or Claude alone, so a setup that
        // failed is tried again whichever way the reader comes back (ADR-0103).
        // A self sign-up's link opened once sign-up is full makes none, and sets nothing up (ADR-0111).
        redeem: async (codeHash, sessionHash, options) => {
          const redeemed = await registry().redeemSignIn(codeHash, sessionHash, options);
          if (redeemed?.tenant) await setUpTenant(redeemed);
          return redeemed;
        },
        identitySignIn: async (identity, sessionHash) => {
          const opened = await registry().identitySignIn(identity, sessionHash);
          if (opened) await setUpTenant(opened);
          return opened;
        },
        signInLink: (codeHash, options) => registry().signInLink(codeHash, options),
        // Whether sign-up is open and full, and the landing page's waitlist, which /login names
        // while it is (ADR-0111).
        signUp: () => registry().signUp(),
        waitlist: waitlistUrl(env[HOSTED_LANDING_HOST]),
        endSession: (sessionHash) => registry().endSession(sessionHash),
        linkIdentity: (sessionHash, identity) => registry().linkIdentity(sessionHash, identity),
        // The mail that tells an address a Google or a Claude account was newly linked to it, through
        // the sign-in's own binding and sender (ADR-0103, ADR-0105).
        tellLinked: createLinkedMail({
          mail: env.MAIL,
          from: env.CYRIS_HOSTED_MAIL_FROM,
          domain: env[READER_HOST],
          alert: mailAlert((post) => ctx.waitUntil(post)),
        }),
        authorize: oauth !== null,
        google,
        claude,
        turnstile,
      },
    });
  },

  // Every message the catch-all rule routes here: stored in the tenant whose address it came to,
  // or dropped. A paused tenant still takes mail, so pausing loses none; its queue's cap bounds it.
  // A tenant whose deletion is pending takes none: the registry answers its address as no
  // tenant's, so its mail is dropped as an unknown address's is (ADR-0034, ADR-0061).
  async email(message) {
    await receiveInbound(message, {
      tenantFor: (address) => tenantRegistry(env).inboundTenant(address),
      store: (tenant, id, record) => tenantDb(env, tenant).receiveNewsletter(id, record),
    });
  },

  // Each active tenant of the registry first polls its RSS feeds into its own buffer, then asks
  // the registry's schedule whether this is a digest hour, or the tenant's own digest_runs
  // whether a digest hour has none to catch up, and queues that issue's run in the registry,
  // which starts it as a container is free (run_queue.js); a tenant of any other status is
  // neither polled nor ticked, and one with no schedule in the registry, no source or no reader is
  // polled only. The poll
  // comes first so that a run this tick queues reads this hour's entries: they are stamped when
  // the poll starts, before the run's window closes. A poll that fails is logged, and its
  // tenant's run is still queued on what its buffer holds, once a read of its sources finds some.
  // Off a digest hour, a tenant whose
  // digest_runs cannot be read gets no catch-up. One tenant's failure is logged and leaves the
  // others' polls and ticks alone. A tenant whose deletion is pending is neither polled nor
  // ticked: the tick only reminds its reader as the end nears, and deletes it once it is due
  // (`settleDeletion`, ADR-0061). A deleted tenant whose object is not yet known emptied is
  // erased again (`finishErase`). A test reader's tenant is neither polled nor ticked; a test
  // account past its day is deleted (`settleTestAccount`, ADR-0129).
  async scheduled() {
    const tick = { started: Date.now(), calls: 0, polls: [], queued: 0 };
    const call = (what) => {
      tick.calls += 1;
      return what;
    };
    const registry = tenantRegistry(env);
    let rows;
    try {
      rows = await call(registry.tenants({ status: ACTIVE, readers: true, testTenants: false }));
    } catch (error) {
      console.log("tenants not listed", { error: String(error?.message ?? error) });
      await alertOperator(env, WORDING.tick_every_tenant, failureAlert("tick_list_failed", "tick", error));
      throw error;
    }
    const tenants = rows.map((row) => row.id);
    const ticks = await Promise.allSettled(
      rows.map(async (row) => {
        const tenant = row.id;
        const polled = await pollTenant(tenant, call);
        tick.polls.push(polled);
        const waiting = () => console.log("waiting for onboarding: no source, so no run is queued", { tenant });
        // A tenant with no source is waiting for onboarding (ADR-0020): a run would fetch nothing,
        // so none is started for it (ADR-0064).
        if (polled.sources === 0) return waiting();
        // A tenant with no reader, such as one whose reader the operator revoked, makes a digest no
        // one can read: it is polled, and its runs wait until a reader is invited to it (ADR-0064).
        if (!row.readers) {
          console.log("no reader: polled, no run queued", { tenant });
          return;
        }
        const schedule = registrySchedule(row);
        if (!schedule) {
          console.log("no schedule in the registry; nothing queued", { tenant });
          return;
        }
        const read = tenantRows(env, tenant);
        // A poll that failed says nothing of the tenant's sources, so they are read on their own: a
        // tenant with some still runs on what its buffer holds, and one with none, or whose sources
        // cannot be read either, gets no run, as a failed read starts none (ADR-0054).
        if (polled.error) {
          const counted = await call(read(COUNTED_SOURCES, [], "sources"));
          if (!counted) {
            console.log("sources not read after a failed poll; nothing queued", { tenant });
            return;
          }
          if (counted[0].n === 0) return waiting();
        }
        const plan = await planTick({
          env,
          schedule,
          nameDue: true,
          counts: HOSTED_TIMES,
          read: (...args) => call(read(...args)),
          unreadable: null,
        });
        if (!plan) return;
        const { period, date, origin = CATCH_UP } = plan;
        if (origin === CATCH_UP) console.log("catching up a digest hour with no ok run", { tenant, period, date });
        const answer = await call(registry.queueRun(tenant, { period, date, origin }));
        if (answer.refused) console.log("run not queued", { tenant, period, date, origin, reason: answer.refused });
        else tick.queued += 1;
      }),
    );
    await Promise.all(
      ticks.map(async (result, i) => {
        if (result.status !== "rejected") return;
        console.log("tick failed", { tenant: tenants[i], error: String(result.reason) });
        await alertOperator(env, tenants[i], failureAlert("tick_failed", "tick", result.reason));
      }),
    );
    console.log("hosted tick", tickMeasure(tick, tenants));
    await settleDeletions(registry);
  },
};

// Each deleted tenant whose object is not yet known emptied, its erase again; then each tenant
// whose deletion is pending, its reminder, or its deletion once it is due; then each test account
// past its day, its expiry.
async function settleDeletions(registry) {
  const now = new Date();
  const alerts = [];
  const deps = {
    recordAccess: (access) => registry.recordAccess(access),
    deleteDue: (tenant, access) => registry.deleteDueTenant(tenant, access),
    erase: eraseTenant,
    tenant: (tenant) => registry.tenant(tenant),
    members: (tenant) => registry.members(tenant),
    language: tenantInterfaceLanguage,
    send: accountMailer((post) => alerts.push(post)),
    reminded: (tenant) => registry.deletionReminded(tenant),
    expireTest: (email, access) => registry.expireTestAccount(email, access),
  };
  const unerased = (await registry.tenants({ status: DELETED })).filter((row) => !row.erased_at);
  await settleEach(unerased, "unfinished erase", (row) => finishErase(row, deps));
  await settleEach(await registry.tenants({ status: PENDING_DELETION }), "pending deletion", (row) => settleDeletion(row, now, deps));
  const expired = (await registry.expiredTestAccounts()).map((account) => ({ ...account, id: account.tenant_id ?? account.email }));
  await settleEach(expired, "test account expiry", (row) => settleTestAccount(row, deps));
  // The alerts of reminders that were not sent; alertOperator never throws, so none fails this.
  await Promise.allSettled(alerts);
}

// `settle(row)` for each of `rows`, one after another, what it did logged as `what`. One tenant's
// failure is logged and leaves the others alone.
async function settleEach(rows, what, settle) {
  for (const row of rows) {
    try {
      const settled = await settle(row);
      if (Object.keys(settled).length > 1) console.log(what, settled);
    } catch (error) {
      console.log(`${what} failed`, { tenant: row.id, error: String(error?.message ?? error) });
    }
  }
}

// The handlers above, with the hourly tick followed by the daily backup or, later that day, its
// check (hosted_backup.js): after the tick, so no poll or queued run waits on it, and even when
// the tick threw. A backup that throws is logged, so the tick's own failure is what the invocation
// reports. The daily copy of the day's readings to R2 (hosted_reading_export.js) follows the backup
// at the same hour, and the daily check that each tenant's issues came out (hosted_issues.js) follows
// that; each that throws is logged the same way.
export default {
  ...hosted,
  async scheduled(controller, ctx) {
    const at = new Date(controller?.scheduledTime ?? Date.now());
    try {
      await hosted.scheduled(controller, ctx);
    } finally {
      await dailyBackup(env, { now: at }).catch((error) => {
        console.log("hosted backup failed", { error: String(error?.message ?? error) });
      });
      await dailyReadingCopy(env, { now: at }).catch((error) => {
        console.log("hosted reading copy failed", { error: String(error?.message ?? error) });
      });
      await checkIssues(env, { now: at }).catch((error) => {
        console.log("hosted issue check failed", { error: String(error?.message ?? error) });
      });
    }
  },
};
