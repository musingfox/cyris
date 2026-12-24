"""Tests for docker/entrypoint.sh role defaults."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"

# The image's /bin/sh is dash, and macOS's sh is bash: signal handling differs between the
# two, so the SIGTERM behaviour is only evidence when dash itself runs the script.
DASH = shutil.which("dash")


def _require_dash(dash: str | None, ci: str | None) -> None:
    """Skip without dash on a laptop; in CI a missing dash fails, since a skip there would
    pass the SIGTERM tests without their evidence. Per test, so the rest still run."""
    if dash is None:
        if ci:
            pytest.fail("dash is not installed; CI must run the SIGTERM tests under it")
        pytest.skip("dash is not installed")


@pytest.fixture
def dash() -> None:
    _require_dash(DASH, os.environ.get("CI"))


needs_dash = pytest.mark.usefixtures("dash")


@pytest.fixture(params=["sh", "dash"])
def shell(request: pytest.FixtureRequest) -> str:
    if request.param == "dash":
        request.getfixturevalue("dash")
    return request.param


def _recorded_env(
    tmp_path: Path,
    *,
    role: str,
    stub: str,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    rec = tmp_path / "recorded.env"
    script = bin_dir / stub
    script.write_text(f"#!/bin/sh\nenv > '{rec}'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    _stub(bin_dir, "python", "exit 0")

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env["CYRIS_ROLE"] = role
    for name in (
        "CYRIS_STORE_BACKEND",
        "CYRIS_HTML_OUTPUT_ENABLED",
        "CYRIS_PROMOTE_PUBLISH_ENABLED",
    ):
        env.pop(name, None)
    if extra_env:
        env.update(extra_env)

    subprocess.run(["sh", str(ENTRYPOINT)], env=env, check=True, cwd=tmp_path)
    recorded: dict[str, str] = {}
    for line in rec.read_text().splitlines():
        key, _, value = line.partition("=")
        recorded[key] = value
    return recorded


def _stub(bin_dir: Path, name: str, body: str) -> None:
    script = bin_dir / name
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)


def _stubbed_env(
    tmp_path: Path, role: str, python_body: str, cyris_body: str
) -> tuple[dict[str, str], Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.log"
    _stub(bin_dir, "python", f"echo python >> '{calls}'\n{python_body}")
    _stub(bin_dir, "cyris", f"echo \"cyris $1\" >> '{calls}'\n{cyris_body}")
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env["CYRIS_ROLE"] = role
    return env, calls


def _calls(calls: Path) -> list[str]:
    return calls.read_text().splitlines() if calls.exists() else []


def _run_role(
    tmp_path: Path, role: str, python_body: str, cyris_body: str = "exit 0", shell: str = "sh"
) -> tuple[int, list[str]]:
    """Run the entrypoint with `python` and `cyris` stubbed; return exit code and call order."""
    env, calls = _stubbed_env(tmp_path, role, python_body, cyris_body)
    result = subprocess.run([shell, str(ENTRYPOINT)], env=env, cwd=tmp_path)
    return result.returncode, _calls(calls)


class _RunPass:
    """A `run` pass under dash, started in its own process group so a test can clean up
    whatever the pass leaves behind."""

    def __init__(self, tmp_path: Path, python_body: str, cyris_body: str) -> None:
        assert DASH is not None
        env, self.calls = _stubbed_env(tmp_path, "run", python_body, cyris_body)
        # A file, not a pipe: a step the shell leaves behind would hold a pipe open.
        self.stderr = tmp_path / "stderr.log"
        with self.stderr.open("wb") as err:
            self.proc = subprocess.Popen(
                [DASH, str(ENTRYPOINT)], env=env, cwd=tmp_path, stderr=err, start_new_session=True
            )

    def wait_for_call(self, line: str, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while line not in _calls(self.calls):
            assert time.monotonic() < deadline, f"{line!r} never ran: {_calls(self.calls)}"
            time.sleep(0.02)

    def terminate(self, within: float) -> int:
        """SIGTERM the shell alone, as the platform's stop does; its exit code."""
        self.proc.send_signal(signal.SIGTERM)
        return self.proc.wait(timeout=within)

    def stderr_lines(self) -> list[str]:
        return self.stderr.read_text().splitlines()

    def cleanup(self) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait()


@pytest.fixture
def run_pass(tmp_path: Path):
    started: list[_RunPass] = []

    def start(python_body: str = "exit 0", cyris_body: str = "exit 0") -> _RunPass:
        started.append(_RunPass(tmp_path, python_body, cyris_body))
        return started[-1]

    yield start
    for p in started:
        p.cleanup()


class TestRunRoleProbesEgress:
    """Gemini and OpenAI refuse by egress location, and placement moves between runs."""

    def test_probe_runs_before_the_pipeline(self, tmp_path: Path, shell: str) -> None:
        code, calls = _run_role(tmp_path, "run", "exit 0", shell=shell)
        assert code == 0
        assert calls == ["python", "cyris run", "cyris promote-sync"]

    def test_a_failed_probe_does_not_stop_the_run(self, tmp_path: Path, shell: str) -> None:
        code, calls = _run_role(tmp_path, "run", "exit 1", shell=shell)
        assert code == 0
        assert calls == ["python", "cyris run", "cyris promote-sync"]

    def test_a_failed_run_still_syncs_votes_and_fails_the_pass(
        self, tmp_path: Path, shell: str
    ) -> None:
        # A run that stops on incomplete settings must not strand the votes.
        code, calls = _run_role(
            tmp_path, "run", "exit 0", 'test "$1" = run && exit 3; exit 0', shell=shell
        )
        assert calls == ["python", "cyris run", "cyris promote-sync"]
        assert code == 3

    def test_a_run_with_no_internet_of_its_own_sends_no_probe(
        self, tmp_path: Path, shell: str
    ) -> None:
        # The hosted Worker sets it on a run it starts closed (ADR-0118): its model calls leave
        # from the Worker, so where the container would leave from decides nothing.
        env, calls = _stubbed_env(tmp_path, "run", "exit 0", "exit 0")
        env["CYRIS_RUN_NO_INTERNET"] = "1"
        result = subprocess.run([shell, str(ENTRYPOINT)], env=env, cwd=tmp_path)
        assert result.returncode == 0
        assert _calls(calls) == ["cyris run", "cyris promote-sync"]

    def test_ui_role_does_not_probe(self, tmp_path: Path) -> None:
        # `exec` hands the process to the stub, so the ui role records one call.
        _, calls = _run_role(tmp_path, "ui", "exit 0")
        assert calls == ["cyris triage-ui"]


class TestPrefilterRole:
    """The app Worker's early pass, which the digest hour's run may stand on."""

    def test_it_judges_the_named_issue_and_neither_runs_nor_syncs(
        self, tmp_path: Path, shell: str
    ) -> None:
        env, calls = _stubbed_env(tmp_path, "prefilter", "exit 0", "exit 0")
        _stub(tmp_path / "bin", "cyris", f"echo \"cyris $*\" >> '{calls}'")
        env |= {"CYRIS_RUN_PERIOD": "morning", "CYRIS_RUN_DATE": "2026-10-19"}

        subprocess.run([shell, str(ENTRYPOINT)], env=env, cwd=tmp_path, check=True)

        assert _calls(calls) == [
            "cyris prefilter --period morning --date 2026-10-19"
            " --config /app/cyris.toml --sources /app/sources.yaml"
        ]

    def test_a_sigterm_reaches_the_pass_itself(self, tmp_path: Path, shell: str) -> None:
        env, _ = _stubbed_env(tmp_path, "prefilter", "exit 0", "exit 0")
        ready = tmp_path / "ready"
        _stub(
            tmp_path / "bin",
            "cyris",
            f"trap 'exit 42' TERM\ntouch '{ready}'\nwhile :; do sleep 0.05; done",
        )
        env |= {"CYRIS_RUN_PERIOD": "morning", "CYRIS_RUN_DATE": "2026-10-19"}
        proc = subprocess.Popen([shell, str(ENTRYPOINT)], env=env, cwd=tmp_path)
        try:
            deadline = time.monotonic() + 5
            while not ready.exists():
                assert time.monotonic() < deadline, "the pass never started"
                time.sleep(0.02)
            proc.terminate()
            assert proc.wait(timeout=5) == 42
        finally:
            proc.kill()


@needs_dash
class TestRunRoleStopsOnSigterm:
    """The platform's stop is one SIGTERM to the shell, which is PID 1 in the `run` role."""

    @pytest.mark.parametrize(
        "run_body",
        [
            pytest.param("exec sleep 30", id="killed-by-the-signal"),
            # The real `cyris run` catches SIGTERM and exits 143 itself, and then dash
            # prints no job-status line, so the entrypoint's own line is all stderr has.
            pytest.param("trap 'exit 143' TERM; sleep 30 & wait $!", id="exits-143-itself"),
        ],
    )
    def test_sigterm_during_the_run_ends_the_pass_with_143(self, run_pass, run_body: str) -> None:
        p = run_pass(cyris_body=f'test "$1" = run && {{ {run_body}; }}; exit 0')
        p.wait_for_call("cyris run")
        assert p.terminate(within=3) == 143
        time.sleep(0.5)
        assert _calls(p.calls) == ["python", "cyris run"]
        assert "entrypoint: SIGTERM, stopping" in p.stderr_lines()

    def test_sigterm_during_the_probe_ends_the_pass_before_the_run(self, run_pass) -> None:
        p = run_pass(python_body="exec sleep 0.5")
        p.wait_for_call("python")
        assert p.terminate(within=3) == 143
        assert _calls(p.calls) == ["python"]
        assert "entrypoint: SIGTERM, stopping" in p.stderr_lines()

    def test_sigterm_after_a_failed_run_keeps_the_run_status(self, run_pass) -> None:
        p = run_pass(cyris_body='test "$1" = run && exit 3; exec sleep 30')
        p.wait_for_call("cyris promote-sync")
        assert p.terminate(within=3) == 3

    @pytest.mark.parametrize("step", ["run", "promote-sync"])
    def test_sigterm_reaches_the_running_step(self, run_pass, tmp_path: Path, step: str) -> None:
        pidfile = tmp_path / "step.pid"
        p = run_pass(
            cyris_body=f"test \"$1\" = {step} && echo $$ > '{pidfile}' && exec sleep 30\nexit 0"
        )
        # The stub logs its call before the step records its pid, so the call alone
        # does not mean there is a pid to check yet.
        p.wait_for_call(f"cyris {step}")
        deadline = time.monotonic() + 5
        while not (pidfile.exists() and pidfile.read_text().endswith("\n")):
            assert time.monotonic() < deadline, f"cyris {step} never recorded its pid"
            time.sleep(0.02)
        p.terminate(within=5)
        with pytest.raises(ProcessLookupError):
            os.kill(int(pidfile.read_text()), 0)

    def test_sigterm_before_the_step_pid_is_recorded_still_reaches_it(self, tmp_path: Path) -> None:
        # A TERM landing between `"$@" &` and `child=$!` finds `child` still empty;
        # no test can time the real window, so this runs the real trap inside it.
        match = re.search(r"^( *)on_term\(\) \{\n.*?^\1\}\n", ENTRYPOINT.read_text(), re.M | re.S)
        assert match is not None
        pidfile = tmp_path / "step.pid"
        harness = f"""{textwrap.dedent(match.group(0))}
child=
sh -c 'echo $$ > "{pidfile}"; exec sleep 30' &
while [ ! -s "{pidfile}" ]; do sleep 0.05; done
on_term
"""
        assert DASH is not None
        # Not a pipe: a step the harness leaves behind would hold it open.
        result = subprocess.run(
            [DASH, "-c", harness], timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        pid = int(pidfile.read_text())
        try:
            assert result.returncode == 143
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


class TestAHostedPassNamesItsTenant:
    """Every hosted tenant's container writes to one Workers Logs stream."""

    @staticmethod
    def _probe(tenant: str | None) -> dict:
        # The probe's own script, run by a real Python whose request fails at once: a proxy on
        # a closed local port, so no test reaches Cloudflare.
        match = re.search(
            r"python - <<'PY' \|\| true\n(.*?)^PY$", ENTRYPOINT.read_text(), re.M | re.S
        )
        assert match is not None
        env = {k: v for k, v in os.environ.items() if k != "CYRIS_STORE_TENANT_ID"}
        env.update(https_proxy="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9")
        if tenant:
            env["CYRIS_STORE_TENANT_ID"] = tenant
        result = subprocess.run(
            [sys.executable, "-I", "-c", match.group(1)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        return json.loads(result.stdout)

    def test_the_egress_probe_line_carries_the_tenant_and_stays_json(self) -> None:
        line = self._probe("alpha")

        assert line["event"] == "egress_probe"
        assert line["tenant"] == "alpha"

    def test_a_self_hosted_probe_line_names_no_tenant(self) -> None:
        assert "tenant" not in self._probe(None)

    @pytest.mark.parametrize(
        ("tenant", "line"),
        [
            ("alpha", "tenant=alpha entrypoint: SIGTERM, stopping"),
            ("", "entrypoint: SIGTERM, stopping"),
        ],
    )
    def test_the_sigterm_line_names_the_tenant(self, shell: str, tenant: str, line: str) -> None:
        match = re.search(r"^( *)on_term\(\) \{\n.*?^\1\}\n", ENTRYPOINT.read_text(), re.M | re.S)
        assert match is not None
        harness = f"{textwrap.dedent(match.group(0))}\nchild=\non_term\n"
        env = {**os.environ, "CYRIS_STORE_TENANT_ID": tenant}

        result = subprocess.run(
            [shell, "-c", harness], env=env, capture_output=True, text=True, timeout=10
        )

        assert result.returncode == 143
        assert result.stderr.splitlines() == [line]


class TestDashIsRequiredInCi:
    def test_a_missing_dash_fails_in_ci(self) -> None:
        with pytest.raises(pytest.fail.Exception):
            _require_dash(None, "true")

    def test_a_missing_dash_skips_locally(self) -> None:
        with pytest.raises(pytest.skip.Exception):
            _require_dash(None, None)

    def test_an_installed_dash_runs(self) -> None:
        _require_dash("/bin/dash", "true")


class TestContainerRoleDefaultsToD1Store:
    def test_prefilter_defaults_store_to_d1(self, tmp_path: Path) -> None:
        issue = {"CYRIS_RUN_PERIOD": "morning", "CYRIS_RUN_DATE": "2026-10-19"}
        recorded = _recorded_env(tmp_path, role="prefilter", stub="cyris", extra_env=issue)
        assert recorded["CYRIS_STORE_BACKEND"] == "d1"

    def test_run_defaults_store_to_d1(self, tmp_path: Path) -> None:
        recorded = _recorded_env(tmp_path, role="run", stub="cyris")
        assert recorded["CYRIS_STORE_BACKEND"] == "d1"

    def test_run_keeps_preset_sqlite_store(self, tmp_path: Path) -> None:
        recorded = _recorded_env(
            tmp_path, role="run", stub="cyris", extra_env={"CYRIS_STORE_BACKEND": "sqlite"}
        )
        assert recorded["CYRIS_STORE_BACKEND"] == "sqlite"

    def test_ui_defaults_store_to_d1(self, tmp_path: Path) -> None:
        recorded = _recorded_env(tmp_path, role="ui", stub="cyris")
        assert recorded["CYRIS_STORE_BACKEND"] == "d1"

    def test_cron_does_not_set_store_backend(self, tmp_path: Path) -> None:
        recorded = _recorded_env(tmp_path, role="cron", stub="supercronic")
        assert "CYRIS_STORE_BACKEND" not in recorded


class TestContainerRoleDefaultsToPublishing:
    def test_run_defaults_publish_flags_on(self, tmp_path: Path) -> None:
        recorded = _recorded_env(tmp_path, role="run", stub="cyris")
        assert recorded["CYRIS_HTML_OUTPUT_ENABLED"] == "true"
        assert recorded["CYRIS_PROMOTE_PUBLISH_ENABLED"] == "true"

    def test_run_keeps_preset_publish_disabled(self, tmp_path: Path) -> None:
        recorded = _recorded_env(
            tmp_path,
            role="run",
            stub="cyris",
            extra_env={"CYRIS_PROMOTE_PUBLISH_ENABLED": "false"},
        )
        assert recorded["CYRIS_PROMOTE_PUBLISH_ENABLED"] == "false"

    def test_ui_does_not_set_publish_flags(self, tmp_path: Path) -> None:
        recorded = _recorded_env(tmp_path, role="ui", stub="cyris")
        assert "CYRIS_HTML_OUTPUT_ENABLED" not in recorded
        assert "CYRIS_PROMOTE_PUBLISH_ENABLED" not in recorded


class TestRunRolePassesTheManualRunsChoice:
    """`POST /run` sets CYRIS_RUN_PERIOD, and CYRIS_RUN_DATE for a named date."""

    def _run_args(self, tmp_path: Path, extra_env: dict[str, str]) -> list[str]:
        env, calls = _stubbed_env(tmp_path, "run", "exit 0", "exit 0")
        _stub(tmp_path / "bin", "cyris", f"echo \"cyris $*\" >> '{calls}'")
        for name in ("CYRIS_RUN_PERIOD", "CYRIS_RUN_DATE", "CYRIS_RUN_CATCH_UP"):
            env.pop(name, None)
        env.update(extra_env)
        subprocess.run(["sh", str(ENTRYPOINT)], env=env, cwd=tmp_path, check=True)
        conf = " --config /app/cyris.toml --sources /app/sources.yaml"
        return [line.removesuffix(conf) for line in _calls(calls) if line.startswith("cyris run")]

    def test_a_period_and_a_date_reach_the_run(self, tmp_path: Path) -> None:
        runs = self._run_args(
            tmp_path, {"CYRIS_RUN_PERIOD": "evening", "CYRIS_RUN_DATE": "2026-10-19"}
        )

        assert runs == ["cyris run --period evening --date 2026-10-19"]

    def test_a_period_alone_runs_as_before(self, tmp_path: Path) -> None:
        assert self._run_args(tmp_path, {"CYRIS_RUN_PERIOD": "morning"}) == [
            "cyris run --period morning"
        ]

    def test_the_workers_catch_up_reaches_the_run(self, tmp_path: Path) -> None:
        runs = self._run_args(
            tmp_path,
            {
                "CYRIS_RUN_PERIOD": "evening",
                "CYRIS_RUN_DATE": "2026-10-19",
                "CYRIS_RUN_CATCH_UP": "1",
            },
        )

        assert runs == ["cyris run --period evening --date 2026-10-19 --catch-up"]

    def test_the_tick_asks_the_schedule_and_never_names_a_date(self, tmp_path: Path) -> None:
        runs = self._run_args(tmp_path, {"CYRIS_RUN_DATE": "2026-10-19"})

        assert runs == ["cyris run --if-due"]
