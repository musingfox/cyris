import { describe, expect, it } from "vitest";
import { registryObject } from "./sql_storage.js";

const NOW = new Date("2026-12-24T06:00:00Z");

const mail = (registry, tenant, date, period, { state = "sent", reason = null, attempts = 1, claimed = `${date}T05:00:00+00:00`, ended = `${date}T05:00:01+00:00` } = {}) =>
  registry.ctx.storage.sql.exec(
    "INSERT INTO issue_mails (tenant_id, date, period, state, reason, attempts, claimed_at, ended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    tenant,
    date,
    period,
    state,
    reason,
    attempts,
    claimed,
    ended,
  );

describe("the registry's report of each tenant's latest issue mail", () => {
  it("answers one row per registered tenant, with the latest issue's record and null for a tenant never mailed", () => {
    const registry = registryObject();
    registry.register("alpha", { now: NOW });
    registry.register("bravo", { status: "paused", now: NOW });
    mail(registry, "alpha", "2026-12-22", "morning");
    mail(registry, "alpha", "2026-12-23", "morning", { state: "failed", reason: "send_failed", attempts: 2 });

    const { tenants } = registry.issueMailReport();

    expect(tenants).toEqual([
      {
        tenant: "alpha",
        status: "active",
        date: "2026-12-23",
        period: "morning",
        state: "failed",
        reason: "send_failed",
        attempts: 2,
        claimed_at: "2026-12-23T05:00:00+00:00",
        ended_at: "2026-12-23T05:00:01+00:00",
      },
      { tenant: "bravo", status: "paused", date: null, period: null, state: null, reason: null, attempts: null, claimed_at: null, ended_at: null },
    ]);
  });

  it("orders issues by date and then the day's period order, not by claim time or the period's spelling", () => {
    const registry = registryObject();
    registry.register("alpha", { now: NOW });
    // The evening's claim is the earlier one, and "evening" sorts before "morning" as a string.
    mail(registry, "alpha", "2026-12-23", "morning", { claimed: "2026-12-23T23:00:00+00:00" });
    mail(registry, "alpha", "2026-12-23", "evening", { claimed: "2026-12-23T01:00:00+00:00" });
    expect(registry.issueMailReport().tenants[0]).toMatchObject({ date: "2026-12-23", period: "evening" });

    mail(registry, "alpha", "2026-12-24", "morning", { claimed: "2026-12-24T00:00:00+00:00" });
    expect(registry.issueMailReport().tenants[0]).toMatchObject({ date: "2026-12-24", period: "morning" });
  });

  it("holds no member's address", () => {
    const registry = registryObject();
    registry.register("alpha", { now: NOW });
    registry.ctx.storage.sql.exec("INSERT INTO members (email, tenant_id, created_at) VALUES (?, ?, ?)", "ana@example.com", "alpha", "2026-12-01T00:00:00+00:00");
    mail(registry, "alpha", "2026-12-23", "morning");

    expect(JSON.stringify(registry.issueMailReport())).not.toMatch(/@/);
  });
});
