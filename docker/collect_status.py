import json
import os
import socket
import time
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlencode

DIRECTORY = Path("/run/envoy-status")
STATES = {"created", "running", "paused", "restarting", "exited", "dead", "removing"}
HEALTH_SUFFIXES = {
    " (healthy)": "healthy",
    " (unhealthy)": "unhealthy",
    " (health: starting)": "starting",
}


class DockerConnection(HTTPConnection):
    def connect(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(self.timeout)
            connection.connect("/var/run/docker.sock")
            self.sock = connection.dup()


def containers(project: str) -> list[dict[str, object]]:
    filters = {"label": [f"com.docker.compose.project={project}"]}
    query = urlencode({"all": "1", "filters": json.dumps(filters)})
    client = DockerConnection("localhost", timeout=3)
    try:
        client.request("GET", f"/containers/json?{query}")
        with client.getresponse() as response:
            if response.status != 200:
                raise HTTPException(f"Docker returned HTTP {response.status}")
            rows = json.load(response)
    finally:
        client.close()

    result = []
    for row in rows:
        labels = row["Labels"]
        service = labels.get("com.docker.compose.service")
        if not service or labels.get("com.docker.compose.oneoff", "").lower() == "true":
            continue
        state = row["State"]
        status = row["Status"]
        result.append(
            {
                "name": row["Names"][0].removeprefix("/"),
                "service": service,
                "state": state if state in STATES else "unknown",
                "health": next(
                    (
                        health
                        for suffix, health in HEALTH_SUFFIXES.items()
                        if status.endswith(suffix)
                    ),
                    None,
                ),
                "completed": service == "migrate"
                and state == "exited"
                and status.startswith("Exited (0)"),
            }
        )
    return sorted(result, key=lambda row: (str(row["service"]), str(row["name"])))


def run() -> None:
    project = os.environ["COMPOSE_PROJECT_NAME"]
    target = DIRECTORY / "containers.json"
    temporary = DIRECTORY / "containers.tmp"
    while True:
        try:
            rows = containers(project)
            temporary.write_text(
                json.dumps({"checked_at": datetime.now(UTC).isoformat(), "containers": rows})
            )
            temporary.replace(target)
        except (OSError, ValueError, HTTPException, KeyError, TypeError, IndexError) as error:
            target.unlink(missing_ok=True)
            print(f"Container snapshot failed: {type(error).__name__}", flush=True)
        time.sleep(10)


if __name__ == "__main__":
    run()
