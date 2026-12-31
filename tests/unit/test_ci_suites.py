import shlex
from collections import Counter
from pathlib import Path

import yaml


def test_ci_runs_each_python_test_file_once() -> None:
    workflow = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())
    suites = workflow["jobs"]["pytest"]["strategy"]["matrix"]["include"]
    assert len({suite["suite"] for suite in suites}) == len(suites)
    selected: Counter[Path] = Counter()
    files = set(Path("tests").rglob("test_*.py")) | set(Path("tests").rglob("*_test.py"))
    for suite in suites:
        args = shlex.split(suite["args"])
        roots = [Path(arg) for arg in args if not arg.startswith("--")] or [Path("tests")]
        ignored = [
            Path(arg.removeprefix("--ignore=")) for arg in args if arg.startswith("--ignore=")
        ]
        assert all(path.exists() for path in roots + ignored)
        for root in roots:
            selected.update(
                path
                for path in files
                if path.is_relative_to(root)
                and not any(path.is_relative_to(skip) for skip in ignored)
            )
    assert selected == Counter(files)
