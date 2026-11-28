"""The Pages direct-upload protocol, read off wrangler and pinned here."""

import base64
import json

import httpx
import pytest
from fakes import ModuleStandIn

from cyris.adapters.output import pages_deploy
from cyris.adapters.output.pages_deploy import (
    MAX_BUCKET_FILES,
    DeploymentRecord,
    PagesClient,
    PagesDeployError,
    _buckets,
    asset_hash,
)

pytestmark = pytest.mark.unit


def test_the_asset_hash_is_blake3_of_base64_plus_extension():
    """Not blake3 of the bytes. Cloudflare's account-wide asset store is keyed by
    this exact formulation, and any other one makes `check-missing` answer "all of
    them are new" — a silent full re-upload on every deploy, forever."""
    from blake3 import blake3

    contents = b"<html>hi</html>"
    expected = blake3((base64.b64encode(contents).decode() + "html").encode("utf-8")).hexdigest()[
        :32
    ]

    assert asset_hash(contents, "html") == expected
    assert len(asset_hash(contents, "html")) == 32
    assert asset_hash(contents, "html") != asset_hash(contents, "txt")


def test_buckets_split_on_size_and_never_lose_a_file():
    files = [{"contents": b"x" * (15 * 1024 * 1024)} for _ in range(5)]

    buckets = _buckets(files)

    assert sum(len(b) for b in buckets) == 5
    assert all(sum(len(f["contents"]) for f in b) <= 40 * 1024 * 1024 for b in buckets)


def test_an_empty_input_makes_no_buckets():
    assert _buckets([]) == []


def _routed(handler, tmp_path):
    (tmp_path / "index.html").write_text("<html>index</html>")
    (tmp_path / "2026-08-27-morning.html").write_text("<html>digest</html>")
    client = PagesClient("acct", "tok", "proj")
    original = httpx.Client

    class Patched(original):
        def __init__(self, *a, **kw):
            super().__init__(*a, **{**kw, "transport": httpx.MockTransport(handler)})

    return client, Patched


def test_only_the_files_the_account_lacks_are_uploaded(tmp_path, monkeypatch):
    """The whole archive goes in the manifest every deploy — a Pages deployment is
    a full snapshot — but the bytes only go up once per account."""
    seen = {"uploaded": [], "manifest": None}
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if request.url.path.endswith("/upload-token"):
            return httpx.Response(200, json={"success": True, "result": {"jwt": "j"}})
        if request.url.path.endswith("/check-missing"):
            hashes = json.loads(request.content)["hashes"]
            # The account already holds the first one.
            return httpx.Response(200, json={"success": True, "result": hashes[1:]})
        if request.url.path.endswith("/assets/upload"):
            seen["uploaded"].extend(item["key"] for item in json.loads(request.content))
            return httpx.Response(200, json={"success": True, "result": None})
        if request.url.path.endswith("/upsert-hashes"):
            return httpx.Response(200, json={"success": True, "result": None})
        if request.url.path.endswith("/deployments"):
            body = request.content.decode("utf-8", "replace")
            seen["manifest"] = json.loads(
                body.split('name="manifest"')[1].split("\r\n\r\n")[1].split("\r\n")[0]
            )
            seen["branch"] = "main" in body
            return httpx.Response(200, json={"success": True, "result": {"id": "dep-1"}})
        raise AssertionError(f"unexpected call: {request.url.path}")

    client, patched = _routed(handler, tmp_path)
    monkeypatch.setattr(httpx, "Client", patched)

    assert client.deploy_files(pages_deploy._collect(tmp_path)).id == "dep-1"
    assert [(r.url.path.rsplit("/", 1)[-1], r.headers["Authorization"]) for r in sent] == [
        ("upload-token", "Bearer tok"),
        ("check-missing", "Bearer j"),
        ("upload", "Bearer j"),
        ("upsert-hashes", "Bearer j"),
        ("deployments", "Bearer tok"),
    ]
    assert len(seen["uploaded"]) == 1, "an asset the account already holds was re-uploaded"
    assert sorted(seen["manifest"]) == ["/2026-08-27-morning.html", "/index.html"]
    assert seen["branch"], "without the production branch this lands as a preview"


def test_a_one_bucket_deploy_makes_the_requests_its_worst_case_counts(tmp_path, monkeypatch):
    """publish budgets an attempt at `DEPLOY_WORST_CASE_SECONDS`; that is only true
    while a deploy that uploads makes `DEPLOY_REQUESTS` requests."""
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/upload-token"):
            return httpx.Response(200, json={"success": True, "result": {"jwt": "j"}})
        if request.url.path.endswith("/check-missing"):
            hashes = json.loads(request.content)["hashes"]
            return httpx.Response(200, json={"success": True, "result": hashes})
        if request.url.path.endswith("/deployments"):
            return httpx.Response(200, json={"success": True, "result": {"id": "dep-1"}})
        return httpx.Response(200, json={"success": True, "result": None})

    client, patched = _routed(handler, tmp_path)
    monkeypatch.setattr(httpx, "Client", patched)

    client.deploy_files(pages_deploy._collect(tmp_path))

    assert len(paths) == pages_deploy.DEPLOY_REQUESTS
    assert pages_deploy.DEPLOY_WORST_CASE_SECONDS == (
        pages_deploy.DEPLOY_REQUESTS * pages_deploy.TIMEOUT_SECONDS
    )


def _deploying(deployment_result):
    """Every protocol step answers success; the deployments POST answers `deployment_result`.

    The handler keeps each request it answered in `handler.requests`.
    """
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/upload-token"):
            return httpx.Response(200, json={"success": True, "result": {"jwt": "j"}})
        if request.url.path.endswith("/check-missing"):
            return httpx.Response(200, json={"success": True, "result": []})
        if request.url.path.endswith("/deployments"):
            return httpx.Response(200, json={"success": True, "result": deployment_result})
        return httpx.Response(200, json={"success": True, "result": None})

    handler.requests = requests
    return handler


# With nothing missing from the asset store: upload-token, check-missing, upsert-hashes,
# deployments.
NOTHING_MISSING_REQUESTS = 4


def test_a_deploy_returns_cloudflares_verdict_on_the_deployment(tmp_path, monkeypatch):
    """Accepted is not landed: the stage Cloudflare reports is what the caller acts on."""
    result = {
        "id": "dep-1",
        "url": "https://f64788e9.proj.pages.dev",
        "latest_stage": {"name": "deploy", "status": "success"},
    }
    handler = _deploying(result)
    client, patched = _routed(handler, tmp_path)
    monkeypatch.setattr(httpx, "Client", patched)

    record = client.deploy_files(pages_deploy._collect(tmp_path))

    assert len(handler.requests) == NOTHING_MISSING_REQUESTS
    url = "https://f64788e9.proj.pages.dev"
    assert record == DeploymentRecord("dep-1", url, "deploy", "success")
    assert record.landed is True
    assert record.failed is False


@pytest.mark.parametrize(
    ("stage", "landed", "failed"),
    [
        ({"name": "queued", "status": "active"}, False, False),
        ({"name": "deploy", "status": "failure"}, False, True),
        # Success at a stage before `deploy` is progress, not a landed deployment.
        ({"name": "build", "status": "success"}, False, False),
    ],
)
def test_only_deploy_success_is_landed(tmp_path, monkeypatch, stage, landed, failed):
    handler = _deploying({"id": "dep-1", "latest_stage": stage})
    client, patched = _routed(handler, tmp_path)
    monkeypatch.setattr(httpx, "Client", patched)

    record = client.deploy_files(pages_deploy._collect(tmp_path))

    assert len(handler.requests) == NOTHING_MISSING_REQUESTS
    assert record.landed is landed
    assert record.failed is failed


def test_a_deployment_without_a_stage_is_neither_landed_nor_failed(tmp_path, monkeypatch):
    handler = _deploying({"id": "dep-1"})
    client, patched = _routed(handler, tmp_path)
    monkeypatch.setattr(httpx, "Client", patched)

    record = client.deploy_files(pages_deploy._collect(tmp_path))

    assert len(handler.requests) == NOTHING_MISSING_REQUESTS
    assert (record.stage, record.status) == (None, None)
    assert record.landed is False
    assert record.failed is False


def test_a_deployment_result_without_an_id_is_an_error(tmp_path, monkeypatch):
    handler = _deploying({"url": "https://x.proj.pages.dev"})
    client, patched = _routed(handler, tmp_path)
    monkeypatch.setattr(httpx, "Client", patched)

    with pytest.raises(PagesDeployError, match="no id"):
        client.deploy_files(pages_deploy._collect(tmp_path))

    assert len(handler.requests) == NOTHING_MISSING_REQUESTS


def test_a_step_that_answers_success_false_is_an_error(tmp_path, monkeypatch):
    """Cloudflare returns 200 with success:false. Raising on status alone would let
    a deploy that uploaded nothing report as a success — the 08-18 failure mode."""

    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"success": False, "errors": [{"code": 8000013}]})

    client, patched = _routed(handler, tmp_path)
    monkeypatch.setattr(httpx, "Client", patched)

    with pytest.raises(PagesDeployError, match="8000013"):
        client.deploy_files(pages_deploy._collect(tmp_path))

    assert len(seen) == 1


def test_an_empty_directory_is_refused_rather_than_wiping_the_site(tmp_path):
    """A deployment is a full snapshot: an empty manifest deletes every page."""
    with pytest.raises(PagesDeployError, match="nothing to deploy"):
        PagesClient("a", "t", "p").deploy_manifest({}, {}, recover=lambda _p: None)


def _probe(handler, monkeypatch):
    original = httpx.Client

    class Patched(original):
        def __init__(self, *a, **kw):
            super().__init__(*a, **{**kw, "transport": httpx.MockTransport(handler)})

    monkeypatch.setattr(httpx, "Client", Patched)
    return PagesClient("acct", "tok", "proj")


def test_has_deployments_is_true_when_the_list_holds_one(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True, "result": [{"id": "dep-1"}]})

    assert _probe(handler, monkeypatch).has_deployments() is True
    assert len(seen) == 1
    assert seen[0].headers["Authorization"] == "Bearer tok"


def test_has_deployments_is_false_when_the_list_is_empty(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True, "result": []})

    assert _probe(handler, monkeypatch).has_deployments() is False
    assert len(seen) == 1


def test_has_deployments_raises_when_the_project_is_missing(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            404,
            json={"success": False, "errors": [{"message": "Project not found"}]},
        )

    with pytest.raises(PagesDeployError, match="404"):
        _probe(handler, monkeypatch).has_deployments()

    assert len(seen) == 1


def test_has_deployments_raises_when_result_is_missing(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True})

    with pytest.raises(PagesDeployError):
        _probe(handler, monkeypatch).has_deployments()

    assert len(seen) == 1


def test_has_deployments_asks_for_one_page_of_the_project_list(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True, "result": []})

    _probe(handler, monkeypatch).has_deployments()

    assert len(seen) == 1
    assert seen[0].url.path.endswith("/pages/projects/proj/deployments")
    assert seen[0].url.params.get("per_page") == "1"
    assert "env" not in seen[0].url.params


def test_an_error_carries_the_status_it_was_answered_with(monkeypatch):
    """404 (no such project) and 403 (no such permission) need telling apart."""

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(404, json={"success": False, "errors": [{"message": "not found"}]})

    with pytest.raises(PagesDeployError) as caught:
        _probe(handler, monkeypatch).has_deployments()

    assert len(seen) == 1
    assert caught.value.status == 404


def test_creating_the_project_names_it_and_its_production_branch(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True, "result": {"name": "proj"}})

    _probe(handler, monkeypatch).create_project()

    assert len(seen) == 1
    assert seen[0].headers["Authorization"] == "Bearer tok"
    assert seen[0].method == "POST"
    assert seen[0].url.path.endswith("/accounts/acct/pages/projects")
    assert json.loads(seen[0].content) == {"name": "proj", "production_branch": "main"}


def test_a_refused_creation_is_an_error_rather_than_a_silent_no_op(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(403, json={"success": False, "errors": [{"message": "forbidden"}]})

    with pytest.raises(PagesDeployError) as caught:
        _probe(handler, monkeypatch).create_project()

    assert len(seen) == 1
    assert caught.value.status == 403


def test_a_deployment_is_reread_by_its_id(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        result = {"id": "dep-1", "latest_stage": {"name": "deploy", "status": "success"}}
        return httpx.Response(200, json={"success": True, "result": result})

    assert _probe(handler, monkeypatch).get_deployment("dep-1").landed is True
    assert len(seen) == 1
    assert seen[0].method == "GET"
    assert seen[0].url.path.endswith("/pages/projects/proj/deployments/dep-1")


def test_rereading_a_deployment_cloudflare_does_not_know_is_an_error(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(404, json={"success": False, "errors": [{"code": 8000009}]})

    with pytest.raises(PagesDeployError, match="8000009") as caught:
        _probe(handler, monkeypatch).get_deployment("dep-1")

    assert len(seen) == 1
    assert caught.value.status == 404


def _upload_protocol(monkeypatch, missing=lambda hashes: hashes, answer=None):
    """Answer the direct-upload protocol for pages_deploy alone; return what it was sent."""
    seen = {"uploads": [], "manifest": None}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if answer is not None:
            return answer
        if path.endswith("/upload-token"):
            return httpx.Response(200, json={"success": True, "result": {"jwt": "j"}})
        if path.endswith("/check-missing"):
            hashes = json.loads(request.content)["hashes"]
            return httpx.Response(200, json={"success": True, "result": missing(hashes)})
        if path.endswith("/assets/upload"):
            seen["uploads"].append(json.loads(request.content))
            return httpx.Response(200, json={"success": True, "result": None})
        if path.endswith("/upsert-hashes"):
            return httpx.Response(200, json={"success": True, "result": None})
        if path.endswith("/deployments"):
            body = request.content.decode("utf-8", "replace")
            seen["manifest"] = json.loads(
                body.split('name="manifest"')[1].split("\r\n\r\n")[1].split("\r\n")[0]
            )
            return httpx.Response(200, json={"success": True, "result": {"id": "dep-1"}})
        raise AssertionError(f"unexpected call: {path}")

    class Routed(httpx.Client):
        def __init__(self, *a, **kw):
            super().__init__(*a, **{**kw, "transport": httpx.MockTransport(handler)})

    # Only the name pages_deploy reads: every other user of httpx keeps the real Client.
    monkeypatch.setattr(pages_deploy, "httpx", ModuleStandIn(httpx, Client=Routed))
    return seen


def _file(path: str, contents: bytes) -> dict:
    return {
        "path": path,
        "hash": asset_hash(contents, path.rsplit(".", 1)[-1]),
        "contents": contents,
        "content_type": "text/html",
    }


def test_a_new_page_is_hashed_typed_and_deployed_beside_the_archive(monkeypatch):
    page = b"<html>new issue</html>"
    seen = _upload_protocol(monkeypatch, missing=lambda hashes: [h for h in hashes if h != "old"])

    _, manifest = PagesClient("acct", "tok", "proj").deploy_manifest(
        {"/2026-11-27-morning.html": page},
        {"/2026-11-26-morning.html": "old"},
        recover=lambda path: None,
    )

    expected = {
        "/2026-11-26-morning.html": "old",
        "/2026-11-27-morning.html": asset_hash(page, "html"),
    }
    assert manifest == expected
    assert seen["manifest"] == expected
    assert seen["uploads"] == [
        [
            {
                "key": asset_hash(page, "html"),
                "value": base64.b64encode(page).decode("ascii"),
                "metadata": {"contentType": "text/html"},
                "base64": True,
            }
        ]
    ]


@pytest.mark.parametrize(
    "sizes",
    [[5, 6], [1, 10], [6, 5, 6]],
    ids=["one-past", "small-then-the-cap", "after-a-split"],
)
def test_no_upload_holds_more_than_the_byte_cap(monkeypatch, sizes):
    monkeypatch.setattr(pages_deploy, "MAX_BUCKET_BYTES", 10)
    seen = _upload_protocol(monkeypatch)
    files = [_file(f"/{i}.html", bytes([97 + i]) * size) for i, size in enumerate(sizes)]

    PagesClient("acct", "tok", "proj").deploy_files(files)

    uploaded = [item for upload in seen["uploads"] for item in upload]
    assert sorted(item["key"] for item in uploaded) == sorted(f["hash"] for f in files)
    for upload in seen["uploads"]:
        assert sum(len(base64.b64decode(item["value"])) for item in upload) <= 10


def test_no_upload_holds_more_than_the_file_cap(monkeypatch):
    seen = _upload_protocol(monkeypatch)
    files = [_file(f"/{i}.html", str(i).encode()) for i in range(MAX_BUCKET_FILES + 1)]

    PagesClient("acct", "tok", "proj").deploy_files(files)

    uploaded = [item for upload in seen["uploads"] for item in upload]
    assert sorted(item["key"] for item in uploaded) == sorted(f["hash"] for f in files)
    assert max(len(upload) for upload in seen["uploads"]) <= MAX_BUCKET_FILES


def test_an_answer_without_success_true_is_a_failed_step(monkeypatch):
    _upload_protocol(monkeypatch, answer=httpx.Response(200, json={"result": []}))

    with pytest.raises(PagesDeployError):
        PagesClient("acct", "tok", "proj").has_deployments()
