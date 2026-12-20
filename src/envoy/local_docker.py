import json
import os
import subprocess
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import structlog

from envoy.app.system_status import SNAPSHOT, ContainerSnapshot

logger = structlog.get_logger()

STATES = {"created", "running", "paused", "restarting", "exited", "dead", "removing"}
HEALTH_SUFFIXES = {
    " (healthy)": "healthy",
    " (unhealthy)": "unhealthy",
    " (health: starting)": "starting",
}
ROW_FORMAT = (
    '[{{json .Names}},{{json (.Label "com.docker.compose.project")}},'
    '{{json (.Label "com.docker.compose.service")}},{{json (.Label "com.docker.compose.oneoff")}},'
    "{{json .State}},{{json .Status}}]"
)


def compose_project(directory: Path, component: str) -> str:
    return f"envoy-{component}-{sha256(os.fsencode(directory)).hexdigest()[:16]}"


def local_docker_snapshot(directory: Path) -> ContainerSnapshot | None:
    logs_project = compose_project(directory, "logs")
    projects = {
        compose_project(directory, "db"),
        compose_project(directory, "redis"),
        logs_project,
        f"{logs_project}-grafana",
    }
    try:
        output = subprocess.run(
            [
                "docker",
                "ps",
                "--all",
                "--filter",
                "label=com.docker.compose.project",
                "--format",
                ROW_FORMAT,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            timeout=3,
            check=True,
        ).stdout
        rows = []
        for line in output.splitlines():
            name, project, service, oneoff, state, status = json.loads(line)
            if project not in projects or not service or oneoff.lower() == "true":
                continue
            rows.append(
                {
                    "name": name,
                    "service": service,
                    "state": state if state in STATES else "unknown",
                    "health": next(
                        (
                            value
                            for suffix, value in HEALTH_SUFFIXES.items()
                            if status.endswith(suffix)
                        ),
                        None,
                    ),
                    "completed": False,
                }
            )
        return SNAPSHOT.validate_python(
            {
                "checked_at": datetime.now(UTC),
                "containers": sorted(rows, key=lambda row: (str(row["service"]), str(row["name"]))),
            }
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        logger.info("local_docker_status_failed", reason=type(error).__name__)
        return None
