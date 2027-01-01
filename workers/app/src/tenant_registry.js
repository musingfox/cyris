// The operator's registry: one SQLite Durable Object that holds what belongs to the hosted
// deployment rather than to any one tenant. Why one object and not KV or D1:
// docs/decisions/0030-the-operator-registry-is-one-sqlite-durable-object.md.
//
// Only the hosted Worker reaches it, through its REGISTRY binding (wrangler.hosted.toml). No
// tenant's run container does: it holds no binding, and the only Worker code it can reach is
// TenantDbGateway (tenant_db.js) and OperatorAlertGateway (hosted_alerts.js), which each answer
// one tenant and never name this object, and SpendGateway (hosted_spend.js), which answers one
// tenant's allowance and adds to its spend here and does nothing else.

import { DurableObject } from "cloudflare:workers";
import {
  MONTHLY_AI_BUDGET_COLUMN,
  SPEND_COLUMNS,
  SPEND_REPORTS_SCHEMA,
  SPEND_REPORT_IDS_KEPT_MS,
  SPEND_ROLLUP_SCHEMA,
  addSpend,
  checkBudget,
  checkSpend,
  monthSpend,
  spendMonth,
  spendReport,
} from "./ai_budget.js";
import { alertOperator, workerAlert } from "./hosted_alerts.js";
import { AUDIT_DAY_MS, AUDIT_KEPT_DAYS, AUDIT_SCHEMA, auditLog, recordAccess } from "./hosted_audit.js";
import LEGAL from "./hosted_legal.json";
import RESERVED_IDS from "./hosted_reserved_ids.json";
import { SHORT_RETENTION } from "./hosted_identity.js";
import { inactiveMembers, signInDate } from "./hosted_inactive.js";
import { PERIODS } from "./schedule.js";
import { dumpObject } from "./sqlite_dump.js";
import {
  ACCOUNT_DELETE,
  ACCOUNT_PURPOSES,
  SESSION_TTL_MS,
  SIGN_IN_ADDRESS_CAP,
  SIGN_IN_DAY_MS,
  SIGN_IN_GAP_MS,
  SIGN_IN_HOUR_MS,
  SIGN_IN_TENANT_DAILY_CAP,
  INVITE_TTL_MS,
  SIGN_IN_TTL_MS,
  VOTE_TOKEN_TTL_MS,
  isEmail,
  newToken,
  normalEmail,
  sameText,
} from "./hosted_session.js";
import { BASE32, randomAddress } from "./inbound_address.js";
import {
  DEFAULT_DAILY_RUN_CAP,
  DEFAULT_MAX_DIGEST_TIMES,
  LOST,
  RUNS_SCHEMA,
  checkSchedule,
  dispatchRuns,
  endRun,
  expireLeases,
  heldRun,
  monthRuns,
  nextPassAt,
  queueRun,
  recentRuns,
  startsAsCatchUp,
  tenantRun,
} from "./run_queue.js";
import { firstIssueKey, scheduleNow } from "./first_issue_key.js";
import { issueMailReason } from "./issue_mail_record.js";
import { TEST_ADDRESSES, TEST_TENANT_IDS, monthlyCost, onTime, runHealth, userCounts } from "./ops_overview.js";
import { TENANT, tenantRows } from "./tenant_db.js";
import { ACTIVE, DELETED, PENDING_DELETION, TENANT_STATUSES } from "./tenant_status.js";
import {
  WAITLIST_DAILY_CAP,
  WAITLIST_IP_HOURLY_CAP,
  WAITLIST_MAX_ENTRIES,
  WAITLIST_RATE_DAY_MS,
  WAITLIST_RATE_HOUR_MS,
  normalizeLanguage,
  normalizeNote,
} from "./hosted_waitlist.js";

export { REGISTRY_NAME, tenantRegistry } from "./tenant_db.js";

// The registry's own tables: not schema.sql, which is a tenant's. `tenants` is the tenant list,
// and a tenant's schedule is the registry's, never its own database's, which its run container
// can rewrite (ADR-0032): `digest_times`, its digest hours as a JSON list, and `timezone`,
// the zone they are hours of; neither is set until the operator's schedule route or the seed
// sets both. `max_digest_times` is how many digest hours it may have, one unless the operator
// allows two (ADR-0042), and `daily_run_cap` the most runs it may start in 24 hours. The run queue's `runs`
// (run_queue.js) holds every hosted run. `inbound_addresses.address` is a newsletter address's
// random local part (inbound_address.js); a revoked address is deleted, so a row is an address
// that takes mail. The sign-in (ADR-0033) has four: `members`, the operator's invite list, one
// tenant per address and one address per tenant (ADR-0060); `invites`, each single-use sign-in
// link, the operator's invitation and every later one alike, keyed by its token's SHA-256 in
// `code` and never by the token; `sessions`, keyed the same way; and `sign_in_asks`, each link a
// reader asked for at /login, kept a day so the caps on asking can count it. `pending_members` is
// each address the operator invited with no tenant yet (`inviteAddress`): its first sign-in makes
// its tenant, binds it there in `members` and deletes its row (ADR-0064); until then its links in
// `invites` name no tenant, and its asks in `sign_in_asks` are kept under NO_TENANT. A link a
// reader asked for with an address on no list, while sign-up was open (ADR-0111), names no tenant
// either and has `invites.self_sign_up` 1; its address is put in no list until its first sign-in
// makes its tenant, and its asks are kept under NO_TENANT too. `sign_up` is the operator's one row
// of sign-up state: `cap`, the most tenants not deleted that a self sign-up may bring the registry
// to, 0 or no row for sign-up closed (`signUp`). `sign_up_denied` is each address the operator
// took off the service, by `revoke` or `revokeInvite`, with when: a self sign-up from it is issued
// no link, so a revoked reader cannot come back by asking, until the operator invites it again or
// removes it (`allowSignUp`). A reader's own deletion adds none. `members.issue_mail_off_at` is when the
// reader turned the hosted issue mail off from the mail's own unsubscribe link (ADR-0125), null while it is on; it is
// here and never in the tenant's database, which its run container can write, and a revoke deletes the row with it, so
// an address invited again starts with the mail on. `vote_key` is the one key that signs a vote
// token (ADR-0039) and an unsubscribe token (ADR-0125), each under its own purpose string, made on first use and never
// read outside this object. `spend_rollup` is each
// tenant's AI spend per UTC month, which its runs report through SpendGateway (hosted_spend.js),
// and `tenants.monthly_ai_budget_usd` the allowance a run is checked against as it starts
// (ai_budget.js, ADR-0038). `audit_log` is the operator's audit log, one row for each operator
// request that reached tenant data (hosted_audit.js, ADR-0056). A reader's own deletion in its
// grace period is four columns of `tenants`: when it was asked for, when it is due, the status to
// give back if it is cancelled, and when its reminder was mailed (ADR-0061). `tenants.erased_at`
// is when a deleted tenant's own object was known emptied; until it is set, the tick erases that
// object again (ADR-0061). `account_links` is each link a reader asked for to confirm a deletion
// or download an export, keyed by its token's SHA-256 as `invites` is, bound to its purpose, its
// tenant and the address it was mailed to, and kept a day so the cap on asking can count it.
// `mcp_tokens` is each tenant's one bearer for its MCP endpoint (hosted_mcp.js, ADR-0067), keyed by
// its tenant and holding the token's SHA-256 and whether it manages sources (ADR-0076), never the
// token: the operator's route hands the token out once, as it is made. `connection_stamps` is the
// random value every OAuth grant of a tenant carries (ADR-0088), made at the first Allow that finds
// none; deleting it ends them all. It is no credential: knowing it opens nothing. `issue_mails` is
// the delivery record of a hosted issue's mail (ADR-0099), one row for each tenant, date and
// period: `state` is `claimed` from the claim that precedes the first send, then `sent` when one
// address accepted the mail or `failed` when none did; `reason` is null or one of a fixed list of
// error codes or `other`; `attempts` counts the claims. It holds no address, no mail and no message
// id, so a deleted tenant's rows are kept as its `runs` are. `identities` is each outside account a
// reader signs in with, `provider` (`google` or `claude`) and its `subject` (the provider's `sub`),
// bound to `email`, the address of the mailed link it was first used with (ADR-0103, ADR-0105): never
// the address the provider names, which is not read. Its rows go with the member's row of that
// address. A Claude row also goes when its tenant's reader confirms a deletion, and is left out of
// the registry's backup export (ADR-0105). `test_accounts` marks each address the Worker made for a
// test reader (`issueTestSignIn`, ADR-0128): `tenant_id` is null until its first sign-in makes its
// tenant, and the row outlives that tenant's deletion. That table alone says what a test tenant or
// address is: neither counts against the sign-up cap or in the dashboard's figures, and the tick runs
// no test tenant and deletes it TEST_ACCOUNT_TTL_MS after it was made (ADR-0129).
export const REGISTRY_SCHEMA = `
CREATE TABLE IF NOT EXISTS tenants (
  id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  digest_times TEXT,
  timezone TEXT,
  daily_run_cap INTEGER NOT NULL DEFAULT ${DEFAULT_DAILY_RUN_CAP},
  max_digest_times INTEGER NOT NULL DEFAULT ${DEFAULT_MAX_DIGEST_TIMES},
  monthly_ai_budget_usd ${MONTHLY_AI_BUDGET_COLUMN},
  deletion_requested_at TEXT,
  deletion_due_at TEXT,
  status_before_deletion TEXT,
  deletion_reminded_at TEXT,
  erased_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
  code TEXT PRIMARY KEY,
  email TEXT NOT NULL,
  tenant_id TEXT,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT,
  self_sign_up INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sign_up (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  cap INTEGER NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sign_up_denied (
  email TEXT PRIMARY KEY,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL,
  email TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_tenant ON sessions(tenant_id);
CREATE INDEX IF NOT EXISTS idx_sessions_email ON sessions(email);
CREATE INDEX IF NOT EXISTS idx_invites_email ON invites(email);
CREATE TABLE IF NOT EXISTS members (
  email TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_members_tenant ON members(tenant_id);
CREATE TABLE IF NOT EXISTS pending_members (
  email TEXT PRIMARY KEY,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS test_accounts (
  email TEXT PRIMARY KEY,
  tenant_id TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sign_in_asks (
  email TEXT NOT NULL,
  tenant_id TEXT NOT NULL,
  asked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sign_in_asks_asked ON sign_in_asks(asked_at);
CREATE TABLE IF NOT EXISTS account_links (
  code TEXT PRIMARY KEY,
  purpose TEXT NOT NULL,
  tenant_id TEXT NOT NULL,
  email TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_account_links_tenant ON account_links(tenant_id, created_at);
CREATE TABLE IF NOT EXISTS vote_key (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inbound_addresses (
  address TEXT PRIMARY KEY,
  tenant_id TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inbound_addresses_tenant ON inbound_addresses(tenant_id);
CREATE TABLE IF NOT EXISTS waitlist (
  email TEXT PRIMARY KEY,
  note TEXT NOT NULL DEFAULT '',
  language TEXT NOT NULL DEFAULT 'en',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS waitlist_attempts (
  ip_hash TEXT NOT NULL,
  at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_waitlist_attempts_at ON waitlist_attempts(at);
CREATE INDEX IF NOT EXISTS idx_waitlist_attempts_ip ON waitlist_attempts(ip_hash, at);
CREATE TABLE IF NOT EXISTS mcp_tokens (
  tenant_id TEXT PRIMARY KEY,
  token_hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  manages_sources INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS connection_stamps (
  tenant_id TEXT PRIMARY KEY,
  stamp TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identities (
  provider TEXT NOT NULL,
  subject TEXT NOT NULL,
  email TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (provider, subject)
);
CREATE INDEX IF NOT EXISTS idx_identities_email ON identities(email);
${SPEND_ROLLUP_SCHEMA}
${SPEND_REPORTS_SCHEMA}
CREATE TABLE IF NOT EXISTS issue_mails (
  tenant_id TEXT NOT NULL,
  date TEXT NOT NULL,
  period TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('claimed', 'sent', 'failed')),
  reason TEXT,
  attempts INTEGER NOT NULL,
  claimed_at TEXT NOT NULL,
  ended_at TEXT,
  PRIMARY KEY (tenant_id, date, period)
);
${RUNS_SCHEMA}
${AUDIT_SCHEMA}`;

// A reader's own deletion in its grace period (ADR-0061): none set unless the tenant is
// `pending_deletion`, and cleared when it is cancelled.
const DELETION_COLUMNS = ["deletion_requested_at", "deletion_due_at", "status_before_deletion", "deletion_reminded_at"];

// The columns a registry created before them lacks, added in place: each is additive and has a
// default, so a check of the table's own columns is the whole migration (ADR-0032). An entry may
// name a fourth element, a function of the registry's SQL and the start's time that runs once,
// right after its column is added and never again.
const ADDED_COLUMNS = [
  ["tenants", "timezone", "TEXT"],
  ["tenants", "daily_run_cap", `INTEGER NOT NULL DEFAULT ${DEFAULT_DAILY_RUN_CAP}`],
  ["tenants", "max_digest_times", `INTEGER NOT NULL DEFAULT ${DEFAULT_MAX_DIGEST_TIMES}`],
  ...SPEND_COLUMNS,
  ...DELETION_COLUMNS.map((column) => ["tenants", column, "TEXT"]),
  ["tenants", "erased_at", "TEXT"],
  // The lost run a queued run retries (run_queue.js `expireLeases`); null on every other row.
  ["runs", "retry_of", "INTEGER"],
  // Only a token made after ADR-0076 manages sources: a row from before it keeps the default 0.
  ["mcp_tokens", "manages_sources", "INTEGER NOT NULL DEFAULT 0"],
  // The UTC date, YYYY-MM-DD, of the member's last sign-in (`#openSession`); null until one. No default,
  // since a fixed date would stamp every later invitation too: the members there already are
  // stamped with the day the column is added, when the policy's count of inactive months starts.
  [
    "members",
    "last_sign_in_on",
    "TEXT",
    (sql, now) => sql.exec("UPDATE members SET last_sign_in_on = ?", signInDate(now)),
  ],
  // Every link from before ADR-0111 was the operator's invitation or a listed address's ask.
  ["invites", "self_sign_up", "INTEGER NOT NULL DEFAULT 0"],
  // When the reader turned the hosted issue mail off (ADR-0125): null is on, which every member from before it is.
  ["members", "issue_mail_off_at", "TEXT"],
];

const TENANT_COLUMNS =
  "id, status, digest_times, timezone, daily_run_cap, max_digest_times, monthly_ai_budget_usd, " +
  `${DELETION_COLUMNS.join(", ")}, erased_at, created_at, updated_at`;
const TENANT_INSERT = "INSERT INTO tenants (id, status, created_at, updated_at) VALUES (?, ?, ?, ?)";
// A status named sets it; none named adds an absent tenant as active and leaves a present one alone.
const TENANT_UPSERT =
  `${TENANT_INSERT} ON CONFLICT(id) DO UPDATE SET status = excluded.status, updated_at = excluded.updated_at`;
const TENANT_ADD = `${TENANT_INSERT} ON CONFLICT(id) DO NOTHING`;
// A cap or a maximum of null keeps the tenant's own: re-scheduling its hours never resets its
// spend limit or the digest times it is allowed.
const TENANT_SCHEDULE =
  "UPDATE tenants SET digest_times = ?, timezone = ?, daily_run_cap = COALESCE(?, daily_run_cap), " +
  "max_digest_times = COALESCE(?, max_digest_times), updated_at = ? WHERE id = ?";
// Whether a run's issue was made since it started, for a run whose lease ran out (expireLeases).
const MADE_SINCE =
  "SELECT 1 AS made FROM digest_runs WHERE period = ? AND status = 'ok' AND dry_run = 0 AND finished_at >= ? LIMIT 1";

// A tenant's sign-in links, ?1 the tenant: those it issued, and any to one of its members'
// addresses, so they are found before its members are deleted.
const INVITES_OF = "tenant_id = ?1 OR email IN (SELECT email FROM members WHERE tenant_id = ?1)";
// The outside accounts bound to a tenant's members, ?1 the tenant, found before its members are
// deleted: an identity names an address, not a tenant.
const IDENTITIES_OF = "email IN (SELECT email FROM members WHERE tenant_id = ?1)";
// The providers of SHORT_RETENTION as `?2, ?3, ...`, for the identity rows a reader's confirmed
// deletion removes at once, and the same as a list of values, for the dump that leaves them out.
const SHORT_RETENTION_MARKS = SHORT_RETENTION.map((_, i) => `?${i + 2}`).join(", ");

// An address's tenant, only while the registry holds that tenant and its deletion is not pending:
// a pending tenant keeps its address, so a cancel gives it back, but takes no mail (ADR-0061).
const INBOUND_TENANT =
  "SELECT a.tenant_id FROM inbound_addresses a JOIN tenants t ON t.id = a.tenant_id WHERE a.address = ? AND t.status != ?";

// The time a row is written at, as the container's stores write it (seconds, UTC offset). Every
// stamp has this one shape, so comparing two as text compares the times.
const stamp = (now) => `${now.toISOString().slice(0, 19)}+00:00`;
const after = (now, ms) => stamp(new Date(now.getTime() + ms));
const DAY_MS = 24 * 60 * 60 * 1000;

// A new tenant's id: 12 characters of lowercase base32 (inbound_address.js BASE32), 60 random
// bits, which the first sign-in of an address the operator invited with no tenant takes
// (ADR-0064). It is a name in the operator's routes, logs and backups, not a credential: no URL a
// reader sees names a tenant (ADR-0029).
// grade A: short enough for the operator to type, and 60 bits make a repeat, which the registry
// refuses anyway, as good as never (ADR-0064).
export const TENANT_ID_LENGTH = 12;

// How many ids a first sign-in draws before it gives up: each is checked against every id the
// registry ever held and the reserved ones, and at 60 bits a second draw is already a curiosity.
// grade A: a bound on a loop that a real registry never repeats (ADR-0064).
const TENANT_ID_TRIES = 8;

// The domain of every test reader's address (`issueTestSignIn`, ADR-0128).
// grade A: `.invalid` is reserved and never resolves (RFC 6761), so no mail reaches such an address
// and none of them can be a person's.
export const TEST_ACCOUNT_DOMAIN = "test.cyris.invalid";

// How long after it was made a test account is kept; the first tick past that deletes it.
// grade A: the owner's decision of 2027-01-01, a day: far past any test's run, and short enough that
// test tenants do not pile up (ADR-0129).
export const TEST_ACCOUNT_TTL_MS = 24 * 60 * 60 * 1000;

// A fresh tenant id, drawn from `random` alone, as crypto.getRandomValues fills a byte array (a
// test passes its own): no address, name or time goes into it. Each byte's low five bits pick one
// character, every character as likely as another since 256 is a multiple of 32. It matches TENANT
// and starts and ends with a letter or a digit, as `refuseTenantId` asks.
export function newTenantId(random = (bytes) => crypto.getRandomValues(bytes)) {
  const bytes = random(new Uint8Array(TENANT_ID_LENGTH));
  return Array.from(bytes, (byte) => BASE32[byte & 31]).join("");
}

// What `sign_in_asks.tenant_id` holds for an ask of an address invited with no tenant yet; its
// first sign-in moves them to the tenant it makes. No tenant id is empty.
const NO_TENANT = "";

// Why `id` may not be registered, or null. TENANT is the shape of a name the tenant's objects
// can take; a new tenant must also start and end with a letter or a digit, as a host label
// does, and take no reserved word (hosted_reserved_ids.json).
export function refuseTenantId(id) {
  if (typeof id !== "string" || !TENANT.test(id)) return `a tenant id matches ${TENANT}: ${id}`;
  if (id.startsWith("-") || id.endsWith("-")) return `a tenant id starts and ends with a letter or a digit: ${id}`;
  if (RESERVED_IDS.reserved.includes(id)) return `${id} is reserved, so no tenant can take it`;
  return null;
}

// A member of a registered tenant: the address and the tenant the operator invited it to.
const MEMBER_SQL =
  "SELECT m.email, m.tenant_id, m.created_at FROM members m JOIN tenants t ON t.id = m.tenant_id WHERE m.email = ?";
// A live session, only while its address is still a member of its tenant and the tenant is
// registered: removing either ends the session at its next request, before any row is deleted.
// Its tenant's status comes with it, so a tenant whose deletion is pending is served only the
// page that cancels it (ADR-0061).
const SESSION_SQL =
  "SELECT s.tenant_id, s.email, s.expires_at, t.status FROM sessions s " +
  "JOIN members m ON m.email = s.email AND m.tenant_id = s.tenant_id " +
  "JOIN tenants t ON t.id = s.tenant_id WHERE s.token_hash = ? AND s.expires_at > ?";

export class TenantRegistry extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    // Every statement is CREATE ... IF NOT EXISTS, so this is a no-op on every start but the first.
    ctx.storage.sql.exec(REGISTRY_SCHEMA);
    for (const [table, column, type, once] of ADDED_COLUMNS) {
      const columns = ctx.storage.sql.exec(`PRAGMA table_info(${table})`).toArray().map((row) => row.name);
      if (columns.includes(column)) continue;
      // One transaction, so a start that dies after the ALTER leaves no column without its one-time
      // fill: the next start sees the column missing and runs both again.
      ctx.storage.transactionSync(() => {
        ctx.storage.sql.exec(`ALTER TABLE ${table} ADD COLUMN ${column} ${type}`);
        if (once) once(ctx.storage.sql, new Date());
      });
    }
    // A waitlist entry is deleted once its address is invited or signs up (the privacy policy's
    // retention). Rows left by a registry from before that: removed here, and a no-op once none match.
    ctx.storage.sql.exec(
      "DELETE FROM waitlist WHERE email IN (SELECT email FROM members UNION SELECT email FROM pending_members)",
    );
  }

  // The registry's tables as one gzip dump (sqlite_dump.js), for the daily backup
  // (hosted_backup.js), every row of them but the Claude identities (ADR-0105) and the waitlist's
  // rate-limit rows. No route loads one back: the registry makes its own tables as it starts.
  // `maxBytes` lowers the size it is refused above, as a test does.
  exportDump({ maxBytes } = {}) {
    // Two things are left out, and the dump's trailer counts each. The identity rows of
    // SHORT_RETENTION's providers (ADR-0105). And every row of `waitlist_attempts`, the unsalted
    // hash of each waitlist submitter's IP: the privacy policy keeps it one day, and a backup
    // would keep it the 30 days the backups are.
    const marks = SHORT_RETENTION.map(() => "?").join(", ");
    const leaveOut = {
      identities: { where: `provider IN (${marks})`, params: [...SHORT_RETENTION] },
      waitlist_attempts: { where: "1", params: [] },
    };
    return dumpObject(this.ctx, { maxBytes, leaveOut });
  }

  // The operator's audit log (hosted_audit.js, ADR-0056). Records `access`, `{identity, tenant,
  // from, method, path, sql}`, stamped `now`, after clearing records past AUDIT_KEPT_DAYS; answers
  // `{recorded}`, its id, or `{refused}`, writing nothing. No method changes or deletes a record.
  recordAccess(access, { now = new Date() } = {}) {
    const keptFrom = stamp(new Date(now.getTime() - AUDIT_KEPT_DAYS * AUDIT_DAY_MS));
    return recordAccess(this.ctx.storage.sql, access, stamp(now), keptFrom);
  }

  // `tenant`'s records and those that reached every tenant, oldest first: the operator's list.
  audit(tenant) {
    return auditLog(this.ctx.storage.sql, tenant);
  }

  // The registered tenants in id order, every one or only those with `status`; with `readers`, the
  // tick's, each also says how many readers it has, its members (ADR-0060). With `testTenants` false,
  // the tick's and its daily check's, no test tenant (ADR-0129).
  tenants({ status, readers = false, testTenants = true } = {}) {
    const sql = this.ctx.storage.sql;
    const columns = readers
      ? `${TENANT_COLUMNS}, (SELECT count(*) FROM members m WHERE m.tenant_id = tenants.id) AS readers`
      : TENANT_COLUMNS;
    const where = [status && "status = ?", !testTenants && `id NOT IN (${TEST_TENANT_IDS})`].filter(Boolean);
    const filter = where.length ? ` WHERE ${where.join(" AND ")}` : "";
    const rows = sql.exec(`SELECT ${columns} FROM tenants${filter} ORDER BY id`, ...(status ? [status] : []));
    return rows.toArray().map((row) => ({ ...row }));
  }

  // How many tenants are not deleted, test tenants included: what `GET /hosted/build` answers.
  tenantCount() {
    return this.ctx.storage.sql.exec("SELECT count(*) AS n FROM tenants WHERE status != ?", DELETED).one().n;
  }

  // Whether `id` is a test reader's tenant (ADR-0129).
  isTestTenant(id) {
    return this.ctx.storage.sql.exec("SELECT 1 AS held FROM test_accounts WHERE tenant_id = ?", id).toArray().length > 0;
  }

  // The operator's test accounts, oldest first, `{email, tenant_id, created_at, status}`: the tenant's
  // id and status are null before the first sign-in.
  testAccounts() {
    return this.ctx.storage.sql
      .exec(
        "SELECT a.email, a.tenant_id, a.created_at, t.status FROM test_accounts a " +
          "LEFT JOIN tenants t ON t.id = a.tenant_id ORDER BY a.created_at, a.email",
      )
      .toArray()
      .map((row) => ({ ...row }));
  }

  // The test accounts made more than TEST_ACCOUNT_TTL_MS before `now` that are still to be expired:
  // one whose tenant is deleted is done, its row kept (ADR-0128).
  expiredTestAccounts({ now = new Date() } = {}) {
    const madeBefore = stamp(new Date(now.getTime() - TEST_ACCOUNT_TTL_MS));
    return this.testAccounts().filter((account) => account.created_at < madeBefore && account.status !== DELETED);
  }

  // The tick's expiry of `email`'s test account, decided and done in one synchronous turn, as
  // `deleteDueTenant` is. One with a tenant is deleted as `deleteTenant` does, once `access`, the
  // tick's, is in the audit log (ADR-0056), and answers as it does. One that never signed in holds
  // only an invitation: that, its links and its mark go, answering `{removed}`. `{refused}`, writing
  // nothing, for an account not due and for an access the log refuses.
  expireTestAccount(email, access, { now = new Date() } = {}) {
    const account = this.expiredTestAccounts({ now }).find((one) => one.email === email);
    if (!account) return { refused: `${email} is not a test account past its time` };
    if (account.tenant_id === null) {
      const sql = this.ctx.storage.sql;
      sql.exec("DELETE FROM pending_members WHERE email = ?", email);
      sql.exec("DELETE FROM invites WHERE email = ?", email);
      sql.exec("DELETE FROM test_accounts WHERE email = ?", email);
      return { removed: email };
    }
    const record = this.recordAccess(access, { now });
    if (record.refused) return { refused: `the audit log did not record the deletion: ${record.refused}` };
    return this.deleteTenant(account.tenant_id, { now });
  }

  // One tenant's row, or null when the id is not registered.
  tenant(id) {
    const [row] = this.ctx.storage.sql.exec(`SELECT ${TENANT_COLUMNS} FROM tenants WHERE id = ?`, id).toArray();
    return row ? { ...row } : null;
  }

  // Registers `id` and answers `{tenant}`, its row. With `status`, the tenant gets it whether or
  // not it was registered. Without one, an absent tenant is registered as active and a present
  // one keeps its status, so registering again never resumes a paused tenant. An id
  // `refuseTenantId` refuses, a status outside TENANT_STATUSES, a deleted tenant's id, whose
  // status never changes and which no new tenant takes (ADR-0059), or a status for a tenant whose
  // reader's deletion is pending, which only the reader's cancel or the tick's deletion ends
  // (ADR-0061), writes nothing and answers `{refused}`, the reason: an answer and not a throw, so
  // the caller can tell the operator's mistake from a registry that failed. A tenant it inserts is
  // given its newsletter address in the same turn (ADR-0101); one it already held is not, so a
  // revoked address stays revoked.
  register(id, { status, now = new Date() } = {}) {
    const refused = refuseTenantId(id);
    if (refused) return { refused };
    if (status !== undefined && !TENANT_STATUSES.includes(status)) {
      return { refused: `a tenant's status is one of ${TENANT_STATUSES.join(", ")}, not ${status}` };
    }
    const held = this.tenant(id);
    if (held?.status === DELETED) {
      return { refused: `${id} was deleted, and a deleted tenant's id is never registered again` };
    }
    if (held?.status === PENDING_DELETION && status !== undefined) {
      return { refused: `${id}'s reader asked for its deletion, due ${held.deletion_due_at}; only their cancel ends it` };
    }
    const at = stamp(now);
    if (status === undefined) this.ctx.storage.sql.exec(TENANT_ADD, id, ACTIVE, at, at);
    else this.ctx.storage.sql.exec(TENANT_UPSERT, id, status, at, at);
    if (!held) this.#issueFirstAddress(id, at);
    return { tenant: this.tenant(id) };
  }

  // What deleting `id` would remove from the registry, `{tenant, rows}`: its row, and how many rows
  // of it each table its deletion empties holds. Null for an id the registry does not hold.
  deletion(id) {
    const row = this.tenant(id);
    return row ? { tenant: row, rows: this.#deletable(id) } : null;
  }

  // Deletes every row of `id` that holds a reader's address or lets a reader or a mail in, and its
  // spend report ids, and marks it deleted, for good: no session of it opens again, no address of
  // it takes mail, and the tick, the backup, the run routes and `register` pass it by. Its row, its
  // runs, its `issue_mails`, its `spend_rollup` and its audit records are kept (ADR-0059). So is a
  // test reader's `test_accounts` row, address and all: the Worker made the address and no person
  // holds it (ADR-0128). The
  // statements run in one synchronous turn of the object, which commits them together. Answers `{tenant, deleted}`, its
  // row and how many rows went from each table; a deleted tenant is deleted again with nothing
  // left to go. `{refused, status}` for an id the registry does not hold, and for a tenant with a
  // run starting or running, whose container could still write to the database its deletion empties.
  deleteTenant(id, { now = new Date() } = {}) {
    if (!this.tenant(id)) return { refused: `${id} is not a registered tenant`, status: 404 };
    const sql = this.ctx.storage.sql;
    const held = heldRun(sql, id);
    if (held) return { refused: `${id} has a run ${held.state}; delete it once that run has ended`, status: 409 };
    const deleted = this.#deletable(id);
    sql.exec(`DELETE FROM invites WHERE ${INVITES_OF}`, id);
    sql.exec("DELETE FROM sessions WHERE tenant_id = ?", id);
    sql.exec("DELETE FROM sign_in_asks WHERE tenant_id = ?", id);
    sql.exec("DELETE FROM account_links WHERE tenant_id = ?", id);
    sql.exec("DELETE FROM inbound_addresses WHERE tenant_id = ?", id);
    sql.exec("DELETE FROM spend_reports WHERE tenant_id = ?", id);
    sql.exec("DELETE FROM mcp_tokens WHERE tenant_id = ?", id);
    this.#endConnections(id);
    sql.exec(`DELETE FROM identities WHERE ${IDENTITIES_OF}`, id);
    sql.exec("DELETE FROM members WHERE tenant_id = ?", id);
    sql.exec("UPDATE tenants SET status = ?, updated_at = ? WHERE id = ?", DELETED, stamp(now), id);
    return { tenant: this.tenant(id), deleted };
  }

  // Deletes `id` at the end of its reader's grace period (ADR-0061), as `deleteTenant` does, once
  // `access`, the tick's, is in the audit log (ADR-0056). Whether to is decided here, in the same
  // synchronous turn as the deletion, so a cancel this object accepted first is kept: only while
  // the tenant is still `pending_deletion` and due at `now`. Answers as `deleteTenant` does, or
  // `{refused}`, writing nothing, for a tenant whose deletion is not pending or not yet due, and
  // for an access the log refuses.
  deleteDueTenant(id, access, { now = new Date() } = {}) {
    const row = this.tenant(id);
    if (row?.status !== PENDING_DELETION) return { refused: `${id}'s deletion is not pending` };
    if (row.deletion_due_at > stamp(now)) return { refused: `${id}'s deletion is due ${row.deletion_due_at}` };
    const record = this.recordAccess(access, { now });
    if (record.refused) return { refused: `the audit log did not record the deletion: ${record.refused}` };
    return this.deleteTenant(id, { now });
  }

  // Marks deleted `id`'s own object as emptied (TenantDb.erase), so the tick stops erasing it.
  tenantErased(id, { now = new Date() } = {}) {
    this.ctx.storage.sql.exec("UPDATE tenants SET erased_at = ? WHERE id = ? AND status = ?", stamp(now), id, DELETED);
    return { tenant: this.tenant(id) };
  }

  // How many rows of `id` each table its deletion empties holds.
  #deletable(id) {
    const sql = this.ctx.storage.sql;
    const count = (cursor) => cursor.one().n;
    return {
      invites: count(sql.exec(`SELECT count(*) AS n FROM invites WHERE ${INVITES_OF}`, id)),
      sessions: count(sql.exec("SELECT count(*) AS n FROM sessions WHERE tenant_id = ?", id)),
      sign_in_asks: count(sql.exec("SELECT count(*) AS n FROM sign_in_asks WHERE tenant_id = ?", id)),
      account_links: count(sql.exec("SELECT count(*) AS n FROM account_links WHERE tenant_id = ?", id)),
      inbound_addresses: count(sql.exec("SELECT count(*) AS n FROM inbound_addresses WHERE tenant_id = ?", id)),
      spend_reports: count(sql.exec("SELECT count(*) AS n FROM spend_reports WHERE tenant_id = ?", id)),
      mcp_tokens: count(sql.exec("SELECT count(*) AS n FROM mcp_tokens WHERE tenant_id = ?", id)),
      connection_stamps: count(sql.exec("SELECT count(*) AS n FROM connection_stamps WHERE tenant_id = ?", id)),
      identities: count(sql.exec(`SELECT count(*) AS n FROM identities WHERE ${IDENTITIES_OF}`, id)),
      members: count(sql.exec("SELECT count(*) AS n FROM members WHERE tenant_id = ?", id)),
    };
  }

  // Sets a registered tenant's schedule, `{ times, timeZone, dailyRunCap, maxDigestTimes }`,
  // checked by `checkSchedule` against the maximum named or else the tenant's own, and answers
  // `{tenant}`, its row, or `{refused}`, writing nothing. With no `dailyRunCap` or
  // `maxDigestTimes` the tenant keeps the one it has.
  setSchedule(id, schedule, { now = new Date() } = {}) {
    const row = this.tenant(id);
    if (!row) return { refused: `${id} is not a registered tenant` };
    const checked = checkSchedule(schedule, row.max_digest_times);
    if (checked.refused) return checked;
    const { digestTimes, timeZone, dailyRunCap, maxDigestTimes } = checked.schedule;
    this.ctx.storage.sql.exec(
      TENANT_SCHEDULE,
      JSON.stringify(digestTimes),
      timeZone,
      dailyRunCap,
      maxDigestTimes,
      stamp(now),
      id,
    );
    return { tenant: this.tenant(id) };
  }

  // Queues one run of `id`'s issue `{ period, date, origin }` (run_queue.js `queueRun`) and has
  // the alarm start it as soon as a slot is free. Leases already over are expired first, so an
  // issue whose stop report never came is queued again rather than refused as live. With `after`, the
  // tenant's newest run when a reader started their first issue, in the one turn that would queue it:
  // refused as `overtaken` once a later run was queued, whatever became of it, and as `stale` once the
  // first issue's key is another.
  async queueRun(id, issue, { now = new Date() } = {}) {
    const told = [];
    const requeued = await expireLeases(this.ctx.storage.sql, now.getTime(), this.#finished, this.#tell(told));
    const answer = this.#outdated(id, issue, now) ?? queueRun(this.ctx.storage.sql, this.tenant(id), issue, now.getTime());
    await this.#arm(now.getTime(), Boolean(answer.queued || requeued));
    await Promise.all(told);
    return answer;
  }

  #outdated(id, { period, date, after }, now) {
    if (after === undefined) return null;
    if (this.runs(id).some((run) => run.id > after)) return { refused: `${id} has had a run since`, code: "overtaken" };
    const held = scheduleNow(this.tenant(id), now);
    const key = held && firstIssueKey(held.local, held.times);
    if (key?.period === period && key.date === date) return null;
    return { refused: `${id}'s first issue is no longer the ${period} of ${date}`, code: "stale" };
  }

  // `id`'s container stopped, `{ exitCode, reason, run }` as its monitor saw it: the held run its
  // start ran, `run`, ends or goes back in the queue, and the alarm hands the freed slot on.
  async runEnded(id, outcome, { now = new Date() } = {}) {
    const told = [];
    const run = endRun(this.ctx.storage.sql, id, outcome, now.getTime(), this.#tell(told));
    await this.#arm(now.getTime(), true);
    await Promise.all(told);
    return run;
  }

  // Claims `id`'s issue `{ date, period }` for its mail, in one synchronous turn, and answers
  // whether the caller may send: true with no row (a `claimed` one is made) or after a `failed`
  // one (back to `claimed`, one more attempt), false for a `claimed` or a `sent` one. A claim never
  // expires (ADR-0099).
  claimIssueMail(id, { date, period }, { now = new Date() } = {}) {
    const sql = this.ctx.storage.sql;
    const [row] = sql.exec("SELECT state FROM issue_mails WHERE tenant_id = ? AND date = ? AND period = ?", id, date, period).toArray();
    if (!row) {
      sql.exec(
        "INSERT INTO issue_mails (tenant_id, date, period, state, attempts, claimed_at) VALUES (?, ?, ?, 'claimed', 1, ?)",
        id, date, period, stamp(now),
      );
      return true;
    }
    if (row.state !== "failed") return false;
    sql.exec(
      "UPDATE issue_mails SET state = 'claimed', reason = NULL, ended_at = NULL, attempts = attempts + 1, claimed_at = ? " +
        "WHERE tenant_id = ? AND date = ? AND period = ?",
      stamp(now), id, date, period,
    );
    return true;
  }

  // Records the end of the send `claimIssueMail` granted: `sent` when `accepted` addresses took the
  // mail, `failed` when none did. `reason` is the first error's code as the record's list keeps it
  // (`other` for a value off it), null when no send failed. Only a `claimed` row is ended.
  endIssueMail(id, { date, period }, { accepted, reason = null }, { now = new Date() } = {}) {
    const stored = reason === null || reason === undefined ? null : issueMailReason(reason);
    this.ctx.storage.sql.exec(
      "UPDATE issue_mails SET state = ?, reason = ?, ended_at = ? " +
        "WHERE tenant_id = ? AND date = ? AND period = ? AND state = 'claimed'",
      accepted > 0 ? "sent" : "failed", stored, stamp(now), id, date, period,
    );
  }

  // `id`'s run the queue holds, starting or running, or null: the tenant's run object asks before
  // it alerts, since a held run's start and its no-instance stop are this queue's to tell.
  heldRun(id) {
    return heldRun(this.ctx.storage.sql, id);
  }

  // `id`'s most recent runs, newest first.
  runs(id) {
    return recentRuns(this.ctx.storage.sql, id);
  }

  // One pass of the run queue, then the next: a minute on while a run waits, and at the earliest
  // held run's lease end (run_queue.js `nextPassAt`). A catch-up's start, and a lost run's retry's,
  // says it is one (`startsAsCatchUp`).
  async alarm() {
    const told = [];
    const start = (run) =>
      tenantRun(this.env, run.tenant_id).startRun({
        period: run.period,
        date: run.date,
        run: { id: run.id, attempt: run.attempts },
        ...(startsAsCatchUp(run) ? { catchUp: true } : {}),
      });
    await dispatchRuns(this.ctx.storage.sql, start, { finished: this.#finished, tell: this.#tell(told) });
    await this.#arm(Date.now(), false);
    await Promise.all(told);
  }

  // Sets the alarm for now when `immediate`, else for `nextPassAt`, unless one is already set
  // sooner; nothing when no run waits or is held.
  async #arm(nowMs, immediate) {
    const at = immediate ? nowMs : nextPassAt(this.ctx.storage.sql, nowMs);
    if (at === null) return;
    const set = await this.ctx.storage.getAlarm();
    if (set === null || set > at) await this.ctx.storage.setAlarm(at);
  }

  // The run queue's `tell`: each run it ends as failed or lost is told to the operator once,
  // through alertOperator, which names the tenant; the alerts go out once the queue's rows are
  // written, and `told` collects them for the caller to await.
  #tell(told) {
    return (run, cause) => told.push(this.#alertEnded(run, cause));
  }

  // One alert for `run`, ended by its start (`cause` "start") or by its lease ("lease"). None for
  // a start refused because the tenant is no longer active: that run was never due (ADR-0035).
  // None for a lease end whose run object already told the operator how that start ended, by the
  // run's own alert or by its abnormal stop, when the stop's report never reached this registry.
  async #alertEnded(run, cause) {
    if (cause === "start" && this.tenant(run.tenant_id)?.status !== ACTIVE) return;
    if (cause === "lease" && (await this.#endTold(run))) return;
    const kind = cause === "start" ? "start_failed" : run.state === LOST ? "lost" : "lost_failed";
    const detail = `period=${run.period} date=${run.date} run=${run.state} starts=${run.attempts}\n${run.outcome}`;
    await alertOperator(this.env, run.tenant_id, workerAlert(kind, detail));
  }

  // Whether `run`'s tenant's run object has told the operator how its last start ended; false when
  // it cannot say, so the alert is sent rather than lost.
  async #endTold(run) {
    try {
      return Boolean(await tenantRun(this.env, run.tenant_id).endTold({ id: run.id, attempt: run.attempts }));
    } catch {
      return false;
    }
  }

  // Whether the tenant's own digest_runs holds an ok run of `run`'s period since it started; false
  // when it cannot be read, so the run is queued again rather than taken as made.
  #finished = async (run) => {
    if (!this.env.TENANT_DB) return false;
    const rows = await tenantRows(this.env, run.tenant_id)(MADE_SINCE, [run.period, run.started_at], "digest_runs");
    return Boolean(rows?.length);
  };

  // AI spend (ai_budget.js, ADR-0038). Every month is a UTC `YYYY-MM`, taken from `now`.

  // `id`'s month so far and whether its allowance is spent: what its run asks as it starts, and
  // what its report shows. Null for a tenant the registry does not hold.
  budget(id, { now = new Date() } = {}) {
    const row = this.tenant(id);
    return row ? monthSpend(this.ctx.storage.sql, row, spendMonth(now)) : null;
  }

  // Adds one run's AI spend, as its run reported it, to `id`'s month, and answers `{spend}`, the
  // month after it, with `repeated` for a report already added, which adds nothing; or
  // `{refused}` for a report `checkSpend` refuses, writing nothing. A tenant the registry no
  // longer holds is still charged: what a run spent was spent.
  addSpend(id, report, { now = new Date() } = {}) {
    if (!TENANT.test(id ?? "")) return { refused: `not a tenant: ${id}` };
    const checked = checkSpend(report);
    if (checked.refused) return checked;
    const month = spendMonth(now);
    const kept = stamp(new Date(now.getTime() - SPEND_REPORT_IDS_KEPT_MS));
    const added = addSpend(this.ctx.storage.sql, id, checked.spend, month, stamp(now), kept);
    const row = this.tenant(id) ?? { id, monthly_ai_budget_usd: null };
    return { spend: monthSpend(this.ctx.storage.sql, row, month), repeated: !added };
  }

  // Every registered tenant's `month`, this one unless named: the operator's list.
  spend({ month, now = new Date() } = {}) {
    return { month: month ?? spendMonth(now), tenants: spendReport(this.ctx.storage.sql, month ?? spendMonth(now)) };
  }

  // Every registered tenant with its latest `issue_mails` row, null throughout for a tenant with none:
  // the operator's report of what was mailed. "Latest" is by issue, its date and then its place in
  // PERIODS, not by `claimed_at`, which a retry moves. Nothing of a member is read, so no address.
  issueMailReport() {
    const sql = this.ctx.storage.sql;
    const latest = new Map();
    const order = (row) => `${row.date}#${PERIODS.indexOf(row.period)}`;
    for (const row of sql.exec("SELECT tenant_id, date, period, state, reason, attempts, claimed_at, ended_at FROM issue_mails").toArray()) {
      const held = latest.get(row.tenant_id);
      if (!held || order(row) > order(held)) latest.set(row.tenant_id, row);
    }
    const tenants = sql.exec("SELECT id, status FROM tenants ORDER BY id").toArray();
    return {
      tenants: tenants.map(({ id, status }) => {
        const { date = null, period = null, state = null, reason = null, attempts = null, claimed_at = null, ended_at = null } = latest.get(id) ?? {};
        return { tenant: id, status, date, period, state, reason, attempts, claimed_at, ended_at };
      }),
    };
  }

  // Sets a registered tenant's monthly allowance, in USD, from the next run that starts; answers
  // `{tenant}`, its row, or `{refused}`, writing nothing. What the month has spent stays.
  setBudget(id, raw, { now = new Date() } = {}) {
    if (!this.tenant(id)) return { refused: `${id} is not a registered tenant` };
    const checked = checkBudget(raw);
    if (checked.refused) return checked;
    this.ctx.storage.sql.exec(
      "UPDATE tenants SET monthly_ai_budget_usd = ?, updated_at = ? WHERE id = ?",
      checked.usd,
      stamp(now),
      id,
    );
    return { tenant: this.tenant(id) };
  }

  // The tenant `address` delivers to, or null when no registered tenant holds it or that tenant's
  // deletion is pending: the hosted email() handler's one lookup (hosted_inbound.js).
  inboundTenant(address) {
    const [row] = this.ctx.storage.sql.exec(INBOUND_TENANT, address, PENDING_DELETION).toArray();
    return row ? row.tenant_id : null;
  }

  // The tenant's current address and when it was issued, or null when it has none.
  inboundAddress(id) {
    const [row] = this.ctx.storage.sql
      .exec("SELECT address, created_at FROM inbound_addresses WHERE tenant_id = ?", id)
      .toArray();
    return row ? { ...row } : null;
  }

  // Gives a registered tenant a fresh address and revokes every one it held, so an address that
  // leaked stops taking mail at once: the statements run in one synchronous turn of the object,
  // which commits them together. Answers `{address, created_at, revoked}`, or `{refused}` for a
  // tenant the registry does not hold or a deleted one. `address` is for a test; the Worker never
  // passes one.
  rotateInboundAddress(id, { now = new Date(), address = randomAddress() } = {}) {
    const row = this.tenant(id);
    if (!row) return { refused: `${id} is not a registered tenant` };
    if (row.status === DELETED) return { refused: `${id} was deleted` };
    const revoked = this.#revoke(id);
    const at = stamp(now);
    this.#insertAddress(id, address, at);
    return { address, created_at: at, revoked };
  }

  // The one insert of an address; every way to hold one comes through it.
  #insertAddress(id, address, at) {
    this.ctx.storage.sql.exec("INSERT INTO inbound_addresses (address, tenant_id, created_at) VALUES (?, ?, ?)", address, id, at);
  }

  // Gives a tenant whose row this turn inserted its first address (ADR-0101), in the turn that
  // inserted it, so the row and the address commit together. One that already holds an address
  // keeps it: this never revokes. Only a creation calls it; `register` on a tenant the registry
  // held never does, so a revoked address stays revoked.
  #issueFirstAddress(id, at) {
    if (!this.inboundAddress(id)) this.#insertAddress(id, randomAddress(), at);
  }

  // Revokes every address the tenant holds, at once; answers `{revoked}`, how many.
  revokeInboundAddress(id) {
    return { revoked: this.#revoke(id) };
  }

  #revoke(id) {
    const sql = this.ctx.storage.sql;
    const held = sql.exec("SELECT count(*) AS n FROM inbound_addresses WHERE tenant_id = ?", id).one().n;
    sql.exec("DELETE FROM inbound_addresses WHERE tenant_id = ?", id);
    return held;
  }

  // The sign-in (ADR-0033). Only the operator's routes call `invite`, `revoke` and `members`; the
  // registry alone says which tenant an address may enter, and no request names one for it. Each
  // method is synchronous, so no other request runs between its read and its write. A refusal is
  // `{refused, status}`, the HTTP status the operator's route answers with.

  // Puts `email` on `tenant`'s invite list and answers `{member}`, its row. An address belongs to
  // one tenant, and a tenant has one reader (ADR-0060): inviting an address to a second tenant, or
  // a second address to a tenant, is refused, and inviting the reader again keeps the row. To
  // change a tenant's address, the operator revokes the old one first. A deleted tenant takes no
  // member again. An address invited alone (`inviteAddress`) is handed to `tenant` and listed as
  // invited alone no more. The address's waitlist entry is deleted in the same call, as
  // `inviteAddress`'s and a first sign-in's are.
  invite(tenant, rawEmail, { now = new Date() } = {}) {
    const email = normalEmail(rawEmail);
    const row = this.tenant(tenant);
    if (!row) return { refused: `${tenant} is not a registered tenant`, status: 404 };
    if (row.status === DELETED) return { refused: `${tenant} was deleted`, status: 410 };
    if (!isEmail(email)) return { refused: "the invite needs an email address", status: 400 };
    const sql = this.ctx.storage.sql;
    const [held] = sql.exec("SELECT tenant_id FROM members WHERE email = ?", email).toArray();
    if (held && held.tenant_id !== tenant) {
      return { refused: `${email} is already invited to ${held.tenant_id}`, status: 409 };
    }
    const [reader] = held ? [] : sql.exec("SELECT email FROM members WHERE tenant_id = ?", tenant).toArray();
    if (reader) return { refused: `${tenant} already has a reader, ${reader.email}; revoke it first`, status: 409 };
    if (!held) sql.exec("INSERT INTO members (email, tenant_id, created_at) VALUES (?, ?, ?)", email, tenant, stamp(now));
    // The operator's invitation lifts a denial of sign-up (ADR-0111).
    sql.exec("DELETE FROM sign_up_denied WHERE email = ?", email);
    this.#adoptInvited(email, tenant);
    return { member: { ...sql.exec(MEMBER_SQL, email).one() } };
  }

  // Puts `email` on the invite list with no tenant (ADR-0064): the operator's invitation of a new
  // reader, whose first sign-in makes their tenant (`redeemSignIn`). Answers `{member}`, `{email,
  // tenant_id, created_at}`: `tenant_id` null for an address invited this way, which keeps its row
  // when invited again, or the tenant an address already reads, which it stays a member of. Writes
  // no tenant, so an address that never signs in leaves none behind. `{refused, status}` for what
  // is not an address.
  inviteAddress(rawEmail, { now = new Date() } = {}) {
    const email = normalEmail(rawEmail);
    if (!isEmail(email)) return { refused: "the invite needs an email address", status: 400 };
    const sql = this.ctx.storage.sql;
    const [member] = sql.exec(MEMBER_SQL, email).toArray();
    sql.exec("DELETE FROM waitlist WHERE email = ?", email);
    // The operator's invitation lifts a denial of sign-up (ADR-0111).
    sql.exec("DELETE FROM sign_up_denied WHERE email = ?", email);
    if (member) return { member: { ...member } };
    sql.exec("INSERT INTO pending_members (email, created_at) VALUES (?, ?) ON CONFLICT(email) DO NOTHING", email, stamp(now));
    const { created_at } = sql.exec("SELECT created_at FROM pending_members WHERE email = ?", email).one();
    return { member: { email, tenant_id: null, created_at } };
  }

  // The operator's test reader (ADR-0128), which takes no address: a fresh one under
  // TEST_ACCOUNT_DOMAIN, marked in `test_accounts`, invited with no tenant as `inviteAddress` does,
  // and issued the sign-in link keyed by `codeHash`, as short-lived as a reader's own. No cap on
  // asking holds it, as none holds the operator's invitation. Answers `{email, expires_at}`.
  issueTestSignIn(codeHash, { now = new Date() } = {}) {
    const email = `e2e-${newTenantId()}@${TEST_ACCOUNT_DOMAIN}`;
    const sql = this.ctx.storage.sql;
    sql.exec("INSERT INTO test_accounts (email, created_at) VALUES (?, ?)", email, stamp(now));
    this.inviteAddress(email, { now });
    const expires = after(now, SIGN_IN_TTL_MS);
    sql.exec(
      "INSERT INTO invites (code, email, tenant_id, created_at, expires_at, self_sign_up) VALUES (?, ?, NULL, ?, ?, 0)",
      codeHash,
      email,
      stamp(now),
      expires,
    );
    return { email, expires_at: expires };
  }

  // Sign-up (ADR-0111): whether an address on no list may ask at /login for a link whose first
  // sign-in makes its tenant. Answers `{cap, tenants, open, full}`: `cap` the operator's, 0 with no
  // row; `tenants` how many tenants are not deleted and no test tenant, whoever made them; `open` while `cap` is above
  // 0; and `full` while it is open and `tenants` has reached `cap`. Closed, every sign-in is as it
  // was before sign-up existed. The operator's invitations are held by none of it.
  signUp() {
    const sql = this.ctx.storage.sql;
    const [row] = sql.exec("SELECT cap FROM sign_up WHERE id = 1").toArray();
    const cap = row ? row.cap : 0;
    const tenants = sql.exec(`SELECT count(*) AS n FROM tenants WHERE status != ? AND id NOT IN (${TEST_TENANT_IDS})`, DELETED).one().n;
    return { cap, tenants, open: cap > 0, full: cap > 0 && tenants >= cap };
  }

  // Sets the sign-up cap from the operator's route: a whole number of tenants, 0 to close sign-up.
  // A cap below the tenants already held deletes none; it only stops new sign-ups. Answers what
  // `signUp` does after it, or `{refused}`, writing nothing.
  setSignUpCap(raw, { now = new Date() } = {}) {
    const text = String(raw ?? "").trim();
    const cap = /^\d{1,9}$/.test(text) ? Number(text) : NaN;
    if (!Number.isSafeInteger(cap)) return { refused: `the sign-up cap is a whole number of tenants, 0 to close sign-up, not ${raw}` };
    this.ctx.storage.sql.exec(
      "INSERT INTO sign_up (id, cap, updated_at) VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET cap = excluded.cap, updated_at = excluded.updated_at",
      cap,
      stamp(now),
    );
    return this.signUp();
  }

  // The addresses the operator took off the service that may not sign themselves up again, oldest
  // first, `{email, created_at}` each (ADR-0111).
  deniedSignUps() {
    return this.ctx.storage.sql
      .exec("SELECT email, created_at FROM sign_up_denied ORDER BY created_at, email")
      .toArray()
      .map((row) => ({ ...row }));
  }

  // Takes `email` off the deny list, so it may sign itself up again while sign-up has room. Answers
  // `{allowed: email}`, or `{refused, status}`: 400 for what is not an address, 404 for one not on it.
  allowSignUp(rawEmail) {
    const email = normalEmail(rawEmail);
    if (!isEmail(email)) return { refused: "allowing a sign-up needs an email address", status: 400 };
    if (!this.#denied(email)) return { refused: `${email} is not denied sign-up`, status: 404 };
    this.ctx.storage.sql.exec("DELETE FROM sign_up_denied WHERE email = ?", email);
    return { allowed: email };
  }

  // Puts `email` on the deny list, keeping the first time it was put there.
  #deny(email, now) {
    this.ctx.storage.sql.exec("INSERT INTO sign_up_denied (email, created_at) VALUES (?, ?) ON CONFLICT(email) DO NOTHING", email, stamp(now));
  }

  #denied(email) {
    return this.ctx.storage.sql.exec("SELECT 1 AS held FROM sign_up_denied WHERE email = ?", email).toArray().length > 0;
  }

  // Whether a self sign-up may make a tenant now: sign-up is open and not full.
  #signUpRoom() {
    const { open, full } = this.signUp();
    return open && !full;
  }

  // What the operator's dashboard shows (hosted_dashboard.js), in one call: each tenant's row with
  // its readers' addresses, this month's spend, runs and their seconds, and its newest run, the pending invitations and the
  // waitlist, and the series the charts draw (ops_overview.js): reader counts, the runs by UTC day
  // and over all those days, the AI cost by UTC month, and `on_time`, how many of the issues the schedules
  // expected came out within the tolerance (ops_overview.js `onTime`). No figure holds a test tenant
  // or address; `tenants` still lists each test tenant, with `test: true` (ADR-0129).
  overview({ now = new Date() } = {}) {
    const sql = this.ctx.storage.sql;
    const month = spendMonth(now);
    const testTenants = new Set(sql.exec(TEST_TENANT_IDS).toArray().map((row) => row.tenant_id));
    const testAddresses = new Set(sql.exec(TEST_ADDRESSES).toArray().map((row) => row.email));
    const tenants = this.tenants().map((row) => ({
      ...row,
      ...(testTenants.has(row.id) ? { test: true } : {}),
      reader_emails: sql.exec("SELECT email FROM members WHERE tenant_id = ? ORDER BY email", row.id).toArray().map(({ email }) => email),
      spend: monthSpend(sql, row, month),
      month_runs: monthRuns(sql, row.id, month),
      run: recentRuns(sql, row.id, 1)[0] ?? null,
    }));
    const { daily, window } = runHealth(sql, now);
    return {
      month,
      tenants,
      invites: this.pendingInvites().filter(({ email }) => !testAddresses.has(email)),
      waitlist: this.waitlistEntries().entries,
      users: userCounts(sql, now),
      daily,
      window,
      months: monthlyCost(sql, now),
      on_time: onTime(sql, now),
    };
  }

  // The addresses invited with no tenant that have not signed in yet, oldest first.
  pendingInvites() {
    return this.ctx.storage.sql
      .exec("SELECT email, created_at FROM pending_members ORDER BY created_at, email")
      .toArray()
      .map((row) => ({ ...row }));
  }

  // Takes an address invited with no tenant off the list, with every link and ask it holds, so no
  // link mailed to it opens anything. Answers `{revoked: {email, links}}`, the links it held, or
  // `{refused, status}`: 404 for an address not invited this way, 409 for one already a tenant's
  // reader, which the tenant's own revoke takes off. The address is put on the deny list, so it
  // cannot sign itself up in the invitation's place (ADR-0111).
  revokeInvite(rawEmail, { now = new Date() } = {}) {
    const email = normalEmail(rawEmail);
    const sql = this.ctx.storage.sql;
    const [member] = sql.exec("SELECT tenant_id FROM members WHERE email = ?", email).toArray();
    if (member) return { refused: `${email} reads ${member.tenant_id}; revoke it from that tenant`, status: 409 };
    if (!this.#invitedWithNoTenant(email)) return { refused: `${email} is not invited`, status: 404 };
    const links = sql.exec("SELECT count(*) AS n FROM invites WHERE email = ? AND tenant_id IS NULL", email).one().n;
    sql.exec("DELETE FROM invites WHERE email = ? AND tenant_id IS NULL", email);
    sql.exec("DELETE FROM sign_in_asks WHERE email = ? AND tenant_id = ?", email, NO_TENANT);
    sql.exec("DELETE FROM pending_members WHERE email = ?", email);
    this.#deny(email, now);
    return { revoked: { email, links } };
  }

  // Hands `email`, invited with no tenant, to `tenant`, the one it now reads: its row of
  // `pending_members` gone, so it is listed as invited alone no more, and its links and asks moved
  // to that tenant. Its waitlist entry goes too (the policy keeps none past an invite or sign-up).
  // Nothing else for an address that was never invited alone.
  #adoptInvited(email, tenant) {
    const sql = this.ctx.storage.sql;
    sql.exec("DELETE FROM waitlist WHERE email = ?", email);
    sql.exec("DELETE FROM pending_members WHERE email = ?", email);
    sql.exec("UPDATE invites SET tenant_id = ? WHERE email = ? AND tenant_id IS NULL", tenant, email);
    sql.exec("UPDATE sign_in_asks SET tenant_id = ? WHERE email = ? AND tenant_id = ?", tenant, email, NO_TENANT);
  }

  #invitedWithNoTenant(email) {
    return this.ctx.storage.sql.exec("SELECT 1 AS held FROM pending_members WHERE email = ?", email).toArray().length > 0;
  }

  // Binds `email`, invited with no tenant, to a tenant of its own, made now: a new id
  // (`newTenantId`, drawn by `newId`), registered active, the address its one member, and handed
  // over to it (`#adoptInvited`), given its newsletter address (ADR-0101), and, for a test reader's
  // address, named in its `test_accounts` row (ADR-0128), all in one transaction. Answers `{tenant, created: true}`;
  // `{tenant}`, the one it reads, for an address a first link, or the operator, has bound already,
  // whose row of an address invited alone is cleared too; null for an address no longer invited.
  // With `selfSignUp`, the link was a self sign-up's (ADR-0111): an address the operator has not
  // invited since is bound the same way only while `#signUpRoom` says so, checked here, in the
  // transaction that would make the tenant, and otherwise answers `{full: true}` and makes nothing.
  #bindInvited(email, now, newId, { selfSignUp = false } = {}) {
    const storage = this.ctx.storage;
    return storage.transactionSync(() => {
      const sql = storage.sql;
      const [member] = sql.exec("SELECT tenant_id FROM members WHERE email = ?", email).toArray();
      if (member) {
        this.#adoptInvited(email, member.tenant_id);
        return { tenant: member.tenant_id };
      }
      if (!this.#invitedWithNoTenant(email)) {
        if (!selfSignUp || this.#denied(email)) return null;
        if (!this.#signUpRoom()) return { full: true };
      }
      const tenant = this.#unheldId(newId);
      const at = stamp(now);
      sql.exec(TENANT_INSERT, tenant, ACTIVE, at, at);
      this.#issueFirstAddress(tenant, at);
      sql.exec("INSERT INTO members (email, tenant_id, created_at) VALUES (?, ?, ?)", email, tenant, at);
      this.#adoptInvited(email, tenant);
      sql.exec("UPDATE test_accounts SET tenant_id = ? WHERE email = ?", tenant, email);
      return { tenant, created: true };
    });
  }

  // An id `newId` draws that no tenant ever held, a deleted one's included, and that is not
  // reserved; throws after TENANT_ID_TRIES draws.
  #unheldId(newId) {
    for (let tries = 0; tries < TENANT_ID_TRIES; tries++) {
      const id = newId();
      if (!refuseTenantId(id) && !this.tenant(id)) return id;
    }
    throw new Error(`no tenant id was free in ${TENANT_ID_TRIES} draws`);
  }

  // Takes `email` off `tenant`'s list, and with it every session and sign-in link it holds, so the
  // next request of any of its sessions is refused, every outside account bound to it (ADR-0103),
  // so none signs a later reader of the address in, and the tenant's MCP token, which was handed to
  // that one reader (ADR-0060, ADR-0067), and its OAuth connections, so a reader invited after them never
  // inherits either. Answers
  // `{revoked: {email, tenant_id, sessions, mcp_tokens}}`, the sessions ended and the tokens revoked.
  // The address is put on the deny list, so it cannot sign itself up again while sign-up is open
  // (ADR-0111); a reader's own deletion never comes here, and denies nothing.
  revoke(tenant, rawEmail, { now = new Date() } = {}) {
    const email = normalEmail(rawEmail);
    const sql = this.ctx.storage.sql;
    const [held] = sql.exec("SELECT tenant_id FROM members WHERE email = ?", email).toArray();
    if (!held || held.tenant_id !== tenant) return { refused: `${email} is not invited to ${tenant}`, status: 404 };
    const sessions = sql.exec("SELECT count(*) AS n FROM sessions WHERE email = ?", email).one().n;
    sql.exec("DELETE FROM sessions WHERE email = ?", email);
    sql.exec("DELETE FROM invites WHERE email = ?", email);
    sql.exec("DELETE FROM sign_in_asks WHERE email = ?", email);
    sql.exec("DELETE FROM identities WHERE email = ?", email);
    sql.exec("DELETE FROM members WHERE email = ?", email);
    this.#deny(email, now);
    const { revoked: mcp_tokens } = this.revokeMcpToken(tenant);
    this.#endConnections(tenant);
    return { revoked: { email, tenant_id: tenant, sessions, mcp_tokens } };
  }

  // The MCP endpoint's bearer (hosted_mcp.js, ADR-0067). A tenant holds at most one; the registry
  // keeps its SHA-256 and nothing else, and the token itself is made and handed out by the
  // operator's route, once. Each method is synchronous, so issuing and revoking cannot interleave.

  // Keys `tenant`'s MCP token by `tokenHash`, replacing any it held, which stops opening anything at
  // once. Answers `{tenant, created_at, replaced}`, `replaced` 1 when a token was replaced, or
  // `{refused, status, code}`: 404 for an id the registry does not hold, 410 for a deleted tenant,
  // 409 for one whose reader's deletion is pending, which only a cancel or the deletion ends. A
  // paused tenant may be given one by the operator; it opens nothing until the tenant is active
  // again. The reader's own page (hosted_mcp_tokens.js) asks for more: `activeOnly` refuses any
  // tenant that is not active (`inactive`), and `replace: false` refuses a tenant that holds a
  // token already (`held`), so a page that showed none never replaces one unconfirmed. Both are
  // checked in this one synchronous turn, with the write. So is `sessionHash`, the reader's session
  // when the reader asks: one over or of another tenant by now, as when it was signed out of all
  // devices while its request was still being read, is refused 401 (`session`, ADR-0088).
  issueMcpToken(tenant, tokenHash, { now = new Date(), activeOnly = false, replace = true, sessionHash } = {}) {
    if (sessionHash !== undefined && this.session(sessionHash, { now })?.tenant_id !== tenant) return { refused: "the session has ended", status: 401, code: "session" };
    const row = this.tenant(tenant);
    if (!row) return { refused: `${tenant} is not a registered tenant`, status: 404, code: "unknown" };
    if (row.status === DELETED) return { refused: `${tenant} was deleted`, status: 410, code: "inactive" };
    if (row.status === PENDING_DELETION) return { refused: `${tenant}'s reader asked for its deletion`, status: 409, code: "inactive" };
    if (activeOnly && row.status !== ACTIVE) return { refused: `${tenant} is ${row.status}, not ${ACTIVE}`, status: 409, code: "inactive" };
    if (!/^[0-9a-f]{64}$/.test(tokenHash ?? "")) return { refused: "an MCP token is keyed by its SHA-256, as hex", status: 400, code: "hash" };
    const sql = this.ctx.storage.sql;
    const replaced = sql.exec("SELECT count(*) AS n FROM mcp_tokens WHERE tenant_id = ?", tenant).one().n;
    if (replaced && !replace) return { refused: `${tenant} holds an MCP token; replacing it must be asked for`, status: 409, code: "held" };
    const at = stamp(now);
    sql.exec(
      "INSERT INTO mcp_tokens (tenant_id, token_hash, created_at, manages_sources) VALUES (?, ?, ?, 1) " +
        "ON CONFLICT(tenant_id) DO UPDATE SET token_hash = excluded.token_hash, created_at = excluded.created_at, manages_sources = 1",
      tenant,
      tokenHash,
      at,
    );
    return { tenant, created_at: at, replaced };
  }

  // Whether `tenant` holds an MCP token, as `{created_at, manages_sources}`, or null: all the
  // reader's page shows of it, since the token itself is kept nowhere.
  mcpToken(tenant) {
    const [row] = this.ctx.storage.sql.exec("SELECT created_at, manages_sources FROM mcp_tokens WHERE tenant_id = ?", tenant).toArray();
    return row ? { created_at: row.created_at, manages_sources: row.manages_sources === 1 } : null;
  }

  // Revokes `tenant`'s MCP token, if it holds one; answers `{revoked}`, how many, 0 or 1.
  revokeMcpToken(tenant) {
    const sql = this.ctx.storage.sql;
    const revoked = sql.exec("SELECT count(*) AS n FROM mcp_tokens WHERE tenant_id = ?", tenant).one().n;
    sql.exec("DELETE FROM mcp_tokens WHERE tenant_id = ?", tenant);
    return { revoked };
  }

  // The tenant the MCP token keyed by `tokenHash` opens, as `{tenant, manages_sources}`, or null: for a token no tenant holds, and
  // for a tenant that is not active, paused or pending its deletion, which keeps its token for when
  // it is active again. Read on every request, never cached, so a revoke ends the token at once.
  mcpTenant(tokenHash) {
    const [row] = this.ctx.storage.sql
      .exec(
        "SELECT k.tenant_id, k.manages_sources FROM mcp_tokens k JOIN tenants t ON t.id = k.tenant_id WHERE k.token_hash = ? AND t.status = ?",
        tokenHash,
        ACTIVE,
      )
      .toArray();
    return row ? { tenant: row.tenant_id, manages_sources: row.manages_sources === 1 } : null;
  }

  // What a grant approved in the live session keyed by `sessionHash` carries, `{tenant, stamp}`
  // (ADR-0088), making the tenant's stamp if it has none; null when the session is not live. The
  // session is checked and the stamp read in one synchronous turn, so a `signOutEverywhere` that
  // comes first leaves no session to approve, and a `disconnectTools` that comes after leaves the
  // grant a stamp no longer held.
  connectionStamp(sessionHash, { now = new Date() } = {}) {
    const session = this.session(sessionHash, { now });
    if (!session) return null;
    const sql = this.ctx.storage.sql;
    sql.exec("INSERT OR IGNORE INTO connection_stamps (tenant_id, stamp) VALUES (?, ?)", session.tenant_id, newToken());
    const { stamp } = sql.exec("SELECT stamp FROM connection_stamps WHERE tenant_id = ?", session.tenant_id).one();
    return { tenant: session.tenant_id, stamp };
  }

  // The status of `tenant` while `stamp` is the one it holds, else null. Read on every request with
  // a grant, never cached, so deleting the stamp ends each at its next one.
  connectionStatus(tenant, stamp) {
    const [row] = this.ctx.storage.sql
      .exec("SELECT t.status FROM connection_stamps c JOIN tenants t ON t.id = c.tenant_id WHERE c.tenant_id = ? AND c.stamp = ?", tenant, stamp)
      .toArray();
    return row ? row.status : null;
  }

  // Ends every OAuth connection of `tenant`.
  #endConnections(tenant) {
    this.ctx.storage.sql.exec("DELETE FROM connection_stamps WHERE tenant_id = ?", tenant);
  }

  // `tenant`'s invite list in address order, each with its live session count.
  members(tenant, { now = new Date() } = {}) {
    const rows = this.ctx.storage.sql.exec(
      "SELECT m.email, m.created_at, " +
        "(SELECT count(*) FROM sessions s WHERE s.email = m.email AND s.expires_at > ?) AS sessions " +
        "FROM members m WHERE m.tenant_id = ? ORDER BY m.email",
      stamp(now),
      tenant,
    );
    return rows.toArray().map((row) => ({ ...row }));
  }

  // The members the privacy policy's inactivity promise reaches (hosted_inactive.js): those more than
  // `inactive_months` past their last sign-in, and those within `inactive_reminder_days` of it, each
  // with its tenant and date. It only lists.
  inactiveMembers({ now = new Date() } = {}) {
    const rows = this.ctx.storage.sql
      .exec("SELECT m.email, m.tenant_id, m.created_at, m.last_sign_in_on FROM members m JOIN tenants t ON t.id = m.tenant_id")
      .toArray();
    return inactiveMembers(rows, now);
  }

  // Records a sign-in link for `email`, keyed by `codeHash`, the SHA-256 of a token only the mail
  // will carry, and answers `{tenant, expires_at}`: the tenant the link opens, from the invite
  // list, or null for an address invited with no tenant, whose link makes one (`redeemSignIn`). An
  // address on no list gets `{refused}` and writes no row while sign-up is closed or full, so a
  // stranger asking then adds nothing here. With `invitation`, the operator's invite route, a listed
  // address always gets its link. A reader's own ask also gets `{refused}`, and no row, when the
  // address was sent a link less than SIGN_IN_GAP_MS ago, which that link still serves, or when a
  // cap on asking is reached, `capped` naming which: SIGN_IN_ADDRESS_CAP asks for the address in
  // an hour, or SIGN_IN_TENANT_DAILY_CAP for its tenant in a day, or for an address invited with no
  // tenant, for that address in a day. No cap counts another tenant's asks (ADR-0060). Only an ask that is issued a link writes a `sign_in_asks` row, kept a day, so
  // that table holds at most SIGN_IN_TENANT_DAILY_CAP rows a tenant.
  // A reader's ask for an address on no list is a self sign-up (ADR-0111): while sign-up is open
  // and not full (`signUp`) it is issued a link as an address invited with no tenant is, held to the
  // same caps on asking, and the link is marked `self_sign_up`; the address goes on no list. An
  // address on the deny list (`revoke`, `revokeInvite`) is refused as one with sign-up closed.
  // Otherwise it is refused as before. The operator's invitation never comes here unlisted.
  issueSignIn(rawEmail, codeHash, { now = new Date(), invitation = false } = {}) {
    const email = normalEmail(rawEmail);
    const sql = this.ctx.storage.sql;
    const since = (ms) => stamp(new Date(now.getTime() - ms));
    sql.exec("DELETE FROM invites WHERE expires_at <= ?", stamp(now));
    sql.exec("DELETE FROM sign_in_asks WHERE asked_at <= ?", since(SIGN_IN_DAY_MS));
    const [member] = sql.exec(MEMBER_SQL, email).toArray();
    const listed = Boolean(member) || this.#invitedWithNoTenant(email);
    const selfSignUp = !listed && !invitation && isEmail(email) && !this.#denied(email) && this.#signUpRoom();
    if (!listed && !selfSignUp) return { refused: "not invited" };
    const tenant = member ? member.tenant_id : null;
    if (!invitation) {
      const refused = this.#refuseAsk(email, tenant, since);
      if (refused) return refused;
      sql.exec("INSERT INTO sign_in_asks (email, tenant_id, asked_at) VALUES (?, ?, ?)", email, tenant ?? NO_TENANT, stamp(now));
    }
    const expires = after(now, invitation ? INVITE_TTL_MS : SIGN_IN_TTL_MS);
    sql.exec(
      "INSERT INTO invites (code, email, tenant_id, created_at, expires_at, self_sign_up) VALUES (?, ?, ?, ?, ?, ?)",
      codeHash,
      email,
      tenant,
      stamp(now),
      expires,
      selfSignUp ? 1 : 0,
    );
    return { tenant, expires_at: expires, ...(selfSignUp ? { self_sign_up: true } : {}) };
  }

  // Why a reader's ask for `email`, a member of `tenant`, or with no tenant yet when `tenant` is
  // null (invited alone, or a self sign-up), gets no link now, or null.
  #refuseAsk(email, tenant, since) {
    const sql = this.ctx.storage.sql;
    const count = (where, ...values) => sql.exec(`SELECT count(*) AS n FROM ${where}`, ...values).one().n;
    if (count("invites WHERE email = ? AND used_at IS NULL AND created_at > ?", email, since(SIGN_IN_GAP_MS)) > 0) {
      return { refused: "a link was sent less than a minute ago" };
    }
    if (count("sign_in_asks WHERE email = ? AND asked_at > ?", email, since(SIGN_IN_HOUR_MS)) >= SIGN_IN_ADDRESS_CAP) {
      return { refused: `${SIGN_IN_ADDRESS_CAP} links were sent to this address in an hour`, capped: "address" };
    }
    const [scope, ...held] = tenant === null ? ["email = ? AND tenant_id = ?", email, NO_TENANT] : ["tenant_id = ?", tenant];
    if (count(`sign_in_asks WHERE ${scope} AND asked_at > ?`, ...held, since(SIGN_IN_DAY_MS)) >= SIGN_IN_TENANT_DAILY_CAP) {
      const reader = tenant === null ? "an address with no tenant yet" : `${tenant}'s reader`;
      return { refused: `${SIGN_IN_TENANT_DAILY_CAP} links were sent to ${reader} in a day`, capped: "tenant" };
    }
    return null;
  }

  // Spends the sign-in link `codeHash` and opens a session keyed by `sessionHash` for the address
  // and tenant the link was issued to, never for any the caller names. A link of an address
  // invited with no tenant first makes that address's tenant (`#bindInvited`, with an id `newId`
  // draws), or opens the one an earlier link of it made, so however many links it follows it has
  // one tenant (ADR-0064). A self sign-up's link does the same while sign-up has room, rechecked
  // as the tenant would be made, and otherwise is spent and answers `{full: true}`, opening no
  // session and making nothing (ADR-0111). Answers `{tenant, expires_at}`, with `created: true` when this link made
  // the tenant, or null for a link that is unknown, used, expired, or whose address has since left
  // the list: the caller cannot tell which, and neither can the reader.
  // With `identity`, `{provider, subject}`, an outside account the reader chose on the link's page
  // (ADR-0103), a redeem that opens a session also binds it to the link's address, which the mail
  // proved, and the answer has `linked: true` and that `email`, so the Worker tells the address;
  // binding it to that address again changes nothing and has neither. An identity bound to another
  // address answers null before the link is spent, so the reader can still press Sign in with it.
  redeemSignIn(codeHash, sessionHash, { now = new Date(), newId = newTenantId, identity } = {}) {
    const sql = this.ctx.storage.sql;
    const [link] = sql
      .exec("SELECT email, tenant_id, self_sign_up FROM invites WHERE code = ? AND used_at IS NULL AND expires_at > ?", codeHash, stamp(now))
      .toArray();
    if (!link) return null;
    const held = identity ? this.#identityEmail(identity) : null;
    if (held !== null && held !== link.email) return null;
    // Nothing of a provider on the short retention is bound while the address's tenant waits to be
    // deleted, and the link stays unspent (ADR-0105).
    if (identity && this.#bindingWaits(identity, link.email)) return null;
    sql.exec("UPDATE invites SET used_at = ? WHERE code = ?", stamp(now), codeHash);
    const bound =
      link.tenant_id === null ? this.#bindInvited(link.email, now, newId, { selfSignUp: link.self_sign_up === 1 }) : { tenant: link.tenant_id };
    if (!bound) return null;
    // A self sign-up's link opened once sign-up was full or closed: spent, and nothing made.
    if (bound.full) return { full: true };
    const [member] = sql.exec(MEMBER_SQL, link.email).toArray();
    if (!member || member.tenant_id !== bound.tenant) return null;
    // Whether this redeem adds the identity's row: none was held above, and the object runs one call
    // at a time, so none was added since.
    const linked = Boolean(identity) && held === null;
    if (identity) {
      sql.exec(
        "INSERT INTO identities (provider, subject, email, created_at) VALUES (?, ?, ?, ?) ON CONFLICT(provider, subject) DO NOTHING",
        identity.provider,
        identity.subject,
        link.email,
        stamp(now),
      );
    }
    const expires = this.#openSession(sessionHash, bound.tenant, link.email, now);
    return {
      tenant: bound.tenant,
      expires_at: expires,
      ...(bound.created ? { created: true } : {}),
      ...(linked ? { linked: true, email: link.email } : {}),
    };
  }

  // The address the sign-in link `codeHash` was mailed to, `{email}`, while it would still open a
  // session, or null: it reads and spends nothing, so a page can name the address before the reader
  // chooses (ADR-0103). With `identity`, `{provider, subject}`, it also says whether that account is
  // bound to `none`, the `same` address or an `other`, which it never names, or that it `waits`: the
  // address's tenant has a deletion pending and the provider is one whose identity is not bound
  // while it does (ADR-0105), so nothing of it is bound or spent.
  signInLink(codeHash, { identity, now = new Date() } = {}) {
    const [link] = this.ctx.storage.sql
      .exec("SELECT email FROM invites WHERE code = ? AND used_at IS NULL AND expires_at > ?", codeHash, stamp(now))
      .toArray();
    if (!link) return null;
    if (!identity) return { email: link.email };
    if (this.#bindingWaits(identity, link.email)) return { email: link.email, identity: "waits" };
    const held = this.#identityEmail(identity);
    return { email: link.email, identity: held === null ? "none" : held === link.email ? "same" : "other" };
  }

  // Opens a session keyed by `sessionHash` for the address an outside account, `{provider,
  // subject}`, is bound to (ADR-0103), in the tenant that address is a member of, as `redeemSignIn`
  // opens one. Answers `{tenant, expires_at}`, or null for an account bound to no address, or to one
  // that is no longer a member of a registered tenant. It never makes a tenant: only a mailed link
  // does, so an account no link bound gets nothing.
  identitySignIn(identity, sessionHash, { now = new Date() } = {}) {
    const email = this.#identityEmail(identity);
    if (email === null) return null;
    const [member] = this.ctx.storage.sql.exec(MEMBER_SQL, email).toArray();
    if (!member) return null;
    return { tenant: member.tenant_id, expires_at: this.#openSession(sessionHash, member.tenant_id, email, now) };
  }

  // Whether an account of `provider` is bound to the address of the live session keyed by
  // `sessionHash`, `{linked}`, or null when the session is not live: the settings page's account
  // row, for the session's own address and no other (ADR-0103).
  identityLinked(sessionHash, provider, { now = new Date() } = {}) {
    const session = this.session(sessionHash, { now });
    if (!session) return null;
    const count = this.ctx.storage.sql.exec("SELECT count(*) AS n FROM identities WHERE email = ? AND provider = ?", session.email, provider).one().n;
    return { linked: count > 0 };
  }

  // Binds `{provider, subject}` to the address of the live session keyed by `sessionHash`, which is
  // the proof of the address here, as a mailed link's is on the confirm page (ADR-0103). Answers
  // `{linked: true, email, tenant}`, the session's, when the row was added, so the Worker tells the
  // address, `{linked: false}` when the account is bound to that address already, `{refused: "bound_elsewhere"}`, binding nothing, when it is bound to another
  // address, which is never named, `{refused: "deletion_pending"}`, binding nothing, for a provider
  // of SHORT_RETENTION while the session's tenant has a deletion pending (ADR-0105), or null when
  // the session is not live.
  linkIdentity(sessionHash, identity, { now = new Date() } = {}) {
    const session = this.session(sessionHash, { now });
    if (!session) return null;
    if (SHORT_RETENTION.includes(identity.provider) && session.status === PENDING_DELETION) return { refused: "deletion_pending" };
    const held = this.#identityEmail(identity);
    if (held !== null) return held === session.email ? { linked: false } : { refused: "bound_elsewhere" };
    this.ctx.storage.sql.exec(
      "INSERT INTO identities (provider, subject, email, created_at) VALUES (?, ?, ?, ?)",
      identity.provider,
      identity.subject,
      session.email,
      stamp(now),
    );
    return { linked: true, email: session.email, tenant: session.tenant_id };
  }

  // Deletes every account of `provider` bound to the address of the live session keyed by
  // `sessionHash`, so none of them signs that address in again, and answers `{unlinked}`, how many,
  // or null when the session is not live. Its sessions stay: unlinking is no sign-out.
  unlinkIdentities(sessionHash, provider, { now = new Date() } = {}) {
    const session = this.session(sessionHash, { now });
    if (!session) return null;
    const sql = this.ctx.storage.sql;
    const unlinked = sql.exec("SELECT count(*) AS n FROM identities WHERE email = ? AND provider = ?", session.email, provider).one().n;
    sql.exec("DELETE FROM identities WHERE email = ? AND provider = ?", session.email, provider);
    return { unlinked };
  }

  // Whether binding `identity` to `email` must wait: its provider is one of SHORT_RETENTION and the
  // tenant `email` is a member of has a deletion pending. An address that is a member of no tenant
  // yet, an invitation's, has none pending.
  #bindingWaits({ provider }, email) {
    if (!SHORT_RETENTION.includes(provider)) return false;
    const [row] = this.ctx.storage.sql
      .exec("SELECT t.status FROM members m JOIN tenants t ON t.id = m.tenant_id WHERE m.email = ?", email)
      .toArray();
    return row?.status === PENDING_DELETION;
  }

  // The address `{provider, subject}` is bound to, or null.
  #identityEmail({ provider, subject }) {
    const [row] = this.ctx.storage.sql.exec("SELECT email FROM identities WHERE provider = ? AND subject = ?", provider, subject).toArray();
    return row ? row.email : null;
  }

  // The one insert of a session, keyed by `sessionHash`, for `email` in `tenant`, lasting
  // SESSION_TTL_MS from `now`; answers when it expires. Sessions past their time go first.
  #openSession(sessionHash, tenant, email, now) {
    const sql = this.ctx.storage.sql;
    // Whatever path the sign-in took, a reader who signs in has no waitlist entry.
    sql.exec("DELETE FROM waitlist WHERE email = ?", email);
    // The one write of a member's last sign-in: a mailed link, an invitation's first, Google and
    // Claude all open their session here, and nothing else does.
    sql.exec("UPDATE members SET last_sign_in_on = ? WHERE email = ?", signInDate(now), email);
    sql.exec("DELETE FROM sessions WHERE expires_at <= ?", stamp(now));
    const expires = after(now, SESSION_TTL_MS);
    sql.exec(
      "INSERT INTO sessions (token_hash, tenant_id, email, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
      sessionHash,
      tenant,
      email,
      stamp(now),
      expires,
    );
    return expires;
  }

  // The live session keyed by `sessionHash`, `{tenant_id, email, expires_at}`, or null. Read on
  // every request, never cached, so an ended or revoked session is refused at its next one.
  session(sessionHash, { now = new Date() } = {}) {
    const [row] = this.ctx.storage.sql.exec(SESSION_SQL, sessionHash, stamp(now)).toArray();
    return row ? { ...row } : null;
  }

  // The vote token for the live session keyed by `sessionHash`: what the Worker puts in a tenant
  // page it serves to that session, for the page's own votes (ADR-0039). The page is sandboxed
  // and its requests carry no cookie, so a vote cannot use the session cookie; this is the
  // session's own, narrower credential. It is the session's hash, the second it was made at, and
  // an HMAC of both under the registry's `vote_key`, so it opens no page and no operator route,
  // it ends `VOTE_TOKEN_TTL_MS` after the page view that made it, and a request that holds it
  // still has to be a live session at the vote. Null when the session is not live.
  async voteToken(sessionHash, { now = new Date() } = {}) {
    if (!this.session(sessionHash, { now })) return null;
    const issued = String(Math.floor(now.getTime() / 1000));
    return `${sessionHash}.${issued}.${await this.#voteMac(sessionHash, issued)}`;
  }

  // The live session a vote token names, `{tenant_id, email, expires_at}`, or null for a token
  // whose MAC is not this registry's, that is past its own lifetime, whose session has ended, or
  // whose address was revoked: this answer cannot tell which, and `voteTokenExpired`, just below,
  // is what separates the stale token of a live session. The tenant is the session's, never one
  // the request names.
  async voteSession(token, { now = new Date() } = {}) {
    const [sessionHash, issued, mac, ...extra] = typeof token === "string" ? token.split(".") : [];
    if (!sessionHash || !/^\d{1,12}$/.test(issued ?? "") || !mac || extra.length) return null;
    const expected = await this.#voteMac(sessionHash, issued);
    if (!sameText(mac, expected)) return null;
    const age = now.getTime() - Number(issued) * 1000;
    if (age < 0 || age >= VOTE_TOKEN_TTL_MS) return null;
    return this.session(sessionHash, { now });
  }

  // Whether `token` is one this registry made, past its own lifetime, for a session that is still
  // live: the reader's page is stale and a reload mends it. False for every other token that
  // `voteSession` refuses, so a token that was never made here, or whose session has ended, is
  // not told to reload.
  async voteTokenExpired(token, { now = new Date() } = {}) {
    const [sessionHash, issued, mac, ...extra] = typeof token === "string" ? token.split(".") : [];
    if (!sessionHash || !/^\d{1,12}$/.test(issued ?? "") || !mac || extra.length) return false;
    if (!sameText(mac, await this.#voteMac(sessionHash, issued))) return false;
    return now.getTime() - Number(issued) * 1000 >= VOTE_TOKEN_TTL_MS && this.session(sessionHash, { now }) !== null;
  }

  // The mail's unsubscribe token for `email`, a member of `tenant` (ADR-0125): the tenant's id, a dot and an
  // HMAC-SHA-256, as hex, under `vote_key` over `unsubscribe:`, the tenant's id and the address. It holds no
  // address, never expires, is kept nowhere and can only turn that member's issue mail off. The purpose
  // string keeps it from passing as a vote token, which `voteSession` splits in three. Null for an address
  // that is no member of `tenant`, so none is made for one a revoke took off.
  async unsubscribeToken(tenant, rawEmail) {
    const email = normalEmail(rawEmail);
    const [member] = this.ctx.storage.sql.exec("SELECT 1 AS held FROM members WHERE email = ? AND tenant_id = ?", email, tenant).toArray();
    return member ? `${tenant}.${await this.#unsubscribeMac(tenant, email)}` : null;
  }

  // `tenant`'s members, for one issue's mail: `on`, each `{email, unsubscribe_token}` of a member whose
  // issue mail is on, in address order, and `off`, how many have turned it off. Nobody, with
  // `deletionPending`, while the tenant's deletion is: a run under way when its reader confirmed the
  // deletion still makes its issue, which the reader was told would not come (ADR-0061).
  async issueMailReaders(tenant) {
    if (this.tenant(tenant)?.status === PENDING_DELETION) return { on: [], off: 0, deletionPending: true };
    const rows = this.ctx.storage.sql
      .exec("SELECT email, issue_mail_off_at FROM members WHERE tenant_id = ? ORDER BY email", tenant)
      .toArray();
    const on = [];
    for (const { email, issue_mail_off_at } of rows) {
      if (!issue_mail_off_at) on.push({ email, unsubscribe_token: `${tenant}.${await this.#unsubscribeMac(tenant, email)}` });
    }
    return { on, off: rows.length - on.length };
  }

  // Turns off the issue mail of the member `token` names, if it names one, and keeps the first time of a
  // member already off. The token is checked by computing the mac of each of the tenant's members and comparing
  // each in constant time, as `voteSession` does, with no early exit. Answers whether it named a member, which
  // the route never tells: a token of no member, a revoked one's, another tenant's or a vote token's writes
  // nothing and answers as a good one does.
  async unsubscribe(token, { now = new Date() } = {}) {
    const [tenant, mac, ...extra] = typeof token === "string" ? token.split(".") : [];
    if (!tenant || !/^[0-9a-f]{64}$/.test(mac ?? "") || extra.length) return false;
    const sql = this.ctx.storage.sql;
    const members = sql.exec("SELECT email, issue_mail_off_at FROM members WHERE tenant_id = ?", tenant).toArray();
    let named = null;
    for (const member of members) {
      if (sameText(mac, await this.#unsubscribeMac(tenant, member.email))) named = member;
    }
    if (!named) return false;
    sql.exec(
      "UPDATE members SET issue_mail_off_at = ? WHERE email = ? AND tenant_id = ? AND issue_mail_off_at IS NULL",
      stamp(now),
      named.email,
      tenant,
    );
    return true;
  }

  // The vote token's mac: HMAC-SHA-256, as hex, over the session hash and the token's issue second.
  #voteMac(sessionHash, issued) {
    return this.#mac(`vote:${sessionHash}.${issued}`);
  }

  // The unsubscribe token's mac, over the purpose, the tenant's id and the address.
  #unsubscribeMac(tenant, email) {
    return this.#mac(`unsubscribe:${tenant}:${email}`);
  }

  // HMAC-SHA-256, as hex, of `message` under `vote_key`, made here on first use. The key is made
  // before any await, so two first calls cannot make two; INSERT OR IGNORE keeps the first.
  async #mac(message) {
    const sql = this.ctx.storage.sql;
    let [row] = sql.exec("SELECT key FROM vote_key WHERE id = 1").toArray();
    if (!row) {
      const fresh = [...crypto.getRandomValues(new Uint8Array(32))].map((b) => b.toString(16).padStart(2, "0")).join("");
      sql.exec("INSERT OR IGNORE INTO vote_key (id, key) VALUES (1, ?)", fresh);
      [row] = sql.exec("SELECT key FROM vote_key WHERE id = 1").toArray();
    }
    const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(row.key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(message));
    return [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, "0")).join("");
  }

  // Ends one session: the reader's sign-out.
  endSession(sessionHash) {
    this.ctx.storage.sql.exec("DELETE FROM sessions WHERE token_hash = ?", sessionHash);
    return { ended: true };
  }

  // Ends every session of `tenant`, the session asking among it (ADR-0061), and leaves its AI tools
  // connected (ADR-0091). Answers `{ended}`, how many sessions.
  signOutEverywhere(tenant) {
    const sql = this.ctx.storage.sql;
    const ended = sql.exec("SELECT count(*) AS n FROM sessions WHERE tenant_id = ?", tenant).one().n;
    sql.exec("DELETE FROM sessions WHERE tenant_id = ?", tenant);
    return { ended };
  }

  // Ends every AI tool of `tenant`: its OAuth connections and its MCP token, and leaves its sessions
  // (ADR-0091). No session is checked, since ending access is never unsafe. Answers
  // `{connections, mcp_tokens}`, how many of each were ended, 0 or 1.
  disconnectTools(tenant) {
    const sql = this.ctx.storage.sql;
    const connections = sql.exec("SELECT count(*) AS n FROM connection_stamps WHERE tenant_id = ?", tenant).one().n;
    this.#endConnections(tenant);
    const { revoked: mcp_tokens } = this.revokeMcpToken(tenant);
    return { connections, mcp_tokens };
  }

  // A reader's account links (ADR-0061). Each is a sign-in link's sibling: issued only to a live
  // session's own address, for that session's tenant, keyed by its token's SHA-256, spent once
  // within SIGN_IN_TTL_MS, and good for its one `purpose` (ACCOUNT_PURPOSES) alone.

  // Records an account link for `purpose`, keyed by `codeHash`, for `rawEmail`, a member of
  // `tenant`, and answers `{tenant, email, expires_at}`. Writes nothing and answers `{refused,
  // code}` for an address that is not the tenant's member (`member`), a tenant whose deletion is
  // pending or done (`pending`), a link of the same purpose sent less than SIGN_IN_GAP_MS ago that
  // is still unspent (`gap`), or SIGN_IN_TENANT_DAILY_CAP links for the tenant in a day (`cap`),
  // which bounds the mail a session can make.
  issueAccountLink(tenant, rawEmail, purpose, codeHash, { now = new Date() } = {}) {
    if (!ACCOUNT_PURPOSES.includes(purpose)) return { refused: `an account link is for ${ACCOUNT_PURPOSES.join(" or ")}`, code: "purpose" };
    const email = normalEmail(rawEmail);
    const sql = this.ctx.storage.sql;
    const since = (ms) => stamp(new Date(now.getTime() - ms));
    const count = (where, ...values) => sql.exec(`SELECT count(*) AS n FROM account_links WHERE ${where}`, ...values).one().n;
    sql.exec("DELETE FROM account_links WHERE created_at <= ?", since(SIGN_IN_DAY_MS));
    const [member] = sql.exec(MEMBER_SQL, email).toArray();
    if (!member || member.tenant_id !== tenant) return { refused: `${email} is not invited to ${tenant}`, code: "member" };
    const status = this.tenant(tenant).status;
    if (status === PENDING_DELETION || status === DELETED) return { refused: `${tenant} is ${status}`, code: "pending" };
    if (count("tenant_id = ? AND purpose = ? AND used_at IS NULL AND created_at > ?", tenant, purpose, since(SIGN_IN_GAP_MS)) > 0) {
      return { refused: "a link was sent less than a minute ago", code: "gap" };
    }
    if (count("tenant_id = ? AND created_at > ?", tenant, since(SIGN_IN_DAY_MS)) >= SIGN_IN_TENANT_DAILY_CAP) {
      return { refused: `${SIGN_IN_TENANT_DAILY_CAP} account links were sent to ${tenant}'s reader in a day`, code: "cap" };
    }
    const expires = after(now, SIGN_IN_TTL_MS);
    sql.exec(
      "INSERT INTO account_links (code, purpose, tenant_id, email, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
      codeHash,
      purpose,
      tenant,
      email,
      stamp(now),
      expires,
    );
    return { tenant, email, expires_at: expires };
  }

  // Spends the account link `codeHash` for `purpose` and answers its `{tenant, email}`: the tenant
  // it was issued for, never one the caller names. For ACCOUNT_DELETE it also starts that tenant's
  // grace period, in the same synchronous turn: the tenant becomes `pending_deletion`, its status
  // kept to give back on a cancel, due LEGAL.deletion_grace_days from now; the answer adds the
  // tenant's row. Null, spending nothing, for a link that is unknown, of another purpose, spent or
  // expired; spent and null when its address has since left the tenant's list. `{refused:
  // "pending"}`, spending nothing, for a tenant whose deletion is pending or done, which neither
  // purpose acts on.
  redeemAccountLink(codeHash, purpose, { now = new Date() } = {}) {
    const sql = this.ctx.storage.sql;
    const [link] = sql
      .exec(
        "SELECT tenant_id, email FROM account_links WHERE code = ? AND purpose = ? AND used_at IS NULL AND expires_at > ?",
        codeHash,
        purpose,
        stamp(now),
      )
      .toArray();
    if (!link) return null;
    const row = this.tenant(link.tenant_id);
    if (!row || row.status === PENDING_DELETION || row.status === DELETED) return { refused: "pending" };
    sql.exec("UPDATE account_links SET used_at = ? WHERE code = ?", stamp(now), codeHash);
    const [member] = sql.exec(MEMBER_SQL, link.email).toArray();
    if (!member || member.tenant_id !== link.tenant_id) return null;
    const answer = { tenant: link.tenant_id, email: link.email };
    if (purpose !== ACCOUNT_DELETE) return answer;
    sql.exec(
      "UPDATE tenants SET status = ?, status_before_deletion = ?, deletion_requested_at = ?, deletion_due_at = ?, " +
        "deletion_reminded_at = NULL, updated_at = ? WHERE id = ?",
      PENDING_DELETION,
      row.status,
      stamp(now),
      after(now, LEGAL.deletion_grace_days * DAY_MS),
      stamp(now),
      link.tenant_id,
    );
    // The identities of SHORT_RETENTION's providers go now, not at the end of the grace period, and a
    // cancel does not bring them back (ADR-0105).
    sql.exec(`DELETE FROM identities WHERE provider IN (${SHORT_RETENTION_MARKS}) AND ${IDENTITIES_OF}`, link.tenant_id, ...SHORT_RETENTION);
    return { ...answer, row: this.tenant(link.tenant_id) };
  }

  // Ends `id`'s grace period at its reader's cancel: the status it had before is given back, a
  // paused tenant staying paused, and the deletion's columns are cleared. Answers `{tenant}`, its
  // row, or `{refused}` for a tenant whose deletion is not pending.
  cancelDeletion(id, { now = new Date() } = {}) {
    const row = this.tenant(id);
    if (row?.status !== PENDING_DELETION) return { refused: `${id}'s deletion is not pending` };
    this.ctx.storage.sql.exec(
      "UPDATE tenants SET status = ?, status_before_deletion = NULL, deletion_requested_at = NULL, deletion_due_at = NULL, " +
        "deletion_reminded_at = NULL, updated_at = ? WHERE id = ? AND status = ?",
      TENANT_STATUSES.includes(row.status_before_deletion) ? row.status_before_deletion : ACTIVE,
      stamp(now),
      id,
      PENDING_DELETION,
    );
    return { tenant: this.tenant(id) };
  }

  // Marks the reminder of `id`'s pending deletion as mailed, so the tick mails it once.
  deletionReminded(id, { now = new Date() } = {}) {
    this.ctx.storage.sql.exec(
      "UPDATE tenants SET deletion_reminded_at = ? WHERE id = ? AND status = ?",
      stamp(now),
      id,
      PENDING_DELETION,
    );
    return { tenant: this.tenant(id) };
  }

  // Records a waitlist submission attempt for `ipHash` after checking the hourly per-IP and
  // daily global caps; prunes attempts older than 24 hours first.
  recordWaitlistAttempt(
    ipHash,
    { now = new Date(), ipCap = WAITLIST_IP_HOURLY_CAP, dailyCap = WAITLIST_DAILY_CAP } = {},
  ) {
    const sql = this.ctx.storage.sql;
    const since = (ms) => stamp(new Date(now.getTime() - ms));
    const count = (where, ...values) => sql.exec(`SELECT count(*) AS n FROM ${where}`, ...values).one().n;
    sql.exec("DELETE FROM waitlist_attempts WHERE at <= ?", since(WAITLIST_RATE_DAY_MS));
    if (count("waitlist_attempts WHERE ip_hash = ? AND at > ?", ipHash, since(WAITLIST_RATE_HOUR_MS)) >= ipCap) {
      return { refused: "too many attempts from this address", capped: "ip" };
    }
    if (count("waitlist_attempts WHERE at > ?", since(WAITLIST_RATE_DAY_MS)) >= dailyCap) {
      return { refused: "daily waitlist limit reached", capped: "daily" };
    }
    sql.exec("INSERT INTO waitlist_attempts (ip_hash, at) VALUES (?, ?)", ipHash, stamp(now));
    return { ok: true };
  }

  // Adds or updates a waitlist entry by normalized email, except for an address already in
  // `members` or `pending_members`, which answers `{created: false}` and stores nothing. Keeps the first `created_at` and
  // preserves an existing note when a repeat submission leaves `note` blank.
  joinWaitlist(
    { email: rawEmail, note: rawNote = "", language: rawLang = "en" },
    { now = new Date(), maxEntries = WAITLIST_MAX_ENTRIES } = {},
  ) {
    const email = normalEmail(rawEmail);
    if (!isEmail(email)) return { refused: "enter a valid email address", code: "invalid_email", status: 400 };
    const checkedNote = normalizeNote(rawNote);
    if (checkedNote.refused) return { ...checkedNote, status: 400 };
    const language = normalizeLanguage(rawLang);
    const sql = this.ctx.storage.sql;
    // An address already invited or a reader is stored no entry (the policy keeps none past an
    // invite): it is answered as a repeat submission, so the form and the operator's notice
    // reveal nothing of who is a member.
    const [held] = sql.exec("SELECT email FROM members WHERE email = ? UNION SELECT email FROM pending_members WHERE email = ?", email, email).toArray();
    if (held) return { created: false };
    const at = stamp(now);
    const [existing] = sql
      .exec("SELECT email, note, language, created_at, updated_at FROM waitlist WHERE email = ?", email)
      .toArray();
    if (existing) {
      const nextNote = checkedNote.note === "" ? existing.note : checkedNote.note;
      sql.exec(
        "UPDATE waitlist SET note = ?, language = ?, updated_at = ? WHERE email = ?",
        nextNote,
        language,
        at,
        email,
      );
      const [row] = sql
        .exec("SELECT email, note, language, created_at, updated_at FROM waitlist WHERE email = ?", email)
        .toArray();
      return { entry: { ...row }, created: false };
    }
    const total = sql.exec("SELECT count(*) AS n FROM waitlist").one().n;
    if (total >= maxEntries) {
      return { refused: "waitlist is full", code: "waitlist_full", status: 503 };
    }
    sql.exec(
      "INSERT INTO waitlist (email, note, language, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
      email,
      checkedNote.note,
      language,
      at,
      at,
    );
    const [row] = sql
      .exec("SELECT email, note, language, created_at, updated_at FROM waitlist WHERE email = ?", email)
      .toArray();
    // `count` is the entry count with this one in it, for the operator's notice (hosted_waitlist.js).
    return { entry: { ...row }, created: true, count: total + 1 };
  }

  // Lists waitlist entries in signup order (FIFO).
  waitlistEntries() {
    const entries = this.ctx.storage.sql
      .exec("SELECT email, note, language, created_at, updated_at FROM waitlist ORDER BY created_at ASC, email ASC")
      .toArray()
      .map((row) => ({ ...row }));
    return { count: entries.length, entries };
  }

  // Removes one address from the waitlist (e.g., on invite or deletion request).
  removeWaitlist(rawEmail) {
    const email = normalEmail(rawEmail);
    if (!isEmail(email)) return { refused: "remove needs an email address", status: 400 };
    const sql = this.ctx.storage.sql;
    const [held] = sql.exec("SELECT email FROM waitlist WHERE email = ?", email).toArray();
    if (!held) return { refused: `${email} is not on the waitlist`, status: 404 };
    sql.exec("DELETE FROM waitlist WHERE email = ?", email);
    return { removed: { email } };
  }
}
