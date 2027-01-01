"""The browser's door to a hosted Worker on this machine, as one mitmproxy addon.

A browser keeps the reader's `__Host-` session cookie only for an HTTPS origin, and the Worker
under wrangler's test harness answers plain HTTP on 127.0.0.1, by its Host header
(`worker_edition.mjs`). Through this proxy `https://<reader host>` is that front door. Every
other request is refused, and so is every other upstream connection, before it opens: the local
Worker shares the deployed reader host's name, which must never be dialled.

`scripts/hosted_local.py` starts it as `harness.py` starts `fakes.py`. mitmproxy is imported
inside the hooks, so a test calls `forward` without it.
"""

import json
from pathlib import Path

REFUSAL = b"door: only https://<reader host> on the default port is forwarded"


def forward(flow, reader_host: str, front: tuple[str, int]) -> bool:
    """Send `flow` to the front door `front` if it asks for `https://<reader_host>` on the
    default port, its Host kept. Answers whether it did."""
    request = flow.request
    asked = (request.scheme, request.host, request.port, request.pretty_host)
    if asked != ("https", reader_host, 443, reader_host):
        return False
    request.scheme = "http"
    request.host, request.port = front
    # Last: mitmproxy rewrites the Host with each of the three above.
    request.host_header = reader_host
    return True


class Door:
    def __init__(self):
        self.script = {}

    def load(self, loader):
        loader.add_option("e2e_script", str, "", "The door's file, written by hosted_local.py")

    def configure(self, updated):
        from mitmproxy import ctx

        if "e2e_script" in updated and ctx.options.e2e_script:
            self.script = json.loads(Path(ctx.options.e2e_script).read_text(encoding="utf-8"))

    def running(self):
        Path(self.script["ready"]).write_text("ready", encoding="utf-8")

    def request(self, flow):
        if not forward(flow, self.script["reader_host"], tuple(self.script["front"])):
            from mitmproxy import http

            flow.response = http.Response.make(403, REFUSAL, {"Content-Type": "text/plain"})

    def server_connect(self, data):
        # As fakes.py: mitmproxy forwards a flow its addon failed on, so the connection is
        # refused as well as the request.
        if data.server.address != tuple(self.script["front"]):
            data.server.error = "door: upstream connections go to the front door alone"

    def server_connected(self, data):
        with Path(self.script["connections"]).open("a", encoding="utf-8") as f:
            f.write(json.dumps(list(data.server.address)) + "\n")


addons = [Door()]
