"""Every edge the end-to-end suite fakes, as one mitmproxy addon.

mitmdump loads this file (`tests/e2e/harness.py` starts it through `uvx`), so it runs
on mitmproxy's own Python and imports nothing from cyris or the test venv. The
proxy is started with `connection_strategy=lazy`, every request is answered in the
`request` hook, and `server_connect` refuses any upstream connection, so no request
is ever forwarded to a real host.

The APIs mirrored here, by route name:

- `d1_query`: Cloudflare D1's REST query endpoint, over a sqlite file the test owns.
  It refuses what D1 refuses and sqlite would not: more than 100 bound parameters,
  and a compound SELECT of more than five terms (see tests/fakes.py), each statement's
  own. A `batch` runs as one transaction and a refused statement undoes it, as D1 did.
- `pages_*`: Cloudflare Pages direct upload, the steps `adapters/output/pages_deploy.py`
  takes, for a project that exists and has no deployment yet. A new deployment can be
  scripted to answer "active" until it is re-read. `pages_site` serves what the last
  deployment uploaded, with the type and encoding the upload declared, and the front
  page for a missing path, as Pages does for a site with no 404.html.
- `workers_domains`, `email_send`: the Workers custom-domain list and Email Sending.
- `discord_webhook`: a Discord webhook post, held to Discord's embed limits.
- `gemini_generate`: Gemini's generateContent. It answers by the prompt kind it
  finds in the system prompt, from rules the test scripts (see `_llm_answer`).
- `gemini_embed`: Gemini's batchEmbedContents, one fixed vector per text (`_vector`),
  so a title embeds the same on every call. `workers_ai_embed` answers bge-m3 on Workers AI,
  which embeds for a hosted tenant's run, with the same vectors.
- `aig_messages`: Anthropic's Messages API behind a Cloudflare AI Gateway, which a hosted
  Worker calls for its runs. It answers as `gemini_generate` does, by the prompt kind.
- `feed_xml`: a publisher's own RSS 2.0 feed, on the hosts of the scenario's feeds,
  which a local install polls directly when no rss Worker is configured.
- `rss_articles`, `newsletter_*`, `promote_*`: the three Workers cyris pulls from,
  on the hosts the test configured, as `workers/*/src/index.js` answers.
- `article_page`: a feed article's own page, on the hosts of the scenario's RSS rows.
  Every page is gone (404), so a run keeps each article's feed text.
- `web_page`: a publisher's web page that is not a feed, on the hosts of the scenario's
  web pages, answering the HTML the test wrote for it.
- `access_certs`: a Cloudflare Access team's signing keys, on the team host the test
  configured. The fake is the team: it holds one RSA key, made when the proxy starts, and
  writes the token Access would give the operator it signed in, for the test to send.

Every route refuses a missing or wrong credential, as its service does: the script
names the one header and value each route requires, and Discord's webhook path.

Each request is appended to the run's record as one JSON line: method, host, path,
query, headers, body, and the route that answered it. A request no route claims
gets a 502 and the route `null`; one the addon fails on gets a 500 and an `error`.
"""

import base64
import hashlib
import json
import re
import sqlite3
import time
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from xml.sax.saxutils import escape

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from mitmproxy import ctx, http

CF = "api.cloudflare.com"
CF_ACCOUNT = r"/client/v4/accounts/[^/]+"
PAGES_PROJECT = CF_ACCOUNT + r"/pages/projects/[^/]+"
GEMINI = "generativelanguage.googleapis.com"
AI_GATEWAY = "gateway.ai.cloudflare.com"

# D1's own limits (adapters/store/d1.py, tests/fakes.py): five compound SELECT
# terms pass and a sixth is refused, measured against the live database.
D1_MAX_BOUND_PARAMS = 100
D1_COMPOUND_SELECT_TERMS = 5
_UNION_ALL = re.compile(r"\bUNION\s+ALL\b", re.IGNORECASE)

# docs.discord.com/developers/resources/message, "Embed Limits"; 10 embeds a message.
DISCORD_MAX_EMBEDS = 10
DISCORD_EMBED_TEXT_TOTAL = 6000
DISCORD_EMBED_FIELD_MAX = {"title": 256, "description": 4096}
DISCORD_CONTENT_MAX = 2000

# workers/rss/src/index.js: a request's limit, defaulting to 500, capped at 2000.
RSS_DEFAULT_LIMIT = 500
RSS_MAX_LIMIT = 2000
# workers/rss/src/index.js: the SELECT list of a window read; fetched_at is never returned.
RSS_COLUMNS = (
    "url",
    "guid",
    "title",
    "content",
    "author",
    "published_at",
    "source_name",
    "image_url",
)
# workers/newsletter/src/index.js VALUE_HEADERS: the headers it keeps a value for.
NEWSLETTER_VALUE_HEADERS = {
    "archived-at", "list-id", "list-post", "list-archive", "list-help", "x-mc-user",
    "x-campaignid", "x-campaign", "feedback-id", "content-type", "x-mailer",
}  # fmt: skip

# The id the Access fake names its one key by, in its certs and in each token's header.
ACCESS_KID = "e2e-access"

# The JSON key each system prompt asks the model to answer under is what tells the
# four prompt kinds apart (service_layer/prompts.py), not the prose around it.
PROMPT_KINDS = (
    ("scoring", '"scores"'),
    ("filter", '"selected"'),
    ("summarize", '"sections"'),
    ("sand_line", '"lines"'),
)
_PROMPT_LINE = re.compile(r"^\[([^\]]+)\] (.*)$")
_SOURCED_TITLE = re.compile(r"^\((.*?)\) (.*)$")


def _json(status, body):
    return status, json.dumps(body, ensure_ascii=False).encode(), "application/json"


def _cf(result):
    return _json(200, {"success": True, "errors": [], "messages": [], "result": result})


def _cf_error(status, message):
    return _json(status, {"success": False, "errors": [{"code": 7500, "message": message}]})


class Fakes:
    def __init__(self):
        self.script = {}
        self.db = None
        self.record_path = None
        self.seq = 0
        self.assets = {}  # Pages asset hash -> (bytes, content type)
        self.deployed = {}  # path -> hash, from the last deployment
        self.pending_reads = 0
        self.access_key = None
        self.routes = self._routes()

    def load(self, loader):
        loader.add_option("e2e_script", str, "", "The scenario file the harness wrote")

    def configure(self, updated):
        if "e2e_script" not in updated or not ctx.options.e2e_script:
            return
        self.script = json.loads(Path(ctx.options.e2e_script).read_text(encoding="utf-8"))
        self.record_path = Path(self.script["record"])
        self.db = sqlite3.connect(self.script["d1_sqlite"], check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.pending_reads = self.script.get("pages_pending_reads", 0)
        access = self.script["access"]
        self.access_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        Path(access["token_out"]).write_text(self._access_token(access), encoding="utf-8")

    def running(self):
        names = [name for name, *_ in self.routes]
        Path(self.script["routes_out"]).write_text(json.dumps(names), encoding="utf-8")
        Path(self.script["ready"]).write_text("ready", encoding="utf-8")

    def done(self):
        if self.db is not None:
            self.db.close()

    # ---- routing ---------------------------------------------------------

    def _routes(self):
        return [
            ("d1_query", "POST", CF, CF_ACCOUNT + r"/d1/database/[^/]+/query", self.d1_query),
            ("pages_deployments_list", "GET", CF, PAGES_PROJECT + r"/deployments", self.no_list),
            ("pages_upload_token", "GET", CF, PAGES_PROJECT + r"/upload-token", self.token),
            (
                "pages_check_missing",
                "POST",
                CF,
                r"/client/v4/pages/assets/check-missing",
                self.check_missing,
            ),
            ("pages_upload", "POST", CF, r"/client/v4/pages/assets/upload", self.upload),
            (
                "pages_upsert_hashes",
                "POST",
                CF,
                r"/client/v4/pages/assets/upsert-hashes",
                self.upsert,
            ),
            ("pages_deployment_create", "POST", CF, PAGES_PROJECT + r"/deployments", self.deploy),
            (
                "pages_deployment_get",
                "GET",
                CF,
                PAGES_PROJECT + r"/deployments/[^/]+",
                self.deployment,
            ),
            ("pages_project_create", "POST", CF, CF_ACCOUNT + r"/pages/projects", self.ok),
            ("pages_site", "GET", "pages_host", r"/.*", self.site),
            ("workers_domains", "GET", CF, CF_ACCOUNT + r"/workers/domains", self.domains),
            ("email_send", "POST", CF, CF_ACCOUNT + r"/email/sending/send", self.mail),
            ("discord_webhook", "POST", "discord.com", r"/api/webhooks/[^/]+/[^/]+", self.discord),
            (
                "gemini_generate",
                "POST",
                GEMINI,
                r"/v1beta/models/[^/:]+:generateContent",
                self.gemini,
            ),
            (
                "gemini_embed",
                "POST",
                GEMINI,
                r"/v1beta/models/[^/:]+:batchEmbedContents",
                self.gemini_embed,
            ),
            (
                "aig_messages",
                "POST",
                AI_GATEWAY,
                r"/v1/[^/]+/[^/]+/anthropic/v1/messages",
                self.aig_messages,
            ),
            (
                "workers_ai_clef",
                "POST",
                CF,
                CF_ACCOUNT + r"/ai/run/@cf/cloudflare/clef-flash",
                self.clef,
            ),
            (
                "workers_ai_embed",
                "POST",
                CF,
                CF_ACCOUNT + r"/ai/run/@cf/baai/bge-m3",
                self.workers_ai_embed,
            ),
            ("rss_articles", "GET", "rss_host", r"/articles", self.rss_articles),
            ("newsletter_list", "GET", "newsletter_host", r"/newsletters", self.newsletters),
            ("newsletter_ack", "POST", "newsletter_host", r"/ack", self.newsletter_ack),
            ("promote_list", "GET", "promote_host", r"/promotions", self.promotions),
            ("promote_ack", "POST", "promote_host", r"/ack", self.promote_ack),
            ("article_page", "GET", "article_hosts", r"/.*", self.article_page),
            ("feed_xml", "GET", "feed_hosts", r"/.*", self.feed),
            ("web_page", "GET", "web_page_hosts", r"/.*", self.web_page),
            ("access_certs", "GET", "access_host", r"/cdn-cgi/access/certs", self.access_certs),
        ]

    def _claim(self, request):
        """The route that answers this request, or None. A host key names a scripted host,
        or a list of them."""
        dropped = set(self.script.get("drop", []))
        for name, method, host, path, handler in self.routes:
            hosts = self.script["hosts"].get(host, host)
            if (
                name not in dropped
                and request.method == method
                and request.pretty_host in (hosts if isinstance(hosts, list) else [hosts])
                and re.fullmatch(path, request.path.split("?", 1)[0])
            ):
                return name, handler
        return None, None

    def server_connect(self, data):
        # mitmproxy swallows an addon's exception and forwards a flow left without a
        # response; refusing every upstream connection here keeps that from reaching
        # a real host, whatever the request hook did.
        data.server.error = "e2e: upstream connections are forbidden"

    def _authorized(self, route, request):
        if route == "discord_webhook":
            return request.path == self.script["discord_path"]
        header, value = self.script["credentials"].get(route, (None, None))
        return header is None or request.headers.get(header) == value

    def request(self, flow: http.HTTPFlow) -> None:
        entry = {"seq": self.seq, "route": None}
        self.seq += 1
        status, body, content_type = _cf_error(502, "e2e: no fake claims this request")
        try:
            request = flow.request
            entry.update(
                method=request.method,
                host=request.pretty_host,
                path=request.path.split("?", 1)[0],
                query=[[k, v] for k, v in request.query.items(multi=True)],
                headers={k.lower(): v for k, v in request.headers.items()},
                body=request.get_text(strict=False) or "",
            )
            route, handler = self._claim(request)
            entry["route"] = route
            if request.headers.get("content-type", "").startswith("multipart/form-data"):
                entry["form"] = {
                    k.decode(): v.decode() for k, v in request.multipart_form.items(multi=True)
                }
            if handler is not None and not self._authorized(route, request):
                status, body, content_type = _refusal(route)
            elif handler is not None:
                status, body, content_type = handler(request, entry)
        except Exception as e:  # noqa: BLE001 - a fake's bug must reach the record
            entry["error"] = f"{type(e).__name__}: {e}"
            status, body, content_type = _cf_error(500, entry["error"])
        finally:
            entry["status"] = status
            # The response first: a record that cannot be written must not leave the
            # flow to be forwarded.
            headers = {"Content-Type": content_type} if content_type else {}
            flow.response = http.Response.make(status, body, headers)
            with self.record_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    # ---- D1 ----------------------------------------------------------------

    def d1_query(self, request, entry):
        payload = json.loads(request.get_text())
        if "batch" in payload:
            return self._d1_batch(payload["batch"])
        sql, params = payload["sql"], payload.get("params") or []
        if len(params) > D1_MAX_BOUND_PARAMS:
            return _cf_error(400, "too many SQL variables: SQLITE_ERROR")
        if len(_UNION_ALL.findall(sql)) >= D1_COMPOUND_SELECT_TERMS:
            return _cf_error(400, "too many terms in compound SELECT: SQLITE_ERROR")
        # Not cursor.rowcount: sqlite reports -1 for `WITH ... UPDATE`, where D1
        # reports the rows it changed.
        before = self.db.total_changes
        try:
            try:
                cursor = self.db.execute(sql, params)
            except sqlite3.ProgrammingError as e:
                # The REST endpoint runs a whole script in one POST; sqlite3.execute
                # takes one statement, so a params-free script goes to executescript.
                if "one statement at a time" not in str(e) or params:
                    raise
                self.db.executescript(sql)
                self.db.commit()
                return _cf([{"results": [], "success": True, "meta": {"changes": 0}}])
            rows = [dict(row) for row in cursor.fetchall()]
            self.db.commit()
        except sqlite3.Error as e:
            return _cf_error(400, f"{e}: SQLITE_ERROR")
        meta = {"changes": self.db.total_changes - before}
        return _cf([{"results": rows, "success": True, "meta": meta}])

    def _d1_batch(self, statements):
        """Every statement or none, answering each one's result in order."""
        refused = None
        for statement in statements:
            params = statement.get("params") or []
            if len(params) > D1_MAX_BOUND_PARAMS:
                refused = "too many SQL variables: SQLITE_ERROR"
            elif len(_UNION_ALL.findall(statement["sql"])) >= D1_COMPOUND_SELECT_TERMS:
                refused = "too many terms in compound SELECT: SQLITE_ERROR"
        if refused:
            return _cf_error(400, refused)
        results = []
        try:
            for statement in statements:
                before = self.db.total_changes
                cursor = self.db.execute(statement["sql"], statement.get("params") or [])
                rows = [dict(row) for row in cursor.fetchall()]
                meta = {"changes": self.db.total_changes - before}
                results.append({"results": rows, "success": True, "meta": meta})
        except sqlite3.Error as e:
            self.db.rollback()
            return _cf_error(400, f"{e}: SQLITE_ERROR")
        self.db.commit()
        return _cf(results)

    # ---- Pages -------------------------------------------------------------

    def no_list(self, request, entry):
        return _cf([])

    def token(self, request, entry):
        return _cf({"jwt": self.script["pages_upload_jwt"]})

    def check_missing(self, request, entry):
        hashes = json.loads(request.get_text())["hashes"]
        return _cf([h for h in hashes if h not in self.assets])

    def upload(self, request, entry):
        for asset in json.loads(request.get_text()):
            value = asset["value"]
            contents = base64.b64decode(value) if asset.get("base64") else value.encode()
            content_type = (asset.get("metadata") or {}).get("contentType")
            self.assets[asset["key"]] = (contents, content_type or "application/octet-stream")
        return _cf({"successful_key_count": len(self.assets)})

    def upsert(self, request, entry):
        return _cf(True)

    def _deployment_record(self):
        """The deployment as one read sees it: "active" for the scripted reads, then done."""
        project = self.script["pages_project"]
        status = "active" if self.pending_reads > 0 else "success"
        self.pending_reads = max(self.pending_reads - 1, 0)
        return {
            "id": "e2e-deployment",
            "url": f"https://e2e-deployment.{project}.pages.dev",
            "latest_stage": {"name": "deploy", "status": status},
        }

    def deploy(self, request, entry):
        self.deployed = json.loads(entry["form"]["manifest"])
        return _cf(self._deployment_record())

    def deployment(self, request, entry):
        return _cf(self._deployment_record())

    def ok(self, request, entry):
        return _cf({})

    def site(self, request, entry):
        """Serve the deployed bytes, by clean URL as Pages does, or the front page."""
        path = entry["path"]
        candidates = (path, f"{path}.html", f"{path.rstrip('/')}/index.html", "/index.html")
        for candidate in candidates:
            digest = self.deployed.get(candidate)
            if digest in self.assets:
                contents, content_type = self.assets[digest]
                return 200, contents, content_type
        return 404, b"not found", "text/plain"

    # ---- other Cloudflare APIs and Discord ---------------------------------

    def domains(self, request, entry):
        service = request.query.get("service", "")
        return _cf([{"hostname": h, "service": service} for h in self.script["worker_domains"]])

    def mail(self, request, entry):
        recipient = json.loads(request.get_text())["to"]
        return _cf({"delivered": [recipient], "permanent_bounces": [], "queued": []})

    def discord(self, request, entry):
        payload = json.loads(request.get_text())
        embeds = payload.get("embeds") or []
        too_long = [
            name
            for embed in embeds
            for name, limit in DISCORD_EMBED_FIELD_MAX.items()
            if len(embed.get(name) or "") > limit
        ]
        total = sum(_embed_text(embed) for embed in embeds)
        if (
            len(embeds) > DISCORD_MAX_EMBEDS
            or too_long
            or total > DISCORD_EMBED_TEXT_TOTAL
            or len(payload.get("content") or "") > DISCORD_CONTENT_MAX
        ):
            return _json(400, {"message": "Invalid Form Body", "code": 50035})
        return 204, b"", None

    # ---- Workers -----------------------------------------------------------

    def rss_articles(self, request, entry):
        """The Worker's window read: fetched_at bounds, newest-buffered first, a capped limit."""
        after, before = request.query.get("after"), request.query.get("before")
        if not after or not before:
            return _json(400, {"error": "after and before required"})
        try:
            limit = int(request.query.get("limit") or 0)
        except ValueError:
            limit = 0
        limit = min(limit or RSS_DEFAULT_LIMIT, RSS_MAX_LIMIT)
        rows = [r for r in self.script["rss_rows"] if after <= r["fetched_at"] < before]
        rows.sort(key=lambda r: r["fetched_at"], reverse=True)
        rows = [{k: r[k] for k in RSS_COLUMNS if k in r} for r in rows]
        # The Worker binds the limit into SQL, and SQLite reads a negative one as none.
        return _json(200, rows if limit < 0 else rows[:limit])

    def article_page(self, request, entry):
        return 404, b"<html><body>Not found</body></html>", "text/html"

    def feed(self, request, entry):
        """The scenario's feed at this address, as RSS 2.0; any other path is gone."""
        items = self.script.get("feeds", {}).get(f"https://{request.pretty_host}{entry['path']}")
        if items is None:
            return 404, b"not found", "text/plain"
        return 200, _rss(items).encode(), "application/rss+xml"

    def web_page(self, request, entry):
        """The scenario's page at this address, as HTML; any other path is gone."""
        html = self.script.get("web_pages", {}).get(f"https://{request.pretty_host}{entry['path']}")
        if html is None:
            return 404, b"not found", "text/plain"
        return 200, html.encode(), "text/html; charset=utf-8"

    def newsletters(self, request, entry):
        return _json(200, [_worker_item(Path(p)) for p in self.script["newsletters"]])

    def newsletter_ack(self, request, entry):
        if not isinstance(_json_object(request).get("ids"), list):
            return _json(400, {"error": "missing ids"})
        return _json(200, {"ok": True})

    def promote_ack(self, request, entry):
        if not isinstance(_json_object(request).get("urls"), list):
            return _json(400, {"error": "missing urls"})
        return _json(200, {"ok": True})

    def promotions(self, request, entry):
        return _json(200, self.script["promotions"])

    def clef(self, request, entry):
        return _cf(
            {
                "model": "clef-flash",
                "answers": {"q": {"type": "noul", "noul": 0.5}},
                "usage": {"input_tokens": 842, "output_tokens": 0},
            }
        )

    # ---- Cloudflare Access -------------------------------------------------

    def _access_token(self, access):
        """The RS256 JWT Access signs for the operator: the claims the Worker checks
        (router.js `accessRefusal`), as long-lived as the scenario asks."""
        now = int(time.time())
        header = {"alg": "RS256", "kid": ACCESS_KID, "typ": "JWT"}
        claims = {
            "iss": f"https://{self.script['hosts']['access_host']}",
            "aud": [access["aud"]],
            "email": access["email"],
            "sub": access["email"],
            "iat": now,
            "exp": now + access["seconds"],
        }
        signing = f"{_b64url(json.dumps(header).encode())}.{_b64url(json.dumps(claims).encode())}"
        signature = self.access_key.sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{signing}.{_b64url(signature)}"

    def access_certs(self, request, entry):
        numbers = self.access_key.public_key().public_numbers()
        key = {
            "kty": "RSA",
            "kid": ACCESS_KID,
            "alg": "RS256",
            "use": "sig",
            "n": _b64url(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
            "e": _b64url(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
        }
        return _json(200, {"keys": [key]})

    # ---- Gemini ------------------------------------------------------------

    def gemini_embed(self, request, entry):
        requests = json.loads(request.get_text())["requests"]
        texts = [r["content"]["parts"][0]["text"] for r in requests]
        entry["embed"] = texts
        return _json(200, {"embeddings": [{"values": _vector(t)} for t in texts]})

    def workers_ai_embed(self, request, entry):
        entry["embed"] = json.loads(request.get_text())["text"]
        data = [_vector(text) for text in entry["embed"]]
        meta = {"neurons": 0.1, "cost_metric_name_1": "input_tokens", "cost_metric_value_1": 10}
        result = {"data": data, "shape": [len(data), len(data[0])], "meta": meta}
        return _json(200, {"success": True, "errors": [], "messages": [], "result": result})

    def aig_messages(self, request, entry):
        """A Messages call: the system prompt names its kind, the one user turn its articles."""
        body = json.loads(request.get_text())
        system = _text(body.get("system") or "")
        prompt = _text(body["messages"][0]["content"])
        kind = next((k for k, key in PROMPT_KINDS if key in system), None)
        articles = _prompt_articles(prompt, sourced=kind != "scoring")
        entry["llm"] = {"kind": kind, "articles": articles}
        if kind is None:
            error = {"type": "invalid_request_error", "message": "e2e: unknown prompt kind"}
            return _json(400, {"type": "error", "error": error})
        answer = _llm_answer(kind, prompt, articles, self.script["llm"])
        return _json(
            200,
            {
                "id": f"msg_e2e_{entry['seq']}",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": [{"type": "text", "text": json.dumps(answer, ensure_ascii=False)}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1000, "output_tokens": 200},
            },
        )

    def gemini(self, request, entry):
        body = json.loads(request.get_text())
        system = body.get("system_instruction", {}).get("parts", [{}])[0].get("text", "")
        prompt = body["contents"][0]["parts"][0]["text"]
        kind = next((k for k, key in PROMPT_KINDS if key in system), None)
        articles = _prompt_articles(prompt, sourced=kind != "scoring")
        entry["llm"] = {"kind": kind, "articles": articles}
        if kind is None:
            return _json(
                400,
                {
                    "error": {
                        "code": 400,
                        "status": "INVALID_ARGUMENT",
                        "message": "e2e: unknown prompt kind",
                    }
                },
            )
        answer = _llm_answer(kind, prompt, articles, self.script["llm"])
        return _json(
            200,
            {
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": json.dumps(answer, ensure_ascii=False)}],
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 1000,
                    "candidatesTokenCount": 200,
                    "thoughtsTokenCount": 300,
                },
            },
        )


def _text(content):
    """A Messages content field's text: the string, or its text blocks joined."""
    if isinstance(content, str):
        return content
    return "".join(block["text"] for block in content if block.get("type") == "text")


def _rss(items):
    """An RSS 2.0 document of `items`: title, url, content and an ISO `published_at` each."""
    entries = "".join(
        "<item>"
        f"<title>{escape(item['title'])}</title>"
        f"<link>{escape(item['url'])}</link>"
        f"<guid>{escape(item['url'])}</guid>"
        f"<pubDate>{format_datetime(datetime.fromisoformat(item['published_at']))}</pubDate>"
        f"<description>{escape(item['content'])}</description>"
        "</item>"
        for item in items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<rss version="2.0"><channel><title>e2e feed</title>{entries}</channel></rss>'
    )


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _vector(text):
    """Eight numbers from the text's hash: the same text always embeds the same."""
    return [byte / 255 - 0.5 for byte in hashlib.sha256(text.encode()).digest()[:8]]


def _refusal(route):
    """What each service answers a missing or wrong credential with."""
    if route in ("gemini_generate", "gemini_embed"):
        error = {"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid."}
        return _json(400, {"error": error})
    if route == "discord_webhook":
        return _json(401, {"message": "Invalid Webhook Token", "code": 50027})
    if route.startswith(("rss_", "newsletter_", "promote_")):
        return _json(401, {"error": "unauthorized"})
    return _cf_error(401, "Authentication error")


def _json_object(request):
    try:
        body = json.loads(request.get_text())
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _embed_text(embed):
    """The characters Discord counts toward the 6000 an embed's message may hold."""
    fields = embed.get("fields") or []
    return sum(
        len(text or "")
        for text in (
            embed.get("title"),
            embed.get("description"),
            (embed.get("footer") or {}).get("text"),
            (embed.get("author") or {}).get("name"),
            *(f.get("name") for f in fields),
            *(f.get("value") for f in fields),
        )
    )


def _prompt_articles(prompt, *, sourced):
    """[[id, source, title], ...] for each article the prompt lists, in order."""
    articles = []
    for line in prompt.splitlines():
        match = _PROMPT_LINE.match(line)
        if not match:
            continue
        article_id, rest = match.groups()
        source = None
        if sourced:
            sourced_match = _SOURCED_TITLE.match(rest)
            if sourced_match:
                source, rest = sourced_match.groups()
        articles.append([article_id, source, rest])
    return articles


def _llm_answer(kind, prompt, articles, rules):
    """A schema-valid answer built from the article positions the prompt names.

    `rules` is the test's script: a score per title, the filter's picks and each title's
    topic, the summaries per title and per topic group, the line per sand topic's heading,
    and the format the model "rewrites" a position into before echoing it.
    """
    rewrite = rules["rewrite_id"].format
    titles = [title for _, _, title in articles]
    if kind == "scoring":
        return {
            "scores": [
                {"id": article_id, "score": rules["scores"][title], "language": "en", "tags": []}
                for article_id, _, title in articles
                if title in rules["scores"]
            ]
        }
    if kind == "filter":
        picks = [t for t in rules["filter_select"] if t in titles]
        # A title the script does not pick but gives a topic is one the prompt marks to keep.
        kept = [t for t in titles if t not in picks and t in rules["topics"]]
        return {
            "selected": [
                {
                    "id": rewrite(titles.index(t)),
                    "title": t,
                    "summary": rules["filter_summaries"][t],
                    "source": articles[titles.index(t)][1],
                    **rules["topics"][t],
                }
                for t in picks
            ]
            + [{"id": rewrite(titles.index(t)), **rules["topics"][t]} for t in kept],
            "rejected_count": len(titles) - len(picks) - len(kept),
        }
    if kind == "sand_line":
        lines = rules.get("sand_lines", {})
        return {
            "lines": {
                rewrite(int(topic_id)): lines[heading]
                for topic_id, _, heading in articles
                if heading in lines
            }
        }
    tag = prompt.splitlines()[0].split(":", 1)[1].strip()
    group = rules["groups"][tag]
    return {
        "sections": [
            {
                "heading": group["heading"],
                "summary": group["summary"],
                "summaries": {
                    str(i): rules["own_summaries"][t]
                    for i, t in enumerate(titles)
                    if t in rules["own_summaries"]
                },
                "article_ids": list(range(len(titles))),
            }
        ]
    }


def _worker_item(eml):
    """One queued newsletter as workers/newsletter stores it, parsed from an .eml file."""
    message = message_from_bytes(eml.read_bytes(), policy=policy.default)
    html_part = message.get_body(preferencelist=("html",))
    text_part = message.get_body(preferencelist=("plain",))
    return {
        "id": f"nl:{eml.stem}",
        "from": message["From"].addresses[0].addr_spec,
        "subject": str(message["Subject"]),
        "html": html_part.get_content() if html_part else "",
        "text": text_part.get_content() if text_part else "",
        # JavaScript's toISOString(), as the Worker writes it.
        "date": parsedate_to_datetime(message["Date"])
        .astimezone(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        "headers": [
            {"key": key.lower(), "value": str(value)}
            if key.lower() in NEWSLETTER_VALUE_HEADERS
            else {"key": key.lower()}
            for key, value in message.items()
        ],
        "raw_size": len(eml.read_bytes()),
    }


addons = [Fakes()]
