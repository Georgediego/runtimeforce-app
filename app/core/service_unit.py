"""R5: restart policy for the per-user systemd service.

Installs written before 2.1 use Restart=on-failure with a fixed 3 s delay and
no start limit, so a crash at startup loops thousands of times. At startup
the app adds a drop-in with exponential restart delay and a start limit.
User-level only; nothing outside ~/.config/systemd/user is touched.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys

logger = logging.getLogger("runtimeforce.core.service_unit")

UNIT_NAME = "runtimeforce-app.service"
DROPIN_NAME = "10-restart-policy.conf"
RESTART_POLICY = """# Managed by RuntimeForce: restart with backoff, give up after a crash loop.
[Unit]
StartLimitIntervalSec=600
StartLimitBurst=10

[Service]
Restart=on-failure
RestartSec=5
RestartSteps=6
RestartMaxDelaySec=120
"""


def ensure_restart_policy(config_home: str | None = None, reload: bool = True) -> str:
    """Write the drop-in if the user unit exists. Returns 'installed', 'current' or 'skipped'."""
    if not sys.platform.startswith("linux"):
        return "skipped"
    base = config_home or os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    unit_dir = os.path.join(base, "systemd", "user")
    if not os.path.isfile(os.path.join(unit_dir, UNIT_NAME)):
        return "skipped"
    dropin_dir = os.path.join(unit_dir, f"{UNIT_NAME}.d")
    path = os.path.join(dropin_dir, DROPIN_NAME)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            if handle.read() == RESTART_POLICY:
                return "current"
    except OSError:
        pass
    os.makedirs(dropin_dir, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        handle.write(RESTART_POLICY)
    os.replace(path + ".tmp", path)
    if reload:
        try:
            subprocess.run(["systemctl", "--user", "daemon-reload"], timeout=15, check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            logger.debug("daemon-reload skipped", exc_info=True)
    return "installed"
