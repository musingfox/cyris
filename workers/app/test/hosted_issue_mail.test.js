import { afterEach, describe, expect, it, vi } from "vitest";
import LEGAL from "../src/hosted_legal.json" with { type: "json" };
import { ISSUE_MAIL_SQL, sendIssueMail } from "../src/hosted_issue_mail.js";
import { HOSTED_ISSUE_MAIL_FROM, HOSTED_ISSUE_MAIL_FROM_NAME, HOSTED_ISSUE_MAIL_PILOT_TENANT } from "../src/router.js";
import { REGISTRY_NAME } from "../src/tenant_registry.js";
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

// The hosted Worker's env for tenant `alpha`, the one the pilot names, with `readers` invited to it,
// and its database holding the schemas and, unless `row` is null, the issue's mail.
async function hosted({ readers = [READER], row = MAIL_ROW, mail = mailBinding() } = {}) {
  const env = {
    TENANT_DB: namespace(),
    ISSUE_MAIL: mail,
    [HOSTED_ISSUE_MAIL_FROM]: SENDER.email,
    [HOSTED_ISSUE_MAIL_FROM_NAME]: SENDER.name,
    [HOSTED_ISSUE_MAIL_PILOT_TENANT]: "alpha",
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
  afterEach(() => vi.restoreAllMocks());

  it("sends the issue's stored mail unchanged to each member, from the Worker's sender and reply address", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, mail } = await hosted({ readers: [READER, "second@reader.example"] });

    const outcome = await sendIssueMail(env, "alpha", ISSUE);

    expect(mail.sent).toEqual(
      [READER, "second@reader.example"].sort().map((to) => ({
        to,
        from: SENDER,
        replyTo: LEGAL.contacts.support,
        ...MAIL_ROW,
      })),
    );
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
    expect(Object.keys(mail.sent[0]).sort()).toEqual(["from", "html", "replyTo", "subject", "text", "to"]);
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

  it("mails no tenant the pilot does not name, and reads nothing of it", async () => {
    vi.spyOn(console, "log").mockImplementation(() => {});
    const { env, mail } = await hosted();
    const gets = env.TENANT_DB.gets.length;

    expect(await sendIssueMail({ ...env, [HOSTED_ISSUE_MAIL_PILOT_TENANT]: "bravo" }, "alpha", ISSUE)).toBeNull();
    expect(await sendIssueMail({ ...env, [HOSTED_ISSUE_MAIL_PILOT_TENANT]: undefined }, "alpha", ISSUE)).toBeNull();

    expect(mail.sent).toEqual([]);
    expect(env.TENANT_DB.gets.length).toBe(gets);
    expect(logged()).toEqual([]);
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
});
