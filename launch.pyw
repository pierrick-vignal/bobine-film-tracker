"""Start the hub without a terminal and open it in the browser.

If it is already running, only open the browser.
"""

import json
import logging
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from repaire import config
from repaire.main import app
from repaire.web import templates

ADDRESS = f"http://{config.HOST}:{config.PORT}"


def is_running() -> bool:
    try:
        with urllib.request.urlopen(ADDRESS + "/health", timeout=1) as response:
            return json.load(response).get("app") == config.HUB_NAME
    except (OSError, ValueError):
        return False


def open_when_ready() -> None:
    for _ in range(60):
        if is_running():
            webbrowser.open(ADDRESS)
            return
        time.sleep(0.25)


if __name__ == "__main__":
    if is_running():
        webbrowser.open(ADDRESS)
    else:
        log = open(config.data_dir() / "repaire.log", "w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log  # pythonw has no console
        logging.basicConfig(stream=log, level=logging.WARNING)
        if "--no-browser" not in sys.argv:
            threading.Thread(target=open_when_ready, daemon=True).start()
        # Keep the pages that go with the running code, even when an update changes the files.
        templates.env.auto_reload = False
        for name in templates.env.list_templates():
            templates.env.get_template(name)
        server = uvicorn.Server(uvicorn.Config(
            app, host=config.HOST, port=config.PORT, log_config=None,
            timeout_graceful_shutdown=2))
        app.state.server = server
        server.run()
