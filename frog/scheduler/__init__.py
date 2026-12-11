"""Operating-system schedulers that start FROG's background runs."""

from __future__ import annotations

import sys

from frog.scheduler.windows import WindowsTaskScheduler


def default_scheduler() -> WindowsTaskScheduler | None:
    """The scheduler of this computer, or None where none is supported yet."""
    if sys.platform == "win32":
        return WindowsTaskScheduler()
    return None
