"""Guard: the production backend runs exactly one uvicorn worker (#1210).

``app.job_store.job_store`` keeps every async job (AI review, export,
audiobook, Medium import, bulk fill) in a plain dict inside the worker
process. With two workers the request that submits a job and the request that
streams it can land on different processes, and the stream answers 404 "Job
not found" while the job itself runs to completion. Compose shipped
``--workers 2`` and every async review in the production container hit it.

The store is shared by ten modules, so moving it out of process memory is a
design change of its own. Until that happens, this test keeps the deployment
on one worker: it fails when a compose command or a Dockerfile CMD asks for
more.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE_FILES = ("docker-compose.prod.yml", "docker-compose.yml")
_DOCKERFILE = _REPO_ROOT / "backend" / "Dockerfile"
_WORKERS_FLAG = re.compile(r"--workers[ =](\d+)")


def _backend_command(compose_name: str) -> str:
    """Return the backend service command of a compose file as one string."""
    compose = yaml.safe_load((_REPO_ROOT / compose_name).read_text(encoding="utf-8"))
    command = compose["services"]["backend"].get("command", "")
    return " ".join(command) if isinstance(command, list) else str(command)


def _requested_workers(command: str) -> int:
    """Return the worker count a command line asks for; uvicorn defaults to one."""
    match = _WORKERS_FLAG.search(command)
    return int(match.group(1)) if match else 1


def test_prod_compose_backend_runs_one_worker():
    """The shipped production compose file must not start more than one worker."""
    assert _requested_workers(_backend_command("docker-compose.prod.yml")) == 1


def test_every_existing_compose_file_runs_one_worker():
    """No compose variant may reintroduce a second worker."""
    existing = [name for name in _COMPOSE_FILES if (_REPO_ROOT / name).exists()]
    assert "docker-compose.prod.yml" in existing
    for name in existing:
        assert _requested_workers(_backend_command(name)) == 1, name


def test_dockerfile_cmd_runs_one_worker():
    """The image default must not start more than one worker either."""
    cmd_lines = [
        line
        for line in _DOCKERFILE.read_text(encoding="utf-8").splitlines()
        if line.startswith("CMD")
    ]
    assert cmd_lines, "backend/Dockerfile has no CMD line"
    assert all(_requested_workers(line) == 1 for line in cmd_lines)


def test_worker_flag_parser_reads_both_spellings():
    """The guard itself must see `--workers 4` and `--workers=4`, not only the default."""
    assert _requested_workers("uvicorn app.main:app --workers 4") == 4
    assert _requested_workers("uvicorn app.main:app --workers=3 --port 8000") == 3
    assert _requested_workers("uvicorn app.main:app --port 8000") == 1
