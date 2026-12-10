import { describe, expect, it, vi } from "vitest";
import WORDING from "../src/hosted_alerts.json" with { type: "json" };
import { mailFailureAlert, mailTenant } from "../src/hosted_alerts.js";
import { createAccountLinks, createMailer, settleDeletion } from "../src/hosted_account.js";
import { createSignIn } from "../src/hosted_login.js";

// A failed mail is told to the operator once, by kind and tenant, naming neither the address, the
// link nor its token (ADR-0035); a send that goes, or a link the registry declines to issue, tells
// no one. The routes' own answers are in hosted_login.test.js and hosted_account.test.js.

const DOMAIN = "app.cyris.example";
const SENDER = "cyris@mail.example";
const ADDRESS = "ana@example.com";

const refusing = () => ({ send: vi.fn(async () => Promise.reject(Object.assign(new Error(`refused ${ADDRESS}`), { code: "E_REFUSED" }))) });
const working = () => ({ send: vi.fn(async () => ({ messageId: "m1" })) });

describe("the alert of a mail that was not sent", () => {
  it("names the mail and the cause from hosted_alerts.json, and holds neither address, link nor token", () => {
    const alert = mailFailureAlert("invitation", "send_failed");

    expect(alert.subject).toBe(WORDING.mail_failed);
    expect(alert.body).toContain(WORDING.mail_kinds.invitation);
    expect(alert.body).toContain(WORDING.mail_causes.send_failed);
    expect(mailTenant(null)).toBe(WORDING.mail_no_tenant);
    expect(mailTenant("alpha")).toBe("alpha");
  });
});

describe("createSignIn's alert", () => {
  const issue = async () => ({ tenant: "alpha", expires_at: "2026-11-20T06:15:00+00:00" });

  it("is raised once for a send that fails, naming the kind and the tenant", async () => {
    const alert = vi.fn();

    const answer = await createSignIn({ issue, mail: refusing(), from: SENDER, domain: DOMAIN, alert })(ADDRESS);
    const invited = await createSignIn({ issue, mail: refusing(), from: SENDER, domain: DOMAIN, alert })(ADDRESS, { invitation: true });

    expect(answer.error).toContain("E_REFUSED");
    expect(invited.error).toContain("E_REFUSED");
    expect(alert.mock.calls).toEqual([
      ["sign_in", "alpha", "send_failed"],
      ["invitation", "alpha", "send_failed"],
    ]);
  });

  it("is raised once, with no tenant, for a config that lacks the binding, the sender or the domain", async () => {
    const alert = vi.fn();
    const mail = working();

    for (const deps of [
      { mail: undefined, from: SENDER, domain: DOMAIN },
      { mail, from: "", domain: DOMAIN },
      { mail, from: SENDER, domain: undefined },
    ]) {
      alert.mockClear();
      const answer = await createSignIn({ issue, ...deps, alert })(ADDRESS);

      expect(answer.error).toContain("no link can be mailed");
      expect(alert.mock.calls).toEqual([["sign_in", null, "unset"]]);
    }
  });

  it("is raised with no tenant for an address invited with none yet", async () => {
    const alert = vi.fn();

    await createSignIn({ issue: async () => ({ tenant: null }), mail: refusing(), from: SENDER, domain: DOMAIN, alert })(ADDRESS, { invitation: true });

    expect(alert.mock.calls).toEqual([["invitation", null, "send_failed"]]);
  });

  it("is not raised for a mail that went or a link the registry declined to issue", async () => {
    const alert = vi.fn();

    const sent = await createSignIn({ issue, mail: working(), from: SENDER, domain: DOMAIN, alert })(ADDRESS);
    for (const capped of [undefined, "address"]) {
      const mail = working();
      const refused = await createSignIn({ issue: async () => ({ refused: "not on the list", capped }), mail, from: SENDER, domain: DOMAIN, alert })(ADDRESS);
      expect(refused).toEqual({ refused: "not on the list" });
      expect(mail.send).not.toHaveBeenCalled();
    }

    expect(sent.sent).toBe(true);
    expect(alert).not.toHaveBeenCalled();
  });

  it("never changes the answer when the alert throws or rejects", async () => {
    for (const alert of [
      () => {
        throw new Error("no webhook");
      },
      async () => Promise.reject(new Error("no webhook")),
    ]) {
      const answer = await createSignIn({ issue, mail: refusing(), from: SENDER, domain: DOMAIN, alert })(ADDRESS);

      expect(answer).toEqual({ error: "the sign-in mail was not sent: E_REFUSED" });
    }
  });
});

describe("createMailer's alert", () => {
  const build = () => ({ to: ADDRESS, subject: "s", text: "t", html: "h" });

  it("is raised once for a send that fails, naming the caller's kind and tenant", async () => {
    const alert = vi.fn();
    const send = createMailer({ mail: refusing(), from: SENDER, domain: DOMAIN, alert });

    const answer = await send(build, { kind: "deletion_pending", tenant: "alpha" });

    expect(answer).toEqual({ error: "the account mail was not sent: E_REFUSED" });
    expect(alert.mock.calls).toEqual([["deletion_pending", "alpha", "send_failed"]]);
  });

  it("is raised once for a config that lacks the binding, the sender or the domain", async () => {
    const mail = working();

    for (const deps of [
      { mail: undefined, from: SENDER, domain: DOMAIN },
      { mail, from: "", domain: DOMAIN },
      { mail, from: SENDER, domain: undefined },
    ]) {
      const alert = vi.fn();
      const answer = await createMailer({ ...deps, alert })(build, { kind: "account_export", tenant: "alpha" });

      expect(answer.error).toContain("nothing can be mailed");
      expect(alert.mock.calls).toEqual([["account_export", "alpha", "unset"]]);
    }
    expect(mail.send).not.toHaveBeenCalled();
  });

  it("is not raised for a mail that went, and never changes the answer when it throws", async () => {
    const alert = vi.fn();

    expect(await createMailer({ mail: working(), from: SENDER, domain: DOMAIN, alert })(build, { kind: "account_export", tenant: "alpha" })).toEqual({ sent: true });
    expect(alert).not.toHaveBeenCalled();
    const throwing = createMailer({ mail: refusing(), from: SENDER, domain: DOMAIN, alert: () => Promise.reject(new Error("x")) });
    expect(await throwing(build, { kind: "account_export", tenant: "alpha" })).toEqual({ error: "the account mail was not sent: E_REFUSED" });
  });

  it("is raised by an account link's mail, once, by its purpose, and not for a registry's refusal", async () => {
    const alert = vi.fn();
    const send = createMailer({ mail: refusing(), from: SENDER, domain: DOMAIN, alert });
    const issue = async (tenant, email, purpose) => (purpose === "refused" ? { refused: "gap", code: "gap" } : { email });

    for (const purpose of ["export", "delete"]) await createAccountLinks({ issue, send })("alpha", ADDRESS, purpose, "en");
    const declined = await createAccountLinks({ issue, send })("alpha", ADDRESS, "refused", "en");

    expect(declined).toEqual({ refused: "gap", code: "gap" });
    expect(alert.mock.calls).toEqual([
      ["account_export", "alpha", "send_failed"],
      ["account_delete", "alpha", "send_failed"],
    ]);
  });

  it("is raised by a reminder that fails, once for each address, by the tenant", async () => {
    const alert = vi.fn();
    const send = createMailer({ mail: refusing(), from: SENDER, domain: DOMAIN, alert });
    const now = new Date("2026-11-20T06:00:00Z");
    const row = { id: "alpha", deletion_due_at: "2026-11-22T06:00:00+00:00", timezone: "UTC", deletion_reminded_at: null, status: "pending_deletion" };
    const deps = {
      language: async () => "en",
      members: async () => [{ email: ADDRESS }, { email: "bo@example.com" }],
      tenant: async () => ({ ...row }),
      reminded: vi.fn(),
      send,
    };

    const settled = await settleDeletion(row, now, deps);

    expect(settled.held).toBeTruthy();
    expect(alert.mock.calls).toEqual([
      ["deletion_reminder", "alpha", "send_failed"],
      ["deletion_reminder", "alpha", "send_failed"],
    ]);
  });
});
