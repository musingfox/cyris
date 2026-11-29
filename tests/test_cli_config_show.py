"""`cyris config show`: every graded setting, its effective value, and where that came from."""

import json
import re
from importlib.resources import files
from pathlib import Path

import pytest
from fakes import SqliteD1, seed_d1_settings, settings_toml
from typer.testing import CliRunner

from cyris.adapters.store.feed_health import UNHEALTHY_FAILURE_STREAK
from cyris.bootstrap import default_model, embedding_defaults
from cyris.config import B_GRADE_ENV_VARS, GRADE_D_KEYS
from cyris.diagnostics.config_show import IDENTITY, SECRETS
from cyris.entrypoints.cli import app

pytestmark = pytest.mark.integration

runner = CliRunner()
_REGISTRY = json.loads((files("cyris.diagnostics") / "config_show.json").read_text("utf-8"))

# Long enough that a printed suffix or prefix could not be mistaken for the whole.
SECRET = "sk-fake-" + "q" * 32
WEBHOOK_TOKEN = "hookTOKEN" + "z" * 24
WEBHOOK = f"https://discord.com/api/webhooks/123/{WEBHOOK_TOKEN}"


def _show(tmp_path: Path, toml: str | None, *, color: bool = False):
    config_path = tmp_path / "cyris.toml"
    if toml is not None:
        config_path.write_text(toml)
    return runner.invoke(
        app,
        [
            "config",
            "show",
            "--config",
            str(config_path),
            "--sources",
            str(tmp_path / "sources.yaml"),
        ],
        color=color,
    )


def _rows(output: str) -> dict[str, tuple[str, str]]:
    """Each printed row as key → (value, source)."""
    rows = {}
    for line in output.splitlines():
        cells = re.split(r"\s{2,}", line.strip())
        if len(cells) == 3:
            rows[cells[0]] = (cells[1], cells[2])
    return rows


def test_a_d1_setting_is_labelled_d1_whatever_the_file_says(tmp_path: Path, d1: SqliteD1) -> None:
    seed_d1_settings(d1, **{"llm_provider.provider": "gemini", "llm_provider.model": "g-d1"})

    result = _show(tmp_path, settings_toml(**{"llm_provider.model": "g-file"}))

    assert result.exit_code == 0, result.output
    assert _rows(result.stdout)["llm_provider.model"] == ('"g-d1"', "D1 settings")


def test_a_missing_d1_setting_is_shown_missing_and_still_exits_0(
    tmp_path: Path, d1: SqliteD1
) -> None:
    seed_d1_settings(d1, omit=["digest.style_prompt"])

    result = _show(tmp_path, None)

    assert result.exit_code == 0, result.output
    assert _rows(result.stdout)["digest.style_prompt"] == ("-", "missing")


EFFORT_KEY = "llm_provider.reasoning_effort"


def test_an_absent_reasoning_effort_is_listed_as_default_from_code_in_d1(
    tmp_path: Path, d1: SqliteD1
) -> None:
    seed_d1_settings(d1, omit=[EFFORT_KEY])

    result = _show(tmp_path, None)

    assert result.exit_code == 0, result.output
    assert _rows(result.stdout)[EFFORT_KEY] == ('"default"', "code")


def test_an_absent_reasoning_effort_is_listed_as_default_from_code_on_a_new_install(
    tmp_path: Path,
) -> None:
    result = _show(tmp_path, None)

    assert result.exit_code == 0, result.output
    assert _rows(result.stdout)[EFFORT_KEY] == ('"default"', "code")


def test_a_stored_reasoning_effort_is_listed_with_its_home(tmp_path: Path, d1: SqliteD1) -> None:
    seed_d1_settings(d1, **{EFFORT_KEY: "high"})

    result = _show(tmp_path, None)

    assert result.exit_code == 0, result.output
    assert _rows(result.stdout)[EFFORT_KEY] == ('"high"', "D1 settings")


def test_an_invalid_stored_reasoning_effort_is_listed_missing_and_exits_0(
    tmp_path: Path, d1: SqliteD1
) -> None:
    seed_d1_settings(d1, **{EFFORT_KEY: "xhigh"})

    result = _show(tmp_path, None)

    assert result.exit_code == 0, result.output
    assert _rows(result.stdout)[EFFORT_KEY] == ("-", "missing")


def test_every_grade_d_and_grade_b_key_gets_a_row(tmp_path: Path) -> None:
    result = _show(tmp_path, settings_toml())

    rows = _rows(result.stdout)
    assert set(GRADE_D_KEYS) <= rows.keys()
    assert set(B_GRADE_ENV_VARS) <= rows.keys()


def test_an_empty_llm_model_shows_the_provider_default(tmp_path: Path, d1: SqliteD1) -> None:
    seed_d1_settings(d1, **{"llm_provider.provider": "gemini", "llm_provider.model": ""})

    result = _show(tmp_path, None)

    value, source = _rows(result.stdout)["llm_provider.model"]
    assert value == f'"{default_model("gemini")}"'
    assert source.startswith("default")


def test_only_an_empty_model_is_shown_as_its_provider_default(tmp_path: Path, d1: SqliteD1) -> None:
    """Other empty settings (a style prompt, a mail address) are shown as the empty value stored."""
    seed_d1_settings(
        d1,
        **{
            "llm_provider.provider": "gemini",
            "llm_provider.model": "",
            "vote_similarity.provider": "gemini",
            "vote_similarity.model": "",
            "digest.style_prompt": "",
            "notify.email_to": "",
        },
    )

    rows = _rows(_show(tmp_path, None).stdout)

    assert rows["llm_provider.model"][0] == f'"{default_model("gemini")}"'
    assert rows["llm_provider.model"][1].startswith("default")
    assert rows["vote_similarity.model"][0] == f'"{embedding_defaults("gemini")["model"]}"'
    assert rows["vote_similarity.model"][1].startswith("default")
    assert rows["digest.style_prompt"] == ('""', "D1 settings")
    assert rows["notify.email_to"] == ('""', "D1 settings")


def _grade_of_each_row(output: str) -> dict[str, str]:
    """Each printed key → the grade title it is listed under; a key listed twice fails."""
    titles = set(_REGISTRY["grades"].values())
    grade_of, current = {}, None
    for line in output.splitlines():
        if line in titles:
            current = line
        elif current is not None and line.strip():
            key = re.split(r"\s{2,}", line.strip())[0]
            assert key not in grade_of, f"{key} is listed twice"
            grade_of[key] = current
    return grade_of


def test_each_row_is_listed_once_under_its_own_grade(tmp_path: Path, d1: SqliteD1) -> None:
    seed_d1_settings(d1)

    grade_of = _grade_of_each_row(_show(tmp_path, None).stdout)

    titles = _REGISTRY["grades"]
    expected = {
        **{key: titles["A"] for key in [*_REGISTRY["baked"], *_REGISTRY["baked_env"]]},
        **{key: titles["B"] for key in IDENTITY},
        **{key: titles["C"] for key in SECRETS},
        **{key: titles["D"] for key in GRADE_D_KEYS},
    }
    assert grade_of == expected


def test_each_baked_environment_name_is_listed_with_its_value(
    tmp_path: Path, d1: SqliteD1, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Which commit the image was built from, and whether it runs behind the app Worker."""
    names = _REGISTRY["baked_env"]
    for i, name in enumerate(names):
        monkeypatch.setenv(name, f"baked-{i}")
    seed_d1_settings(d1)

    rows = _rows(_show(tmp_path, None).stdout)

    assert names
    assert {name: rows.get(name) for name in names} == {
        name: (f'"baked-{i}"', "environment") for i, name in enumerate(names)
    }


def test_a_secret_from_dotenv_shows_only_that_it_is_set(
    tmp_path: Path, d1: SqliteD1, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Absent before the load, so the `.env` value is the one that lands, and
    # monkeypatch removes it again afterwards.
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    (tmp_path / ".env").write_text(f"GEMINI_API_KEY={SECRET}\n")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", SECRET[::-1])
    seed_d1_settings(d1, **{"notify.discord_webhook_url": WEBHOOK})

    result = _show(tmp_path, None)

    assert result.exit_code == 0, result.output
    rows = _rows(result.stdout)
    assert rows["GEMINI_API_KEY"] == ("set", ".env")
    assert rows["CLOUDFLARE_API_TOKEN"] == ("set", "environment")
    for printed in (result.stdout, result.stderr, result.output):
        assert SECRET not in printed
        assert SECRET[::-1] not in printed
        assert WEBHOOK_TOKEN not in printed


def test_a_secret_from_the_environment_is_labelled_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    result = _show(tmp_path, settings_toml())

    rows = _rows(result.stdout)
    assert rows["OPENAI_API_KEY"] == ("set", "environment")
    assert rows["ANTHROPIC_API_KEY"] == ("-", "unset")
    assert SECRET not in result.output


def test_a_file_identity_value_beats_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CYRIS_PROMOTE_PAGES_PROJECT", "from-env")
    monkeypatch.setenv("CYRIS_RSS_WORKER_URL", "https://rss.example")

    result = _show(tmp_path, '[promote]\npages_project = "from-file"\n\n' + settings_toml())

    rows = _rows(result.stdout)
    assert rows["promote.pages_project"] == ('"from-file"', "cyris.toml")
    assert rows["rss.worker_url"] == ('"https://rss.example"', "environment")
    assert rows["store.backend"] == ('"sqlite"', "code")


@pytest.mark.parametrize("toml", [None, "", "[store]\n"], ids=["no-file", "empty", "bare"])
def test_the_default_backend_is_sqlite_and_labelled_code(tmp_path: Path, toml: str | None) -> None:
    rows = _rows(_show(tmp_path, toml).stdout)

    assert rows["store.backend"] == ('"sqlite"', "code")


def test_a_baked_threshold_is_labelled_code(tmp_path: Path) -> None:
    result = _show(tmp_path, settings_toml())

    rows = _rows(result.stdout)
    assert rows["feed_health.unhealthy_failure_streak"] == (str(UNHEALTHY_FAILURE_STREAK), "code")


def test_the_clef_constants_are_listed_as_code(tmp_path: Path) -> None:
    result = _show(tmp_path, settings_toml())

    rows = _rows(result.stdout)
    assert {k: v for k, v in rows.items() if k.startswith("clef.")} == {
        "clef.model": ('"@cf/cloudflare/clef-flash"', "code"),
        "clef.request_timeout_seconds": ("20", "code"),
        "clef.neighbours_per_side": ("5", "code"),
        "clef.concurrency": ("8", "code"),
        "clef.pass_seconds": ("60", "code"),
    }


def test_the_outlier_margin_is_listed_as_code_with_the_value_it_runs(tmp_path: Path) -> None:
    rows = _rows(_show(tmp_path, settings_toml()).stdout)

    assert rows["vote_similarity.outlier_margin"] == ("3.5", "code")
    assert rows["vote_similarity.min_outlier_window"] == ("10", "code")
    assert rows["vote_similarity.suppression_clock_days"] == ("7", "code")


def test_the_listed_margin_is_read_from_the_code(tmp_path: Path, monkeypatch) -> None:
    import cyris.domain.similarity as similarity

    monkeypatch.setattr(similarity, "OUTLIER_MARGIN", 4.0)

    rows = _rows(_show(tmp_path, settings_toml()).stdout)

    assert rows["vote_similarity.outlier_margin"] == ("4.0", "code")


def test_the_listed_minimum_window_is_read_from_the_code(tmp_path: Path, monkeypatch) -> None:
    import cyris.domain.similarity as similarity

    monkeypatch.setattr(similarity, "MIN_OUTLIER_WINDOW", 12)

    rows = _rows(_show(tmp_path, settings_toml()).stdout)

    assert rows["vote_similarity.min_outlier_window"] == ("12", "code")


def test_no_threshold_row_appears_even_with_one_in_the_file(tmp_path: Path) -> None:
    toml = settings_toml().replace("[vote_similarity]\n", "[vote_similarity]\nthreshold = 0.9\n", 1)

    result = _show(tmp_path, toml)

    assert result.exit_code == 0, result.output
    assert {key for key in _rows(result.stdout) if key.startswith("vote_similarity.")} == {
        *(key for key in GRADE_D_KEYS if key.startswith("vote_similarity.")),
        "vote_similarity.outlier_margin",
        "vote_similarity.min_outlier_window",
        "vote_similarity.suppression_clock_days",
    }


def test_the_output_has_no_terminal_escapes_and_aligned_columns(
    tmp_path: Path, d1: SqliteD1
) -> None:
    seed_d1_settings(d1)

    result = _show(tmp_path, None, color=True)

    assert "\x1b" not in result.output
    header = next(line for line in result.stdout.splitlines() if line.startswith("KEY"))
    source_column = header.index("SOURCE")
    row = next(
        line
        for line in result.stdout.splitlines()
        if line.startswith("digest.max_articles_per_digest")
    )
    assert row.index("D1 settings") == source_column


def test_a_config_that_cannot_load_prints_the_error_and_exits_1(tmp_path: Path) -> None:
    result = _show(tmp_path, "[store\n")

    assert result.exit_code == 1
    assert "config" in result.output
