"""Monitoring in the GUI: repeat a scraper job every N minutes while FROG is open.

Each repetition is a normal scraper job (one provenance run with
``mode = "monitor"``), so new messages are captured early and the hour-based
re-checks detect edits and deletions. For monitoring without the GUI (server,
days or weeks) use ``python -m frog monitor``.
"""

import threading
from datetime import datetime, timedelta, timezone


class MonitorScheduler:
    def __init__(self, start_job, scrape_handler) -> None:
        self._start_job = start_job  # callable(refs) -> (status, body)
        self._lock = threading.Lock()
        self._timer = None
        self._refs = []
        self._interval_minutes = 0.0
        self._active = False
        self._cycles = 0
        self._skipped = 0
        self._last_start = None
        self._next_run = None
        self._last_message = None
        scrape_handler.add_job_finished_listener(self.job_finished)

    def start(self, refs, interval_minutes) -> tuple:
        if interval_minutes <= 0:
            return 400, {"message": "Interval must be a positive number of minutes."}
        if not refs:
            return 400, {"message": "No channel references given."}
        with self._lock:
            if self._active:
                return 409, {"message": "Monitoring is already running."}
            self._refs = list(refs)
            self._interval_minutes = float(interval_minutes)
            self._active = True
            self._cycles = 0
            self._skipped = 0
        status, body = self._run_cycle()
        if status != 201:
            self.stop()
            return status, body
        return 201, self.status()

    def stop(self) -> dict:
        with self._lock:
            self._active = False
            if self._timer is not None:
                self._timer.cancel()
            self._timer = None
            self._next_run = None
        return self.status()

    def _run_cycle(self) -> tuple:
        with self._lock:
            if not self._active:
                return 409, {"message": "Monitoring is not active."}
            self._last_start = datetime.now(timezone.utc)
            self._next_run = None
            refs = list(self._refs)
        status, body = self._start_job(refs)
        with self._lock:
            if status == 201:
                self._cycles += 1
                self._last_message = None
            else:
                self._skipped += 1
                self._last_message = body.get("message")
        if status != 201 and self._cycles > 0:
            # e.g. a manual job is still running: try again after one interval
            self._schedule(self._interval_minutes * 60)
        return status, body

    def job_finished(self, aborted: bool = False) -> None:
        """Called when a scraper job ends; plans the next cycle.

        If the user aborted the scraper, monitoring stops as well.
        """
        if aborted:
            self.stop()
            with self._lock:
                self._last_message = (
                    "Monitoring stopped because the scraper was aborted."
                )
            return
        with self._lock:
            if not self._active or self._last_start is None:
                return
            elapsed = (datetime.now(timezone.utc) - self._last_start).total_seconds()
        self._schedule(max(0.0, self._interval_minutes * 60 - elapsed))

    def _schedule(self, delay_seconds: float) -> None:
        with self._lock:
            if not self._active:
                return
            if self._timer is not None:
                self._timer.cancel()
            self._next_run = datetime.now(timezone.utc) + timedelta(
                seconds=delay_seconds
            )
            self._timer = threading.Timer(delay_seconds, self._run_cycle)
            self._timer.daemon = True
            self._timer.start()

    def status(self) -> dict:
        with self._lock:
            return {
                "active": self._active,
                "interval_minutes": self._interval_minutes,
                "channels": len(self._refs),
                "cycles": self._cycles,
                "skipped": self._skipped,
                "next_run_utc": (
                    self._next_run.isoformat(timespec="seconds")
                    if self._next_run
                    else None
                ),
                "message": self._last_message,
            }
