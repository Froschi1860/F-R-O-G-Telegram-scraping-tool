"""Folders of a FROG installation (no side effects, safe to import anywhere).

Everything lives next to the program: ``AppData`` (database, sessions,
credentials, media) and ``output`` (exports). In development the program is
the Python interpreter of the virtual environment, e.g. ``.venv/Scripts``.
The GUI and background runs (Windows Task Scheduler) use the same folders.
"""

import os
import sys

program_dir = os.path.dirname(os.path.abspath(sys.executable))
app_data_dir = os.path.join(program_dir, "AppData")
auth_dir = os.path.join(app_data_dir, "auth")
db_dir = os.path.join(app_data_dir, "storage")
media_dir = os.path.join(app_data_dir, "media")
output_dir = os.path.join(program_dir, "output")

sqlite_path = os.path.join(db_dir, "frog.sqlite3")
pseudonymization_key_path = os.path.join(db_dir, "pseudonymization.key")
credentials_path = os.path.join(db_dir, "f-r-o-g_cred.db")
background_job_path = os.path.join(app_data_dir, "background_job.json")
background_state_path = os.path.join(app_data_dir, "background_state.json")
background_log_path = os.path.join(app_data_dir, "background.log")
run_lock_path = os.path.join(app_data_dir, "scraper.lock")
measurement_settings_path = os.path.join(app_data_dir, "measurement_settings.json")
