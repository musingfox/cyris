import { afterEach, describe, expect, it, vi } from "vitest";
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import { ISSUE_MAIL_SQL, receivesIssueMail, sendIssueMail } from "../src/hosted_issue_mail.js";
import { HOSTED_ISSUE_MAIL_FROM, HOSTED_ISSUE_MAIL_FROM_NAME } from "../src/router.js";
import { FLAG_TIMEOUT_MS, ISSUE_MAIL_FLAG } from "../src/hosted_flags.js";
import { REGISTRY_NAME } from "../src/tenant_registry.js";
import { READER_HOST } from "../src/hosted_hosts.js";
import { flagBinding } from "./flag_binding.js";
import { HOSTED_SCHEMA_SQL, SCHEMA_SQL, namespace, registryNamespace } from "./sql_storage.js";

const READER = "reader@reader.example";
const SENDER = { email: "digest@cyris.example", name: "Cyris Digest" };
const ISSUE = { date: "2026-12-10", period: "morning" };
const MAIL_ROW = {
  subject: "Cyris · Morning, Dec 10",
  text: "Cyris · Morning, Dec 10\n\nRead online at https://app.cyris.example/20261210-1",
  html: '<!doctype html><html><body><a href="https://app.cyris.example/20261210-1">Read online</a></body></html>',
};

// The Email Service binding: each send recorded, or each one refused with `refusal`.
function mailBinding(refusal = null) {
  return {
    sent: [],
    async send(message) {
      if (refusal) throw refusal;
      this.sent.push(message);
      return { messageId: `m${this.sent.length}` };
    },
  };
}

// The hosted Worker's env for tenant `alpha`, the one the flag `issue-mail` is on for, with `readers` invited to it,
// and its database holding the schemas and, unless `row` is null, the issue's mail.
async function hosted({ readers = [READER], row = MAIL_ROW, mail = mailBinding() } = {}) {
  const env = {
    TENANT_DB: namespace(),
    ISSUE_MAIL: mail,
    [HOSTED_ISSUE_MAIL_FROM]: SENDER.email,
    [HOSTED_ISSUE_MAIL_FROM_NAME]: SENDER.name,
    FLAGS: flagBinding({ [ISSUE_MAIL_FLAG]: ["alpha"] }),
    [READER_HOST]: "app.cyris.example",
  };
  env.REGISTRY = registryNamespace(env);
  const registry = env.REGISTRY.getByName(REGISTRY_NAME);
  registry.register("alpha");
  // Directly, not by invite: a tenant has one reader now (ADR-0060), and only one made before that
  // rule can hold a second.
  for (const reader of readers) {
    registry.ctx.storage.sql.exec("INSERT INTO members (email, tenant_id, created_at) VALUES (?, ?, ?)", reader, "alpha", "2026-12-01T00:00:00+00:00");
  }
  const db = env.TENANT_DB.getByName("alpha");
  db.query(SCHEMA_SQL);
  db.query(HOSTED_SCHEMA_SQL);
  if (row) {
    db.query("INSERT INTO digest_mails (date, period, subject, text, html) VALUES (?, ?, ?, ?, ?)", [
      ISSUE.date,
      ISSUE.period,
      row.subject,
      row.text,
      row.html,
    ]);
  }
  return { env, db, mail, registry };
}

const logged = () =>
  vi
    .mocked(console.log)
    .mock.calls.filter(([line]) => line === "issue mail")
    .map(([, fields]) => fields);

describe("a hosted issue's mail, sent by the hosted Worker once its run is done", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("sends the issue's stored mail unchanged to each member, from the Worker's sender and reply address", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, mail } = await hosted({ readers: [READER, "second@reader.example"] });

    const outcome = await sendIssueMail(env, "alpha", ISSUE);

    expect(mail.sent.map(({ to, from, replyTo, subject }) => ({ to, from, replyTo, subject }))).toEqual(
      [READER, "second@reader.example"].sort().map((to) => ({ to, from: SENDER, replyTo: LEGAL.contacts.support, subject: MAIL_ROW.subject })),
    );
    // The stored text and HTML are sent as they are, with the one unsubscribe line added to each
    // (hosted_unsubscribe.test.js holds exactly where).
    for (const message of mail.sent) {
      expect(message.text.startsWith(MAIL_ROW.text)).toBe(true);
      expect(message.html.startsWith(MAIL_ROW.html.slice(0, MAIL_ROW.html.lastIndexOf("</body>")))).toBe(true);
    }
    expect(outcome).toMatchObject({ outcome: "sent", sent: 2 });
  });

  it("takes the recipients from the registry's members alone, never from what the container can write", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, db, mail } = await hosted();
    // The container can write any row of its own database: a notify target, and a mail naming
    // another address. Neither reaches a recipient, sender or header.
    db.query("INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)", [
      "notify.email_to",
      JSON.stringify("other@else.example"),
      "2026-12-10T00:00:00+00:00",
    ]);
    db.query("UPDATE digest_mails SET subject = ?, text = ?", ["To: other@else.example", "Bcc: other@else.example"]);

    await sendIssueMail(env, "alpha", ISSUE);

    expect(mail.sent.map(({ to, from, replyTo }) => ({ to, from, replyTo }))).toEqual([
      { to: READER, from: SENDER, replyTo: LEGAL.contacts.support },
    ]);
    expect(Object.keys(mail.sent[0]).sort()).toEqual(["from", "headers", "html", "replyTo", "subject", "text", "to"]);
    // The read takes the three parts of the issue the registry's run names, and no other column.
    expect(ISSUE_MAIL_SQL).toBe("SELECT subject, text, html FROM digest_mails WHERE date = ? AND period = ?");
  });

  it("sends nothing and says no_mail_body when the issue has no stored mail", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, mail } = await hosted({ row: null });

    const outcome = await sendIssueMail(env, "alpha", ISSUE);

    expect(outcome).toMatchObject({ outcome: "skipped", reason: "no_mail_body" });
    expect(mail.sent).toEqual([]);
    expect(logged()).toEqual([expect.objectContaining({ tenant: "alpha", ...ISSUE, outcome: "skipped", reason: "no_mail_body" })]);
  });

  it("sends nothing and says no_reader for a tenant with no member", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, mail } = await hosted({ readers: [] });

    expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "skipped", reason: "no_reader" });
    expect(mail.sent).toEqual([]);
  });

  it("mails the tenant the flag is on for and not another, which it reads nothing of and claims nothing for", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, mail, registry } = await hosted();
    registry.register("bravo");
    const gets = env.TENANT_DB.gets.length;

    expect(await sendIssueMail(env, "bravo", ISSUE)).toBeNull();

    expect(mail.sent).toEqual([]);
    expect(env.TENANT_DB.gets.length).toBe(gets);
    expect(registry.ctx.storage.sql.exec("SELECT * FROM issue_mails").toArray()).toEqual([]);
    expect(logged()).toEqual([]);
    expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "sent" });
    expect(mail.sent).toHaveLength(1);
  });

  it("mails a tenant's next issue once the flag is turned on for it, with the same env and no deploy", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, mail, registry } = await hosted();
    registry.register("bravo");
    registry.ctx.storage.sql.exec("INSERT INTO members (email, tenant_id, created_at) VALUES (?, ?, ?)", "bea@reader.example", "bravo", "2026-12-01T00:00:00+00:00");
    const bravo = env.TENANT_DB.getByName("bravo");
    bravo.query(SCHEMA_SQL);
    bravo.query(HOSTED_SCHEMA_SQL);
    bravo.query("INSERT INTO digest_mails (date, period, subject, text, html) VALUES (?, ?, ?, ?, ?)", [ISSUE.date, ISSUE.period, "B", "t", "<p>h</p>"]);

    expect(await sendIssueMail(env, "bravo", ISSUE)).toBeNull();
    env.FLAGS.turnOn(ISSUE_MAIL_FLAG, "bravo");
    expect(await sendIssueMail(env, "bravo", ISSUE)).toMatchObject({ outcome: "sent", sent: 1 });

    expect(mail.sent.map(({ to, subject }) => [to, subject])).toEqual([["bea@reader.example", "B"]]);
  });

  describe("fails closed: an issue whose flag could not be read is not mailed, and nothing retries it", () => {
    const rows = (registry) => registry.ctx.storage.sql.exec("SELECT * FROM issue_mails").toArray();
    const unreadable = {
      "no FLAGS binding": () => undefined,
      "a flag the app does not hold": () => flagBinding({ other: ["alpha"] }),
      "a binding that throws": () => ({ getBooleanValue: () => { throw new Error("flagship down"); } }),
      "a binding that rejects": () => ({ getBooleanValue: () => Promise.reject(new Error("flagship down")) }),
    };

    for (const [name, binding] of Object.entries(unreadable)) {
      it(`mails nothing, claims nothing and does not throw for ${name}`, async () => {
        vi.spyOn(console, "log").mockImplementation(() => {});
        vi.spyOn(console, "error").mockImplementation(() => {});
        const { env, mail, registry } = await hosted();

        const outcome = await sendIssueMail({ ...env, FLAGS: binding() }, "alpha", ISSUE);

        expect(outcome).toBeNull();
        expect(mail.sent).toEqual([]);
        expect(rows(registry)).toEqual([]);
        expect(logged()).toEqual([]);
      });
    }

    it("mails nothing, claims nothing and does not throw for a binding that never answers within FLAG_TIMEOUT_MS", async () => {
      vi.useFakeTimers();
      vi.spyOn(console, "log").mockImplementation(() => {});
      vi.spyOn(console, "error").mockImplementation(() => {});
      const { env, mail, registry } = await hosted();
      const FLAGS = { getBooleanValue: () => new Promise(() => {}) };

      const sending = sendIssueMail({ ...env, FLAGS }, "alpha", ISSUE);
      await vi.advanceTimersByTimeAsync(FLAG_TIMEOUT_MS);

      expect(await sending).toBeNull();
      expect(mail.sent).toEqual([]);
      expect(rows(registry)).toEqual([]);
      expect(logged()).toEqual([]);
    });
  });

  describe("a test reader's tenant", () => {
    const markTest = (registry, tenant) =>
      registry.ctx.storage.sql.exec("INSERT INTO test_accounts (email, tenant_id, created_at) VALUES ('e2e-x@test.cyris.invalid', ?, '2026-12-10T00:00:00+00:00')", tenant);

    it("is mailed nothing with the flag on, claims nothing and alerts nobody, while a reader's tenant is mailed", async () => {
      vi.spyOn(console, "log").mockImplementation(() => {});
      const fetch = vi.fn();
      vi.stubGlobal("fetch", fetch);
      const { env, mail, registry } = await hosted();
      registry.register("bravo");
      env.FLAGS.turnOn(ISSUE_MAIL_FLAG, "bravo");
      markTest(registry, "bravo");
      const bravo = env.TENANT_DB.getByName("bravo");
      bravo.query(SCHEMA_SQL);
      bravo.query(HOSTED_SCHEMA_SQL);
      bravo.query("INSERT INTO digest_mails (date, period, subject, text, html) VALUES (?, ?, 'B', 't', '<p>h</p>')", [ISSUE.date, ISSUE.period]);
      registry.ctx.storage.sql.exec("INSERT INTO members (email, tenant_id, created_at) VALUES ('e2e-x@test.cyris.invalid', 'bravo', '2026-12-10T00:00:00+00:00')");

      expect(await sendIssueMail(env, "bravo", ISSUE)).toBeNull();

      expect(mail.sent).toEqual([]);
      expect(registry.ctx.storage.sql.exec("SELECT * FROM issue_mails").toArray()).toEqual([]);
      expect(fetch).not.toHaveBeenCalled();
      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "sent" });
      expect(mail.sent.map(({ to }) => to)).toEqual([READER]);
      vi.unstubAllGlobals();
    });

    it("is not mailed, nor is any, when the registry cannot say which tenants are test ones", async () => {
      vi.spyOn(console, "log").mockImplementation(() => {});
      const { env, mail, registry } = await hosted();
      registry.isTestTenant = () => {
        throw new Error("registry down");
      };

      expect(await sendIssueMail(env, "alpha", ISSUE)).toBeNull();

      expect(mail.sent).toEqual([]);
    });
  });

  describe("receivesIssueMail", () => {
    it("asks the binding for the key `issue-mail` with a context of exactly the tenant id", async () => {
      const FLAGS = flagBinding({ [ISSUE_MAIL_FLAG]: ["alpha"] });
      const REGISTRY = registryNamespace();

      expect(ISSUE_MAIL_FLAG).toBe("issue-mail");
      expect(await receivesIssueMail({ FLAGS, REGISTRY }, "alpha")).toBe(true);
      expect(await receivesIssueMail({ FLAGS, REGISTRY }, "bravo")).toBe(false);

      expect(FLAGS.asked).toEqual([
        { key: "issue-mail", fallback: false, context: { tenantId: "alpha" } },
        { key: "issue-mail", fallback: false, context: { tenantId: "bravo" } },
      ]);
    });

    it("is false for no tenant without asking the flag", async () => {
      const FLAGS = flagBinding({ [ISSUE_MAIL_FLAG]: ["alpha"] });

      for (const tenant of [undefined, null, ""]) expect(await receivesIssueMail({ FLAGS }, tenant)).toBe(false);

      expect(FLAGS.getBooleanValue).not.toHaveBeenCalled();
    });
  });

  it("logs one line with the send's time and the mail's size, and no address, even from a refusal that quotes one", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const sent = await hosted();
    await sendIssueMail(sent.env, "alpha", ISSUE);
    const refusal = Object.assign(new Error(`${READER} is suppressed`), { code: "E_RECIPIENT_SUPPRESSED" });
    const refused = await hosted({ mail: mailBinding(refusal) });

    const outcome = await sendIssueMail(refused.env, "alpha", ISSUE);

    expect(outcome).toMatchObject({ outcome: "failed", errors: ["E_RECIPIENT_SUPPRESSED"], sent: 0 });
    const lines = logged();
    expect(lines).toHaveLength(2);
    for (const line of lines) {
      expect(line).toMatchObject({
        tenant: "alpha",
        ...ISSUE,
        text_bytes: new TextEncoder().encode(MAIL_ROW.text).length,
        html_bytes: new TextEncoder().encode(MAIL_ROW.html).length,
      });
      expect(line.send_ms).toHaveLength(1);
      expect(typeof line.read_ms).toBe("number");
      expect(JSON.stringify(line)).not.toContain("@");
    }
  });

  it("sends nothing without its own binding or sender, and never through the sign-in mail's", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, mail } = await hosted();
    const signIn = mailBinding();
    const withSignIn = { ...env, MAIL: signIn, CYRIS_HOSTED_MAIL_FROM: "signin@mail.cyris.example" };

    expect(await sendIssueMail({ ...withSignIn, [HOSTED_ISSUE_MAIL_FROM]: "" }, "alpha", ISSUE)).toMatchObject({ reason: "no_sender" });
    expect(await sendIssueMail({ ...withSignIn, ISSUE_MAIL: undefined }, "alpha", ISSUE)).toMatchObject({ reason: "no_sender" });
    expect(mail.sent).toEqual([]);
    expect(signIn.sent).toEqual([]);
  });

  it("sends from the bare address when no display name is set", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, mail } = await hosted();

    await sendIssueMail({ ...env, [HOSTED_ISSUE_MAIL_FROM_NAME]: undefined }, "alpha", ISSUE);

    expect(mail.sent.map(({ from }) => from)).toEqual([SENDER.email]);
  });

  describe("once for each issue, by the registry's record", () => {
    const rows = (registry) => registry.ctx.storage.sql.exec("SELECT * FROM issue_mails ORDER BY date, period").toArray();
    const silent = () => vi.spyOn(console, "log").mockImplementation(() => {});

    it("mails an issue once, though a later call finds a newer mail or none", async () => {
      silent();
      const { env, db, mail, registry } = await hosted();

      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "sent" });
      db.query("UPDATE digest_mails SET subject = ?", ["Newer"]);
      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "skipped", reason: "already_mailed" });
      db.query("DELETE FROM digest_mails");
      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "skipped", reason: "no_mail_body" });

      expect(mail.sent).toHaveLength(1);
      expect(rows(registry)).toEqual([
        expect.objectContaining({ tenant_id: "alpha", ...ISSUE, state: "sent", reason: null, attempts: 1 }),
      ]);
      expect(logged()).toHaveLength(3);
    });

    it("writes no row for no_sender, no_mail_body or no_reader, so a later mail is still sent", async () => {
      silent();
      const none = await hosted({ row: null });
      await sendIssueMail(none.env, "alpha", ISSUE);
      expect(rows(none.registry)).toEqual([]);
      none.db.query("INSERT INTO digest_mails (date, period, subject, text, html) VALUES (?, ?, ?, ?, ?)", [
        ISSUE.date, ISSUE.period, MAIL_ROW.subject, MAIL_ROW.text, MAIL_ROW.html,
      ]);
      expect(await sendIssueMail(none.env, "alpha", ISSUE)).toMatchObject({ outcome: "sent" });
      expect(none.mail.sent).toHaveLength(1);

      const noReader = await hosted({ readers: [] });
      await sendIssueMail(noReader.env, "alpha", ISSUE);
      await sendIssueMail({ ...noReader.env, ISSUE_MAIL: undefined }, "alpha", ISSUE);
      expect(rows(noReader.registry)).toEqual([]);
    });

    it("mails neither reader again when one send failed and another was accepted", async () => {
      silent();
      const refusal = Object.assign(new Error("suppressed"), { code: "E_RECIPIENT_SUPPRESSED" });
      const sent = [];
      const mail = {
        sent,
        async send(message) {
          if (message.to === READER) throw refusal;
          sent.push(message);
        },
      };
      const { env, registry } = await hosted({ readers: [READER, "second@reader.example"], mail });

      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "failed", sent: 1 });
      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ reason: "already_mailed" });

      expect(sent).toHaveLength(1);
      expect(rows(registry)).toEqual([expect.objectContaining({ state: "sent", reason: "E_RECIPIENT_SUPPRESSED", attempts: 1 })]);
    });

    it("mails an issue again when every send failed, as a second attempt", async () => {
      silent();
      const { env, registry } = await hosted({ mail: mailBinding(Object.assign(new Error("x"), { code: "E_DAILY_LIMIT_EXCEEDED" })) });
      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "failed", sent: 0 });
      expect(rows(registry)).toEqual([expect.objectContaining({ state: "failed", reason: "E_DAILY_LIMIT_EXCEEDED", attempts: 1 })]);

      const working = mailBinding();
      expect(await sendIssueMail({ ...env, ISSUE_MAIL: working }, "alpha", ISSUE)).toMatchObject({ outcome: "sent" });

      expect(working.sent).toHaveLength(1);
      expect(rows(registry)).toEqual([expect.objectContaining({ state: "sent", reason: null, ended_at: expect.any(String), attempts: 2 })]);
    });

    it("sends one mail for two concurrent calls", async () => {
      silent();
      const { env, mail } = await hosted();

      const outcomes = await Promise.all([sendIssueMail(env, "alpha", ISSUE), sendIssueMail(env, "alpha", ISSUE)]);

      expect(mail.sent).toHaveLength(1);
      expect(outcomes.map((outcome) => outcome.outcome).sort()).toEqual(["sent", "skipped"]);
    });

    it("mails another period or date of the tenant on its own, each with its row", async () => {
      silent();
      const { env, db, mail, registry } = await hosted();
      for (const [date, period] of [["2026-12-10", "evening"], ["2026-12-11", "morning"]]) {
        db.query("INSERT INTO digest_mails (date, period, subject, text, html) VALUES (?, ?, ?, ?, ?)", [date, period, "s", "t", "<p>h</p>"]);
      }

      await sendIssueMail(env, "alpha", ISSUE);
      await sendIssueMail(env, "alpha", { date: "2026-12-10", period: "evening" });
      await sendIssueMail(env, "alpha", { date: "2026-12-11", period: "morning" });

      expect(mail.sent).toHaveLength(3);
      expect(rows(registry).map((row) => [row.date, row.period, row.state])).toEqual([
        ["2026-12-10", "evening", "sent"],
        ["2026-12-10", "morning", "sent"],
        ["2026-12-11", "morning", "sent"],
      ]);
    });

    it("keeps no address in the row or the log from a refusal quoting one, and has only the listed columns", async () => {
      silent();
      const refusal = Object.assign(new Error(`${READER} bounced`), { code: `E_${READER}` });
      const { env, registry } = await hosted({ mail: mailBinding(refusal) });

      const outcome = await sendIssueMail(env, "alpha", ISSUE);

      expect(outcome).toMatchObject({ outcome: "failed", errors: ["other"] });
      const [row] = rows(registry);
      expect(row.reason).toBe("other");
      expect(JSON.stringify(row)).not.toContain("@");
      expect(JSON.stringify(logged())).not.toContain("@");
      expect(Object.keys(row)).toEqual(["tenant_id", "date", "period", "state", "reason", "attempts", "claimed_at", "ended_at"]);
    });

    it("stores a code off the list as other, whatever a caller passes", async () => {
      const { registry } = await hosted();
      registry.claimIssueMail("alpha", ISSUE);
      registry.endIssueMail("alpha", ISSUE, { accepted: 0, reason: "free text, with words" });
      expect(rows(registry)[0]).toMatchObject({ state: "failed", reason: "other" });
    });

    it("clears the reason and the end of a failed row when it is claimed again", async () => {
      const { registry } = await hosted();
      registry.claimIssueMail("alpha", ISSUE);
      registry.endIssueMail("alpha", ISSUE, { accepted: 0, reason: "E_DAILY_LIMIT_EXCEEDED" });
      expect(rows(registry)[0]).toMatchObject({ state: "failed", reason: "E_DAILY_LIMIT_EXCEEDED", attempts: 1 });

      expect(registry.claimIssueMail("alpha", ISSUE)).toBe(true);

      expect(rows(registry)).toEqual([expect.objectContaining({ state: "claimed", reason: null, ended_at: null, attempts: 2 })]);
      expect(registry.claimIssueMail("alpha", ISSUE)).toBe(false);
    });

    it("stores the first error's code when several sends fail", async () => {
      silent();
      const codes = ["E_ACCOUNT_SUSPENDED", "E_DAILY_LIMIT_EXCEEDED"];
      const mail = {
        sent: [],
        async send() {
          throw Object.assign(new Error("refused"), { code: codes.shift() });
        },
      };
      const { env, registry } = await hosted({ readers: [READER, "second@reader.example"], mail });

      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({
        outcome: "failed",
        errors: ["E_ACCOUNT_SUSPENDED", "E_DAILY_LIMIT_EXCEEDED"],
      });
      expect(rows(registry)[0]).toMatchObject({ state: "failed", reason: "E_ACCOUNT_SUSPENDED" });
    });

    it("ends only a claimed row, and no row that was never claimed", async () => {
      const { registry } = await hosted();
      registry.endIssueMail("alpha", ISSUE, { accepted: 1 });
      expect(rows(registry)).toEqual([]);

      registry.claimIssueMail("alpha", ISSUE);
      registry.endIssueMail("alpha", ISSUE, { accepted: 1 });
      const sent = rows(registry)[0];
      registry.endIssueMail("alpha", ISSUE, { accepted: 0, reason: "E_ACCOUNT_SUSPENDED" });
      expect(rows(registry)[0]).toEqual(sent);

      registry.ctx.storage.sql.exec("UPDATE issue_mails SET state = 'failed', reason = 'other'");
      const failed = rows(registry)[0];
      registry.endIssueMail("alpha", ISSUE, { accepted: 1 });
      expect(rows(registry)[0]).toEqual(failed);
    });

    it("sends nothing when the claim throws", async () => {
      silent();
      const { env, mail, registry } = await hosted();
      registry.claimIssueMail = () => {
        throw new Error("storage");
      };

      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "failed" });
      expect(mail.sent).toEqual([]);
    });

    it("does not throw when the end cannot be recorded, reports the sends, and a second call sends nothing", async () => {
      silent();
      const { env, mail, registry } = await hosted();
      const end = registry.endIssueMail;
      registry.endIssueMail = () => {
        throw new Error("storage");
      };

      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ outcome: "sent", sent: 1 });
      registry.endIssueMail = end;
      expect(await sendIssueMail(env, "alpha", ISSUE)).toMatchObject({ reason: "already_mailed" });

      expect(mail.sent).toHaveLength(1);
      expect(rows(registry)).toEqual([expect.objectContaining({ state: "claimed", ended_at: null })]);
      expect(logged()).toHaveLength(2);
    });

    it("keeps the issue's row when the tenant is deleted", async () => {
      silent();
      const { env, registry } = await hosted();
      await sendIssueMail(env, "alpha", ISSUE);

      registry.deleteTenant("alpha");

      expect(rows(registry)).toEqual([expect.objectContaining({ tenant_id: "alpha", state: "sent" })]);
    });
  });
});
