"""Choosing a provider and the digest hours from the settings page."""

import json

import httpx
import pytest
import respx
from aiohttp.test_utils import TestClient, TestServer
from fakes import TEST_SETTINGS
from pairclient import ask

from cyris.config import GRADE_D_KEYS, STARTING_VALUES
from cyris.entrypoints.triage_server import PLAIN_KEYS, TriageServer
from cyris.i18n import translator
from cyris.service_layer.prompts import _language_names

pytestmark = pytest.mark.integration


class FakeSettings:
    """Stands in for `D1Settings`; records what the page decided to store."""

    def __init__(self) -> None:
        self.stored: dict = {}
        self.calls: list[dict] = []

    def set(self, values: dict) -> None:
        self.calls.append(dict(values))
        self.stored.update(values)


@pytest.fixture
def settings():
    return FakeSettings()


async def _client(settings=None, values=None):
    server = TriageServer(settings=settings, values=values)
    client = TestClient(TestServer(server._app))
    await client.start_server()
    return client


class TestSettingsApi:
    async def test_reports_the_current_choice_and_what_else_is_available(
        self, settings, monkeypatch
    ):
        monkeypatch.setenv("GEMINI_API_KEY", "g")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        client = await _client(
            settings, {"llm_provider.provider": "gemini", "llm_provider.model": "x"}
        )

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["values"]["llm_provider.provider"] == "gemini"
        assert data["values"]["llm_provider.model"] == "x"
        assert data["writable"] is True
        by_name = {p["name"]: p for p in data["providers"]}
        assert by_name["gemini"]["configured"] is True
        assert by_name["openai"]["configured"] is False
        assert by_name["openai"]["env_var"] == "OPENAI_API_KEY"
        assert by_name["gemini"]["default_model"]  # something to fall back to

    async def test_none_is_offered_last_after_the_live_providers(self, settings):
        from cyris.bootstrap import default_models

        client = await _client(settings)

        data = await (await client.get("/api/settings")).json()
        await client.close()

        names = [p["name"] for p in data["providers"]]
        assert names == [*default_models(), "none"]
        assert data["providers"][-1] == {
            "name": "none",
            "env_var": "",
            "default_model": "",
            "configured": True,
        }

    async def test_an_unknown_provider_is_rejected_before_any_call(self, settings):
        client = await _client(settings)

        res = await client.post("/api/settings", json={"provider": "mistral", "model": "x"})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert "mistral" in body["error"]
        assert settings.stored == {}  # nothing stored

    async def test_a_provider_with_no_key_is_rejected_and_names_the_variable(
        self, settings, monkeypatch
    ):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        client = await _client(settings)

        res = await client.post("/api/settings", json={"provider": "openai", "model": ""})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert "OPENAI_API_KEY" in body["error"]

    async def test_a_model_the_provider_refuses_is_never_stored(self, settings, monkeypatch):
        """The failure this endpoint exists to prevent: a typo saved, and a
        digest run discovering it tomorrow morning after the fetch."""
        monkeypatch.setenv("GEMINI_API_KEY", "g")

        async def boom(*a, **kw):
            raise RuntimeError("models/gemini-3.7-flashh is not found")

        monkeypatch.setattr("cyris.adapters.gemini_client.GeminiClient.complete", boom)
        client = await _client(settings)

        res = await client.post(
            "/api/settings", json={"provider": "gemini", "model": "gemini-3.7-flashh"}
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert "is not found" in body["error"]
        assert settings.stored == {}

    async def test_a_model_that_answers_is_stored(self, settings, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "g")

        async def ok(self, *a, **kw):
            from cyris.service_layer.ports import LLMResponse

            return LLMResponse(text="pong", input_tokens=1, output_tokens=1)

        monkeypatch.setattr("cyris.adapters.gemini_client.GeminiClient.complete", ok)
        client = await _client(settings)

        res = await client.post(
            "/api/settings", json={"provider": "gemini", "model": "gemini-3.7-flash"}
        )
        body = await res.json()
        await client.close()

        assert res.status == 200 and body["ok"] is True
        assert settings.stored == {
            "llm_provider.provider": "gemini",
            "llm_provider.model": "gemini-3.7-flash",
        }

    async def test_a_chosen_model_is_saved_with_its_provider(self, settings, monkeypatch):
        from cyris.diagnostics.doctor import Check

        monkeypatch.setenv("OPENAI_API_KEY", "k")

        async def answers(candidate):
            return Check("llm probe", "ok", f"{candidate.provider} answered")

        monkeypatch.setattr("cyris.diagnostics.doctor.probe_llm", answers)

        res = await ask(
            TriageServer(settings=settings)._app,
            "POST",
            "/api/settings",
            json={"provider": "openai", "model": "gpt-test"},
        )

        assert res.status == 200, res.text()
        assert settings.calls == [
            {"llm_provider.provider": "openai", "llm_provider.model": "gpt-test"}
        ]

    async def test_without_a_settings_store_the_page_refuses_to_save(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "g")
        client = await _client(None)

        listing = await (await client.get("/api/settings")).json()
        res = await client.post("/api/settings", json={"provider": "gemini", "model": ""})
        await client.close()

        assert listing["writable"] is False
        assert res.status == 409


class TestReaderEmailOffered:
    """The cloud edition's app Worker sets the verified Access email on each request it forwards."""

    async def test_answers_the_email_the_worker_set(self, settings):
        from cyris.entrypoints.triage_server import READER_EMAIL_HEADER

        client = await _client(settings)

        data = await (
            await client.get("/api/settings", headers={READER_EMAIL_HEADER: "reader@example.com"})
        ).json()
        await client.close()

        assert data["reader_email"] == "reader@example.com"

    async def test_answers_null_where_nothing_sets_it(self, settings):
        client = await _client(settings)

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["reader_email"] is None

    async def test_names_no_signed_in_address_off_the_hosted_edition(self, settings):
        from cyris.entrypoints.triage_server import READER_EMAIL_HEADER

        client = await _client(settings)

        data = await (
            await client.get("/api/settings", headers={READER_EMAIL_HEADER: "reader@example.com"})
        ).json()
        await client.close()

        assert data["signed_in_as"] is None

    def test_the_header_is_named_alike_in_the_worker_and_the_server(self):
        from pathlib import Path

        from cyris.entrypoints.triage_server import READER_EMAIL_HEADER

        router = Path(__file__).parent.parent / "workers" / "app" / "src" / "router.js"
        assert f'READER_EMAIL_HEADER = "{READER_EMAIL_HEADER}"' in router.read_text()


class TestProviderNone:
    @pytest.fixture(autouse=True)
    def no_probe(self, monkeypatch):
        async def probe(*a, **kw):
            raise AssertionError("provider none must not call a model")

        monkeypatch.setattr("cyris.diagnostics.doctor.probe_llm", probe)

    async def test_none_is_stored_without_a_probe(self, settings):
        client = await _client(settings, {})

        res = await client.post("/api/settings", json={"provider": "none", "model": ""})
        body = await res.json()
        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert res.status == 200
        assert body == {
            "ok": True,
            "provider": "none",
            "model": "",
            "detail": "No model is called.",
            "note": "Saved. The next digest run picks this up.",
        }
        assert settings.calls == [{"llm_provider.provider": "none", "llm_provider.model": ""}]
        assert data["values"]["llm_provider.provider"] == "none"

    async def test_a_leftover_model_is_stored_empty(self, settings):
        client = await _client(settings)

        await client.post("/api/settings", json={"provider": "none", "model": "gemini-3.8-flash"})
        await client.close()

        assert settings.stored["llm_provider.model"] == ""

    async def test_an_empty_provider_is_not_none(self, settings):
        client = await _client(settings)

        res = await client.post("/api/settings", json={"provider": ""})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "unknown provider ''"
        assert settings.calls == []

    async def test_without_a_settings_store_none_is_refused(self):
        client = await _client(None)

        res = await client.post("/api/settings", json={"provider": "none", "model": ""})
        await client.close()

        assert res.status == 409


class TestEveryKeyReported:
    async def test_an_empty_home_reports_every_key_missing(self, settings):
        client = await _client(settings, {})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["missing"] == sorted(GRADE_D_KEYS)
        assert data["values"] == dict.fromkeys(GRADE_D_KEYS)
        assert data["writable"] is True

    async def test_a_home_without_the_vote_order_judge_reports_only_it_missing(self, settings):
        values = {k: v for k, v in TEST_SETTINGS.items() if k != "digest.preference_source"}
        client = await _client(settings, values)

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["missing"] == ["digest.preference_source"]
        assert data["values"]["digest.preference_source"] is None

    async def test_the_keys_an_empty_field_answers_are_named(self, settings):
        client = await _client(settings, {})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert {"digest.style_prompt", "notify.email_to", "notify.email_from"} <= set(
            data["sent_as_shown"]
        )
        assert {"general.timezone", "digest.max_articles_per_digest"}.isdisjoint(
            data["sent_as_shown"]
        )

    async def test_every_missing_select_with_a_starting_value_is_sent_as_shown(self, settings):
        # The page's save sends the keys named here while the home lacks them, so a
        # missing select that shows its starting value, summarize_follow and
        # rank_by_preference among them, is stored by a save with no edit. This is the
        # layer that decides which keys are offered; scripts/settings_probe.py drives
        # settings.js to check the page sends them.
        client = await _client(settings, {})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert {
            "digest.summarize_follow",
            "digest.rank_by_preference",
            "digest.preference_source",
            "digest.type_scale",
        } <= set(data["sent_as_shown"])
        # No starting value, or optional: the page shows "Not set" and a save leaves it out.
        assert {
            "digest.output_language",
            "general.timezone",
            "llm_provider.reasoning_effort",
        }.isdisjoint(data["sent_as_shown"])
        assert set(data["sent_as_shown"]) <= set(data["missing"])
        assert set(data["starting"]) >= {
            key
            for key in data["sent_as_shown"]
            if data["fields"][key].get("select") and key in STARTING_VALUES
        }

    async def test_a_stored_select_is_still_listed_but_not_missing(self, settings):
        values = {k: v for k, v in TEST_SETTINGS.items() if k != "digest.summarize_follow"}
        client = await _client(settings, values)

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["missing"] == ["digest.summarize_follow"]
        assert "digest.rank_by_preference" in data["sent_as_shown"]
        assert "digest.rank_by_preference" not in data["missing"]

    async def test_an_empty_home_is_offered_every_starting_value(self, settings):
        client = await _client(settings, {})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["starting"] == STARTING_VALUES

    async def test_a_stored_key_is_offered_no_starting_value(self, settings):
        """The wizard pre-fills only what it offers, so it cannot write over a stored value."""
        stored = {"digest.max_articles_per_digest": 12, "vote_similarity.provider": "gemini"}
        client = await _client(settings, stored)

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["starting"] == {
            key: value for key, value in STARTING_VALUES.items() if key not in stored
        }

    async def test_a_complete_home_is_offered_none(self, settings):
        client = await _client(settings, dict(TEST_SETTINGS))

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["starting"] == {}

    async def test_embedding_readiness_follows_the_environment(self, settings, monkeypatch):
        monkeypatch.setenv("CLOUDFLARE_EMBEDDING_API_TOKEN", "t")
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        client = await _client(settings, {})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        by_name = {p["name"]: p for p in data["embedding_providers"]}
        assert set(by_name) == {"workers_ai", "gemini"}
        assert by_name["workers_ai"]["configured"] is True
        assert by_name["workers_ai"]["default_model"] == "@cf/baai/bge-m3"
        assert by_name["workers_ai"]["env_var"] == "CLOUDFLARE_EMBEDDING_API_TOKEN"
        assert by_name["gemini"]["configured"] is False
        assert by_name["gemini"]["env_var"] == "GEMINI_API_KEY"

    @pytest.mark.parametrize(
        ("env", "ready"),
        [
            ({"CLOUDFLARE_ACCOUNT_ID": "a", "CLOUDFLARE_AI_TOKEN": "t"}, True),
            ({"CLOUDFLARE_ACCOUNT_ID": "a", "CLOUDFLARE_EMBEDDING_API_TOKEN": "t"}, True),
            ({"CLOUDFLARE_AI_TOKEN": "t"}, False),
            ({"CLOUDFLARE_ACCOUNT_ID": "a"}, False),
        ],
        ids=["ai-token", "embedding-token", "no-account", "no-token"],
    )
    async def test_clef_readiness_follows_what_a_run_would_bind(
        self, settings, monkeypatch, env, ready
    ):
        """The page disables Clef as the vote-order judge where build_ask_clef binds nothing."""
        for name in (
            "CLOUDFLARE_ACCOUNT_ID",
            "CLOUDFLARE_AI_TOKEN",
            "CLOUDFLARE_EMBEDDING_API_TOKEN",
        ):
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        client = await _client(settings, {})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["clef_ready"] is ready

    async def test_the_output_languages_are_offered(self, settings):
        client = await _client(settings, {})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        # Each tag with its name, in languages.json's own order.
        assert data["languages"] == [
            {"tag": tag, "name": name} for tag, name in _language_names().items()
        ]
        assert {"zh-Hant", "en"} <= {language["tag"] for language in data["languages"]}


class TestScheduleApi:
    async def test_the_current_schedule_is_reported(self, settings):
        client = await _client(settings, {"general.digest_schedule": ["08:00", "20:00"]})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["values"]["general.digest_schedule"] == ["08:00", "20:00"]

    async def test_two_whole_hours_are_stored_earliest_first(self, settings):
        client = await _client(settings)

        res = await client.post("/api/settings/schedule", json={"times": ["21:00", "07:00"]})
        body = await res.json()
        await client.close()

        assert res.status == 200
        assert body["times"] == ["07:00", "21:00"]
        assert settings.stored == {"general.digest_schedule": ["07:00", "21:00"]}

    async def test_a_half_hour_is_refused_rather_than_rounded(self, settings):
        """The cron tick is hourly. Accepting 08:30 would fire at 08:00 and the
        reader would never learn why."""
        client = await _client(settings)

        res = await client.post("/api/settings/schedule", json={"times": ["08:30", "20:00"]})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert "whole hour" in body["error"]
        assert settings.stored == {}

    async def test_one_time_is_refused(self, settings):
        client = await _client(settings)

        res = await client.post("/api/settings/schedule", json={"times": ["08:00"]})
        await client.close()

        assert res.status == 400
        assert settings.stored == {}


class TestIntakeCap:
    """`max_articles_per_digest` is grade D: a setting with a writer, not a constant."""

    async def test_the_page_reports_the_cap_a_run_would_use(self, settings):
        client = await _client(settings, {"digest.max_articles_per_digest": 3})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["values"]["digest.max_articles_per_digest"] == 3

    async def test_a_cap_of_zero_is_refused(self, settings):
        """A run that may read no article is no setting, so zero is refused."""
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"digest.max_articles_per_digest": 0}}
        )
        await client.close()

        assert res.status == 400
        assert settings.stored == {}

    async def test_the_old_digest_route_is_gone(self, settings):
        client = await _client(settings)

        res = await client.post("/api/settings/digest", json={"max_articles_per_digest": 8})
        await client.close()

        assert res.status == 404
        assert settings.calls == []

    async def test_the_key_is_writable_and_reaches_the_config(self):
        """Storing a key the loader does not read would silently change nothing."""
        from cyris.adapters.store.settings import WRITABLE_KEYS
        from cyris.config import RawConfig, resolve_config

        assert "digest.max_articles_per_digest" in WRITABLE_KEYS

        raw = RawConfig(toml={}, sources={}, config_file_found=False)
        cfg = resolve_config(
            raw, d1_settings={**TEST_SETTINGS, "digest.max_articles_per_digest": 9}
        )

        assert cfg.app.digest.max_articles_per_digest == 9


class TestPlainValues:
    async def test_several_plain_keys_are_stored_in_one_write(self, settings):
        client = await _client(settings, {})

        res = await client.post(
            "/api/settings/values",
            json={
                "values": {"general.timezone": "Europe/Berlin", "digest.max_articles_per_digest": 3}
            },
        )
        body = await res.json()
        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert res.status == 200
        assert body == {
            "ok": True,
            "values": {"general.timezone": "Europe/Berlin", "digest.max_articles_per_digest": 3},
            "note": "Effective next run.",
            "ui_lang": "en",
        }
        assert settings.calls == [
            {"general.timezone": "Europe/Berlin", "digest.max_articles_per_digest": 3}
        ]
        assert data["values"]["general.timezone"] == "Europe/Berlin"
        assert data["values"]["digest.max_articles_per_digest"] == 3
        assert {"general.timezone", "digest.max_articles_per_digest"}.isdisjoint(data["missing"])

    async def test_a_reasoning_effort_is_stored(self, settings):
        key = "llm_provider.reasoning_effort"
        client = await _client(settings)

        res = await client.post("/api/settings/values", json={"values": {key: "high"}})
        body = await res.json()
        await client.close()

        assert res.status == 200
        assert body == {
            "ok": True,
            "values": {key: "high"},
            "note": "Effective next run.",
            "ui_lang": "en",
        }
        assert settings.calls == [{key: "high"}]
        assert settings.stored[key] == "high"

    async def test_a_reasoning_effort_outside_the_four_is_refused(self, settings):
        key = "llm_provider.reasoning_effort"
        client = await _client(settings)

        res = await client.post("/api/settings/values", json={"values": {key: "xhigh"}})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["field"] == key
        assert body["error"].startswith("Reasoning effort: ")
        assert settings.calls == []

    async def test_one_invalid_value_stores_nothing(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values",
            json={"values": {"digest.max_articles_per_digest": 3, "routing.score_threshold": 150}},
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "Top story score: Input should be less than or equal to 100"
        assert body["field"] == "routing.score_threshold"
        assert settings.calls == []

    async def test_a_key_with_its_own_form_is_refused(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"llm_provider.model": "x"}}
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "Model is saved from its own form"
        assert body["field"] == "llm_provider.model"
        assert settings.calls == []

    async def test_the_vote_order_switch_is_stored_as_a_boolean(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"digest.rank_by_preference": True}}
        )
        body = await res.json()
        await client.close()

        assert res.status == 200
        assert body["values"] == {"digest.rank_by_preference": True}
        assert settings.calls == [{"digest.rank_by_preference": True}]

    async def test_the_vote_order_judge_is_stored(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"digest.preference_source": "clef"}}
        )
        body = await res.json()
        await client.close()

        assert res.status == 200
        assert body["values"] == {"digest.preference_source": "clef"}
        assert settings.calls == [{"digest.preference_source": "clef"}]

    async def test_an_unknown_vote_order_judge_is_refused(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"digest.preference_source": "embedding"}}
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "Order judged by: Input should be 'cosine' or 'clef'"
        assert body["field"] == "digest.preference_source"
        assert settings.calls == []

    async def test_the_summarize_follow_switch_is_stored_as_a_boolean(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"digest.summarize_follow": True}}
        )
        body = await res.json()
        await client.close()

        assert res.status == 200
        assert body["values"] == {"digest.summarize_follow": True}
        assert settings.calls == [{"digest.summarize_follow": True}]

    async def test_the_type_size_as_a_string_is_refused(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"digest.type_scale": "1.125"}}
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "Type size: Input should be 0.875, 1 or 1.125"
        assert body["field"] == "digest.type_scale"
        assert settings.calls == []

    async def test_a_theme_is_stored_and_reaches_the_pages_at_once(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"interface.theme": "light-2"}}
        )
        body = await res.json()
        await client.close()

        assert res.status == 200
        assert body["values"] == {"interface.theme": "light-2"}
        assert body["note"] == "Pages show it within a minute."
        assert settings.calls == [{"interface.theme": "light-2"}]

    @pytest.mark.parametrize("theme", ["blue", 5, ""])
    async def test_a_theme_no_palette_has_is_refused(self, settings, theme):
        client = await _client(settings)

        res = await client.post("/api/settings/values", json={"values": {"interface.theme": theme}})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["field"] == "interface.theme"
        assert settings.calls == []

    @pytest.mark.parametrize(
        ("values", "note"),
        [
            ({"digest.type_scale": 1.125}, "Pages show it within a minute."),
            ({"digest.max_articles_per_digest": 3}, "Effective next run."),
            (
                {"digest.type_scale": 1, "digest.max_articles_per_digest": 3},
                "Type size: pages show it within a minute. The rest: effective next run.",
            ),
        ],
        ids=["live", "next-run", "both"],
    )
    async def test_the_note_says_when_the_saved_keys_apply(self, settings, values, note):
        client = await _client(settings)

        res = await client.post("/api/settings/values", json={"values": values})
        body = await res.json()
        await client.close()

        assert res.status == 200
        assert body["note"] == note
        assert settings.calls == [values]

    async def test_the_webhook_is_not_a_plain_value(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"notify.discord_webhook_url": ""}}
        )
        await client.close()

        assert res.status == 400
        assert settings.calls == []

    @pytest.mark.parametrize("body", [{"values": {}}, {"values": []}, {}], ids=str)
    async def test_nothing_to_store_is_refused(self, settings, body):
        client = await _client(settings)

        res = await client.post("/api/settings/values", json=body)
        await client.close()

        assert res.status == 400
        assert settings.calls == []

    async def test_invalid_json_is_refused(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", data="not-json", headers={"Content-Type": "text/plain"}
        )
        await client.close()

        assert res.status == 400

    async def test_without_a_settings_store_the_page_refuses_to_save(self):
        client = await _client(None)

        res = await client.post(
            "/api/settings/values", json={"values": {"digest.max_articles_per_digest": 3}}
        )
        await client.close()

        assert res.status == 409

    async def test_a_store_failure_is_returned_as_500_and_not_ok(self):
        class Boom:
            def set(self, values):
                raise RuntimeError("D1 down")

        res = await ask(
            TriageServer(settings=Boom())._app,
            "POST",
            "/api/settings/values",
            json={"values": {"digest.max_articles_per_digest": 3}},
        )

        assert res.status == 500
        # The page reads a write's answer by its `ok`.
        assert res.json()["ok"] is False
        assert "D1 down" in res.json()["error"]


class TestVoteSimilarity:
    ON = {"enabled": True, "provider": "workers_ai", "model": "", "max_seeds": 200}

    @pytest.fixture
    def probe(self, monkeypatch):
        """Answers the embedder probe with `probe.result`, recording each call."""
        from cyris.diagnostics.doctor import Check

        calls: list[tuple] = []

        async def fake(provider, model):
            calls.append((provider, model))
            return fake.result

        fake.result = Check("embedding probe", "ok", "workers_ai · @cf/baai/bge-m3 answered")
        fake.calls = calls
        monkeypatch.setattr("cyris.entrypoints.triage_server.probe_embedder", fake)
        return fake

    async def test_turning_it_on_stores_all_four_after_the_probe(self, settings, probe):
        client = await _client(settings, {})

        res = await client.post("/api/settings/vote-similarity", json=self.ON)
        body = await res.json()
        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert res.status == 200
        assert settings.calls == [
            {
                "vote_similarity.enabled": True,
                "vote_similarity.provider": "workers_ai",
                "vote_similarity.model": "",
                "vote_similarity.max_seeds": 200,
            }
        ]
        assert body["detail"] == "workers_ai · @cf/baai/bge-m3 answered"
        assert body["note"] == "Saved. The next digest run picks this up."
        assert probe.calls == [("workers_ai", "")]
        assert data["values"]["vote_similarity.max_seeds"] == 200

    async def test_an_embedder_that_refuses_is_never_turned_on(self, settings, probe):
        from cyris.diagnostics.doctor import Check

        probe.result = Check("embedding probe", "fail", "@cf/x refused: 404 no such model")
        client = await _client(settings)

        res = await client.post("/api/settings/vote-similarity", json=self.ON)
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "@cf/x refused: 404 no such model"
        assert settings.calls == []

    async def test_off_is_stored_without_a_probe(self, settings, probe):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/vote-similarity",
            json={"enabled": False, "provider": "gemini", "model": "typo-model", "max_seeds": 50},
        )
        body = await res.json()
        await client.close()

        assert res.status == 200
        assert probe.calls == []
        assert body["detail"] == (
            "Not checked: vote similarity is off. Turning it on checks the embedder first."
        )
        assert settings.stored["vote_similarity.model"] == "typo-model"

    async def test_an_unknown_embedding_provider_is_refused_before_the_probe(self, settings, probe):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/vote-similarity", json={**self.ON, "provider": "openai"}
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "Embedding provider: Input should be 'workers_ai' or 'gemini'"
        assert body["field"] == "vote_similarity.provider"
        assert probe.calls == []
        assert settings.calls == []

    async def test_every_field_is_required(self, settings, probe):
        client = await _client(settings)

        body = {k: v for k, v in self.ON.items() if k != "max_seeds"}
        res = await client.post("/api/settings/vote-similarity", json=body)
        answer = await res.json()
        await client.close()

        assert res.status == 400
        assert answer["error"] == "Votes compared is required"
        assert answer["field"] == "vote_similarity.max_seeds"
        assert settings.calls == []

    async def test_without_a_settings_store_the_page_refuses_to_save(self, probe):
        client = await _client(None)

        res = await client.post("/api/settings/vote-similarity", json=self.ON)
        await client.close()

        assert res.status == 409

    async def test_a_refusal_never_carries_the_key(self, settings, monkeypatch):
        """The real probe, against a provider that echoes the key in its refusal."""
        import httpx

        import cyris.bootstrap  # noqa: F401 - its SDK imports must precede the patch

        monkeypatch.setenv("GEMINI_API_KEY", "sentinel-key-123")
        real = httpx.AsyncClient
        sent: list[httpx.Request] = []

        def refuse(request):
            sent.append(request)
            return httpx.Response(
                400, json={"error": {"message": "API key sentinel-key-123 not valid"}}
            )

        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(refuse)}),
        )
        client = await _client(settings)

        res = await client.post(
            "/api/settings/vote-similarity",
            json={"enabled": True, "provider": "gemini", "model": "", "max_seeds": 50},
        )
        text = await res.text()
        await client.close()

        assert res.status == 400
        assert len(sent) == 1
        assert "sentinel-key-123" not in text
        assert settings.calls == []


class TestNotifySettingsForm:
    async def test_the_page_has_a_notify_form_and_webhook_field(self):
        client = await _client()
        body = await (await client.get("/settings")).text()
        await client.close()

        assert 'id="notify-form"' in body
        assert 'id="discord-webhook"' in body

    async def test_the_hint_names_no_env_fallback_and_says_turn_off_clears_it(self):
        from cyris.entrypoints.triage_server import render_settings_page

        page = render_settings_page()

        assert "CYRIS_DISCORD_WEBHOOK_URL" not in page
        assert "Turn off clears it: runs then finish without a message." in page
        assert 'id="notify-off"' in page

    async def test_the_form_posts_to_the_notify_route(self):
        client = await _client()
        body = await (await client.get("/settings")).text()
        await client.close()

        assert "/api/settings/notify" in body

    async def test_the_form_has_its_own_result_div(self):
        client = await _client()
        body = await (await client.get("/settings")).text()
        await client.close()

        assert "notify-result" in body


def _leaked(text: str, literals: list[str]) -> list[str]:
    return [literal for literal in literals if literal in text]


class TestSettingsPageCarriesNoCredential:
    SECRETS = ["abcTOKEN", "cyris-probe-sentinel-key"]

    def test_a_leaked_literal_is_named(self):
        page = '<input value="https://discord.com/api/webhooks/123/abcTOKEN">'
        assert _leaked(page, ["abcTOKEN"]) == ["abcTOKEN"]

    @pytest.mark.parametrize("path", ["/settings", "/static/settings.js"])
    async def test_the_served_page_holds_no_key_and_no_webhook_token(
        self, settings, monkeypatch, path
    ):
        monkeypatch.setenv("GEMINI_API_KEY", "cyris-probe-sentinel-key")
        client = await _client(
            settings,
            {
                "llm_provider.provider": "gemini",
                "notify.discord_webhook_url": "https://discord.com/api/webhooks/123/abcTOKEN",
            },
        )

        response = await client.get(path)
        body = await response.text()
        await client.close()

        assert response.status == 200
        assert _leaked(body, self.SECRETS) == []


class TestNotifyWebhookMaskedInSettingsPayload:
    async def test_the_current_webhook_is_returned_with_its_token_replaced(self, settings):
        client = await _client(
            settings,
            {"notify.discord_webhook_url": "https://discord.com/api/webhooks/123/abcTOKEN"},
        )

        res = await client.get("/api/settings")
        text = await res.text()
        await client.close()

        import json

        body = json.loads(text)
        assert body["values"]["notify.discord_webhook_url"] == (
            "https://discord.com/api/webhooks/123/••••"
        )
        assert "abcTOKEN" not in text

    async def test_an_empty_webhook_is_reported_as_off_not_missing(self, settings):
        client = await _client(settings, {"notify.discord_webhook_url": ""})

        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["values"]["notify.discord_webhook_url"] == ""
        assert "notify.discord_webhook_url" not in data["missing"]


class TestNotifyWebhookWrite:
    async def test_a_live_webhook_is_stored_and_returned_masked(self, settings, monkeypatch):
        async def ok(url, transport=None):
            from cyris.diagnostics.doctor import Check

            return Check("discord probe", "ok", "Discord knows it as test")

        monkeypatch.setattr("cyris.entrypoints.triage_server.probe_discord", ok)
        client = await _client(settings)

        res = await client.post(
            "/api/settings/notify",
            json={"discord_webhook_url": "https://discord.com/api/webhooks/1/tok"},
        )
        body = await res.json()
        await client.close()

        assert res.status == 200 and body["ok"] is True
        assert body["discord_webhook_url"] == "https://discord.com/api/webhooks/1/••••"
        # The probe's own sentence rides back: it names the webhook Discord
        # answered for, which is the only confirmation that the URL reached the
        # channel the reader meant.
        assert body["detail"] == "Discord knows it as test"
        assert settings.stored == {
            "notify.discord_webhook_url": "https://discord.com/api/webhooks/1/tok"
        }

    async def test_a_webhook_discord_refuses_is_never_stored(self, settings, monkeypatch):
        async def nope(url, transport=None):
            from cyris.diagnostics.doctor import Check

            return Check("discord probe", "fail", "404 Unknown Webhook")

        monkeypatch.setattr("cyris.entrypoints.triage_server.probe_discord", nope)
        client = await _client(settings)

        res = await client.post(
            "/api/settings/notify",
            json={"discord_webhook_url": "https://discord.com/api/webhooks/1/tok"},
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "404 Unknown Webhook"
        assert settings.stored == {}

    async def test_whitespace_alone_is_refused_without_asking_discord(self, settings, monkeypatch):
        called = []

        async def probe(url, transport=None):
            called.append(url)
            from cyris.diagnostics.doctor import Check

            return Check("discord probe", "ok", "should not run")

        monkeypatch.setattr("cyris.entrypoints.triage_server.probe_discord", probe)
        client = await _client(settings)

        res = await client.post("/api/settings/notify", json={"discord_webhook_url": "   "})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == (
            "Paste a Discord webhook URL, or press Turn off to stop notifications."
        )
        assert "CYRIS_DISCORD_WEBHOOK_URL" not in await res.text()
        assert settings.stored == {}
        assert called == []

    async def test_turning_off_stores_empty_without_asking_discord(self, settings, monkeypatch):
        async def probe(url, transport=None):
            raise AssertionError("turning notifications off must not call Discord")

        monkeypatch.setattr("cyris.entrypoints.triage_server.probe_discord", probe)
        client = await _client(
            settings, {"notify.discord_webhook_url": "https://discord.com/api/webhooks/1/tok"}
        )

        res = await client.post("/api/settings/notify", json={"off": True})
        body = await res.json()
        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert res.status == 200
        assert body == {
            "ok": True,
            "discord_webhook_url": "",
            "note": "Turned off.",
        }
        assert settings.calls == [{"notify.discord_webhook_url": ""}]
        assert data["values"]["notify.discord_webhook_url"] == ""

    async def test_without_a_settings_store_the_page_refuses_to_save(self):
        client = await _client(None)

        res = await client.post(
            "/api/settings/notify",
            json={"discord_webhook_url": "https://discord.com/api/webhooks/1/tok"},
        )
        body = await res.json()
        await client.close()

        assert res.status == 409
        assert body["error"] == "this deployment has no settings store to write"

    async def test_a_body_that_is_not_json_is_refused(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/notify", data="not-json", headers={"Content-Type": "text/plain"}
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "invalid JSON"

    async def test_a_store_failure_is_returned_as_500(self, monkeypatch):
        class Boom:
            def set(self, values):
                raise RuntimeError("d1 down")

        async def ok(url, transport=None):
            from cyris.diagnostics.doctor import Check

            return Check("discord probe", "ok", "Discord knows it as test")

        monkeypatch.setattr("cyris.entrypoints.triage_server.probe_discord", ok)
        client = await _client(Boom())

        res = await client.post(
            "/api/settings/notify",
            json={"discord_webhook_url": "https://discord.com/api/webhooks/1/tok"},
        )
        body = await res.json()
        await client.close()

        assert res.status == 500
        assert "d1 down" in body["error"]

    async def test_a_successful_save_is_what_the_next_get_reports(self, settings, monkeypatch):
        async def ok(url, transport=None):
            from cyris.diagnostics.doctor import Check

            return Check("discord probe", "ok", "Discord knows it as test")

        monkeypatch.setattr("cyris.entrypoints.triage_server.probe_discord", ok)
        client = await _client(settings)

        await client.post(
            "/api/settings/notify",
            json={"discord_webhook_url": "https://discord.com/api/webhooks/1/tok"},
        )
        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert data["values"]["notify.discord_webhook_url"] == (
            "https://discord.com/api/webhooks/1/••••"
        )


class TestLlmDiagnostics:
    """Asking the Container's own egress whether a provider answers, without saving.

    The Worker has its own probe, but the Container leaves from a different place,
    and that is where providers refused by location.
    """

    @pytest.fixture(autouse=True)
    def egress(self, monkeypatch):
        async def fake_egress():
            return {"colo": "SEA", "loc": "US"}

        monkeypatch.setattr("cyris.diagnostics.doctor.probe_egress", fake_egress)

    async def test_a_provider_that_answers_reports_ok_with_the_egress(self, settings, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "o")

        async def ok(self, *a, **kw):
            from cyris.service_layer.ports import LLMResponse

            return LLMResponse(text="pong", input_tokens=1, output_tokens=1)

        monkeypatch.setattr("cyris.adapters.openai_client.OpenAIClient.complete", ok)
        client = await _client(settings)

        res = await client.post(
            "/api/diagnostics/llm", json={"provider": "openai", "model": "gpt-5-mini"}
        )
        body = await res.json()
        await client.close()

        assert res.status == 200
        assert body["ok"] is True
        assert body["provider"] == "openai"
        assert body["egress"] == {"colo": "SEA", "loc": "US"}
        assert settings.stored == {}

    async def test_a_refusal_carries_the_provider_words_and_the_egress(self, settings, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "g")

        async def refused(*a, **kw):
            raise RuntimeError("User location is not supported for the API use")

        monkeypatch.setattr("cyris.adapters.gemini_client.GeminiClient.complete", refused)
        client = await _client(settings)

        res = await client.post(
            "/api/diagnostics/llm", json={"provider": "gemini", "model": "gemini-3.7-flash"}
        )
        body = await res.json()
        await client.close()

        assert res.status == 502
        assert body["ok"] is False
        assert "User location is not supported" in body["detail"]
        assert body["egress"] == {"colo": "SEA", "loc": "US"}
        assert settings.stored == {}

    async def test_it_works_without_a_settings_store(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "g")

        async def ok(self, *a, **kw):
            from cyris.service_layer.ports import LLMResponse

            return LLMResponse(text="pong", input_tokens=1, output_tokens=1)

        monkeypatch.setattr("cyris.adapters.gemini_client.GeminiClient.complete", ok)
        client = await _client(None)

        res = await client.post("/api/diagnostics/llm", json={"provider": "gemini"})
        await client.close()

        assert res.status == 200

    async def test_an_unknown_provider_is_rejected_before_any_call(self, settings):
        client = await _client(settings)

        res = await client.post("/api/diagnostics/llm", json={"provider": "mistral"})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert "mistral" in body["error"]


SETTINGS_ROUTES = [
    "/api/settings",
    "/api/settings/schedule",
    "/api/settings/values",
    "/api/settings/vote-similarity",
    "/api/settings/notify",
]


class TestEverySettingsWriteGuardsAlike:
    @pytest.mark.parametrize("route", SETTINGS_ROUTES)
    async def test_without_a_store_every_route_refuses(self, route):
        client = await _client(None)

        res = await client.post(route, json={})
        body = await res.json()
        await client.close()

        assert (res.status, body["error"]) == (
            409,
            "this deployment has no settings store to write",
        )

    @pytest.mark.parametrize("route", SETTINGS_ROUTES)
    async def test_a_body_that_is_not_an_object_is_refused(self, settings, route):
        client = await _client(settings)

        res = await client.post(route, json=["not", "an", "object"])
        body = await res.json()
        await client.close()

        assert (res.status, body["error"]) == (400, "invalid JSON")
        assert settings.calls == []


EMAIL_SEND = "https://api.cloudflare.com/client/v4/accounts/acct-1/email/sending/send"


@pytest.fixture
def cloudflare_env(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-1")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")


class TestEmailSettingsWrite:
    async def test_the_page_has_both_address_fields_in_the_notify_form(self):
        from cyris.entrypoints.triage_server import render_settings_page

        page = render_settings_page()
        start = page.index('id="notify-form"')
        form = page[start : page.index("</form>", start)]

        assert 'id="email-to"' in form
        assert 'id="email-from"' in form

    @respx.mock
    async def test_a_pair_the_test_message_reaches_is_stored(self, settings, cloudflare_env):
        route = respx.post(EMAIL_SEND).mock(
            return_value=httpx.Response(
                200,
                json={"success": True, "result": {"delivered": ["me@example.org"]}},
            )
        )
        client = await _client(settings)

        res = await client.post(
            "/api/settings/email",
            json={"email_to": " me@example.org ", "email_from": "digest@example.org"},
        )
        body = await res.json()
        await client.close()

        assert res.status == 200 and body["ok"] is True
        assert "me@example.org" in body["detail"]
        assert settings.calls == [
            {"notify.email_to": "me@example.org", "notify.email_from": "digest@example.org"}
        ]
        assert route.call_count == 1
        assert route.calls.last.request.headers["Authorization"] == "Bearer tok"
        sent = json.loads(route.calls.last.request.content)
        assert (sent["to"], sent["from"]) == ("me@example.org", "digest@example.org")

    @respx.mock
    async def test_a_pair_cloudflare_refuses_is_never_stored(self, settings, cloudflare_env):
        route = respx.post(EMAIL_SEND).mock(
            return_value=httpx.Response(
                403,
                json={"success": False, "errors": [{"code": 10102, "message": "forbidden"}]},
            )
        )

        res = await ask(
            TriageServer(settings=settings)._app,
            "POST",
            "/api/settings/email",
            json={"email_to": "me@example.org", "email_from": "digest@example.org"},
        )

        assert res.status == 400
        assert route.call_count == 1
        assert res.json()["ok"] is False
        assert "forbidden" in res.json()["error"]
        assert settings.calls == []

    @respx.mock
    async def test_an_empty_recipient_turns_mail_off_without_sending(
        self, settings, cloudflare_env
    ):
        client = await _client(settings)

        res = await client.post("/api/settings/email", json={"email_to": "", "email_from": ""})
        body = await res.json()
        await client.close()

        assert res.status == 200 and body["ok"] is True
        assert settings.calls == [{"notify.email_to": "", "notify.email_from": ""}]
        assert respx.calls.call_count == 0

    @respx.mock
    async def test_a_recipient_without_a_sender_is_refused(self, settings, cloudflare_env):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/email", json={"email_to": "me@example.org", "email_from": ""}
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert "sent from" in body["error"]
        assert settings.calls == []
        assert respx.calls.call_count == 0

    @pytest.mark.parametrize(
        "env",
        [{}, {"CLOUDFLARE_ACCOUNT_ID": "acct-1"}, {"CLOUDFLARE_API_TOKEN": "tok"}],
        ids=["neither", "account-only", "token-only"],
    )
    @respx.mock
    async def test_without_both_cloudflare_credentials_the_pair_is_refused(
        self, settings, monkeypatch, env
    ):
        monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
        monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        route = respx.post(EMAIL_SEND).mock(return_value=httpx.Response(200, json={}))

        res = await ask(
            TriageServer(settings=settings)._app,
            "POST",
            "/api/settings/email",
            json={"email_to": "me@example.org", "email_from": "digest@example.org"},
        )

        assert res.status == 400
        assert res.json()["ok"] is False
        assert "CLOUDFLARE_ACCOUNT_ID" in res.json()["error"]
        assert settings.calls == []
        assert route.call_count == 0

    async def test_the_addresses_are_not_plain_values(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/values", json={"values": {"notify.email_to": "me@example.org"}}
        )
        await client.close()

        assert res.status == 400
        assert settings.calls == []


class TestRefusalsNameTheField:
    """A refusal names the setting by its label and tells the page which field to mark."""

    @pytest.mark.parametrize("key", PLAIN_KEYS)
    async def test_a_plain_value_refused_is_named_by_its_label(self, settings, key):
        client = await _client(settings)

        res = await client.post("/api/settings/values", json={"values": {key: None}})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body == {
            "ok": False,
            "error": f"{translator('en')(f'settings_field.{key}')}: a value is required",
            "field": key,
        }
        assert settings.calls == []

    async def test_a_refused_model_marks_the_model_and_says_what_to_do(self, settings, monkeypatch):
        from cyris.diagnostics.doctor import Check

        async def refuse(candidate):
            return Check("llm probe", "fail", "typo refused: 404", "Check the model name.")

        monkeypatch.setattr("cyris.diagnostics.doctor.probe_llm", refuse)
        client = await _client(settings)

        res = await client.post("/api/settings", json={"provider": "gemini", "model": "typo"})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "typo refused: 404\nCheck the model name."
        assert body["field"] == "llm_provider.model"
        assert settings.calls == []

    @pytest.mark.parametrize(
        ("keyed", "field"),
        [(True, "vote_similarity.model"), (False, "vote_similarity.provider")],
    )
    async def test_a_refused_embedder_marks_what_would_fix_it(
        self, settings, monkeypatch, keyed, field
    ):
        from cyris.diagnostics.doctor import Check

        async def refuse(provider, model):
            return Check("embedding probe", "fail", "refused", "Do this next.")

        monkeypatch.setattr("cyris.entrypoints.triage_server.probe_embedder", refuse)
        monkeypatch.setenv("GEMINI_API_KEY", "g")
        if not keyed:
            monkeypatch.delenv("GEMINI_API_KEY")
        client = await _client(settings)

        res = await client.post(
            "/api/settings/vote-similarity",
            json={"enabled": True, "provider": "gemini", "model": "", "max_seeds": 200},
        )
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert (body["error"], body["field"]) == ("refused\nDo this next.", field)
        assert settings.calls == []

    async def test_a_refused_webhook_carries_the_probes_next_step(self, settings, monkeypatch):
        from cyris.diagnostics.doctor import Check

        async def refuse(url, transport=None):
            return Check("discord probe", "fail", "not a Discord webhook URL", "Copy it again.")

        monkeypatch.setattr("cyris.entrypoints.triage_server.probe_discord", refuse)
        client = await _client(settings)

        res = await client.post("/api/settings/notify", json={"discord_webhook_url": "x"})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body["error"] == "not a Discord webhook URL\nCopy it again."
        assert body["field"] == "notify.discord_webhook_url"

    async def test_a_refused_schedule_marks_the_hours(self, settings):
        client = await _client(settings)

        res = await client.post("/api/settings/schedule", json={"times": ["08:30", "20:00"]})
        body = await res.json()
        await client.close()

        assert (res.status, body["field"]) == (400, "general.digest_schedule")

    async def test_a_recipient_without_a_sender_marks_the_sender(self, settings):
        client = await _client(settings)

        res = await client.post(
            "/api/settings/email", json={"email_to": "me@example.org", "email_from": ""}
        )
        body = await res.json()
        await client.close()

        assert (res.status, body["field"]) == (400, "notify.email_from")

    async def test_an_unknown_key_is_refused_without_a_field(self, settings):
        client = await _client(settings)

        res = await client.post("/api/settings/values", json={"values": {"nope.x": 1}})
        body = await res.json()
        await client.close()

        assert res.status == 400
        assert body == {"ok": False, "error": "'nope.x' is not a setting"}


class TestReasoningEffortIsProbed:
    """A level the model rejects must not reach a run, so Save asks the model first."""

    KEY = "llm_provider.reasoning_effort"
    STORED = {"llm_provider.provider": "anthropic", "llm_provider.model": "claude-haiku-4-5"}

    @pytest.fixture
    def probed(self, monkeypatch):
        """The candidates probe_llm saw; `verdict` holds the Check it answers with."""
        from cyris.diagnostics.doctor import Check

        seen: list = []
        verdict = {"check": Check("llm probe", "ok", "answered")}

        async def probe(candidate):
            seen.append(candidate)
            return verdict["check"]

        monkeypatch.setattr("cyris.diagnostics.doctor.probe_llm", probe)
        return seen, verdict

    async def test_a_level_the_model_rejects_is_refused_and_nothing_is_stored(
        self, settings, probed
    ):
        from cyris.diagnostics.doctor import Check

        seen, verdict = probed
        verdict["check"] = Check(
            "llm probe",
            "fail",
            "claude-haiku-4-5 refused: effort is not supported",
            "Pick another.",
        )
        client = await _client(settings, dict(self.STORED))

        res = await client.post("/api/settings/values", json={"values": {self.KEY: "high"}})
        body = await res.json()
        data = await (await client.get("/api/settings")).json()
        await client.close()

        assert res.status == 400
        assert body["field"] == self.KEY
        assert "effort is not supported" in body["error"]
        assert settings.calls == []
        assert data["values"].get(self.KEY) is None
        assert [c.reasoning_effort for c in seen] == ["high"]

    async def test_a_level_the_model_accepts_is_stored_after_a_probe_at_that_level(
        self, settings, probed
    ):
        seen, _ = probed
        client = await _client(settings, dict(self.STORED))

        res = await client.post("/api/settings/values", json={"values": {self.KEY: "high"}})
        await client.close()

        assert res.status == 200
        assert settings.stored[self.KEY] == "high"
        assert [(c.provider, c.model, c.reasoning_effort) for c in seen] == [
            ("anthropic", "claude-haiku-4-5", "high")
        ]

    async def test_provider_none_stores_the_level_without_a_probe(self, settings, probed):
        seen, _ = probed
        client = await _client(settings, {"llm_provider.provider": "none"})

        res = await client.post("/api/settings/values", json={"values": {self.KEY: "low"}})
        await client.close()

        assert res.status == 200
        assert settings.stored[self.KEY] == "low"
        assert seen == []

    async def test_a_model_switch_is_probed_at_the_stored_level(self, settings, probed):
        seen, _ = probed
        client = await _client(settings, {**self.STORED, self.KEY: "high"})

        res = await client.post(
            "/api/settings", json={"provider": "anthropic", "model": "claude-sonnet-4-6"}
        )
        await client.close()

        assert res.status == 200
        assert [c.reasoning_effort for c in seen] == ["high"]

    async def test_a_diagnosis_is_probed_at_the_stored_level(self, settings, probed, monkeypatch):
        async def egress():
            return {}

        monkeypatch.setattr("cyris.diagnostics.doctor.probe_egress", egress)
        seen, _ = probed
        client = await _client(settings, {**self.STORED, self.KEY: "low"})

        await client.post("/api/diagnostics/llm", json={"provider": "anthropic", "model": "m"})
        await client.close()

        assert [c.reasoning_effort for c in seen] == ["low"]
