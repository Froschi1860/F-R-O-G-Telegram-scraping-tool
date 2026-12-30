"""One collection at a time per installation (GUI and background runs).

Both the GUI and background runs open the same Telegram session files and
database. A lock file is locked with the operating system's file locking
(``msvcrt`` on Windows, ``fcntl`` elsewhere): the lock disappears
automatically when the process ends, so a crash never leaves a stale lock.

Who holds the lock is written to a separate ``.info`` file: on Windows a
locked byte range cannot be read by other handles, not even to show a name.
"""

from __future__ import annotations

import os
import sys
import threading
from typing import IO


class RunLock:
    def __init__(self, path: str) -> None:
        self._path = path
        self._info_path = path + ".info"
        self._handle: IO[bytes] | None = None
        self._mutex = threading.Lock()
        self.holder: str | None = None

    def acquire(self, holder: str) -> bool:
        """Try to take the lock without waiting; True if this process holds it."""
        with self._mutex:
            if self._handle is not None:
                return False
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            handle = open(self._path, "a+b")
            try:
                _lock(handle)
            except OSError:
                handle.close()
                return False
            with open(self._info_path, "w", encoding="utf-8") as info:
                info.write(f"{holder} (process {os.getpid()})")
            self._handle = handle
            self.holder = holder
            return True

    def release(self) -> None:
        with self._mutex:
            if self._handle is None:
                return
            try:
                _unlock(self._handle)
            finally:
                self._handle.close()
                self._handle = None
                self.holder = None

    def held(self) -> bool:
        return self._handle is not None

    def describe_other(self) -> str | None:
        """Who holds the lock in another process, or None if it is free."""
        if self.held():
            return None
        probe = RunLock(self._path)
        if probe.acquire("probe"):
            probe.release()
            return None
        try:
            with open(self._info_path, encoding="utf-8") as info:
                return info.read().strip() or "another FROG process"
        except OSError:
            return "another FROG process"


if sys.platform == "win32":
    import msvcrt

    def _lock(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock(handle: IO[bytes]) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle: IO[bytes]) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
