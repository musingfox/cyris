// A hosted tenant's status in the operator's registry (tenant_registry.js). Only an `active`
// tenant is scheduled by the tick or started by a run route; a `paused` one keeps its rows and its
// database, and gets no run. A `pending_deletion` one is a reader's own deletion in its grace
// period: it gets no run and no poll, takes no mail, vote or settings write, and its reader sees
// only the page that cancels it; cancelling gives back the status it had, and the tick deletes it
// once the period is up (hosted_account.js, ADR-0061). Only the reader's confirmed link sets it,
// so it is not one `register` takes either. A `deleted` one keeps only its registry row, its runs,
// its spend and its audit records, and never changes status again: only the registry's
// `deleteTenant` sets it, for the operator's deletion or the tick's (ADR-0059), so it is not one
// `register` takes. A module of its own with no workerd-only import, so the hosted router, which
// vitest runs under Node, can read it.
// grade A: each status is a branch the code compares; a tenant's own status is state (ADR-0030).
export const ACTIVE = "active";
export const PENDING_DELETION = "pending_deletion";
export const DELETED = "deleted";
// The statuses `register` sets.
export const TENANT_STATUSES = [ACTIVE, "paused"];
