#!/usr/bin/env python3
"""Compare local ambience artifacts using deterministic audio measurements."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.audio_review import main

if __name__ == "__main__":
    raise SystemExit(main())
