"""Entry point for hosts that load one file by path, such as Vercel.

app/main.py uses relative imports, so it only loads as the module app.main. This file
imports it by that name, whatever name the host gives this file.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.main import app  # noqa: E402

__all__ = ["app"]
