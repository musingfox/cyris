// What the registry's `issue_mails` table may hold as the reason an issue's mail was not accepted
// for every reader (ADR-0099). A send's error code is on this list or it is stored as `other`, so
// no address or other free text a provider put in an error reaches a record that outlives the
// tenant. No workerd-only imports: the hosted issue mail runs under Node in vitest.

export const ISSUE_MAIL_OTHER = "other";

// The mail binding's own codes worth telling apart in a record.
export const ISSUE_MAIL_REASONS = ["E_DAILY_LIMIT_EXCEEDED", "E_RECIPIENT_SUPPRESSED", "E_ACCOUNT_SUSPENDED"];

// `code` as the table stores it: itself when listed, else `other`.
export const issueMailReason = (code) => (ISSUE_MAIL_REASONS.includes(code) ? code : ISSUE_MAIL_OTHER);

// grade A: the shape of an error code (an identifier), which no address has. It is what a log
// line may print of a send's error; the record's own check is the list above.
const CODE_SHAPE = /^[A-Za-z0-9_.-]{1,64}$/;

// `code` as the log and the answer carry it: itself when it is a string shaped like a code, else
// `other`, which is also what an error with no code or name becomes.
export const loggableCode = (code) => (typeof code === "string" && CODE_SHAPE.test(code) ? code : ISSUE_MAIL_OTHER);
