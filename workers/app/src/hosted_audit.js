// The operator's audit log: one row in the registry (tenant_registry.js) for each request an
// operator's identity makes to a route that reads or changes tenant data, written before the
// route acts; a request whose row cannot be written is refused (hosted_router.js). Why the
// registry, and why a /query is recorded as its statement's shape and not its text or a hash:
// docs/decisions/0056-operator-accesses-are-recorded-in-the-registry-before-they-act.md.
//
// Append-only by construction: the registry's only write is ADD below, its only delete
// is CLEAR, the retention's, by age alone, no route changes a row, and /query answers from a tenant's
// own object, which never holds this table. No workerd-only imports: vitest runs this under Node.

// How long a record is kept: a reader's data is kept until 12 months pass without a sign-in
// (hosted_legal.json `inactive_months`), and a request about it may take `answer_days.see`
// twice over, so a year of accesses and the longest answer to a request about them fit.
// grade A: a reader asking who read their digest in the past year can still be answered
// (ADR-0056); the product owner reviews the period.
export const AUDIT_KEPT_DAYS = 400;
export const AUDIT_DAY_MS = 24 * 60 * 60 * 1000;

// `tenant_id` is the tenant the route's path names, or null for a route that reads every tenant
// (the spend list, the backup). `sql` is a /query's statement shape (statementShape), else null.
// AUTOINCREMENT, so an id the retention cleared is never given again and a gap is visible.
export const AUDIT_SCHEMA = `
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  identity TEXT NOT NULL,
  tenant_id TEXT,
  method TEXT NOT NULL,
  path TEXT NOT NULL,
  sql TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_log_tenant ON audit_log(tenant_id, id);
CREATE INDEX IF NOT EXISTS idx_audit_log_at ON audit_log(at);`;

const ADD = "INSERT INTO audit_log (at, identity, tenant_id, method, path, sql) VALUES (?, ?, ?, ?, ?, ?)";
const CLEAR = "DELETE FROM audit_log WHERE at < ?";
// A tenant's own records and every one that reached all tenants at once, oldest first.
const LIST =
  "SELECT id, at, identity, tenant_id, method, path, sql FROM audit_log WHERE tenant_id = ? OR tenant_id IS NULL ORDER BY id";

// In one left-to-right pass: a quoted name, kept; a string or blob literal, which becomes '?',
// closed or not; a comment, which becomes a space; a number, which becomes ?. A name's own digits
// (t1) are not a number, since one follows a letter.
const TOKENS = /("(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])|'(?:[^']|'')*(?:'|$)|--[^\n]*|\/\*[\s\S]*?(?:\*\/|$)|(?<![\w$.])(?:0[xX][0-9a-fA-F]+|\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+)/g;

// A statement as the log records it: its verbs, tables and columns, with every literal value
// replaced, so the log says what a query read or changed without copying a reader's data into a
// table that outlives a deletion. Bound params are never recorded.
export function statementShape(sql) {
  return sql.replace(TOKENS, (token, name) => {
    if (name !== undefined) return name;
    if (token.startsWith("'")) return "'?'";
    if (token.startsWith("--") || token.startsWith("/*")) return " ";
    return "?";
  });
}

const text = (value) => typeof value === "string" && value !== "";

// Why `access` cannot be recorded, or null: an identity, a method and a path, each a non-empty
// string; a tenant and a statement, each a string or null.
function refuseAccess(access) {
  for (const key of ["identity", "method", "path"]) if (!text(access?.[key])) return `an access names its ${key}`;
  for (const key of ["tenant", "sql"]) {
    if (access[key] !== null && access[key] !== undefined && typeof access[key] !== "string") {
      return `an access's ${key} is a string or null`;
    }
  }
  return null;
}

// Clears what the retention no longer keeps, then adds one record, stamped `at`, and answers
// `{recorded}`, its id; or `{refused}`, writing nothing.
export function recordAccess(sql, access, at, keptFrom) {
  const refused = refuseAccess(access);
  if (refused) return { refused };
  sql.exec(CLEAR, keptFrom);
  sql.exec(ADD, at, access.identity, access.tenant ?? null, access.method, access.path, access.sql ?? null);
  return { recorded: sql.exec("SELECT last_insert_rowid() AS id").one().id };
}

// `tenant`'s records, as the operator's list route answers them.
export function auditLog(sql, tenant) {
  const accesses = sql.exec(LIST, tenant).toArray().map((row) => ({ ...row }));
  return { tenant, kept_days: AUDIT_KEPT_DAYS, accesses };
}
