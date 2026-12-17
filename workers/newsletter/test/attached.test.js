// A mail forwarded as an attachment: record.js quotes the attached message into the body, where a
// run reads it as it reads an inline forward, and when it reads none, records the types of the
// mail's attachments for the hosted Inbox. Run by the repo root's vitest.
import { describe, expect, it } from "vitest";
import { SKIPPED_TYPES_KEPT, newsletterRecord } from "../src/record.js";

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
    expect(stored).not.toHaveProperty("skipped_attachments");
  });

  // 200 KB: a quadratic read of it takes tens of seconds and a linear one under a second, so the
  // limit holds on a loaded machine either way.
  it.each(["<", "<style>", "<br "])("reads an unclosed %s repeated over 200 KB in linear time", { timeout: 10_000 }, async (junk) => {
    const inner = [...ISSUE.slice(0, 4), junk.repeat(Math.ceil(200_000 / junk.length))];

    expect((await record(mail("", "message/rfc822", inner))).from).toBe("reader@mail.example");
  });

  it("stores the mail without an attached message that cannot be parsed, and records its type", async () => {
    const depth = 300;
    const nested = Array.from({ length: depth }, (_, i) => [`Content-Type: multipart/mixed; boundary=N${i}`, "", `--N${i}`]).flat();

    const stored = await record(mail("Outer note.", "message/rfc822", ["From: a@letters.example", ...nested, "", "x"]));

    expect(stored.text.trim()).toBe("Outer note.");
    expect(stored.skipped_attachments).toEqual(["message/rfc822"]);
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

// A mail of several parts after its text, each `[headers, body]`.
const parts = (outerText, ...rest) =>
  [
    "From: reader@mail.example",
    "Subject: Fwd: Issue 1",
    "Content-Type: multipart/mixed; boundary=B",
    "",
    "--B",
    "Content-Type: text/plain",
    "",
    outerText,
    ...rest.flatMap(([headers, body]) => ["--B", ...headers, "", ...body]),
    "--B--",
    "",
  ].join("\r\n");

const attachment = (type, name) => [[`Content-Type: ${type}; name=${name}`, `Content-Disposition: attachment; filename=${name}`, "Content-Transfer-Encoding: base64"], ["SGVsbG8="]];

describe("the attachments a mail carries that no run reads", () => {
  it("records the type of each one when no original message was read, and nothing of its name", async () => {
    const stored = await record(
      parts("See attached.", attachment("application/pdf", "issue-one.pdf"), attachment("application/vnd.ms-outlook", "issue-two.msg"), attachment("application/pdf", "issue-three.pdf")),
    );

    expect(stored.skipped_attachments).toEqual(["application/pdf", "application/vnd.ms-outlook"]);
    expect(JSON.stringify(stored)).not.toMatch(/issue-(one|two|three)/);
    expect(JSON.stringify(stored)).not.toContain("SGVsbG8=");
  });

  it("records none when the attached message was read, whatever else is attached", async () => {
    const stored = await record(
      parts("", [["Content-Type: message/rfc822", "Content-Disposition: attachment; filename=issue.eml"], ISSUE], attachment("application/pdf", "extra.pdf")),
    );

    expect(stored.text).toContain("From: <news@letters.example>");
    expect(stored).not.toHaveProperty("skipped_attachments");
  });

  it("records none for an inline image, by cid or with no disposition", async () => {
    const image = (headers) => [["Content-Type: image/png", "Content-Transfer-Encoding: base64", ...headers], ["iVBORw0KGgo="]];
    const stored = await record(parts("A note.", image(["Content-ID: <logo@mail.example>", "Content-Disposition: inline"]), image([])));

    expect(stored.text.trim()).toBe("A note.");
    expect(stored).not.toHaveProperty("skipped_attachments");
  });

  it("records a type no media type is named as application/octet-stream, and a few types at most", async () => {
    const many = Array.from({ length: SKIPPED_TYPES_KEPT + 5 }, (_, i) => attachment(`application/x-part-${i}`, `p${i}.bin`));
    const stored = await record(parts("", [["Content-Type: not a type@mail.example", "Content-Disposition: attachment"], ["x"]], ...many));

    expect(stored.skipped_attachments).toHaveLength(SKIPPED_TYPES_KEPT);
    expect(stored.skipped_attachments[0]).toBe("application/octet-stream");
    expect(JSON.stringify(stored.skipped_attachments)).not.toContain("@");
  });
});
