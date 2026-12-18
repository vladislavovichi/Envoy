import json
import os
import socket
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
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
RESTART_INTERVAL = timedelta(minutes=5)


class DockerConnection(HTTPConnection):
    def connect(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(self.timeout)
            connection.connect("/var/run/docker.sock")
            self.sock = connection.dup()


def docker_request(method: str, path: str, *, timeout: int = 3):
    client = DockerConnection("localhost", timeout=timeout)
    try:
        client.request(method, path)
        with client.getresponse() as response:
            if response.status == 204:
                return None
            if response.status != 200:
                raise HTTPException(f"Docker returned HTTP {response.status}")
            return json.load(response)
    finally:
        client.close()


def containers(project: str) -> tuple[list[dict[str, object]], list[tuple[str, str]]]:
    filters = {"label": [f"com.docker.compose.project={project}"]}
    query = urlencode({"all": "1", "filters": json.dumps(filters)})
    rows = docker_request("GET", f"/containers/json?{query}")
    result = []
    unhealthy = []
    for row in rows:
        labels = row["Labels"]
        service = labels.get("com.docker.compose.service")
        if not service or labels.get("com.docker.compose.oneoff", "").lower() == "true":
            continue
        state = row["State"]
        status = row["Status"]
        health = next(
            (health for suffix, health in HEALTH_SUFFIXES.items() if status.endswith(suffix)),
            None,
        )
        if (
            service != "migrate"
            and state == "running"
            and health == "unhealthy"
            and labels.get("envoy.autoheal") == "true"
        ):
            unhealthy.append((service, row["Id"]))
        result.append(
            {
                "name": row["Names"][0].removeprefix("/"),
                "service": service,
                "state": state if state in STATES else "unknown",
                "health": health,
                "completed": service == "migrate"
                and state == "exited"
                and status.startswith("Exited (0)"),
            }
        )
    return sorted(result, key=lambda row: (str(row["service"]), str(row["name"]))), unhealthy


def heal(
    candidates: list[tuple[str, str]],
    attempted: dict[str, datetime],
) -> None:
    for service, container in candidates:
        now = datetime.now(UTC)
        if service in attempted and now - attempted[service] < RESTART_INTERVAL:
            continue
        try:
            state = docker_request("GET", f"/containers/{container}/json")["State"]
            if state["Status"] != "running" or state["Health"]["Status"] != "unhealthy":
                continue
            if now - datetime.fromisoformat(state["StartedAt"]) < RESTART_INTERVAL:
                continue
            attempted[service] = now
            docker_request("POST", f"/containers/{container}/restart", timeout=100)
        except (OSError, ValueError, HTTPException, KeyError, TypeError) as error:
            print(f"Autoheal failed for {service}: {error}", flush=True)
            continue
        print(f"Autoheal restarted {service}", flush=True)
        return


def run() -> None:
    project = os.environ["COMPOSE_PROJECT_NAME"]
    target = DIRECTORY / "containers.json"
    temporary = DIRECTORY / "containers.tmp"
    attempted: dict[str, datetime] = {}
    pending: Future[None] | None = None
    with ThreadPoolExecutor(max_workers=1) as executor:
        while True:
            try:
                rows, unhealthy = containers(project)
                temporary.write_text(
                    json.dumps({"checked_at": datetime.now(UTC).isoformat(), "containers": rows})
                )
                temporary.replace(target)
                if unhealthy and (pending is None or pending.done()):
                    pending = executor.submit(heal, unhealthy, attempted)
            except (OSError, ValueError, HTTPException, KeyError, TypeError, IndexError) as error:
                target.unlink(missing_ok=True)
                print(f"Container snapshot failed: {type(error).__name__}", flush=True)
            time.sleep(10)


if __name__ == "__main__":
    run()
