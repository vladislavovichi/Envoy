import os
import sys
from pathlib import Path

import typer

from envoy import kubernetes

KUBE_CONTEXT = {
    "allow_extra_args": True,
    "ignore_unknown_options": True,
    "help_option_names": [],
}


def kube(ctx: typer.Context) -> None:
    """Manage Envoy in Kubernetes. Run envoy kube --help for commands."""
    script = Path(kubernetes.__file__).with_name("envoy-kube.sh")
    env = os.environ.copy()
    env.setdefault("ENVOY_KUBE_PYTHON", sys.executable)
    try:
        os.execvpe("bash", ["bash", str(script), *ctx.args], env)
    except OSError as exc:
        typer.echo(f"Could not run Kubernetes commands: {exc}", err=True)
        raise typer.Exit(1) from None
