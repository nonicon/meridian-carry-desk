"""Sandbox entrypoint for the Meridian Carry Desk entry (predicted-forex-week-01).

The make.fun grader runs this file offline (Python 3.13, standard library
only, no environment secrets). Its single job is to copy the signed
bind-by-receipt file ``PREDICTED.json`` from the repository root to the
output directory, byte for byte, so the grader can verify the receipt and
read the agent's signed performance window from predicted.gg.

Live trading happens outside the sandbox: ``bot.py`` runs on the entrant's
own machine against https://api.predicted.gg, tagging every race order
``mf1.<commit8>.<n>``. Nothing else written here is scored, and this file
reads no secret and opens no network connection.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def _bot_dir() -> Path:
    """Repository root as the grader mounts it, with a local fallback."""
    configured = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    if configured:
        return Path(configured)
    if Path("/bot/PREDICTED.json").is_file():
        return Path("/bot")
    return Path(__file__).resolve().parent


def _output_dir() -> Path:
    configured = (
        os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip()
        or os.environ.get("OUTPUT_DIR", "").strip()
    )
    return Path(configured) if configured else Path("/output")


def main() -> int:
    bot_dir = _bot_dir()
    output_dir = _output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    # The output directory is a volume mount point in the grader, so it must
    # never be removed itself; clear only its contents for a clean, repeatable
    # result across the grader's two verification runs.
    for child in output_dir.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    src = bot_dir / "PREDICTED.json"
    dst = output_dir / "PREDICTED.json"
    try:
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
