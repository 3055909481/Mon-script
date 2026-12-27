"""Thread-safe, idempotent hook registry for the framework extensions.

Downstream applications register callbacks during startup instead of
monkey-patching framework classes.  Every hook point isolates errors from
unrelated hooks while always propagating framework cancellation exceptions
(``TaskDisabledException`` / ``FinishedException``).
"""

from __future__ import annotations

import atexit
import logging
import threading
from typing import Any, Callable, Optional, Tuple

logger = logging.getLogger(__name__)


def _is_cancellation_error(exc: BaseException) -> bool:
    """Return True for framework stop/cancel exceptions that must never be swallowed."""
    name = type(exc).__name__
    return name in ("TaskDisabledException", "FinishedException")


class _NamedEntry:
    __slots__ = ("name", "callback", "order")

    def __init__(self, name: str, callback: Callable[..., Any], order: int = 100):
        self.name = name
        self.callback = callback
        self.order = order


class HookRegistry:
    """Central registry for isolated framework extension points."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._task_prepare: list[_NamedEntry] = []
        self._task_finish: list[_NamedEntry] = []
        self._trigger_sleep: list[_NamedEntry] = []
        self._before_start: list[_NamedEntry] = []
        self._should_start_device: list[_NamedEntry] = []
        self._should_exit_on_game_exit: list[_NamedEntry] = []
        self._click_transforms: list[_NamedEntry] = []
        self._key_transforms: list[_NamedEntry] = []
        self._run_bar_factories: list[_NamedEntry] = []
        self._app_quit: list[_NamedEntry] = []
        self._atexit_registered = False
        self._quit_ran = False

    def reset(self) -> None:
        """Clear all registered hooks (intended for unit test isolation)."""
        with self._lock:
            self._task_prepare.clear()
            self._task_finish.clear()
            self._trigger_sleep.clear()
            self._before_start.clear()
            self._should_start_device.clear()
            self._should_exit_on_game_exit.clear()
            self._click_transforms.clear()
            self._key_transforms.clear()
            self._run_bar_factories.clear()
            self._app_quit.clear()
            self._quit_ran = False

    def _register(
        self,
        bucket: list[_NamedEntry],
        callback: Callable[..., Any],
        *,
        name: Optional[str] = None,
        order: int = 100,
    ) -> str:
        if not callable(callback):
            raise TypeError(f"Hook callback must be callable, got {type(callback).__name__}")
        key = name or f"{getattr(callback, '__module__', '')}.{getattr(callback, '__qualname__', repr(callback))}"
        with self._lock:
            for idx, entry in enumerate(bucket):
                if entry.name == key or entry.callback is callback:
                    bucket[idx] = _NamedEntry(key, callback, order)
                    bucket.sort(key=lambda item: item.order)
                    return key
            bucket.append(_NamedEntry(key, callback, order))
            bucket.sort(key=lambda item: item.order)
            return key

    def _unregister(self, bucket: list[_NamedEntry], key_or_cb: Any) -> bool:
        with self._lock:
            before = len(bucket)
            bucket[:] = [
                entry for entry in bucket
                if entry.name != key_or_cb and entry.callback is not key_or_cb
            ]
            return len(bucket) != before

    def _snapshot(self, bucket: list[_NamedEntry]) -> tuple[_NamedEntry, ...]:
        with self._lock:
            return tuple(bucket)

    # ------------------------------------------------------------------
    # TaskExecutor lifecycle hooks
    # ------------------------------------------------------------------

    def register_task_prepare(
        self, callback: Callable[[Any, bool], Any], *, name: Optional[str] = None, order: int = 100
    ) -> str:
        """Called after ``TaskExecutor._prepare_task_for_run`` succeeds."""
        return self._register(self._task_prepare, callback, name=name, order=order)

    def unregister_task_prepare(self, key_or_cb: Any) -> bool:
        return self._unregister(self._task_prepare, key_or_cb)

    def emit_task_prepare(self, executor: Any, is_trigger_task: bool) -> None:
        for entry in self._snapshot(self._task_prepare):
            try:
                entry.callback(executor, is_trigger_task)
            except Exception as exc:
                if _is_cancellation_error(exc):
                    raise
                logger.warning("task_prepare hook %s failed: %s", entry.name, exc)

    def register_task_finish(
        self, callback: Callable[[Any, Any, bool], Any], *, name: Optional[str] = None, order: int = 100
    ) -> str:
        """Called when ``TaskExecutor._finish_task`` completes."""
        return self._register(self._task_finish, callback, name=name, order=order)

    def unregister_task_finish(self, key_or_cb: Any) -> bool:
        return self._unregister(self._task_finish, key_or_cb)

    def emit_task_finish(self, executor: Any, task: Any, is_trigger_task: bool) -> None:
        for entry in self._snapshot(self._task_finish):
            try:
                entry.callback(executor, task, is_trigger_task)
            except Exception as exc:
                if _is_cancellation_error(exc):
                    raise
                logger.warning("task_finish hook %s failed: %s", entry.name, exc)

    def register_trigger_sleep(
        self, callback: Callable[[Any], bool], *, name: Optional[str] = None, order: int = 100
    ) -> str:
        """Provider for ``TaskExecutor.trigger_sleep``. Return True if sleep was handled."""
        return self._register(self._trigger_sleep, callback, name=name, order=order)

    def unregister_trigger_sleep(self, key_or_cb: Any) -> bool:
        return self._unregister(self._trigger_sleep, key_or_cb)

    def run_trigger_sleep(self, executor: Any) -> bool:
        for entry in self._snapshot(self._trigger_sleep):
            try:
                if entry.callback(executor):
                    return True
            except Exception as exc:
                if _is_cancellation_error(exc):
                    raise
                logger.warning("trigger_sleep hook %s failed: %s", entry.name, exc)
        return False

    # ------------------------------------------------------------------
    # StartController lifecycle hooks
    # ------------------------------------------------------------------

    def register_before_start(
        self, callback: Callable[[Any, Any], Any], *, name: Optional[str] = None, order: int = 100
    ) -> str:
        """Called at the start of ``StartController._do_start(task, exit_after)``."""
        return self._register(self._before_start, callback, name=name, order=order)

    def unregister_before_start(self, key_or_cb: Any) -> bool:
        return self._unregister(self._before_start, key_or_cb)

    def emit_before_start(self, controller: Any, task: Any) -> None:
        for entry in self._snapshot(self._before_start):
            try:
                entry.callback(controller, task)
            except Exception as exc:
                if _is_cancellation_error(exc):
                    raise
                logger.warning("before_start hook %s failed: %s", entry.name, exc)

    def register_should_start_device(
        self,
        callback: Callable[[Any, Any], Tuple[bool, Optional[str]]],
        *,
        name: Optional[str] = None,
        order: int = 100,
    ) -> str:
        """Decide whether ``StartController.start_device`` should launch the game.

        Callbacks return ``(True, None)`` to allow normal launch or
        ``(False, reason)`` to skip framework pre-launch cleanly.
        """
        return self._register(self._should_start_device, callback, name=name, order=order)

    def unregister_should_start_device(self, key_or_cb: Any) -> bool:
        return self._unregister(self._should_start_device, key_or_cb)

    def should_start_device(self, controller: Any, task: Any) -> Tuple[bool, Optional[str]]:
        for entry in self._snapshot(self._should_start_device):
            try:
                result = entry.callback(controller, task)
                if isinstance(result, tuple) and len(result) == 2:
                    allow, reason = result
                    if not allow:
                        return False, reason
                elif result is False:
                    return False, entry.name
            except Exception as exc:
                if _is_cancellation_error(exc):
                    raise
                logger.warning("should_start_device hook %s failed: %s", entry.name, exc)
        return True, None

    def register_should_exit_on_game_exit(
        self,
        callback: Callable[[Any], bool],
        *,
        name: Optional[str] = None,
        order: int = 100,
    ) -> str:
        """Decide whether 'Exit App when Game Exits' should quit the app."""
        return self._register(self._should_exit_on_game_exit, callback, name=name, order=order)

    def unregister_should_exit_on_game_exit(self, key_or_cb: Any) -> bool:
        return self._unregister(self._should_exit_on_game_exit, key_or_cb)

    def should_exit_on_game_exit(self, hwnd_window: Any = None) -> bool:
        for entry in self._snapshot(self._should_exit_on_game_exit):
            try:
                if entry.callback(hwnd_window) is False:
                    return False
            except Exception as exc:
                if _is_cancellation_error(exc):
                    raise
                logger.warning("should_exit_on_game_exit hook %s failed: %s", entry.name, exc)
        return True

    # ------------------------------------------------------------------
    # Input middleware hooks (composed in ascending ``order``)
    # ------------------------------------------------------------------

    def register_click_transform(
        self,
        callback: Callable[[Any, Any, Any, float], Tuple[Any, Any, float]],
        *,
        name: Optional[str] = None,
        order: int = 100,
    ) -> str:
        """Transform ``(x, y, down_time)`` for pixel/in-place ``ExecutorOperation.click``."""
        return self._register(self._click_transforms, callback, name=name, order=order)

    def unregister_click_transform(self, key_or_cb: Any) -> bool:
        return self._unregister(self._click_transforms, key_or_cb)

    def transform_click(self, op: Any, x: Any, y: Any, down_time: float) -> Tuple[Any, Any, float]:
        for entry in self._snapshot(self._click_transforms):
            try:
                x, y, down_time = entry.callback(op, x, y, down_time)
            except Exception as exc:
                if _is_cancellation_error(exc):
                    raise
                logger.warning("click_transform hook %s failed: %s", entry.name, exc)
        return x, y, down_time

    def register_key_transform(
        self,
        callback: Callable[[Any, Any, float], Tuple[Any, float]],
        *,
        name: Optional[str] = None,
        order: int = 100,
    ) -> str:
        """Transform ``(key, down_time)`` for ``ExecutorOperation.send_key``."""
        return self._register(self._key_transforms, callback, name=name, order=order)

    def unregister_key_transform(self, key_or_cb: Any) -> bool:
        return self._unregister(self._key_transforms, key_or_cb)

    def transform_key(self, op: Any, key: Any, down_time: float) -> Tuple[Any, float]:
        for entry in self._snapshot(self._key_transforms):
            try:
                key, down_time = entry.callback(op, key, down_time)
            except Exception as exc:
                if _is_cancellation_error(exc):
                    raise
                logger.warning("key_transform hook %s failed: %s", entry.name, exc)
        return key, down_time

    # ------------------------------------------------------------------
    # UI & App shutdown hooks
    # ------------------------------------------------------------------

    def register_run_bar_widget_factory(
        self, callback: Callable[[Any], Any], *, name: Optional[str] = None, order: int = 100
    ) -> str:
        """Factory ``(run_bar) -> QWidget | None`` inserted into ``RunBar``."""
        return self._register(self._run_bar_factories, callback, name=name, order=order)

    def unregister_run_bar_widget_factory(self, key_or_cb: Any) -> bool:
        return self._unregister(self._run_bar_factories, key_or_cb)

    def attach_run_bar_widgets(self, run_bar: Any) -> None:
        for entry in self._snapshot(self._run_bar_factories):
            try:
                widget = entry.callback(run_bar)
                if widget is not None and hasattr(run_bar, "add_status_widget"):
                    run_bar.add_status_widget(widget)
            except Exception as exc:
                logger.warning("run_bar widget factory %s failed: %s", entry.name, exc)

    def register_app_about_to_quit(
        self, callback: Callable[[], Any], *, name: Optional[str] = None, order: int = 100
    ) -> str:
        """Register a shutdown callback invoked on Qt ``aboutToQuit`` or process exit."""
        key = self._register(self._app_quit, callback, name=name, order=order)
        with self._lock:
            if not self._atexit_registered:
                atexit.register(self.emit_app_about_to_quit)
                self._atexit_registered = True
        return key

    def unregister_app_about_to_quit(self, key_or_cb: Any) -> bool:
        return self._unregister(self._app_quit, key_or_cb)

    def emit_app_about_to_quit(self) -> None:
        with self._lock:
            if self._quit_ran:
                return
            self._quit_ran = True
            entries = tuple(self._app_quit)
        for entry in entries:
            try:
                entry.callback()
            except Exception as exc:
                logger.warning("app_about_to_quit hook %s failed: %s", entry.name, exc)

    def attach_app_quit(self, app: Any) -> None:
        """Connect ``app.aboutToQuit`` to ``emit_app_about_to_quit`` if supported."""
        signal = getattr(app, "aboutToQuit", None)
        if signal is not None and hasattr(signal, "connect"):
            try:
                signal.connect(self.emit_app_about_to_quit)
            except Exception as exc:
                logger.warning("failed to connect aboutToQuit hook: %s", exc)


hooks = HookRegistry()
