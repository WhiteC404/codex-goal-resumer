"""Module entrypoint for `python -m codex_goal_resumer`."""

import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
