// A mail forwarded as an attachment: record.js quotes the attached message into the body, where a
// run reads it as it reads an inline forward. Run by the repo root's vitest.
import { describe, expect, it } from "vitest";
import { newsletterRecord } from "../src/record.js";

const mail = (outerText, attachmentType, inner) =>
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
    "Content-Disposition: attachment; filename=issue.eml",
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
});
