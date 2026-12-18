import tomllib
from http.client import HTTPConnection
from pathlib import Path


def check(host: str, port: int, path: str) -> None:
    local = {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(host, host)
    connection = HTTPConnection(local, port, timeout=2)
    try:
        connection.request("GET", path)
        if connection.getresponse().status != 200:
            raise SystemExit(1)
    finally:
        connection.close()


if __name__ == "__main__":
    config = tomllib.loads(Path("/app/envoy.toml").read_text())
    check(config.get("metrics_host", "127.0.0.1"), config.get("metrics_port", 9108), "/livez")
    if "miniapp_port" in config:
        check(config.get("miniapp_host", "127.0.0.1"), config["miniapp_port"], "/app/")
