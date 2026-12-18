import http.client
import json
import os
import signal
import ssl
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any, NotRequired, TypedDict
from urllib.parse import urlencode

ACCESS = Path("/run/envoy-kubernetes")
SNAPSHOT = Path("/run/envoy-status/containers.json")
REASONS = {
    "BackOff": "crash_loop",
    "CrashLoopBackOff": "crash_loop",
    "ErrImagePull": "image_pull",
    "ImagePullBackOff": "image_pull",
    "OOMKilled": "out_of_memory",
    "CreateContainerConfigError": "configuration_error",
}


class ContainerStatus(TypedDict):
    name: str
    service: str
    state: str
    health: str | None
    completed: bool
    reason: NotRequired[str]


def containers(pods: list[dict[str, Any]]) -> Iterator[ContainerStatus]:
    for pod in pods:
        name = pod["metadata"]["name"]
        status = pod.get("status", {})
        for init, specs, statuses in (
            (True, "initContainers", "initContainerStatuses"),
            (False, "containers", "containerStatuses"),
        ):
            by_name = {item["name"]: item for item in status.get(statuses, [])}
            for spec in pod["spec"].get(specs, []):
                service = spec["name"]
                item = by_name.get(service, {})
                state = item.get("state", {})
                terminated = state.get("terminated")
                completed = (
                    init
                    and spec.get("restartPolicy") != "Always"
                    and terminated is not None
                    and terminated["exitCode"] == 0
                )
                if "running" in state:
                    phase, health = "running", "healthy" if item.get("ready") else "starting"
                elif terminated is not None:
                    phase, health = "exited", None
                else:
                    phase = "restarting" if item.get("restartCount") else "created"
                    health = "unhealthy" if phase == "restarting" else "starting"
                reason = state.get("waiting", {}).get("reason") or (terminated or {}).get("reason")
                previous = item.get("lastState", {}).get("terminated", {}).get("reason")
                row: ContainerStatus = {
                    "name": name,
                    "service": service,
                    "state": phase,
                    "health": health,
                    "completed": completed,
                }
                diagnostic = REASONS.get(reason or "") or REASONS.get(previous or "")
                if not item.get("ready") and diagnostic is not None:
                    row["reason"] = diagnostic
                yield row


def collect(connection: http.client.HTTPSConnection, route: str) -> list[ContainerStatus]:
    token = (ACCESS / "token").read_text().strip()
    connection.request("GET", route, headers={"Authorization": f"Bearer {token}"})
    response = connection.getresponse()
    if response.status != 200:
        raise OSError(f"Kubernetes API returned HTTP {response.status}")
    return sorted(
        containers(json.load(response)["items"]),
        key=lambda item: (item["service"], item["name"]),
    )


def main() -> None:
    namespace = os.environ["POD_NAMESPACE"]
    query = urlencode({"labelSelector": "app.kubernetes.io/part-of=envoy"})
    route = f"/api/v1/namespaces/{namespace}/pods?{query}"
    context = ssl.create_default_context(cafile=str(ACCESS / "ca.crt"))

    def stop(_signal: int, _frame: FrameType | None) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    while True:
        connection = http.client.HTTPSConnection(
            "kubernetes.default.svc", timeout=5, context=context
        )
        try:
            snapshot = {
                "checked_at": datetime.now(UTC).isoformat(),
                "containers": collect(connection, route),
            }
            temporary = SNAPSHOT.with_suffix(".tmp")
            temporary.write_text(json.dumps(snapshot))
            temporary.replace(SNAPSHOT)
        except (OSError, ValueError, http.client.HTTPException, KeyError) as error:
            print(json.dumps({"event": "snapshot_failed", "reason": type(error).__name__}))
        finally:
            connection.close()
        time.sleep(10)


if __name__ == "__main__":
    main()
