"""What a run costs, and what happens when we cannot say.

The defect this pins: `estimated_cost` used to apply Sonnet's $3/$15 to every
model, so a Gemini digest printed roughly four times its real cost with nothing
in the output naming the vendor the rate came from.
"""

from datetime import date

import pytest

from cyris.domain import models
from cyris.domain.models import DigestContent, UsageStats

pytestmark = pytest.mark.unit

BEFORE = date(2026, 12, 31)
AFTER = date(2027, 1, 1)


@pytest.fixture(autouse=True)
def _before_the_gemini_repricing(monkeypatch):
    """The rest of this file asserts today's Gemini rate, so it runs on a day before the change."""
    monkeypatch.setattr(models, "_today_utc", lambda: BEFORE)


def _usage(model: str, input_tokens: int = 1_000_000, output_tokens: int = 1_000_000):
    return UsageStats(
        model=model, input_tokens=input_tokens, output_tokens=output_tokens, api_calls=3
    )


def test_a_priced_model_uses_its_own_rate_card():
    """One million of each token is just the per-MTok pair, added up."""
    assert _usage("gemini-3.6-flash").estimated_cost == 0.75 + 3.75
    assert _usage("gemini-3.8-flash").estimated_cost == 0.75 + 3.75
    assert _usage("gpt-5.6-luna").estimated_cost == 0.20 + 1.20
    assert _usage("gemini-3.5-flash-lite").estimated_cost == 0.30 + 2.50
    assert _usage("gpt-6-luna").estimated_cost == 0.10 + 0.50
    assert _usage("claude-haiku-5-5").estimated_cost == 0.10 + 0.50
    assert _usage("claude-haiku-4-5").estimated_cost == 1.00 + 5.00


def test_a_gateway_model_is_priced_as_the_model_it_names():
    """AI Gateway names a model `author/model`; the rate card is the author's own.

    The ticket recomputed one gateway log by hand at these rates and matched it.
    """
    assert _usage("google/gemini-3.8-flash").estimated_cost == 0.75 + 3.75


def test_providers_are_no_longer_priced_as_sonnet():
    """The regression itself: Gemini billed at Sonnet's rate was ~4x too high."""
    sonnet_rate = (1_000_000 * 3 + 1_000_000 * 15) / 1_000_000
    assert _usage("gemini-3.6-flash").estimated_cost != sonnet_rate


def test_an_unknown_model_has_no_cost_rather_than_someone_elses_price():
    assert _usage("@cf/openai/gpt-oss-120b").estimated_cost is None
    assert _usage("mistral-large-3").estimated_cost is None


def test_no_model_at_all_is_also_unknown():
    """Degraded mode writes "none"; an empty string reaches here from bare UsageStats()."""
    assert _usage("none").estimated_cost is None
    assert _usage("").estimated_cost is None


def test_an_unpriced_run_still_renders_a_digest(tmp_path):
    """The failure that would actually page someone: a format string on None."""
    from cyris.adapters.output.html_digest import HtmlDigestWriter

    content = DigestContent(
        date="2026-08-25",
        period="morning",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=_usage("@cf/openai/gpt-oss-120b"),
    )
    rendered = HtmlDigestWriter(tmp_path).render(content)

    assert "2,000,000 tokens" in rendered  # tokens are still real and still reported


def test_an_unpriced_run_still_builds_a_discord_payload():
    from cyris.adapters.notify import build_discord_embeds

    content = DigestContent(
        date="2026-08-25",
        period="morning",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=_usage("@cf/openai/gpt-oss-120b"),
    )
    embeds = build_discord_embeds(content)

    assert embeds  # the stats embed always goes out
    assert "Cost" not in " ".join(e.get("description", "") for e in embeds)


def test_an_unpriced_run_has_a_null_cost_in_its_record():
    from cyris.adapters.output.usage_log import usage_record

    content = DigestContent(
        date="2026-08-25",
        period="morning",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=_usage("@cf/openai/gpt-oss-120b"),
    )

    assert usage_record(content)["estimated_cost_usd"] is None


async def test_neurons_survive_the_trip_from_a_response_to_the_run_total():
    """`complete_json` is the one place every digest call is accounted for.

    Dropping `neurons` there is invisible: the digest still renders and the token
    counts still add up, and the only symptom is that Workers AI runs report no
    cost at all — the number the provider is chosen on.
    """
    from cyris.domain.models import UsageStats
    from cyris.service_layer.ports import LLMResponse, complete_json

    class NeuronReportingLLM:
        model = "@cf/test"

        async def complete(self, prompt, **kwargs):
            return LLMResponse(text="{}", input_tokens=10, output_tokens=2, neurons=1.25)

    usage = UsageStats(model="@cf/test")
    await complete_json(NeuronReportingLLM(), "prompt", usage=usage)
    await complete_json(NeuronReportingLLM(), "prompt", usage=usage)

    assert usage.neurons == 2.5
    assert usage.api_calls == 2


async def test_neurons_and_calls_survive_every_aggregation_hop():
    """The trip does not end at `complete_json`: a run folds three totals into one.

    Each hop used `add`, which counts one call and takes no accumulated neuron
    figure, so a Workers AI run reported no scoring spend at all and collapsed
    the whole scoring stage into a single `api_calls`. The call count is read off
    the digest footer and the `usage_log` row; the neuron figure reaches neither
    — `llm-compare` is its only reader today, and giving it a persistent home
    needs a column and a §4 row.
    """
    from cyris.domain.models import UsageStats

    stage = UsageStats(
        model="@cf/test", input_tokens=300, output_tokens=60, api_calls=3, neurons=9.0
    )
    run = UsageStats(model="@cf/test")

    run.merge(stage)

    assert (run.api_calls, run.neurons) == (3, 9.0)
    assert (run.input_tokens, run.output_tokens) == (300, 60)


async def test_a_batched_scoring_stage_reports_what_it_spent():
    """`score_in_batches` is the hop that hid it, and the one a digest run reads."""
    import json
    from datetime import UTC, datetime

    from cyris.domain.models import ArticleState, Lane, StoredArticle
    from cyris.service_layer.ports import LLMResponse
    from cyris.service_layer.scoring import score_in_batches

    class NeuronReportingLLM:
        model = "@cf/test"

        async def complete(self, prompt, **kwargs):
            scores = [{"id": str(i), "score": 50} for i in range(20)]
            return LLMResponse(
                text=json.dumps({"scores": scores}), input_tokens=100, output_tokens=20, neurons=4.0
            )

    when = datetime(2026, 9, 1, tzinfo=UTC)
    articles = [
        StoredArticle(
            url=f"https://e.test/{i}",
            original_id=str(i),
            title=f"T{i}",
            content="c" * 50,
            published_at=when,
            first_seen_at=when,
            source_name="S",
            source_lane=Lane.READ,
            state=ArticleState.PENDING,
        )
        for i in range(60)
    ]

    usage = await score_in_batches(articles, NeuronReportingLLM(), snippet_length=1000)

    assert usage.api_calls == 3
    assert usage.neurons == 12.0


def test_cache_tokens_are_billed_at_their_own_multiple_of_the_input_rate():
    """`input_tokens` holds all the input: 600k plain, 300k written to the cache, 100k read."""
    usage = UsageStats(
        model="claude-sonnet-4-6",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_write_tokens=300_000,
        cache_read_tokens=100_000,
    )

    input_cost = 3.00 * (0.6 + 0.3 * 1.25 + 0.1 * 0.1)
    assert usage.estimated_cost == pytest.approx(input_cost + 15.00)


def test_a_run_with_no_cache_tokens_costs_what_it_did_before_the_cache():
    assert _usage("claude-haiku-4-5").estimated_cost == 1.00 + 5.00


def test_add_and_merge_sum_the_cache_tokens():
    one = UsageStats(model="claude-haiku-4-5")
    one.add(1_000, 10, cache_write_tokens=800)
    other = UsageStats(model="claude-haiku-4-5")
    other.add(1_000, 10, cache_read_tokens=800)
    other.add(500, 10)

    one.merge(other)

    assert (one.input_tokens, one.cache_write_tokens, one.cache_read_tokens) == (2_500, 800, 800)
    assert one.api_calls == 3
    assert one.model_dump()["cache_read_tokens"] == 800


async def test_a_responses_cache_tokens_reach_the_run_total_and_its_usage_record():
    """Filter calls go through `complete_json`; the record's tokens stay all the input, its cost
    is the cache's."""
    from cyris.adapters.output.usage_log import usage_record
    from cyris.service_layer.ports import LLMResponse, complete_json

    class CachingLLM:
        model = "claude-haiku-4-5"

        async def complete(self, prompt, **kwargs):
            return LLMResponse(
                text="{}",
                input_tokens=1_000_000,
                output_tokens=0,
                cache_creation_input_tokens=200_000,
                cache_read_input_tokens=500_000,
            )

    usage = UsageStats(model=CachingLLM.model)
    await complete_json(CachingLLM(), "p", usage=usage)
    content = DigestContent(
        date="2026-08-25",
        period="morning",
        sources_processed=1,
        articles_received=1,
        articles_included=1,
        usage=usage,
    )

    record = usage_record(content)
    assert record["input_tokens"] == 1_000_000
    assert record["estimated_cost_usd"] == pytest.approx(1.00 * (0.3 + 0.2 * 1.25 + 0.5 * 0.1))
    assert (usage.cache_write_tokens, usage.cache_read_tokens) == (200_000, 500_000)


@pytest.mark.parametrize("model", ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"])
def test_the_promotional_gemini_rate_ends_on_2027_01_01_utc(model):
    """1.50 in and 7.50 out from the first UTC day of 2027; the day before is 0.75 / 3.75."""
    assert _usage(model).estimated_cost_on(BEFORE) == 0.75 + 3.75
    assert _usage(model).estimated_cost_on(AFTER) == 1.50 + 7.50


def test_the_default_gateway_model_costs_4_5_then_9_0():
    usage = _usage("google/gemini-3.8-flash")
    assert usage.estimated_cost_on(BEFORE) == 4.5
    assert usage.estimated_cost_on(AFTER) == 9.0


def test_the_property_follows_the_replaceable_today(monkeypatch):
    monkeypatch.setattr(models, "_today_utc", lambda: AFTER)
    assert _usage("gemini-3.8-flash").estimated_cost == 9.0


@pytest.mark.parametrize(
    "model", ["gemini-3.5-flash-lite", "gemini-2.5-flash", "claude-haiku-5-5", "gpt-6-luna"]
)
def test_a_model_outside_the_change_table_ignores_the_date(model):
    usage = _usage(model)
    assert usage.estimated_cost_on(BEFORE) == usage.estimated_cost_on(AFTER)


def test_an_unpriced_model_stays_unpriced_after_the_change():
    assert _usage("mistral-large-3").estimated_cost_on(AFTER) is None
