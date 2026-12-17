// The outside accounts a hosted reader may sign in with, as the registry's `identities` table names
// them (docs/decisions/0103-a-hosted-reader-may-sign-in-with-google-bound-through-a-mailed-link.md,
// docs/decisions/0105-a-hosted-reader-may-also-sign-in-with-claude.md). No workerd-only import: the
// registry, the login pages and the Worker's wiring each read it.

export const GOOGLE = "google";
export const CLAUDE = "claude";

// The providers whose identity rows the registry deletes at once when a tenant's reader confirms a
// deletion, rather than at the end of its grace period, and leaves out of the daily backup's export
// of the registry (ADR-0105): the owner's decision of 2026-12-17 for Claude alone. Google's rows are
// kept for both, as ADR-0103 has them, so adding a provider here changes only that provider.
// grade A: the owner decided it per provider, and Google's retention is unchanged (ADR-0105).
export const SHORT_RETENTION = [CLAUDE];
