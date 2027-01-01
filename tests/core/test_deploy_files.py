"""The shipped deployment files: one beat, a backup service, the client address from
the proxy, a request timeout that matches nginx, and backup scripts that work."""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BACKUP = ROOT / "docker" / "backup"


def _compose() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((ROOT / "docker-compose.full.yml").read_text())
    return data


def test_beat_runs_once_and_workers_can_scale() -> None:
    services = _compose()["services"]
    worker = services["worker"]["command"]
    assert "-B" not in worker
    assert "--beat" not in worker
    beat = services["beat"]
    assert "beat" in beat["command"]
    assert beat["deploy"]["replicas"] == 1


def test_api_believes_only_the_compose_network() -> None:
    c = _compose()
    subnet = c["networks"]["default"]["ipam"]["config"][0]["subnet"]
    assert c["x-api-env"]["FORWARDED_ALLOW_IPS"] == subnet
    assert "*" not in subnet


def test_gunicorn_waits_as_long_as_nginx() -> None:
    text = (ROOT / "docker" / "Dockerfile").read_text()
    assert "GUNICORN_TIMEOUT=120" in text
    assert "--timeout ${GUNICORN_TIMEOUT}" in text
    assert '--forwarded-allow-ips \\"${FORWARDED_ALLOW_IPS}\\"' in text


def test_backup_service_is_there() -> None:
    backup = _compose()["services"]["backup"]
    env = backup["environment"]
    assert env["BACKUP_S3_BUCKET"] == "${BACKUP_S3_BUCKET:-}"  # off unless set
    assert "appdata:/srv/data:ro" in backup["volumes"]
    assert "backups" in _compose()["volumes"]


@pytest.mark.parametrize("script", ["backup-once.sh", "backup-loop.sh", "restore.sh", "drill.sh"])
def test_backup_scripts_parse(script: str) -> None:
    subprocess.run(["bash", "-n", str(BACKUP / script)], check=True)  # noqa: S603, S607


@pytest.mark.skipif(
    not os.environ.get("SKOOLHAUS_BACKUP_DRILL") or not shutil.which("pg_dump"),
    reason="set SKOOLHAUS_BACKUP_DRILL=1 and PGHOST/PGUSER/PGPASSWORD for a superuser",
)
def test_backup_and_restore_drill(tmp_path: Path) -> None:
    """A real backup of PGDATABASE, then the drill restores it into a scratch database,
    checks it and drops it."""
    files = tmp_path / "data" / "files" / "org"
    files.mkdir(parents=True)
    (files / "one.bin").write_bytes(b"x" * 100)
    env = {
        **os.environ,
        "BACKUP_DIR": str(tmp_path / "backups"),
        "FILES_DIR": str(tmp_path / "data" / "files"),
    }
    subprocess.run([str(BACKUP / "backup-once.sh")], check=True, env=env)  # noqa: S603
    out = subprocess.run(  # noqa: S603
        [str(BACKUP / "drill.sh")], check=True, env=env, capture_output=True, text=True
    ).stdout
    assert "[drill] OK" in out
    assert "files archive unpacked: 1 files" in out
