import os

# Folders of the installation; shared with background runs (frog/app_paths.py).
from frog.app_paths import (  # noqa: F401
    app_data_dir,
    auth_dir,
    db_dir,
    media_dir,
    output_dir,
)

gui_dir = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "frontend")
)
static_dir = os.path.abspath(os.path.join(gui_dir, "static"))
template_dir = os.path.abspath(os.path.join(gui_dir, "templates"))
