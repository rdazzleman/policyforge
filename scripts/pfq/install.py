"""Installs `pfq` as one file (issue 734).

    python scripts/pfq/install.py                 # to C:\\policyforge-local\\bin
    python scripts/pfq/install.py --to <dir>

A zipapp of this package and `stray_processes.py`, whose first line names the python
that ran this, so every session runs one copy and the stray rules stay in one file.
`pfq.cmd` beside it is for PowerShell, which can't run an extensionless file, and
`stray_processes.py` beside it is that same source, for reading the sweep by hand, so
the two instruments keep one rule set. Each is written beside its target and moved
into place: a client reading the old file at that moment goes on with the old file.
Nothing else in the directory is touched.
A daemon already running keeps its old code until `pfq daemon --stop`.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import zipapp
from pathlib import Path, PurePosixPath

SCRIPTS = Path(__file__).resolve().parents[1]

DEFAULT_TARGET = Path(r"C:\policyforge-local\bin")


def _carried(path: Path) -> bool:
    parts = PurePosixPath(path.as_posix()).parts
    if parts[0] == "stray_processes.py":
        return True
    if parts[0] != "pfq" or "__pycache__" in parts:
        return False
    return path.suffix == ".py" or len(parts) == 1


def install(target: Path, interpreter: str | None = None) -> Path:
    """Writes the three files into `target`, and returns the zipapp's path."""
    target.mkdir(parents=True, exist_ok=True)
    python = (interpreter or sys.executable).replace("\\", "/")
    app = target / "pfq"
    fresh = target / "pfq.new"
    zipapp.create_archive(SCRIPTS, fresh, interpreter=python, main="pfq.cli:entry", filter=_carried)
    os.replace(fresh, app)
    windows_python = python.replace("/", "\\")
    command = target / "pfq.cmd.new"
    command.write_bytes(f'@"{windows_python}" "%~dp0pfq" %*\r\n'.encode())
    os.replace(command, target / "pfq.cmd")
    sweep = target / "stray_processes.py.new"
    shutil.copyfile(SCRIPTS / "stray_processes.py", sweep)
    os.replace(sweep, target / "stray_processes.py")
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--to", type=Path, default=DEFAULT_TARGET, help="the directory")
    args = parser.parse_args(argv)
    print(f"installed {install(args.to)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
