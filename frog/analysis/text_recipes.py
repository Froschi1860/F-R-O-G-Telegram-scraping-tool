"""Text-analysis recipes (R and Python scripts) shipped with every export."""

from __future__ import annotations

import shutil
from pathlib import Path

RECIPES_DIR = Path(__file__).resolve().parent / "recipes"
_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "results")


def copy_recipes(target: str | Path) -> Path:
    """Copy the recipes into ``target`` (created; existing files replaced)."""
    destination = Path(target)
    shutil.copytree(RECIPES_DIR, destination, ignore=_IGNORE, dirs_exist_ok=True)
    return destination
