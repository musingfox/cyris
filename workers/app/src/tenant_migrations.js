// A hosted tenant's schema, brought to this build's by its own Durable Object as it wakes, before
// any entry reads it (docs/decisions/0063-a-hosted-tenants-database-is-migrated-as-its-object-wakes.md).
// The steps are the ones a run's boot applies (ADR-0016), read from the one list both runtimes
// read, src/cyris/adapters/store/migrations.json, under the same rules as `apply_steps` in
// src/cyris/adapters/store/migrations.py: schema.sql first, then each step not in
// `schema_migrations`, in order, its SQL skipped when its precondition does not hold, its id
// recorded either way; a step that fails stops the run, unrecorded, and names its id. Here each step
// also runs in one transaction, so a failed one leaves none of its writes.
// No workerd-only imports: vitest runs this under Node.

import LISTED from "../../../src/cyris/adapters/store/migrations.json";
import HOSTED_SCHEMA_SQL from "../../../src/cyris/adapters/store/hosted_schema.sql";
import SCHEMA_SQL from "../../../src/cyris/adapters/store/schema.sql";

export const MIGRATIONS = LISTED.steps;

const hasTable = (sql, name) =>
  sql.exec("SELECT 1 AS found FROM sqlite_master WHERE type = 'table' AND name = ?", name).toArray().length > 0;

// `requires` holds when the table exists and has, or lacks, the column, as `_holds` reads it.
function holds(sql, { table, column, present }) {
  const names = sql.exec(`PRAGMA table_info("${table.replaceAll('"', '""')}")`).toArray().map((row) => row.name);
  return names.length > 0 && names.includes(column) === present;
}

// Whether the object holds a tenant's schema: schema.sql's version table, which every seed and
// every restored tenant's dump has. An object never seeded, an erased one, and one a restore has
// not filled yet hold none, and are left empty, so a restore still finds no table.
export const holdsTenantSchema = (sql) => hasTable(sql, "schema_migrations");

// The id of the step a migration error names, or null for any other error: what a caller that only
// holds the error's message, as one that crossed a Durable Object call does, tells a failed
// migration by.
export const failedStep = (error) => /^migration (\S+) failed/.exec(String(error?.message ?? error))?.[1] ?? null;

// Applies both schemas and every pending step of `steps` to the tenant whose object `storage` is,
// and answers the ids it recorded, in order; null for an object that holds no tenant's schema,
// unless `create`, a new tenant's setup, gives it one. Throws `migration <id> failed: <reason>` for
// a step that failed. Every call is synchronous, so no other event of the object runs between its
// reads and its writes.
export function migrateTenant(storage, steps = MIGRATIONS, { create = false } = {}) {
  const sql = storage.sql;
  if (!create && !holdsTenantSchema(sql)) return null;
  sql.exec(SCHEMA_SQL);
  sql.exec(HOSTED_SCHEMA_SQL);
  const applied = new Set(sql.exec("SELECT id FROM schema_migrations").toArray().map((row) => row.id));
  const ran = [];
  for (const step of steps) {
    if (applied.has(step.id)) continue;
    try {
      storage.transactionSync(() => {
        if (!step.requires || holds(sql, step.requires)) sql.exec(step.statements.join(";\n"));
        sql.exec("INSERT OR IGNORE INTO schema_migrations (id) VALUES (?)", step.id);
      });
    } catch (error) {
      throw new Error(`migration ${step.id} failed: ${error?.message ?? error}`);
    }
    ran.push(step.id);
  }
  return ran;
}
