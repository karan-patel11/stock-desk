#!/usr/bin/env python3
# Deprecated: use `stockdesk move ...`. This shim keeps `python tools/move.py ...` from older docs working.
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))  # a repo checkout without pip install
from stockdesk.cli import main  # noqa: E402

sys.exit(main(["move", *sys.argv[1:]]))
