#!/usr/bin/env python3
"""Plan or explicitly execute a capped hosted sound-effect authoring batch."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.hosted_ambience import main

if __name__ == '__main__':
    raise SystemExit(main())
