"""Check the Spin backup shell commands without a live database or cluster."""

import os
import subprocess
import time
from pathlib import Path

import pytest
import yaml

OPERATIONS = Path(__file__).resolve().parents[3] / "deploy/spin/operations"
TODAY = "simboard-dev-2026-12-17"


def test_backup_publishes_completion_and_prunes_only_expired_daily_files(
    tmp_path: Path,
) -> None:
    for name in (
        "simboard-dev-2026-11-01.dump",
        "simboard-dev-2026-11-01.ok",
        "simboard-dev-2026-12-16.dump",
        "restore-verified.dump",
    ):
        (tmp_path / name).write_text("archive")
    expired = time.time() - 31 * 86400
    for path in tmp_path.glob("*2026-11-01.*"):
        os.utime(path, (expired, expired))
    os.utime(tmp_path / "restore-verified.dump", (expired, expired))
    env = _backup_env(tmp_path)

    backup = _run_backup(env)

    assert backup.returncode == 0, backup.stderr
    assert _check(tmp_path, env) == 0
    assert not list(tmp_path.glob("*2026-11-01.*"))
    assert (tmp_path / "simboard-dev-2026-12-16.dump").is_file()
    assert (tmp_path / "restore-verified.dump").is_file()
    assert (tmp_path / f"{TODAY}.dump").stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob(f".{TODAY}.*"))


@pytest.mark.parametrize("failed_command", ["pg_dump", "pg_restore", "find"])
def test_failed_backup_does_not_report_completion(
    tmp_path: Path, failed_command: str
) -> None:
    env = _backup_env(tmp_path)
    (tmp_path / "bin" / failed_command).write_text("#!/bin/sh\nexit 1\n")

    assert _run_backup(env).returncode != 0
    assert _check(tmp_path, env) == 1
    assert not (tmp_path / f"{TODAY}.ok").exists()
    assert not list(tmp_path.glob(f".{TODAY}.*"))
    if failed_command != "find":
        assert not (tmp_path / f"{TODAY}.dump").exists()


def test_checker_rejects_a_missed_backup_even_with_an_older_archive(
    tmp_path: Path,
) -> None:
    (tmp_path / "simboard-dev-2026-12-16.dump").write_text("archive")
    (tmp_path / "simboard-dev-2026-12-16.ok").touch()
    (tmp_path / f"{TODAY}.ok").touch()

    assert _check(tmp_path, _backup_env(tmp_path)) == 1


def test_directory_at_dump_path_is_not_a_completed_backup(tmp_path: Path) -> None:
    dump_path = tmp_path / f"{TODAY}.dump"
    dump_path.mkdir()
    marker = tmp_path / f"{TODAY}.ok"
    marker.touch()
    env = _backup_env(tmp_path)

    assert _check(tmp_path, env) == 1
    assert _run_backup(env).returncode != 0
    assert not marker.exists()
    assert not list(dump_path.iterdir())


def _backup_env(root: Path) -> dict[str, str]:
    bin_dir = root / "bin"
    bin_dir.mkdir()
    for name, script in {
        "date": "echo 2026-12-17",
        "pg_dump": 'echo archive > "$4"',
        "pg_restore": 'test -s "$2"',
        "find": 'exec /usr/bin/find "$@"',
    }.items():
        path = bin_dir / name
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(0o755)

    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "BACKUP_DIR": str(root),
        "PGDATABASE": "test-db",
        "PGUSER": "test-user",
        "PGPASSWORD": "not-a-real-password",
    }


def _run_backup(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    manifest = yaml.safe_load((OPERATIONS / "postgres-backup.yaml").read_text())
    container = manifest["spec"]["jobTemplate"]["spec"]["template"]["spec"][
        "containers"
    ][0]

    return subprocess.run(
        [*container["command"], *container["args"]],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _check(root: Path, env: dict[str, str]) -> int:
    return subprocess.run(
        ["sh", OPERATIONS / "check-postgres-backup.sh", root],
        env=env,
        capture_output=True,
        check=False,
    ).returncode
