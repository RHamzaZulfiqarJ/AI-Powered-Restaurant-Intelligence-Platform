"""Module 3.16 — auto-start of both services (scripts/service, Windows).

Opt-in: ``pytest -m integration tests/integration/test_autostart.py``. Nothing is installed:

* ``run_forever.ps1`` keeps a program running: output in its log, started again after it
  stops (a crash included), and a limit on restarts;
* ``install_autostart.ps1 -DryRun`` and ``uninstall_autostart.ps1 -DryRun`` show their
  steps, change nothing (no task registered) and never print a secret's value;
* the **published** server (``dotnet publish``, as the installer does) runs as Production
  with its settings from ``appsettings.Local.json``: the pipeline key and the first admin
  come from that file.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from tests.integration.test_aspnet_server import (
    ADMIN,
    ADMIN_PASSWORD,
    KEY,
    PIPELINE,
    PROJECT,
    connection_string,
    drop_database,
    free_port,
)

from restaurant_ai.core.paths import project_root

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != "win32", reason="Windows services (Task Scheduler)"),
]

SCRIPTS = project_root() / "scripts" / "service"


def powershell(script: str, *args: str, timeout: float = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(SCRIPTS / script),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def tasks_installed() -> str:
    done = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-Command",
            "Get-ScheduledTask -TaskName 'RestaurantMonitor*' -ErrorAction SilentlyContinue"
            " | ForEach-Object TaskName",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return done.stdout.strip()


def test_run_forever_restarts_a_program_that_stops(tmp_path: Path) -> None:
    logs = tmp_path / "log folder"  # a space in the path, as in the project's own
    done = powershell(
        "run_forever.ps1",
        "-Name",
        "probe",
        "-FilePath",
        sys.executable,
        "-ArgumentLine",
        "-c print(40+2);raise(SystemExit(3))",  # works, then fails
        "-WorkingDirectory",
        str(tmp_path),
        "-LogDir",
        str(logs),
        "-RestartDelaySeconds",
        "0",
        "-MaxRestarts",
        "2",
        "-Environment",
        "PYTHONNOUSERSITE=1;RAI_PROBE=yes",
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    log = (logs / "probe.log").read_text(encoding="utf-8-sig", errors="replace")
    assert log.count("42") == 3  # the program's own output, each time
    assert log.count("stopped (exit code 3)") == 3
    assert "restart 1" in log and "restart 2" in log
    assert "not started again (MaxRestarts 2 reached)" in log


def test_install_and_uninstall_dry_runs_change_nothing(tmp_path: Path) -> None:
    before = tasks_installed()
    done = powershell("install_autostart.ps1", "-DryRun", "-Camera", "ipcam")
    if done.returncode != 0 and "no pipeline key" in done.stdout:
        pytest.skip("this machine's server has no user secrets (no pipeline key)")
    assert done.returncode == 0, done.stdout + done.stderr
    out = done.stdout
    assert "dry run: nothing is changed" in out
    assert "Task 'RestaurantMonitor Server'" in out and "Task 'RestaurantMonitor Pipeline'" in out
    assert "camera ipcam, 30 s after" in out
    assert "(values not shown)" in out and "Pipelines:" in out
    assert " = " not in out  # no "Key = value" line from the user secrets
    undo = powershell("uninstall_autostart.ps1", "-DryRun")
    assert undo.returncode == 0, undo.stdout + undo.stderr
    assert "Dry run: nothing was changed." in undo.stdout
    assert tasks_installed() == before  # nothing registered, nothing removed


def test_the_published_server_reads_its_local_settings(tmp_path: Path) -> None:
    if shutil.which("dotnet") is None:
        pytest.skip("the .NET SDK is not installed")
    deploy = tmp_path / "deploy server"
    done = subprocess.run(
        [
            "dotnet",
            "publish",
            str(PROJECT),
            "-c",
            "Release",
            "-o",
            str(deploy),
            "--nologo",
            "-v",
            "quiet",
            "--artifacts-path",
            str(tmp_path / "artifacts"),
        ],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    database = f"RestaurantTest_{os.urandom(8).hex()}"
    port = free_port()
    (deploy / "appsettings.Local.json").write_text(
        json.dumps(
            {
                f"Pipelines:{PIPELINE}:Key": KEY,
                "ConnectionStrings:Restaurant": connection_string(database),
                "Bootstrap:AdminUser": ADMIN,
                "Bootstrap:AdminPassword": ADMIN_PASSWORD,
            }
        ),
        encoding="utf-8",
    )
    env = os.environ | {
        "ASPNETCORE_ENVIRONMENT": "Production",
        "ASPNETCORE_URLS": f"http://127.0.0.1:{port}",
    }
    log = (tmp_path / "server.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        ["dotnet", str(deploy / "RestaurantServer.dll")],
        cwd=deploy,
        env=env,
        stdout=log,
        stderr=log,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 90
        while True:
            assert proc.poll() is None, (tmp_path / "server.log").read_text(encoding="utf-8")
            try:
                if httpx.get(f"{url}/account/login", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "the published server did not start"
            time.sleep(0.3)
        signed_in = httpx.post(
            f"{url}/api/v1/auth/login", json={"user_name": ADMIN, "password": ADMIN_PASSWORD}
        )
        assert signed_in.status_code == 200  # the first admin from the local settings
        batch = {
            "contract": "1.0",
            "pipeline_id": PIPELINE,
            "batch_id": "b",
            "sent_at": "2026-12-11T00:00:00Z",
            "messages": [],
        }
        accepted = httpx.post(
            f"{url}/pipeline/v1/events", json=batch, headers={"Authorization": f"Bearer {KEY}"}
        )
        assert accepted.status_code == 200, (
            accepted.text
        )  # the pipeline key from the local settings
        refused = httpx.post(
            f"{url}/pipeline/v1/events", json=batch, headers={"Authorization": "Bearer wrong"}
        )
        assert refused.status_code == 401
        assert httpx.get(f"{url}/api/dev/pipelines").status_code == 404  # no development routes
    finally:
        proc.terminate()
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        drop_database(database)
