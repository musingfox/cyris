// A hosted tenant's status in the operator's registry (tenant_registry.js). Only an `active`
// tenant is scheduled by the tick or started by a run route; a `paused` one keeps its rows and its
// database, and gets no run. A `deleted` one keeps only its registry row, its runs, its spend and
// its audit records, and never changes status again: only the operator's deletion sets it
// (tenant_registry.js `deleteTenant`), so it is not one `register` takes (ADR-0057). A module of
// its own with no workerd-only import, so the hosted router, which vitest runs under Node, can
// read it.
// grade A: each status is a branch the code compares; a tenant's own status is state (ADR-0030).
export const ACTIVE = "active";
export const DELETED = "deleted";
// The statuses `register` sets.
export const TENANT_STATUSES = [ACTIVE, "paused"];
