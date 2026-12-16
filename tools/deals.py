#!/usr/bin/env python3
# Deprecated: use `stockdesk deals ...`. Kept so every tool has the same `python tools/<tool>.py` shim.
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))  # a repo checkout without pip install
from stockdesk.cli import main  # noqa: E402

sys.exit(main(["deals", *sys.argv[1:]]))
