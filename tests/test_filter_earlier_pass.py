"""A filter pass before the run: its verdicts stand, and the run asks only about the rest."""

import json
import re
from datetime import UTC, datetime

import pytest
from fakes import FakeLLM

from cyris.domain.models import Article, Lane, TopicSummary
from cyris.domain.topics import TopicBook
from cyris.service_layer.filtering import FilterVerdict, filter_articles

pytestmark = pytest.mark.integration

STRIKE = "Harbour strike"
SETTINGS = {"filter_snippet_length": 200, "output_language": "en", "style_prompt": ""}


class StoryModel(FakeLLM):
    """Keeps each title it knows the story of, under that story's number once it is offered."""

    def __init__(self, stories: dict[str, str]) -> None:
        super().__init__()
        self.stories = stories

    async def complete(self, prompt, **kwargs):
        offered = {name: int(n) for n, name in re.findall(r"^(\d+): (.*)$", prompt, re.MULTILINE)}
        selected = []
        for i, title in re.findall(r"^\[(\d+)\] \(.*?\) (.*)$", prompt, re.MULTILINE):
            if story := self.stories.get(title):
                entry = {"id": int(i), "title": f"Headline: {title}", "source": "Wire"}
                entry |= {"summary": "S.", "tags": [{"tag": "harbour", "kind": "entity"}]}
                topic = {"topic_id": offered.get(story), "topic_name": story}
                selected.append(entry | topic)
        self._responses = [json.dumps({"selected": selected})]
        return await super().complete(prompt, **kwargs)


def _article(title: str) -> Article:
    return Article(
        id=title,
        title=title,
        url=f"https://example.com/{title.replace(' ', '-')}",
        content="Text.",
        published_at=datetime(2026, 10, 30, tzinfo=UTC),
        source_name="Wire",
        source_lane=Lane.SKIM,
    )


def _book(*recent: str) -> TopicBook:
    seen = datetime(2026, 10, 29, tzinfo=UTC)
    return TopicBook(
        [TopicSummary(id=f"id-{n}", name=n, last_seen=seen) for n in recent],
        date="2026-10-30",
        period="evening",
    )


async def _early_pass(model: FakeLLM, articles: list[Article], book: TopicBook) -> dict:
    verdicts: dict[str, FilterVerdict] = {}
    await filter_articles(articles, model, topics=book, verdicts=verdicts, **SETTINGS)
    return {
        url: FilterVerdict.model_validate_json(verdict.model_dump_json())
        for url, verdict in verdicts.items()
    }


async def test_the_run_sends_only_new_articles_and_offers_the_topics_the_early_pass_opened():
    begins, noise, ends = (_article(t) for t in ("Strike begins", "Noise", "Strike ends"))
    model = StoryModel({"Strike begins": STRIKE, "Strike ends": STRIKE})
    verdicts = await _early_pass(model, [begins, noise], _book())
    book = _book()

    items = await filter_articles(
        [begins, noise, ends], model, topics=book, earlier=verdicts, **SETTINGS
    )

    late_prompt = model.calls[1]["prompt"]
    assert f"0: {STRIKE}" in late_prompt
    assert "Strike ends" in late_prompt
    assert "Strike begins" not in late_prompt
    assert "Noise" not in late_prompt
    assert [i.title for i in items] == ["Headline: Strike begins", "Headline: Strike ends"]
    (topic,) = book.records({begins.url, noise.url, ends.url})
    assert topic.urls == [begins.url, ends.url]
    assert [t.tag for t in topic.tags] == ["harbour"]


async def test_a_topic_joined_by_number_is_found_by_name_when_the_list_has_moved():
    begins = _article("Strike begins")
    model = StoryModel({"Strike begins": STRIKE})
    verdicts = await _early_pass(model, [begins], _book("Lottery", STRIKE))
    book = _book(STRIKE, "Election", "Lottery")

    await filter_articles([begins], model, topics=book, earlier=verdicts, **SETTINGS)

    assert len(model.calls) == 1
    (topic,) = book.records({begins.url})
    assert topic.id == f"id-{STRIKE}"


async def test_an_article_gone_since_the_early_pass_is_not_in_the_issue():
    begins = _article("Strike begins")
    model = StoryModel({"Strike begins": STRIKE})
    verdicts = await _early_pass(model, [begins], _book())

    assert await filter_articles([], model, topics=_book(), earlier=verdicts, **SETTINGS) == []


async def test_a_batch_that_fell_back_leaves_no_verdict_so_the_run_asks_again():
    model = FakeLLM(["not json"] * 3)

    assert await _early_pass(model, [_article("Strike begins")], _book()) == {}
