import sys

from envoy.cli import app

if __name__ == "__main__":
    app(["run"] if len(sys.argv) == 1 else None)
