// One Worker edition under wrangler's test harness (`createTestHarness`), for the reader journeys.
//
//   node tests/e2e/worker_edition.mjs <spec.json>
//
// The spec names the Wrangler config, the Worker's test-only secrets, and the file to write once
// the Worker answers, with five addresses on 127.0.0.1:
//   url    the front door: each request goes to the Worker as https://<its Host header><its path>,
//          as Cloudflare's edge hands it on, so the Worker sees its own hosts over plain HTTP.
//   store  the test's own door into a Durable Object's storage, which the harness opens
//          (`getDurableObjectStorage`): POST {binding, name, sql} answers the rows.
//   flags  the test's own door into the local Flagship store of the binding FLAGS, through the
//          admin API wrangler's `flagship --local` commands use: POST {key, tenantId} turns the
//          boolean flag `key` on for that tenant, beside those it is on for already, as a rule of
//          the operator's dashboard does.
//   post   the test's own post office, as Email Routing hands a message on: POST {from, to, raw}
//          runs the Worker's email() and answers once it has ended.
//   tick   the test's own hand on the Cron Trigger, which the local runtime never fires by itself:
//          POST runs the Worker's scheduled() now and answers once it has ended.
// The harness hands every fetch() the Worker and its Durable Objects make to Node's fetch, which
// wrangler sends through the proxy the environment the test builds names. The Worker's
// console lines are printed as they come, one JSON object each.
import { readFileSync, renameSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { createTestHarness } from "wrangler";

const spec = JSON.parse(readFileSync(process.argv[2], "utf8"));
const server = createTestHarness({ workers: [{ configPath: spec.config, secrets: spec.secrets }] });
await server.listen();

const flushLogs = () => {
  for (const log of server.getLogs()) console.log(JSON.stringify(log));
  server.clearLogs();
};
// grade A: often enough that a failed step's log already holds the line it needs.
const logs = setInterval(flushLogs, 200);

const bodyOf = async (incoming) => {
  const chunks = [];
  for await (const chunk of incoming) chunks.push(chunk);
  return chunks.length ? Buffer.concat(chunks) : undefined;
};

const answering = (handle) => async (incoming, outgoing) => {
  try {
    await handle(incoming, outgoing);
  } catch (error) {
    console.error(error);
    outgoing.writeHead(500).end(String(error?.stack ?? error));
  }
};

const front = createServer(
  answering(async (incoming, outgoing) => {
    const headers = new Headers();
    for (const [name, value] of Object.entries(incoming.headers)) {
      if (name !== "host" && name !== "connection") headers.set(name, [value].flat().join(", "));
    }
    // The Worker's own fetch, not the server's: that one goes through wrangler's dev proxy, which
    // hands every request on as http.
    const response = await server.getWorker().fetch(`https://${incoming.headers.host}${incoming.url}`, {
      method: incoming.method,
      headers,
      body: await bodyOf(incoming),
      redirect: "manual",
    });
    const out = Object.fromEntries([...response.headers].filter(([name]) => name !== "set-cookie"));
    const cookies = response.headers.getSetCookie();
    if (cookies.length) out["set-cookie"] = cookies;
    outgoing.writeHead(response.status, out).end(Buffer.from(await response.arrayBuffer()));
  }),
);

const store = createServer(
  answering(async (incoming, outgoing) => {
    const { binding, name, sql } = JSON.parse(String(await bodyOf(incoming)));
    const storage = await server.getWorker().getDurableObjectStorage(binding, { name });
    const rows = await storage.exec(sql);
    outgoing.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify(rows));
  }),
);

// miniflare's name for the local Flagship binding's admin API (Miniflare#getFlagshipBindingAPI).
const FLAGSHIP_ADMIN = "FlagshipBinding::admin_api";

// The tenants each flag is on for.
const on = {};

const flags = createServer(
  answering(async (incoming, outgoing) => {
    const { key, tenantId } = JSON.parse(String(await bodyOf(incoming)));
    const env = await server.getWorker().getEnv();
    on[key] = [...(on[key] ?? []), tenantId];
    const flag = await env.FLAGS[FLAGSHIP_ADMIN]().putFlag({
      key,
      enabled: true,
      variations: { on: true, off: false },
      default_variation: "off",
      rules: on[key].map((value, i) => ({ priority: i + 1, serve_variation: "on", conditions: [{ attribute: "tenantId", operator: "equals", value }] })),
    });
    outgoing.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify(flag));
  }),
);

const post = createServer(
  answering(async (incoming, outgoing) => {
    const result = await server.getWorker().email(JSON.parse(String(await bodyOf(incoming))));
    outgoing.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify(result));
  }),
);

const tick = createServer(
  answering(async (_incoming, outgoing) => {
    const result = await server.getWorker().scheduled({ cron: "0 * * * *", scheduledTime: new Date() });
    outgoing.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify(result));
  }),
);

const listening = (door) => new Promise((resolve) => door.listen(0, "127.0.0.1", () => resolve(`http://127.0.0.1:${door.address().port}`)));
// Renamed into place, so the test never reads it half written.
writeFileSync(`${spec.ready}.part`, JSON.stringify({ url: await listening(front), store: await listening(store), flags: await listening(flags), post: await listening(post), tick: await listening(tick) }));
renameSync(`${spec.ready}.part`, spec.ready);

const stop = async () => {
  clearInterval(logs);
  front.close();
  store.close();
  flags.close();
  post.close();
  tick.close();
  flushLogs();
  await server.close();
  process.exit(0);
};
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
