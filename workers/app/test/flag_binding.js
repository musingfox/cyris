import { vi } from "vitest";

// A fake Flagship binding, `env.FLAGS`, that answers by key and tenant id: `on` maps a flag key to
// the tenant ids it is on for, and a key it does not hold answers the default the caller passed, as
// the real binding does. `asked` records each call's key, default and context, in order, so a test
// can hold what the Worker asked and how often. A test turns a tenant on between two calls with
// `turnOn`, which changes what the same binding answers next, with no change to the env around it.
export function flagBinding(on = {}) {
  const audience = Object.fromEntries(Object.entries(on).map(([key, tenants]) => [key, new Set(tenants)]));
  const asked = [];
  return {
    asked,
    turnOn: (key, tenant) => (audience[key] ??= new Set()).add(tenant),
    getBooleanValue: vi.fn(async (key, fallback, context) => {
      asked.push({ key, fallback, context });
      return audience[key] ? audience[key].has(context?.tenantId) : fallback;
    }),
  };
}
