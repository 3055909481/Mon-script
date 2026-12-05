"""Unit tests for the isolated Mon.hooks extension framework."""

import ast
import pathlib
import threading
import unittest
from types import SimpleNamespace

from Mon.hooks import HookRegistry, hooks, persist_trigger_switch


class TaskDisabledException(Exception):
    pass


class FinishedException(Exception):
    pass


class TestHookRegistry(unittest.TestCase):
    def setUp(self):
        self.registry = HookRegistry()

    def test_register_is_idempotent_by_name_and_sorted_by_order(self):
        calls = []
        self.registry.register_task_prepare(lambda e, t: calls.append("second"), name="b", order=20)
        self.registry.register_task_prepare(lambda e, t: calls.append("first"), name="a", order=10)
        # Re-registering same name replaces instead of duplicating
        self.registry.register_task_prepare(lambda e, t: calls.append("first_v2"), name="a", order=10)

        self.registry.emit_task_prepare(object(), False)
        self.assertEqual(calls, ["first_v2", "second"])

    def test_register_rejects_non_callable(self):
        with self.assertRaises(TypeError):
            self.registry.register_task_prepare("not_callable")  # type: ignore[arg-type]

    def test_unregister_by_name_and_callable(self):
        calls = []

        def cb(e, t):
            calls.append(1)

        self.registry.register_task_prepare(cb, name="my_hook")
        self.assertTrue(self.registry.unregister_task_prepare("my_hook"))
        self.assertFalse(self.registry.unregister_task_prepare("my_hook"))
        self.registry.emit_task_prepare(object(), False)
        self.assertEqual(calls, [])

        self.registry.register_task_finish(lambda e, task, trig: calls.append(2), name="fin")
        self.assertTrue(self.registry.unregister_task_finish("fin"))
        self.registry.emit_task_finish(object(), object(), False)
        self.assertEqual(calls, [])

    def test_error_isolation_and_cancellation_propagation(self):
        calls = []

        def broken(e, t):
            raise RuntimeError("boom")

        def healthy(e, t):
            calls.append("ok")

        self.registry.register_task_prepare(broken, name="broken", order=1)
        self.registry.register_task_prepare(healthy, name="healthy", order=2)
        self.registry.emit_task_prepare(object(), False)
        self.assertEqual(calls, ["ok"])

        def canceller(e, t):
            raise TaskDisabledException("user stop")

        self.registry.register_task_prepare(canceller, name="cancel", order=0)
        with self.assertRaises(TaskDisabledException):
            self.registry.emit_task_prepare(object(), False)

    def test_trigger_sleep_short_circuits_on_first_handler(self):
        seen = []
        self.registry.register_trigger_sleep(lambda ex: (seen.append("a"), False)[1], name="a", order=1)
        self.registry.register_trigger_sleep(lambda ex: (seen.append("b"), True)[1], name="b", order=2)
        self.registry.register_trigger_sleep(lambda ex: (seen.append("c"), True)[1], name="c", order=3)

        handled = self.registry.run_trigger_sleep(object())
        self.assertTrue(handled)
        self.assertEqual(seen, ["a", "b"])

    def test_should_start_device_first_denial_wins(self):
        self.registry.register_should_start_device(lambda c, t: (True, None), name="allow", order=1)
        self.registry.register_should_start_device(lambda c, t: (False, "custom flow"), name="deny", order=2)
        self.registry.register_should_start_device(lambda c, t: (False, "later"), name="deny2", order=3)

        allow, reason = self.registry.should_start_device(object(), object())
        self.assertFalse(allow)
        self.assertEqual(reason, "custom flow")

    def test_click_and_key_transforms_compose_in_order(self):
        self.registry.register_click_transform(
            lambda op, x, y, dt: (x + 2, y - 1, dt), name="jitter", order=10
        )
        self.registry.register_click_transform(
            lambda op, x, y, dt: (x, y, 0.015), name="humanize", order=20
        )
        x, y, dt = self.registry.transform_click(object(), 100, 200, 0.02)
        self.assertEqual((x, y, dt), (102, 199, 0.015))

        self.registry.register_key_transform(
            lambda op, key, dt: (key, 0.018), name="humanize_key", order=20
        )
        key, kdt = self.registry.transform_key(object(), "e", 0.02)
        self.assertEqual((key, kdt), ("e", 0.018))

    def test_run_bar_widget_attachment(self):
        added = []

        class FakeRunBar:
            def add_status_widget(self, widget, index=1):
                added.append((widget, index))

        self.registry.register_run_bar_widget_factory(lambda rb: "team_widget", name="team", order=10)
        self.registry.register_run_bar_widget_factory(lambda rb: None, name="empty", order=20)
        self.registry.attach_run_bar_widgets(FakeRunBar())
        self.assertEqual(added, [("team_widget", 1)])

    def test_app_about_to_quit_runs_once_even_if_triggered_twice(self):
        calls = []
        self.registry.register_app_about_to_quit(lambda: calls.append("cleanup"), name="c1")
        self.registry.emit_app_about_to_quit()
        self.registry.emit_app_about_to_quit()
        self.assertEqual(calls, ["cleanup"])

        class FakeSignal:
            def __init__(self):
                self.slots = []

            def connect(self, slot):
                self.slots.append(slot)

        self.registry.reset()
        calls.clear()
        self.registry.register_app_about_to_quit(lambda: calls.append("qt_cleanup"), name="c2")
        fake_app = SimpleNamespace(aboutToQuit=FakeSignal())
        self.registry.attach_app_quit(fake_app)
        self.assertEqual(len(fake_app.aboutToQuit.slots), 1)
        fake_app.aboutToQuit.slots[0]()
        self.assertEqual(calls, ["qt_cleanup"])

    def test_thread_safety_under_concurrent_register_and_emit(self):
        errors = []

        def worker(idx):
            try:
                for i in range(50):
                    self.registry.register_before_start(lambda c, t: None, name=f"w{idx}_{i % 5}")
                    self.registry.emit_before_start(object(), object())
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])


class TestPersistTriggerSwitch(unittest.TestCase):
    def test_persists_existing_and_unseeded_trigger_task(self):
        class FakeConfig(dict):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.writes = 0

            def __setitem__(self, k, v):
                self.writes += 1
                super().__setitem__(k, v)

        cfg = FakeConfig(_enabled=False)
        task = SimpleNamespace(config=cfg, trigger_interval=0)
        self.assertTrue(persist_trigger_switch(task, True))
        self.assertTrue(cfg["_enabled"])
        self.assertEqual(cfg.writes, 1)

        # Idempotent: same value should not trigger another write
        self.assertTrue(persist_trigger_switch(task, True))
        self.assertEqual(cfg.writes, 1)

        # Unseeded TriggerTask (has trigger_interval) should still persist
        cfg2 = FakeConfig()
        task2 = SimpleNamespace(config=cfg2, trigger_interval=0.1)
        self.assertTrue(persist_trigger_switch(task2, True))
        self.assertTrue(cfg2["_enabled"])

        # Non-trigger task without _enabled is ignored
        cfg3 = FakeConfig()
        task3 = SimpleNamespace(config=cfg3)
        self.assertFalse(persist_trigger_switch(task3, True))
        self.assertNotIn("_enabled", cfg3)


class TestUpstreamTouchpointsSyntaxAndCompat(unittest.TestCase):
    def test_modified_mon_files_parse_cleanly_and_task_test_case_imports_ok(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        touched = [
            "Mon/hooks/__init__.py",
            "Mon/hooks/registry.py",
            "Mon/hooks/lifecycle.py",
            "Mon/task/TaskExecutor.py",
            "Mon/task/task.py",
            "Mon/core/start_controller.py",
            "Mon/ui/qt/tasks/tasks_page.py",
            "Mon/ui/qt/shell/run_bar.py",
            "Mon/ui/qt/util/app.py",
            "Mon/test/TaskTestCase.py",
        ]
        for rel in touched:
            source = (root / rel).read_text(encoding="utf-8-sig")
            ast.parse(source, filename=rel)

        ttc_src = (root / "Mon/test/TaskTestCase.py").read_text(encoding="utf-8-sig")
        self.assertNotIn("from Mon.test import Mon", ttc_src)
        self.assertIn("from Mon.test import ok", ttc_src)

        sc_src = (root / "Mon/core/start_controller.py").read_text(encoding="utf-8-sig")
        # should_start_device hook must only run for framework pre-launch (initial_refresh_done=True),
        # never blocking explicit in-task start_device() calls.
        self.assertIn("if initial_refresh_done:", sc_src)
        self.assertIn("hooks.should_start_device(", sc_src)

    def test_global_singleton_exists(self):
        self.assertIsInstance(hooks, HookRegistry)


    def test_should_exit_on_game_exit_hook(self):
        self.assertTrue(hooks.should_exit_on_game_exit())
        hooks.register_should_exit_on_game_exit(lambda win: False, name="suppress", order=10)
        self.assertFalse(hooks.should_exit_on_game_exit())
        hooks.unregister_should_exit_on_game_exit("suppress")
        self.assertTrue(hooks.should_exit_on_game_exit())

    def test_executor_operation_start_device_returns_controller_result(self):
        from Mon.task.task import ExecutorOperation
        op = ExecutorOperation.__new__(ExecutorOperation)
        op._app = SimpleNamespace(start_controller=SimpleNamespace(start_device=lambda: False))
        self.assertIs(op.start_device(), False)
        op._app = SimpleNamespace(start_controller=SimpleNamespace(start_device=lambda: True))
        self.assertIs(op.start_device(), True)


if __name__ == "__main__":
    unittest.main()
