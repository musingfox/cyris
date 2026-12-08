// The hosted Worker's daily copy of readings: once a day, in the same tick as the backup
// (hosted_backup.js), every reading of every tenant that has been open a day and was never copied is
// written, de-identified, to the R2 bucket READING, as one NDJSON object for the day. The copy is
// not the backup: its own bucket, with no lifecycle rule, and it holds no tenant, address, issue,
// row id or instant, so an object cannot be traced to a tenant. To keep it so, the day's rows of all
// tenants are shuffled into one object under a random name with no metadata of its own, and a tenant
// whose readings are not copied (pending deletion, deleted) is left out. A row is marked copied in
// its tenant's object before the object is written, so a failed write loses a day's rows and a rerun
// of the tick never repeats one. The backup is taken before the copy, so a restore of a backup into a
// tenant brings back rows the backup held unmarked, and the next copy takes them again. A tenant that fails is logged and the others go on; nothing here reaches the backup.

import { backupDue } from "./hosted_backup.js";
import { tenantDb } from "./tenant_db.js";
import { tenantRegistry } from "./tenant_registry.js";
import { PENDING_DELETION, DELETED } from "./tenant_status.js";

// The R2 binding of wrangler.hosted.toml the copy goes to.
export const READING_BINDING = "READING";

const CONTENT_TYPE = "application/x-ndjson";

const message = (error) => String(error?.message ?? error);

// `rows` in a random order, Fisher-Yates over `random(n)`, an integer in [0, n).
export function shuffled(rows, random = (n) => crypto.getRandomValues(new Uint32Array(1))[0] % n) {
  const out = [...rows];
  for (let i = out.length - 1; i > 0; i--) {
    const j = random(i + 1);
    [out[i], out[j]] = [out[j], out[i]];
  }
  return out;
}

// Copies the day's readings of every tenant to one new object of READING. Without the binding
// nothing is read, so nothing is marked copied. Never throws. Answers `{unbound}`, or `{rows,
// failed, key}`: how many rows were written, how many tenants failed, and the object's name, null
// when no row was due or the write failed; logs the counts as one line, with no tenant in it.
export async function copyReadings(env, { now = new Date(), random, name = () => `${crypto.randomUUID()}.ndjson` } = {}) {
  const bucket = env[READING_BINDING];
  if (!bucket) return { unbound: `no ${READING_BINDING} binding` };
  const done = { rows: 0, failed: 0, key: null };
  let tenants;
  try {
    tenants = (await tenantRegistry(env).tenants()).filter((row) => row.status !== DELETED && row.status !== PENDING_DELETION);
  } catch (error) {
    console.log("hosted reading copy failed", { step: "list", error: message(error) });
    return { ...done, failed: 1 };
  }
  const rows = [];
  for (const tenant of tenants) {
    try {
      rows.push(...(await tenantDb(env, tenant.id).takeReadings({ timeZone: tenant.timezone, now })));
    } catch (error) {
      done.failed += 1;
      console.log("hosted reading copy failed", { step: "read", tenant: tenant.id, error: message(error) });
    }
  }
  if (rows.length) {
    const key = name();
    try {
      await bucket.put(key, `${shuffled(rows, random).map((row) => JSON.stringify(row)).join("\n")}\n`, {
        httpMetadata: { contentType: CONTENT_TYPE },
      });
      done.rows = rows.length;
      done.key = key;
    } catch (error) {
      done.failed += 1;
      console.log("hosted reading copy failed", { step: "write", lost: rows.length, error: message(error) });
    }
  }
  console.log("hosted reading copy", { rows: done.rows, failed: done.failed });
  return done;
}

// What the tick of `now` does for the copy: at the backup's hour, after the backup, the copy, and
// nothing in any other hour.
export async function dailyReadingCopy(env, { now = new Date() } = {}) {
  return backupDue(now) ? copyReadings(env, { now }) : null;
}
