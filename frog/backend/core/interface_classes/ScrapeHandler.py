import threading
import json
import os
from queue import Queue

from frog.backend.core.interface_classes.JobProgress import JobProgress

DEFAULT_RECHECK_HOURS = [1, 6, 24, 168, 720]

# Settings of the "Measurement settings" form; saved in AppData so they
# survive a restart (the other scraper options stay per session, as in v1.0).
MEASUREMENT_KEYS = (
    "recheck_hours",
    "full_recheck",
    "collect_profiles",
    "media_download",
    "media_categories",
    "media_max_mb",
    "collect_channel_stats",
    "collect_comments",
    "comments_max_posts",
    "comments_max_per_thread",
    "recheck_comments",
)


class ScrapeHandler:
    """Construct a global object to handle multithreaded scraping."""

    def __init__(self, phone_numbers: list) -> None:
        self._scraper_queue = Queue()  # Contains channel references
        self._user_queue_reset = False  # Avoid errors from calls to task_done
        self._active_scraper = {}
        self._cur_id = {}
        self._last_scraped = {}
        self._abort_scraper = {}
        self._errors_on_scrape = 0
        self._run_id = None  # provenance: ID of the running scrape run
        self._run_lock = threading.Lock()
        self._job_finished_listeners = []  # e.g. the monitoring scheduler
        self._job_aborted = False
        self.progress = JobProgress()  # live counters for the GUI
        for phone in phone_numbers:
            self._active_scraper[phone] = False
            self._cur_id[phone] = 0
            self._last_scraped[phone] = 0
            self._abort_scraper[phone] = False
        self._cfg = {
            "offset_id": 0,
            "offset_date": None,  # Excluding specified date
            "start_date": None,  # Including specified date
            "add_offset": 0,
            "limit": 100,  # Number of messages scraped in each iteration
            "total_count_limit": 0,  # If last iteration reached this number of messages scraping stops
            "max_id": 0,  # Up to id x-1 are scraped
            "min_id": 0,  # Up to id x are skipped
            "hash": 0,
            "force_full": False,
            # Re-checks (hours after publication): engagement, edits, deletions
            "recheck_hours": list(DEFAULT_RECHECK_HOURS),
            "full_recheck": False,  # re-request every stored message (deletion audit)
            "max_rechecks_per_channel": 5000,
            "date_bounds_timezone": "UTC",  # timezone of start/end date in the config
            "collect_profiles": True,  # store user/group/channel profiles sent with messages
            # Media: metadata is always stored; local copies only if switched on
            "media_download": False,
            "media_categories": [
                "photo",
                "video",
                "video_note",
                "gif",
                "voice",
                "audio",
            ],
            "media_max_mb": 20,
            # Baustein 2: channel snapshots (1 request per channel and run) and
            # comments of linked discussion groups (opt-in, more requests)
            "collect_channel_stats": True,
            "collect_comments": False,
            "comments_max_posts": 100,
            "comments_max_per_thread": 0,
            "recheck_comments": True,
        }

    def scraper_queue(self) -> Queue:
        return self._scraper_queue

    def create_scraper_queue(self, channel_refs: list) -> None:
        if not self.scraper_queue().empty():
            raise ValueError
        new_queue = Queue()
        for ref in channel_refs:
            new_queue.put(ref)
        self._scraper_queue = new_queue
        self.reset_user_queue_reset()

    def add_to_queue(self, channel_refs: list) -> None:
        queue = self.scraper_queue()
        for ref in channel_refs:
            queue.put(ref)

    def reset_queue(self) -> None:
        self.set_user_queue_reset()
        self._scraper_queue = Queue()

    def user_queue_reset(self) -> bool:
        return self._user_queue_reset

    def set_user_queue_reset(self) -> None:
        self._user_queue_reset = True

    def reset_user_queue_reset(self) -> None:
        self._user_queue_reset = False

    def add_phone_number(self, phone: str):
        self._active_scraper[phone] = False
        self._cur_id[phone] = 0
        self._last_scraped[phone] = 0
        self._abort_scraper[phone] = False

    def remove_phone_number(self, phone: str) -> None:
        self._active_scraper.pop(phone)
        self._cur_id.pop(phone)
        self._last_scraped.pop(phone)
        self._abort_scraper.pop(phone)

    def active_scraper(self, phone: str) -> bool:
        return self._active_scraper[phone]

    def any_active_scraper(self) -> bool:
        for active in self._active_scraper.values():
            if active:
                return True
        return False

    def any_inactive_scraper(self) -> bool:
        for active in self._active_scraper.values():
            if not active:
                return True
        return False

    def set_active_scraper(self, phone: str) -> None:
        self._active_scraper[phone] = True

    def reset_active_scraper(self, phone: str) -> None:
        self._active_scraper[phone] = False

    def cur_id(self, phone: str) -> int:
        return self._cur_id[phone]

    def set_cur_id(self, channel_id: int, phone: str) -> None:
        self._cur_id[phone] = channel_id

    def reset_cur_id(self, phone: str) -> None:
        self._cur_id[phone] = 0

    def last_scraped(self, phone: str) -> int:
        return self._last_scraped[phone]

    def set_last_scraped(self, last_scraped_id: int, phone: str) -> None:
        self._last_scraped[phone] = last_scraped_id

    def reset_last_scraped(self, phone: str) -> None:
        self._last_scraped[phone] = 0

    def abort_scraper(self, phone: str):
        return self._abort_scraper[phone]

    def set_abort_scraper(self, phone: str):
        self._abort_scraper[phone] = True

    def reset_abort_scraper(self, phone: str):
        self._abort_scraper[phone] = False

    def errors_on_scrape(self) -> int:
        return self._errors_on_scrape

    def set_error_on_scrape(self) -> None:
        self._errors_on_scrape += 1

    def reset_errors_on_scrape(self) -> None:
        self._errors_on_scrape = 0

    def cfg(self) -> dict:
        return self._cfg.copy()

    def set_cfg(self, key: str, value) -> None:
        new_cfg = self._cfg.copy()
        new_cfg[key] = value
        self._cfg = new_cfg.copy()

    def reset_cfg(self) -> None:
        """Reset the scraper options; the measurement settings are kept."""
        kept = self.measurement_settings()
        self._reset_all_cfg()
        self._cfg.update(kept)

    def _reset_all_cfg(self) -> None:
        self._cfg = {
            "offset_id": 0,
            "offset_date": None,  # Excluding specified date
            "start_date": None,  # Including specified date
            "add_offset": 0,
            "limit": 100,  # Number of messages scraped in each iteration
            "total_count_limit": 0,  # If last iteration reached this number of messages scraping stops
            "max_id": 0,  # Up to id x-1 are scraped
            "min_id": 0,  # Up to id x are skipped
            "hash": 0,
            "force_full": False,
            # Re-checks (hours after publication): engagement, edits, deletions
            "recheck_hours": list(DEFAULT_RECHECK_HOURS),
            "full_recheck": False,  # re-request every stored message (deletion audit)
            "max_rechecks_per_channel": 5000,
            "date_bounds_timezone": "UTC",  # timezone of start/end date in the config
            "collect_profiles": True,  # store user/group/channel profiles sent with messages
            # Media: metadata is always stored; local copies only if switched on
            "media_download": False,
            "media_categories": [
                "photo",
                "video",
                "video_note",
                "gif",
                "voice",
                "audio",
            ],
            "media_max_mb": 20,
            # Baustein 2: channel snapshots (1 request per channel and run) and
            # comments of linked discussion groups (opt-in, more requests)
            "collect_channel_stats": True,
            "collect_comments": False,
            "comments_max_posts": 100,
            "comments_max_per_thread": 0,
            "recheck_comments": True,
        }

    def measurement_settings(self) -> dict:
        return {key: self._cfg[key] for key in MEASUREMENT_KEYS}

    def save_measurement_settings(self, path: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary = path + ".part"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(self.measurement_settings(), handle, indent=2, sort_keys=True)
        os.replace(temporary, path)

    def load_measurement_settings(self, path: str) -> bool:
        """Apply saved settings; unknown keys are ignored. False if none saved."""
        if not os.path.exists(path):
            return False
        try:
            with open(path, encoding="utf-8") as handle:
                saved = json.load(handle)
        except (OSError, ValueError):
            return False
        for key in MEASUREMENT_KEYS:
            if key in saved:
                self.set_cfg(key, saved[key])
        return True

    def scraper_done(self, phone: str) -> None:
        if self.active_scraper(phone):
            self.set_last_scraped(self.cur_id(phone), phone)
            self.reset_cur_id(phone)
            self.reset_active_scraper(phone)

    # Provenance (Baustein 1) -------------------------------------------------

    def run_id(self):
        with self._run_lock:
            return self._run_id

    def set_run_id(self, run_id: str) -> None:
        with self._run_lock:
            self._run_id = run_id

    def add_job_finished_listener(self, callback) -> None:
        self._job_finished_listeners.append(callback)

    def notify_job_finished(self, aborted: bool = False) -> None:
        for callback in list(self._job_finished_listeners):
            callback(aborted)

    def set_job_aborted(self) -> None:
        with self._run_lock:
            self._job_aborted = True

    def reset_job_aborted(self) -> None:
        with self._run_lock:
            self._job_aborted = False

    def job_aborted(self) -> bool:
        with self._run_lock:
            return self._job_aborted

    def pop_run_id(self):
        """Return and clear the run ID atomically (only one worker closes a run)."""
        with self._run_lock:
            run_id, self._run_id = self._run_id, None
            return run_id
