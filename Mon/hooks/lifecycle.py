"""Isolated lifecycle helpers for the framework extensions."""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

_PERSIST_LOCK = threading.Lock()


def persist_trigger_switch(task: Any, enabled: bool) -> bool:
    """Synchronously and atomically persist a trigger task's ``_enabled`` state.

    Upstream ``set_trigger_enabled`` launches ``task.enable()`` on a daemon
    thread where exceptions are swallowed, which can leave the UI showing a
    trigger task enabled while the JSON config on disk still stores ``False``.
    Serializing the config write here avoids both silent loss and concurrent
    write races on Windows.
    """
    config = getattr(task, "config", None)
    if config is None:
        return False
    desired = bool(enabled)
    with _PERSIST_LOCK:
        try:
            # Support TriggerTask configs whether or not '_enabled' was seeded yet.
            if "_enabled" not in config and not hasattr(task, "trigger_interval"):
                return False
            if bool(config.get("_enabled")) != desired:
                config["_enabled"] = desired
            return True
        except Exception as exc:
            logger.warning("persist_trigger_switch failed for %s: %s", task, exc)
            return False
