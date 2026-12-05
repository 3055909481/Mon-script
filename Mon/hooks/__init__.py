"""Isolated downstream extension hooks for Mon-script.

All fork-specific extension mechanisms live in this package (``Mon.hooks``)
so that upstream ``ok-script`` files only need minimal 1–3 line delegation
points marked with ``# [Mon-ext]``.  This keeps upstream merges mechanical
and conflict-free while giving downstream apps (such as Monster-ww) first-class
lifecycle, input-middleware, UI, and shutdown hooks without monkey-patching
private framework internals.
"""

from Mon.hooks.registry import HookRegistry, hooks
from Mon.hooks.lifecycle import persist_trigger_switch

__all__ = [
    "HookRegistry",
    "hooks",
    "persist_trigger_switch",
]
