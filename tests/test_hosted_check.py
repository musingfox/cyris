"""The runbook's verdict on two hosted tenants: runs, issues, articles and pages are their own."""

import hashlib
import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPTS = str(Path(__file__).parent.parent / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
check = importlib.import_module("hosted_check")


def _page(tenant: str, slug: str = "2026-11-18-morning") -> bytes:
    """A digest page as the Worker serves it: its receipt names the issue, its body the tenant's."""
    return (
        f'<html><head><meta name="cyris-issue" content="{slug}"></head><body>{tenant}</body></html>'
    ).encode()


def _sha(page: bytes) -> str:
    return hashlib.sha256(page).hexdigest()


def _report(tenant: str, sources: list[str], **overrides) -> dict:
    report = {
        "tenant": tenant,
        "sources": sources,
        "stored_articles": [{"source_name": sources[0], "articles": 3}] if sources else [],
        "digest_runs": [{"id": 1, "status": "ok", "dry_run": 0, "period": "morning"}],
        "digests": [
            {
                "date": "2026-11-18",
                "period": "morning",
                "saved_at": "2026-11-18T08:05:00+00:00",
                "articles_included": 3,
            }
        ],
        "latest_page": {"path": "/2026-11-18-morning.html", "sha256": _sha(_page(tenant))},
    }
    return {**report, **overrides}


ALPHA = _report("alpha", ["Hacker News", "Ars Technica"])
BRAVO = _report("bravo", ["Quanta Magazine", "Aeon"])


def _files(tmp_path: Path, *reports: dict, pages: dict | None = None) -> list[str]:
    """Each report, and beside it the page its tenant was served unless `pages` says otherwise."""
    pages = pages or {}
    paths = []
    for report in reports:
        tenant = report["tenant"]
        path = tmp_path / f"{tenant}.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        page = pages.get(tenant, _page(tenant))
        if page is not None:
            path.with_suffix(".html").write_bytes(page)
        paths.append(str(path))
    return paths


def test_two_tenants_holding_only_their_own_rows_pass(tmp_path: Path, capsys) -> None:
    assert check.main(_files(tmp_path, ALPHA, BRAVO)) == 0

    assert capsys.readouterr().out.splitlines() == [
        "PASS alpha: 1 run(s), 1 issue(s), only its own sources, "
        "and its latest page is its own newest issue",
        "PASS bravo: 1 run(s), 1 issue(s), only its own sources, "
        "and its latest page is its own newest issue",
    ]


def test_a_page_carrying_the_readers_type_size_is_still_its_own() -> None:
    sized = _page("alpha").replace(
        b"</head>", b"<style>html:root{--type-scale:1.125}</style></head>"
    )

    assert check.page_problems(ALPHA, [BRAVO], sized) == []


@pytest.mark.parametrize(
    ("page", "problems"),
    [
        (None, ["its latest page did not answer 200"]),
        (
            _page("bravo"),
            [
                "its latest page is not the one its own database holds",
                "its latest page is bravo's",
            ],
        ),
        (
            _page("alpha", "2026-11-17-evening"),
            [
                "its latest page is issue 2026-11-17-evening, not its newest 2026-11-18-morning",
                "its latest page is not the one its own database holds",
            ],
        ),
        (
            b"<html>an archive with no receipt</html>",
            [
                "its latest page is issue none, not its newest 2026-11-18-morning",
                "its latest page is not the one its own database holds",
            ],
        ),
    ],
    ids=["no page", "the other tenant's page", "an older issue", "no digest page at all"],
)
def test_a_latest_page_that_is_not_the_tenants_newest_issue_fails(page, problems) -> None:
    assert check.page_problems(ALPHA, [BRAVO], page) == problems


def test_the_newest_issue_is_the_one_saved_last_whatever_its_date() -> None:
    """A rerun of an older issue saves it last, and the site root then leads with it."""
    rerun = _report(
        "alpha",
        ALPHA["sources"],
        digests=[
            {"date": "2026-11-18", "period": "morning", "saved_at": "2026-11-18T08:05:00+00:00"},
            {"date": "2026-11-17", "period": "evening", "saved_at": "2026-11-18T09:00:00+00:00"},
        ],
        latest_page={"sha256": _sha(_page("alpha", "2026-11-17-evening"))},
    )

    assert check.page_problems(rerun, [BRAVO], _page("alpha", "2026-11-17-evening")) == []


def test_a_page_left_on_the_morning_issue_after_the_evening_one_was_saved_fails() -> None:
    """Newest is the one saved last: here a later period, whatever the slugs' own order."""
    report = _report(
        "alpha",
        ALPHA["sources"],
        digests=[
            {"date": "2026-11-18", "period": "morning", "saved_at": "2026-11-18T08:05:00+00:00"},
            {"date": "2026-11-18", "period": "evening", "saved_at": "2026-11-18T20:05:00+00:00"},
        ],
    )

    assert check.page_problems(report, [BRAVO], _page("alpha")) == [
        "its latest page is issue 2026-11-18-morning, not its newest 2026-11-18-evening",
    ]


def test_a_tenant_whose_page_did_not_come_back_fails_in_main(tmp_path: Path, capsys) -> None:
    assert check.main(_files(tmp_path, ALPHA, BRAVO, pages={"bravo": None})) == 1

    out = capsys.readouterr().out
    assert "PASS alpha" in out
    assert "FAIL bravo: its latest page did not answer 200" in out


def test_an_article_from_the_other_tenants_source_fails_the_tenant_that_stored_it() -> None:
    leaked = _report(
        "alpha",
        ALPHA["sources"],
        stored_articles=[{"source_name": "Aeon", "articles": 1}],
    )

    assert check.problems(leaked, [BRAVO]) == [
        "articles from sources it was never given: Aeon",
    ]


def test_an_article_from_a_source_the_tenant_removed_passes_with_a_note(
    tmp_path: Path, capsys
) -> None:
    removed = _report(
        "bravo",
        BRAVO["sources"],
        stored_articles=[
            {"source_name": "Quanta Magazine", "articles": 2},
            {"source_name": "Daring Fireball", "articles": 1},
        ],
    )

    assert check.problems(removed, [ALPHA]) == []
    assert check.main(_files(tmp_path, ALPHA, removed)) == 0

    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("PASS alpha")
    assert out[1].startswith("PASS bravo")
    assert out[2:] == ["NOTE bravo: articles from sources it no longer has: Daring Fireball"]


def test_a_removed_source_is_only_noted_when_a_single_report_is_given(
    tmp_path: Path, capsys
) -> None:
    stray = _report(
        "alpha", ALPHA["sources"], stored_articles=[{"source_name": "Aeon", "articles": 1}]
    )

    assert check.main(_files(tmp_path, stray)) == 0

    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("PASS alpha")
    assert out[1:] == ["NOTE alpha: articles from sources it no longer has: Aeon"]


def test_a_leak_fails_in_main_and_names_the_source(tmp_path: Path, capsys) -> None:
    leaked = _report(
        "alpha",
        ALPHA["sources"],
        stored_articles=[
            {"source_name": "Aeon", "articles": 1},
            {"source_name": "Daring Fireball", "articles": 1},
        ],
    )

    assert check.main(_files(tmp_path, leaked, BRAVO)) == 1

    out = capsys.readouterr().out
    assert "FAIL alpha: articles from sources it was never given: Aeon" in out
    assert "NOTE alpha: articles from sources it no longer has: Daring Fireball" in out


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"digest_runs": []}, "no finished ok run (runs: none)"),
        ({"digest_runs": [{"status": "error", "dry_run": 0}]}, "no finished ok run (runs: error)"),
        (
            {"digest_runs": [{"status": "publish_failed", "dry_run": 0}]},
            "no finished ok run (runs: publish_failed)",
        ),
        ({"digest_runs": [{"status": "ok", "dry_run": 1}]}, "no finished ok run (runs: ok)"),
        ({"digests": []}, "no issue in digests"),
        ({"stored_articles": [], "sources": []}, "it has no sources: seed it first"),
    ],
)
def test_a_tenant_that_has_not_run_or_kept_an_issue_fails(overrides: dict, problem: str) -> None:
    assert check.problems({**ALPHA, **overrides}, [BRAVO]) == [problem]


def _waiting(tenant: str, sources: list[str], **overrides) -> dict:
    """A tenant just made: nothing run, no issue, no page."""
    nothing = {"stored_articles": [], "digest_runs": [], "digests": [], "latest_page": None}
    return _report(tenant, sources, **{**nothing, **overrides})


@pytest.mark.parametrize(
    ("sources", "says"),
    [(["Aeon"], "it has no issue yet"), ([], "it has no sources yet")],
    ids=["no issue", "no sources"],
)
def test_a_tenant_with_nothing_yet_and_no_page_is_not_yet_checkable_and_does_not_fail(
    tmp_path: Path, capsys, sources: list[str], says: str
) -> None:
    new = _waiting("k3x9q7", sources)

    assert check.main(_files(tmp_path, ALPHA, new, pages={"k3x9q7": None})) == 0

    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("PASS alpha")
    assert out[1:] == [f"NOT YET CHECKABLE k3x9q7: {says}"]


@pytest.mark.parametrize("status", ["error", "publish_failed"])
def test_a_tenant_with_no_issue_whose_run_ended_badly_fails_naming_the_status(
    tmp_path: Path, capsys, status: str
) -> None:
    broken = _waiting("k3x9q7", ["Aeon"], digest_runs=[{"status": status, "dry_run": 0}])

    assert check.main(_files(tmp_path, ALPHA, broken, pages={"k3x9q7": None})) == 1

    out = capsys.readouterr().out
    assert f"FAIL k3x9q7: no finished ok run (runs: {status})" in out
    assert "NOT YET CHECKABLE" not in out


def test_a_tenant_whose_only_finished_run_was_a_dry_run_is_still_not_yet_checkable(
    tmp_path: Path, capsys
) -> None:
    new = _waiting("k3x9q7", ["Aeon"], digest_runs=[{"status": "error", "dry_run": 1}])

    assert check.main(_files(tmp_path, ALPHA, new, pages={"k3x9q7": None})) == 0

    assert "NOT YET CHECKABLE k3x9q7: it has no issue yet" in capsys.readouterr().out


@pytest.mark.parametrize("missing", ["digests", "digest_runs"])
def test_a_report_lacking_digests_or_runs_is_malformed_not_an_empty_tenant(
    tmp_path: Path, capsys, missing: str
) -> None:
    """A truncated report with no page must not read as a tenant with nothing yet."""
    truncated = _waiting("k3x9q7", ["Aeon"])
    del truncated[missing]

    assert check.main(_files(tmp_path, ALPHA, truncated, pages={"k3x9q7": None})) == 1

    out = capsys.readouterr().out
    assert f"FAIL k3x9q7: its report is malformed: it has no {missing}" in out
    assert "NOT YET CHECKABLE" not in out


def test_a_tenant_with_no_sources_that_kept_an_issue_and_has_no_page_still_fails(
    tmp_path: Path, capsys
) -> None:
    """Sources are not what excuses a missing page: only having no issue yet does."""
    new = _report("k3x9q7", [], stored_articles=[], latest_page=None)

    assert check.main(_files(tmp_path, ALPHA, new, pages={"k3x9q7": None})) == 1

    out = capsys.readouterr().out
    assert "FAIL k3x9q7:" in out and "it has no sources" in out
    assert "NOT YET CHECKABLE" not in out


def test_a_tenant_that_kept_an_issue_but_has_no_page_still_fails(tmp_path: Path, capsys) -> None:
    assert check.main(_files(tmp_path, ALPHA, BRAVO, pages={"bravo": None})) == 1

    assert "FAIL bravo: its latest page did not answer 200" in capsys.readouterr().out


def test_a_tenant_not_yet_checkable_that_holds_another_tenants_articles_fails(
    tmp_path: Path, capsys
) -> None:
    new = _waiting(
        "k3x9q7", ["Aeon"], stored_articles=[{"source_name": "Hacker News", "articles": 1}]
    )

    assert check.main(_files(tmp_path, ALPHA, new, pages={"k3x9q7": None})) == 1

    out = capsys.readouterr().out
    assert "FAIL k3x9q7: articles from sources it was never given: Hacker News" in out
    assert "NOT YET CHECKABLE" not in out


def test_a_tenant_with_no_issue_that_was_served_a_page_is_judged_not_waved_through(
    tmp_path: Path, capsys
) -> None:
    new = _waiting("k3x9q7", ["Aeon"])

    assert check.main(_files(tmp_path, ALPHA, new, pages={"k3x9q7": _page("alpha")})) == 1

    out = capsys.readouterr().out
    assert "FAIL k3x9q7:" in out and "its latest page is alpha's" in out


def test_two_tenants_sharing_a_source_both_pass(tmp_path: Path, capsys) -> None:
    sharing = _report("bravo", ["Aeon", "Ars Technica"])

    assert check.main(_files(tmp_path, ALPHA, sharing)) == 0

    out = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in out] == ["PASS alpha", "PASS bravo"]


def test_an_article_from_a_source_both_tenants_have_is_not_a_leak() -> None:
    mine = _report("alpha", ["Aeon"], stored_articles=[{"source_name": "Aeon", "articles": 1}])
    other = _report("bravo", ["Aeon"])

    assert check.stored_elsewhere(mine, [other]) == ([], [])


def test_no_report_is_a_usage_error(capsys) -> None:
    assert check.main([]) == 2
    assert "Usage: python3 scripts/hosted_check.py" in capsys.readouterr().err


def test_run_as_a_command_without_a_report_it_exits_with_the_usage_status() -> None:
    """`python3 scripts/hosted_check.py` reaches main, which refuses; its wording is human-read."""
    done = subprocess.run(
        [sys.executable, str(Path(_SCRIPTS) / "hosted_check.py")],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 2, done.stderr
