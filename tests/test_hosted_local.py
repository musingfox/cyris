"""scripts/hosted_local.py and its door (tests/e2e/door.py), with nothing started."""

import importlib
import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from e2e import door

pytestmark = pytest.mark.unit

_SCRIPTS = str(Path(__file__).parents[1] / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
hosted_local = importlib.import_module("hosted_local")

HOST = "app.example.test"
FRONT = ("127.0.0.1", 8787)


class _Request:
    """A stand-in for mitmproxy's request, which rewrites the Host whenever the scheme, host or
    port it is sent to changes."""

    def __init__(self, scheme: str, host: str, port: int, asked_host: str) -> None:
        self.__dict__.update(
            scheme=scheme, host=host, port=port, pretty_host=asked_host, host_header=asked_host
        )

    def __setattr__(self, name: str, value: object) -> None:
        self.__dict__[name] = value
        if name in ("scheme", "host", "port"):
            self.__dict__["host_header"] = f"{self.host}:{self.port}"


def _flow(scheme: str, host: str, port: int, asked_host: str) -> SimpleNamespace:
    return SimpleNamespace(request=_Request(scheme, host, port, asked_host))


def test_the_door_sends_the_reader_host_to_the_front_door_with_its_host_kept() -> None:
    flow = _flow("https", HOST, 443, HOST)
    assert door.forward(flow, HOST, FRONT)
    r = flow.request
    assert (r.scheme, r.host, r.port, r.host_header) == ("http", *FRONT, HOST)


@pytest.mark.parametrize(
    ("scheme", "host", "port", "asked_host"),
    [
        ("https", "fonts.example.test", 443, "fonts.example.test"),
        ("https", HOST, 8443, HOST),
        ("http", HOST, 80, HOST),
        ("http", HOST, 443, HOST),
        # The Host header and the address it was sent to must both be the reader host.
        ("https", "fonts.example.test", 443, HOST),
        ("https", HOST, 443, "fonts.example.test"),
    ],
)
def test_the_door_refuses_every_other_request(scheme, host, port, asked_host) -> None:
    flow = _flow(scheme, host, port, asked_host)
    assert not door.forward(flow, HOST, FRONT)
    assert (flow.request.scheme, flow.request.host, flow.request.port) == (scheme, host, port)


@pytest.mark.parametrize(
    ("address", "refused"), [(FRONT, False), ((HOST, 443), True), (("127.0.0.1", 1), True)]
)
def test_the_door_opens_a_connection_to_the_front_door_alone(address, refused) -> None:
    addon = door.Door()
    addon.script = {"front": list(FRONT)}
    data = SimpleNamespace(server=SimpleNamespace(address=address, error=None))
    addon.server_connect(data)
    assert bool(data.server.error) is refused


def test_the_ready_object_names_what_a_client_needs(tmp_path) -> None:
    ready = hosted_local.ready_object(
        proxy="http://127.0.0.1:1",
        reader={"email": "e", "link": "l", "expires_at": "x"},
        feed="f",
        run_dir=tmp_path,
        ca=tmp_path / "ca.pem",
    )
    assert set(ready) == {
        "proxy",
        "origin",
        "email",
        "link",
        "expires_at",
        "feed",
        "run_dir",
        "ca",
    }
    assert json.loads(json.dumps(ready)) == ready


def test_account_says_so_when_there_is_no_ready_file(tmp_path) -> None:
    with pytest.raises(SystemExit, match="no hosted instance is running"):
        hosted_local.main(["account", "--ready", str(tmp_path / "ready.json")])


def test_account_says_so_when_the_instance_has_stopped(tmp_path) -> None:
    """A named run directory keeps its files, so only the closed port tells."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (tmp_path / "access.jwt").write_text("token", encoding="utf-8")
    (tmp_path / "worker.ready").write_text(
        json.dumps({"url": f"http://127.0.0.1:{port}"}), encoding="utf-8"
    )
    ready = tmp_path / "ready.json"
    ready.write_text(json.dumps({"run_dir": str(tmp_path)}), encoding="utf-8")
    with pytest.raises(SystemExit, match="no hosted instance is running"):
        hosted_local.main(["account", "--ready", str(ready)])


def test_serve_refuses_a_run_directory_that_is_not_empty(tmp_path, monkeypatch) -> None:
    def started(*_: object) -> None:
        raise AssertionError("something was started")

    monkeypatch.setattr(hosted_local.harness, "fakes", started)
    (tmp_path / "worker.ready").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit, match="not an empty directory"):
        hosted_local.main(["serve", "--run-dir", str(tmp_path)])
    assert [p.name for p in tmp_path.iterdir()] == ["worker.ready"]
