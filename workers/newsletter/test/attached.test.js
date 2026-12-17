// A mail forwarded as an attachment: record.js quotes the attached message into the body, where a
// run reads it as it reads an inline forward. Run by the repo root's vitest.
import { describe, expect, it } from "vitest";
import { newsletterRecord } from "../src/record.js";

const mail = (outerText, attachmentType, inner, filename = "issue.eml") =>
  [
    "From: reader@mail.example",
    "Subject: Fwd: Issue 1",
    "Content-Type: multipart/mixed; boundary=B",
    "",
    "--B",
    "Content-Type: text/plain",
    "",
    outerText,
    "--B",
    `Content-Type: ${attachmentType}`,
    `Content-Disposition: attachment; filename=${filename}`,
    "",
    ...inner,
    "--B--",
    "",
  ].join("\r\n");

const ISSUE = ["From: Weekly <news@letters.example>", "Subject: Issue 1", "Content-Type: text/html", "", "<style>p{color:red}</style><p>Hello from the issue.</p>"];

const record = async (raw) => (await newsletterRecord({ raw, from: "reader@mail.example" })).record;

describe("a mail forwarded as an attachment", () => {
  it("quotes the attached message's sender and body, and keeps the outer From", async () => {
    const stored = await record(mail("", "message/rfc822", ISSUE));

    expect(stored.from).toBe("reader@mail.example");
    expect(stored.text).toContain("Forwarded message ---------\nFrom: <news@letters.example>\nSubject: Issue 1");
    expect(stored.text).toContain("Hello from the issue.");
    expect(stored.text).not.toContain("color:red");
    expect(stored.html).toContain("From: &lt;news@letters.example&gt;");
    expect(stored.html).toContain("<p>Hello from the issue.</p>");
  });

  // 200 KB: a quadratic read of it takes tens of seconds and a linear one under a second, so the
  // limit holds on a loaded machine either way.
  it.each(["<", "<style>", "<br "])("reads an unclosed %s repeated over 200 KB in linear time", { timeout: 10_000 }, async (junk) => {
    const inner = [...ISSUE.slice(0, 4), junk.repeat(Math.ceil(200_000 / junk.length))];

    expect((await record(mail("", "message/rfc822", inner))).from).toBe("reader@mail.example");
  });

  it("stores the mail without an attached message that cannot be parsed", async () => {
    const depth = 300;
    const nested = Array.from({ length: depth }, (_, i) => [`Content-Type: multipart/mixed; boundary=N${i}`, "", `--N${i}`]).flat();

    const stored = await record(mail("Outer note.", "message/rfc822", ["From: a@letters.example", ...nested, "", "x"]));

    expect(stored.text.trim()).toBe("Outer note.");
  });

  it("reads no other attachment type", async () => {
    const stored = await record(mail("See attached.", "text/html", ["<p>Not a message.</p>"]));

    expect(stored.text.trim()).toBe("See attached.");
    expect(stored.html).not.toContain("Not a message.");
  });

  it.each(["issue.eml", "ISSUE.EML"])("reads an application/octet-stream attachment named %s as the attached message", async (name) => {
    const stored = await record(mail("", "application/octet-stream", ISSUE, name));

    expect(stored.text).toContain("Forwarded message ---------\nFrom: <news@letters.example>\nSubject: Issue 1");
    expect(stored.html).toContain("<p>Hello from the issue.</p>");
  });

  it("does not read an application/octet-stream attachment whose name does not end in .eml", async () => {
    const stored = await record(mail("See attached.", "application/octet-stream", ISSUE, "issue.eml.bin"));

    expect(stored.text.trim()).toBe("See attached.");
    expect(stored.html).not.toContain("Hello from the issue.");
  });

  it("does not read an .eml attachment of another type", async () => {
    const stored = await record(mail("See attached.", "text/plain", ISSUE, "issue.eml"));

    expect(stored.text.trim()).toBe("See attached.");
  });

  it("prefers a message/rfc822 attachment over an .eml octet-stream one", async () => {
    const other = ["From: Other <other@letters.example>", "Subject: Other", "Content-Type: text/plain", "", "Not this one."];
    const first = mail("", "application/octet-stream", other, "other.eml");
    const second = mail("", "message/rfc822", ISSUE);
    const parts = second.slice(second.indexOf("--B\r\nContent-Type: message/rfc822"));
    const stored = await record(first.replace("--B--\r\n", parts));

    expect(stored.text).toContain("From: <news@letters.example>");
    expect(stored.text).not.toContain("Not this one.");
  });
});
