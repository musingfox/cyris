// A signed-in reader's own MCP token, from the AI tools category of their settings page: whether
// their tenant holds one, and its issue, its replacement and its revocation (ADR-0067). The
// operator's routes do the same from the operator host (hosted_router.js `mcp-token`,
// `mcp-revoke`). No workerd-only imports: vitest runs this under Node.
//
//   GET    /api/account/mcp                 {token: {created_at, manages_sources} | null, time_zone, endpoint}
//   POST   /api/account/mcp  {replace}      a new token, shown in this answer alone, with the line
//                                           that connects Claude Code; `replace: true` is needed
//                                           when the tenant holds one, which stops at once
//   DELETE /api/account/mcp                 the tenant's token revoked
//
// hosted_shared_settings.js has checked the session, and for a write this origin and the page's
// form token, before any of these runs; the tenant is the session's, and no body, path or header
// names one. Each answer that shows a token's time also names `time_zone`, the tenant's zone as
// the registry's schedule holds it (the page's `general.timezone`), so the page writes the time in
// it without waiting for `/api/settings`. The token is made here and handed out in the one answer,
// `no-store`: the registry keeps its SHA-256, and no log line, URL or later answer holds it. Only an
// active tenant is
// given one, which is stricter than the operator's route, since a paused tenant's token opens
// nothing; any tenant that reaches this page may revoke its own.

import { MCP_PATH, connectCommand, newMcpToken } from "./hosted_mcp.js";
import { bodyOf, refusalText } from "./hosted_settings.js";
import { tokenHash } from "./hosted_session.js";

export const MCP_TOKEN_API = "/api/account/mcp";

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });

// Each refusal of the registry's issue, by its code, worded from the catalog; one literal key
// each, so tests/test_catalog_coverage.py reads every one.
const ISSUE_REFUSALS = {
  held: (t) => t("mcp_token.refused_held"),
  inactive: (t) => t("mcp_token.refused_inactive"),
};

// `tokens`: the session's tenant's MCP token in the registry: `held()`, its `{created_at}` or
// null; `issue(tokenHash, {replace})`, the registry's `issueMcpToken` for that tenant and session
// with `activeOnly`; `revoke()`, its `revokeMcpToken`; `timeZone()`, the IANA zone of the tenant's
// schedule in the registry, or null; and `log(what, fields)`, a line that names the tenant and never
// a token.
export async function handleMcpTokens(t, request, tokens) {
  const endpoint = `${new URL(request.url).origin}${MCP_PATH}`;
  if (request.method === "GET" || request.method === "HEAD") {
    return json({ ok: true, token: await tokens.held(), time_zone: await tokens.timeZone(), endpoint });
  }
  if (request.method === "DELETE") {
    const { revoked } = await tokens.revoke();
    tokens.log("mcp token revoked by its reader", { revoked });
    return json({ ok: true, revoked, token: null, note: revoked ? t("mcp_token.revoked") : t("mcp_token.none_held") });
  }
  const read = await bodyOf(request);
  if (read.refused) return json({ ok: false, error: refusalText(t, read.refused) }, 400);
  const replace = read.body?.replace === true;
  const token = newMcpToken();
  const issued = await tokens.issue(await tokenHash(token), { replace });
  // The router's own answer to a request with no live session.
  if (issued.code === "session") return json({ error: "sign in first" }, 401);
  if (issued.refused) {
    const words = ISSUE_REFUSALS[issued.code];
    return json({ ok: false, error: words ? words(t) : refusalText(t, { reason: "body" }), reason: `mcp_${issued.code}` }, issued.status ?? 409);
  }
  tokens.log("mcp token issued by its reader", { replaced: issued.replaced });
  return json({
    ok: true,
    token,
    created_at: issued.created_at,
    time_zone: await tokens.timeZone(),
    replaced: issued.replaced,
    endpoint,
    command: connectCommand(endpoint, token),
    note: issued.replaced ? t("mcp_token.replaced") : t("mcp_token.created"),
  });
}
