import os
import subprocess
import sys
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

import pytest


def test_cli_controls_miniapp_and_keeps_bot_running(tmp_path, unused_tcp_port):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>Envoy Mini App</html>")
    config = tmp_path / "envoy.toml"
    local_settings = f'miniapp_port = {unused_tcp_port}\nminiapp_static = "static"\n'
    config.write_text(local_settings + 'miniapp_url = "https://example.org/app/"\n')
    env = {name: value for name, value in os.environ.items() if not name.startswith("ENVOY_")}
    env.update(
        ENVOY_AGENT_KEY="a1" * 32,
        ENVOY_MASTER_KEY="b1" * 32,
        ENVOY_CAILA_API_KEY="test-key",
        ENVOY_BOT_TOKEN="123456:example-token",
    )
    http = build_opener(ProxyHandler({}))

    def cli(*args):
        result = subprocess.run(
            [sys.executable, "-m", "envoy", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=40,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    def page():
        with http.open(f"http://127.0.0.1:{unused_tcp_port}/app/", timeout=1) as response:
            return response.read()

    def wait_for_page():
        deadline = monotonic() + 10
        while True:
            try:
                return page()
            except URLError:
                if monotonic() >= deadline:
                    raise
                sleep(0.05)

    try:
        cli("up", "bot")
        assert b"Envoy Mini App" in wait_for_page()
        miniapp_status = cli("status", "miniapp", "url")
        assert f"http://127.0.0.1:{unused_tcp_port}/app/" in miniapp_status
        assert "HTTP 200" in miniapp_status
        assert "Bot link: https://example.org/app/" in miniapp_status
        assert "HTTPS URL" in miniapp_status

        cli("stop", "miniapp")
        with pytest.raises(URLError):
            page()
        assert "Bot: running" in cli("status")

        cli("up", "miniapp")
        assert b"Envoy Mini App" in wait_for_page()
        status = cli("status", "bot")
        cli("up", "miniapp")
        assert cli("status", "bot") == status

        config.write_text(local_settings + 'miniapp_url = "https://new.example.org/app/"\n')
        miniapp_status = cli("status", "miniapp", "url")
        assert "Bot link: https://example.org/app/" in miniapp_status
        assert "Configured public URL: https://new.example.org/app/" in miniapp_status
        assert "restart miniapp" in miniapp_status

        cli("restart", "miniapp")
        assert cli("status", "bot") != status
        assert b"Envoy Mini App" in wait_for_page()
        assert "Bot link: https://new.example.org/app/" in cli("status", "miniapp", "url")
        assert cli("logs", "miniapp") == cli("logs", "bot")
    finally:
        cli("stop", "all")
