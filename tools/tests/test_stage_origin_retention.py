# SPDX-License-Identifier: CC-BY-NC-4.0
# Copyright (c) 2026 sol pbc

"""Falsification tests for stage-origin.sh revision retention."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT / "site" / "reader" / "stage-origin.sh"

R1 = "1" * 40
R2 = "2" * 40
R3 = "3" * 40
R4 = "4" * 40
R5 = "5" * 40


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _setup_env(
    tmp_path: Path,
    revs: list[str],
    *,
    curl_exit: int = 0,
    curl_body: str = "",
    nginx_exit: int = 0,
    docker_ps_exit: int = 0,
    extra_env: dict[str, str] | None = None,
) -> tuple[dict[str, str], Path, Path, Path]:
    releases = tmp_path / "releases"
    canned = tmp_path / "canned"
    bin_dir = tmp_path / "bin"
    log_file = tmp_path / "calls.log"
    releases.mkdir()
    canned.mkdir()
    bin_dir.mkdir()

    for idx, rev in enumerate(revs):
        conf = releases / f"{rev}.conf"
        conf.write_text(f"# {rev}\n", encoding="utf-8")
        mtime = 1700000000 + idx * 100
        os.utime(conf, (mtime, mtime))
        canned_dir = canned / rev
        canned_dir.mkdir()
        (canned_dir / "routes.tsv").write_text("", encoding="utf-8")

    containers = "\n".join(f"william-reader-{r}" for r in revs)
    images = "\n".join(f"william-reader:{r}" for r in revs)

    _write_exec(
        bin_dir / "curl",
        f"""#!/usr/bin/env bash
echo "curl $*" >> "{log_file}"
if [[ {curl_exit} -ne 0 ]]; then
    exit {curl_exit}
fi
printf '%s' '{curl_body}'
""",
    )
    _write_exec(
        bin_dir / "nginx",
        f"""#!/usr/bin/env bash
echo "nginx $*" >> "{log_file}"
exit {nginx_exit}
""",
    )
    _write_exec(
        bin_dir / "systemctl",
        f"""#!/usr/bin/env bash
echo "systemctl $*" >> "{log_file}"
exit 0
""",
    )
    _write_exec(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
echo "docker $*" >> "{log_file}"
case "$1 $2" in
    "ps -a")
        if [[ {docker_ps_exit} -ne 0 ]]; then exit {docker_ps_exit}; fi
        printf '%s\\n' "{containers}"
        ;;
    "images --format")
        printf '%s\\n' "{images}"
        ;;
    "container inspect"|"image inspect")
        exit 0
        ;;
    *)
        exit 0
        ;;
esac
""",
    )

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["WILLIAM_RELEASES_DIR"] = str(releases)
    env["WILLIAM_CANNED_DIR"] = str(canned)
    env["WILLIAM_LIVE_RELEASE_URL"] = "https://example.invalid/.well-known/journal-release"
    if extra_env:
        env.update(extra_env)
    return env, releases, canned, log_file


def _run_prune(env: dict[str, str], current_rev: str, keep: int = 3) -> subprocess.CompletedProcess[str]:
    cmd = f'WILLIAM_STAGE_LIB_ONLY=1 source "{SCRIPT}" && prune_old_revisions "{current_rev}" "{keep}"'
    return subprocess.run(["bash", "-euo", "pipefail", "-c", cmd], env=env, text=True, capture_output=True)


def test_preserves_older_live_revision_and_retires_excess(tmp_path: Path) -> None:
    env, releases, canned, log_file = _setup_env(
        tmp_path,
        [R1, R2, R3, R4, R5],
        curl_body=f'{{"revision":"{R1}"}}',
    )
    res = _run_prune(env, R5, keep=3)
    assert res.returncode == 0, res.stderr

    # Must keep current (R5), older live production (R1), and newest remaining (R4).
    for kept in (R5, R1, R4):
        assert (releases / f"{kept}.conf").exists()
        assert (canned / kept).exists()
    # Must retire R2 and R3.
    for retired in (R2, R3):
        assert not (releases / f"{retired}.conf").exists()
        assert not (canned / retired).exists()

    calls = log_file.read_text(encoding="utf-8")
    assert f"docker rm -f william-reader-{R2}" in calls
    assert f"docker rm -f william-reader-{R3}" in calls
    assert f"docker rmi william-reader:{R2}" in calls
    assert f"docker rmi william-reader:{R3}" in calls
    assert f"docker rm -f william-reader-{R1}" not in calls
    assert "docker builder prune -af --max-used-space=2GB" in calls


@pytest.mark.parametrize(
    ("curl_exit", "curl_body"),
    [
        (22, ""),
        (0, "not-json"),
        (0, '{"revision": 12345}'),
        (0, '{"revision": "not-a-sha"}'),
    ],
)
def test_unreachable_or_invalid_live_probe_fails_closed(
    tmp_path: Path, curl_exit: int, curl_body: str
) -> None:
    env, releases, canned, log_file = _setup_env(
        tmp_path,
        [R1, R2, R3, R4, R5],
        curl_exit=curl_exit,
        curl_body=curl_body,
    )
    res = _run_prune(env, R5, keep=3)
    assert res.returncode == 0
    assert "skipping old revision retirement" in res.stderr

    for rev in (R1, R2, R3, R4, R5):
        assert (releases / f"{rev}.conf").exists()
        assert (canned / rev).exists()
    calls = log_file.read_text(encoding="utf-8")
    assert "docker rm -f" not in calls
    assert "docker rmi" not in calls
    assert "docker builder prune -af --max-used-space=2GB" in calls


def test_empty_live_url_explicitly_opts_out(tmp_path: Path) -> None:
    env, releases, canned, log_file = _setup_env(
        tmp_path,
        [R1, R2, R3, R4],
        curl_exit=22,
        extra_env={"WILLIAM_LIVE_RELEASE_URL": ""},
    )
    res = _run_prune(env, R4, keep=2)
    assert res.returncode == 0, res.stderr

    assert (releases / f"{R4}.conf").exists()
    assert (releases / f"{R3}.conf").exists()
    assert not (releases / f"{R1}.conf").exists()
    assert not (releases / f"{R2}.conf").exists()
    assert "curl " not in log_file.read_text(encoding="utf-8")


def test_failed_nginx_test_restores_routes_and_deletes_nothing(tmp_path: Path) -> None:
    env, releases, canned, log_file = _setup_env(
        tmp_path,
        [R1, R2, R3, R4],
        curl_body=f'{{"revision":"{R4}"}}',
        nginx_exit=1,
    )
    res = _run_prune(env, R4, keep=2)
    assert res.returncode == 1
    assert "routes restored" in res.stderr

    for rev in (R1, R2, R3, R4):
        assert (releases / f"{rev}.conf").exists()
        assert (canned / rev).exists()
    calls = log_file.read_text(encoding="utf-8")
    assert "systemctl reload nginx" not in calls
    assert "docker rm -f" not in calls
    assert "docker rmi" not in calls


def test_discovery_failure_aborts_before_pruning(tmp_path: Path) -> None:
    env, releases, canned, log_file = _setup_env(
        tmp_path,
        [R1, R2, R3, R4],
        curl_body=f'{{"revision":"{R4}"}}',
        docker_ps_exit=1,
    )
    res = _run_prune(env, R4, keep=2)
    assert res.returncode != 0
    for rev in (R1, R2, R3, R4):
        assert (releases / f"{rev}.conf").exists()
        assert (canned / rev).exists()
    assert "docker rm -f" not in log_file.read_text(encoding="utf-8")


def test_missing_current_route_refuses_to_prune(tmp_path: Path) -> None:
    env, releases, canned, log_file = _setup_env(
        tmp_path,
        [R1, R2, R3],
        curl_body=f'{{"revision":"{R3}"}}',
    )
    res = _run_prune(env, R4, keep=2)
    assert res.returncode == 1
    assert "Refusing to prune" in res.stderr
    for rev in (R1, R2, R3):
        assert (releases / f"{rev}.conf").exists()
    assert "docker rm -f" not in log_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("bad_value", ["0", "1", "08", "-2", "abc", ""])
def test_invalid_keep_revisions_rejected_upfront(bad_value: str) -> None:
    env = os.environ.copy()
    env["WILLIAM_KEEP_REVISIONS"] = bad_value
    res = subprocess.run(
        ["bash", str(SCRIPT), R1],
        env=env,
        text=True,
        capture_output=True,
    )
    assert res.returncode == 2
    assert "WILLIAM_KEEP_REVISIONS" in res.stderr
