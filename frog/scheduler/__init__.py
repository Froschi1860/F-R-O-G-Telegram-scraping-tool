"""Operating-system schedulers that start FROG's background runs."""

from __future__ import annotations

import os

from frog.scheduler.windows import WindowsTaskScheduler


def default_scheduler() -> WindowsTaskScheduler | None:
    """The scheduler of this computer, or None where none is supported yet."""
    # os.name instead of sys.platform: mypy would mark one branch unreachable
    # on every platform (strict mode, warn_unreachable).
    if os.name == "nt":
        return WindowsTaskScheduler()
    return None
