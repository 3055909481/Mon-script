import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from Mon.core.events import communicate
from Mon.hooks import hooks
from Mon.task.TaskExecutor import FinishedException, TaskExecutor
from Mon.util.windows_schedule import WindowsScheduleManager


class TestWindowsScheduleComState(unittest.TestCase):
    def test_com_state_3_is_ready_and_4_is_running(self):
        mgr = WindowsScheduleManager.__new__(WindowsScheduleManager)
        mgr.SCHEDULE_ROOT_PATH = r'\Monster-ww'

        def make_com_task(state):
            triggers = SimpleNamespace(Count=0)
            actions = SimpleNamespace(Count=0)
            settings = SimpleNamespace(WakeToRun=False)
            reg_info = SimpleNamespace(Description='')
            definition = SimpleNamespace(
                Triggers=triggers, Actions=actions, Settings=settings, RegistrationInfo=reg_info
            )
            return SimpleNamespace(
                Name='Monster-ww_Test',
                Enabled=True,
                State=state,
                Xml='',
                Definition=definition,
                NextRunTime=None,
                LastRunTime=None,
                LastTaskResult=0,
            )

        ready_info = mgr._parse_task_from_com(make_com_task(3), r'\Monster-ww')
        running_info = mgr._parse_task_from_com(make_com_task(4), r'\Monster-ww')
        self.assertEqual(ready_info.status, 'Ready')
        self.assertEqual(running_info.status, 'Running')


class TestTaskExecutorExceptionCleanup(unittest.TestCase):
    def test_exception_still_emits_task_finish_and_exits_after_task(self):
        executor = TaskExecutor.__new__(TaskExecutor)
        executor.lock = threading.Lock()
        executor._wake_condition = threading.Condition()
        executor._wake_version = 0
        executor.exit_event = threading.Event()
        executor.trigger_tasks = []
        executor.onetime_tasks = []
        executor.onetime_task_queue = []
        executor._job_queue = []
        executor.current_job = None
        executor._exclusive_owner = None
        executor.device_manager = Mock()
        executor.ocr_lib = None
        executor.global_config = None
        executor.basic_options = {'Exit After Task': False}
        executor.paused = False
        executor.current_task = None
        executor._frame = None
        executor._last_frame_time = 10**12
        executor.thread = threading.current_thread()
        executor.next_frame = Mock(return_value=object())
        executor.reset_scene = lambda check_enabled=False: None
        executor._destroy_lock = threading.Lock()
        executor.wait_until_done = False
        executor.feature_set = None
        executor.scene = None
        executor.trigger_task_index = -1
        executor.destroy = Mock()

        task = SimpleNamespace(
            name='BrokenTask',
            running=False,
            enabled=True,
            exit_after_task=True,
            config={'Exit After Task': False},
            _app=SimpleNamespace(tr=lambda s: s),
            disable=Mock(),
            info_set=Mock(),
            run=Mock(side_effect=RuntimeError('boom')),
        )

        call_count = {'n': 0}

        def next_task_side_effect():
            call_count['n'] += 1
            if call_count['n'] == 1:
                return (task, False, False)
            executor.exit_event.set()
            return (None, False, False)

        executor.next_task = next_task_side_effect

        finished_calls = []

        def on_finish(ex, t, is_trig):
            finished_calls.append((t.name, is_trig))

        hooks.register_task_finish(on_finish, name='test_cleanup')
        try:
            with patch.object(communicate.quit, 'emit') as quit_emit, \
                 patch.object(communicate.notification, 'emit'), \
                 patch.object(communicate.task, 'emit'):
                executor.execute()
            self.assertEqual(finished_calls, [('BrokenTask', False)])
            self.assertEqual(quit_emit.call_count, 1)
            self.assertIsNone(executor.current_task)
            self.assertFalse(task.running)
        finally:
            hooks.unregister_task_finish('test_cleanup')


if __name__ == '__main__':
    unittest.main()
