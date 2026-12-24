"""A hosted tenant's run calls its model through its model gateway, holding no key.

The hosted Worker hands a tenant's container no model key and no Cloudflare token. The run sends
each Messages call to `MODEL_ORIGIN/t/<tenant>/anthropic`, which the Worker intercepts, keys and
forwards to Anthropic (ADR-0055, `workers/app/src/hosted_model.js`). Here the gateway is a respx
route that records what the run sent it and answers as Anthropic would. The embedder's calls
through the same gateway are `test_hosted_spend.py`'s, beside their spend.
"""

import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import respx
from fakes import seed_d1_settings
from test_hosted_run_wiring import _files, _hosted_env, _through
from test_hosted_spend import HAIKU, SCORES, FakeSpendGateway, _article, ledger_through
from test_run_digest import FakeSource
from test_tenant_gateway import FakeGateway

from cyris import bootstrap
from cyris.adapters.hosted_spend import MODEL_GATEWAY_KEY, MODEL_ORIGIN, MeteredLLM
from cyris.adapters.store.tenant_gateway import apply_hosted_schema
from cyris.service_layer.run_digest import RunOptions, run_digest

pytestmark = pytest.mark.integration

# Every model key and Cloudflare token a hosted container was once handed, none of which it is now.
WORKER_SECRETS = (
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "CLOUDFLARE_AI_TOKEN",
    "CLOUDFLARE_AIG_TOKEN",
    "CLOUDFLARE_EMBEDDING_API_TOKEN",
    "CLOUDFLARE_ACCOUNT_ID",
)


def _message(_request: httpx.Request) -> httpx.Response:
    """Anthropic's answer to a Messages call, which the gateway hands back as it came."""
    return httpx.Response(
        200,
        json={
            "id": "msg_gateway",
            "type": "message",
            "role": "assistant",
            "model": HAIKU,
            "content": [{"type": "text", "text": SCORES}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 1_000, "output_tokens": 200},
        },
    )


@pytest.fixture
def keyless_tenant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Tenant `alpha`'s run container as the Worker starts it: its database and its ledger behind
    fakes, its settings on Haiku, and not one key or token in its environment."""
    _hosted_env(monkeypatch)
    for name in WORKER_SECRETS:
        monkeypatch.delenv(name, raising=False)
    gateway = FakeGateway("alpha")
    apply_hosted_schema(gateway.db)
    seed_d1_settings(
        gateway.db, **{"llm_provider.provider": "anthropic", "llm_provider.model": HAIKU}
    )
    _through(gateway, monkeypatch)
    ledger = FakeSpendGateway("alpha")
    ledger_through(ledger, monkeypatch)
    return bootstrap.load_effective_config(*_files(tmp_path)), ledger


def test_a_tenants_run_needs_no_key_in_its_environment_to_load_and_build_its_model(
    keyless_tenant,
) -> None:
    cfg, _ = keyless_tenant

    cfg.validate_required_keys()
    deps = bootstrap.build_deps(cfg)

    assert cfg.app.llm_provider.api_key == MODEL_GATEWAY_KEY
    assert isinstance(deps.llm, MeteredLLM)
    # Clef's tokens are the Worker's too, so a tenant's run has no Clef to ask (ADR-0049).
    assert deps.ask_clef is None
    # No early pass is ever taken for a tenant, so its run asks for none.
    assert deps.early_verdicts is None


async def test_a_tenants_run_calls_its_model_through_its_own_gateway_and_no_other_host(
    keyless_tenant,
) -> None:
    cfg, ledger = keyless_tenant
    deps = replace(bootstrap.build_deps(cfg), fetch_sources=[FakeSource([_article()])])

    with respx.mock:
        model = respx.post(f"{MODEL_ORIGIN}/t/alpha/anthropic/v1/messages").mock(
            side_effect=_message
        )
        anywhere = respx.route().mock(return_value=httpx.Response(500))
        report = await run_digest(deps, RunOptions(period="morning"))

    assert report.status == "ok"
    assert anywhere.call_count == 0
    assert model.call_count >= 1
    for call in model.calls:
        # The stand-in alone, which the gateway drops for the Worker's key.
        assert call.request.headers["x-api-key"] == MODEL_GATEWAY_KEY
        assert "authorization" not in call.request.headers
        assert json.loads(call.request.content)["model"] == HAIKU
    # Every call the gateway answered is still charged to the tenant's month (ADR-0038).
    [charged] = ledger.reports
    assert charged["llm_calls"] == model.call_count
    assert charged["llm_usd"] > 0
