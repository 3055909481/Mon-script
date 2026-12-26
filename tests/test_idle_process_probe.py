"""Idle-time process probing guards: QUERY_LIMITED image lookup, lazy cmdline, PC ADB skip."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from Mon.device.DeviceManager import DeviceManager
from Mon.device.capture_methods import hwnd_window
from Mon.util import win32_window

GAME_EXE = 'Client-Win64-Shipping.exe'
GAME_PATH = r'C:\Games\WuWa\Client\Binaries\Win64\Client-Win64-Shipping.exe'


class TestGetExeByHwndLimited(unittest.TestCase):
    def test_returns_image_path_without_cmdline_or_psutil(self):
        psutil_boom = Mock(side_effect=AssertionError('psutil must not be used'))
        with patch.object(win32_window.win32gui, 'IsWindow', return_value=True), \
                patch.object(win32_window.win32process, 'GetWindowThreadProcessId', return_value=(0, 4242)), \
                patch.object(win32_window, '_query_full_process_image_name', return_value=GAME_PATH) as query, \
                patch.object(win32_window, 'psutil', psutil_boom):
            name, full_path, cmdline = win32_window.get_exe_by_hwnd(1234)
        self.assertEqual((name, full_path, cmdline), (GAME_EXE, GAME_PATH, ''))
        query.assert_called_once_with(4242)
        psutil_boom.assert_not_called()

    def test_returns_empty_when_image_query_fails(self):
        with patch.object(win32_window.win32gui, 'IsWindow', return_value=True), \
                patch.object(win32_window.win32process, 'GetWindowThreadProcessId', return_value=(0, 4242)), \
                patch.object(win32_window, '_query_full_process_image_name', return_value=''):
            self.assertEqual(win32_window.get_exe_by_hwnd(1234), ('', '', ''))

    def test_rejects_invalid_window(self):
        with patch.object(win32_window.win32gui, 'IsWindow', return_value=False):
            self.assertEqual(win32_window.get_exe_by_hwnd(1234), ('', '', ''))


class TestFindHwndLazyCmdline(unittest.TestCase):
    def _find(self, **kwargs):
        hwnd = 77
        cmdline_mock = Mock(side_effect=AssertionError('cmdline must stay lazy'))
        with patch.object(win32_window.win32gui, 'IsWindow', lambda h: h == hwnd), \
                patch.object(win32_window.win32gui, 'IsWindowEnabled', lambda h: True), \
                patch.object(win32_window.win32gui, 'GetClassName', lambda h: 'UnrealWindow'), \
                patch.object(win32_window.win32gui, 'GetWindowText', lambda h: '鸣潮'), \
                patch.object(win32_window.win32gui, 'EnumWindows', lambda cb, extra: cb(hwnd, extra)), \
                patch.object(win32_window, 'get_exe_by_hwnd', lambda h: (GAME_EXE, GAME_PATH, '')), \
                patch.object(win32_window, 'get_window_bounds', lambda h: (0, 0, 0, 0, 1280, 720, 1.0)), \
                patch.object(win32_window, 'get_cmdline_by_hwnd', cmdline_mock):
            result = win32_window.find_hwnd(
                None, [GAME_EXE], 0, 0, class_name='UnrealWindow', **kwargs)
        return result, cmdline_mock

    def test_idle_lookup_never_reads_cmdline(self):
        result, cmdline_mock = self._find()
        self.assertEqual(result[1], 77)
        cmdline_mock.assert_not_called()

    def test_player_id_lookup_reads_cmdline_explicitly(self):
        with patch.object(win32_window, 'get_cmdline_by_hwnd', return_value=[GAME_EXE, '12345']) as cmd:
            hwnd = 77
            with patch.object(win32_window.win32gui, 'IsWindow', lambda h: h == hwnd), \
                    patch.object(win32_window.win32gui, 'IsWindowEnabled', lambda h: True), \
                    patch.object(win32_window.win32gui, 'GetClassName', lambda h: 'UnrealWindow'), \
                    patch.object(win32_window.win32gui, 'GetWindowText', lambda h: '鸣潮'), \
                    patch.object(win32_window.win32gui, 'EnumWindows', lambda cb, extra: cb(hwnd, extra)), \
                    patch.object(win32_window, 'get_exe_by_hwnd', lambda h: (GAME_EXE, GAME_PATH, '')), \
                    patch.object(win32_window, 'get_window_bounds', lambda h: (0, 0, 0, 0, 1280, 720, 1.0)):
                result = win32_window.find_hwnd(
                    None, [GAME_EXE], 0, 0, player_id=12345, class_name='UnrealWindow')
        self.assertEqual(result[1], 77)
        cmd.assert_called()


class TestDeviceManagerAdbScan(unittest.TestCase):
    _UNSET = object()

    def _manager(self, *, adb=_UNSET, windows=_UNSET, config=None, device_dict=None):
        manager = object.__new__(DeviceManager)
        manager.adb_capture_config = {'packages': []} if adb is self._UNSET else adb
        manager.windows_capture_config = {'exe': [GAME_EXE]} if windows is self._UNSET else windows
        manager.config = {'preferred': '', 'capture': 'windows'} if config is None else config
        manager.device_dict = {} if device_dict is None else device_dict
        manager._force_adb_scan = False
        return manager

    def test_pc_idle_does_not_scan_adb(self):
        for preferred in ('', 'pc', 'pc_12345', 'browser'):
            manager = self._manager(config={'preferred': preferred, 'capture': 'windows'})
            self.assertFalse(manager._should_scan_adb(), preferred)

    def test_adb_capture_or_preferred_adb_device_scans(self):
        self.assertTrue(self._manager(config={'preferred': '', 'capture': 'adb'})._should_scan_adb())
        manager = self._manager(
            config={'preferred': 'phone-1', 'capture': 'windows'},
            device_dict={'phone-1': {'imei': 'phone-1', 'device': 'adb'}})
        self.assertTrue(manager._should_scan_adb())

    def test_no_windows_config_or_forced_scan_keeps_adb(self):
        manager = self._manager()
        manager.windows_capture_config = None
        self.assertTrue(manager._should_scan_adb())
        self.assertFalse(self._manager(adb=None)._should_scan_adb(force=True))

    def test_do_refresh_skips_adb_on_pc_idle(self):
        manager = self._manager()
        manager.refresh_emulators = Mock()
        manager.refresh_phones = Mock()
        manager.update_pc_device = Mock()
        manager.update_browser_device = Mock()
        manager.do_start = Mock()
        manager.exit_event = Mock()
        manager.exit_event.is_set.return_value = True
        with patch.object(DeviceManager, '_idle_refresh_skipped', return_value=False):
            manager.do_refresh()
        manager.refresh_emulators.assert_not_called()
        manager.refresh_phones.assert_not_called()
        manager.update_pc_device.assert_called_once()
        manager.update_browser_device.assert_called_once()

    def test_idle_refresh_is_skipped_entirely(self):
        manager = self._manager()
        manager.refresh_emulators = Mock()
        manager.refresh_phones = Mock()
        manager.update_pc_device = Mock()
        manager.update_browser_device = Mock()
        manager.do_start = Mock()
        manager.exit_event = Mock()
        manager.exit_event.is_set.return_value = False
        with patch.object(DeviceManager, '_idle_refresh_skipped', return_value=True):
            manager.do_refresh()
        manager.refresh_emulators.assert_not_called()
        manager.refresh_phones.assert_not_called()
        manager.update_pc_device.assert_not_called()
        manager.update_browser_device.assert_not_called()
        manager.do_start.assert_not_called()

    def test_idle_refresh_guard_honours_forced_adb_scan(self):
        manager = self._manager()
        manager._force_adb_scan = True
        with patch('Mon.device.capture_methods.hwnd_window.idle_device_refresh_skipped',
                   return_value=True):
            self.assertFalse(manager._idle_refresh_skipped())
        manager._force_adb_scan = False
        with patch('Mon.device.capture_methods.hwnd_window.idle_device_refresh_skipped',
                   return_value=True):
            self.assertTrue(manager._idle_refresh_skipped())
        with patch('Mon.device.capture_methods.hwnd_window.idle_device_refresh_skipped',
                   return_value=False):
            self.assertFalse(manager._idle_refresh_skipped())

    def test_force_adb_refresh_scans_once(self):
        manager = self._manager()
        manager.refresh_emulators = Mock()
        manager.refresh_phones = Mock()
        manager.update_pc_device = Mock()
        manager.update_browser_device = Mock()
        manager.do_start = Mock()
        manager.exit_event = Mock()
        manager.exit_event.is_set.return_value = True
        manager.handler = Mock()
        manager.refresh(force_adb=True)
        manager.handler.post.assert_called_once()
        self.assertTrue(manager._force_adb_scan)
        manager.do_refresh()
        manager.refresh_emulators.assert_called_once()
        manager.refresh_phones.assert_called_once()
        self.assertFalse(manager._force_adb_scan)
        manager.do_refresh()
        manager.refresh_emulators.assert_called_once()


class _FakeEvent:
    def __init__(self):
        self._set = False
        self.waits = []

    def is_set(self):
        return self._set

    def set(self):
        self._set = True

    def wait(self, timeout=None):
        self.waits.append(timeout)
        self._set = True
        return True


def _fake_basic_config(config):
    fake_og = SimpleNamespace(global_config=SimpleNamespace(get_config=lambda name: config))
    return patch.dict('sys.modules', {'Mon': SimpleNamespace(og=fake_og)})


class TestWindowPollOptions(unittest.TestCase):
    def test_poll_interval_default_and_bounds(self):
        with _fake_basic_config({}):
            self.assertEqual(hwnd_window.window_poll_interval_seconds(), 1.0)
        with _fake_basic_config({'Window Poll Interval (ms)': 200}):
            self.assertEqual(hwnd_window.window_poll_interval_seconds(), 0.2)
        with _fake_basic_config({'Window Poll Interval (ms)': 10}):
            self.assertEqual(hwnd_window.window_poll_interval_seconds(), 0.05)
        with _fake_basic_config({'Window Poll Interval (ms)': 99999}):
            self.assertEqual(hwnd_window.window_poll_interval_seconds(), 5.0)
        with _fake_basic_config({'Window Poll Interval (ms)': 'bad'}):
            self.assertEqual(hwnd_window.window_poll_interval_seconds(), 1.0)

    def test_lazy_polling_default_on_and_configurable(self):
        with _fake_basic_config({}):
            self.assertTrue(hwnd_window.lazy_window_polling_enabled())
        with _fake_basic_config({'Lazy Window Polling': False}):
            self.assertFalse(hwnd_window.lazy_window_polling_enabled())

    def test_skip_device_refresh_default_on_and_configurable(self):
        with _fake_basic_config({}):
            self.assertTrue(hwnd_window.skip_device_refresh_when_idle())
        with _fake_basic_config({'Skip Device Refresh When Idle': False}):
            self.assertFalse(hwnd_window.skip_device_refresh_when_idle())

    def test_idle_helpers_combine_option_and_task_state(self):
        with patch.object(hwnd_window, 'lazy_window_polling_enabled', return_value=True), \
                patch.object(hwnd_window, '_has_active_task', return_value=False):
            self.assertTrue(hwnd_window.idle_polling_active())
        with patch.object(hwnd_window, 'lazy_window_polling_enabled', return_value=True), \
                patch.object(hwnd_window, '_has_active_task', return_value=True):
            self.assertFalse(hwnd_window.idle_polling_active())
        with patch.object(hwnd_window, 'lazy_window_polling_enabled', return_value=False), \
                patch.object(hwnd_window, '_has_active_task', return_value=False):
            self.assertFalse(hwnd_window.idle_polling_active())
        with patch.object(hwnd_window, 'skip_device_refresh_when_idle', return_value=True), \
                patch.object(hwnd_window, '_has_active_task', return_value=False):
            self.assertTrue(hwnd_window.idle_device_refresh_skipped())
        with patch.object(hwnd_window, 'skip_device_refresh_when_idle', return_value=True), \
                patch.object(hwnd_window, '_has_active_task', return_value=True):
            self.assertFalse(hwnd_window.idle_device_refresh_skipped())

    def test_has_active_task_states(self):
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=SimpleNamespace())}):
            self.assertFalse(hwnd_window._has_active_task())
        executor = SimpleNamespace(current_task=object(), onetime_task_queue=None)
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=SimpleNamespace(executor=executor))}):
            self.assertTrue(hwnd_window._has_active_task())
        executor = SimpleNamespace(current_task=None, onetime_task_queue=[object()])
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=SimpleNamespace(executor=executor))}):
            self.assertTrue(hwnd_window._has_active_task())
        controller = SimpleNamespace(_active_task=object())
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=SimpleNamespace(app=SimpleNamespace(start_controller=controller)))}):
            self.assertTrue(hwnd_window._has_active_task())
        controller = SimpleNamespace(_pending=(None, [object()]))
        with patch.dict('sys.modules', {'Mon': SimpleNamespace(og=SimpleNamespace(app=SimpleNamespace(start_controller=controller)))}):
            self.assertTrue(hwnd_window._has_active_task())

    def _window(self):
        window = object.__new__(hwnd_window.HwndWindow)
        window.app_exit_event = _FakeEvent()
        window.stop_event = _FakeEvent()
        window.hwnd = 0
        window.mute_option = {'Mute Game while in Background': False}
        window.do_update_window_size = Mock()
        window.check_enforced_size = Mock()
        return window

    def test_lazy_idle_skips_window_enumeration(self):
        window = self._window()
        with patch.object(hwnd_window, 'lazy_window_polling_enabled', return_value=True), \
                patch.object(hwnd_window, '_has_active_task', return_value=False), \
                patch.object(hwnd_window, 'window_poll_interval_seconds', return_value=0.2):
            window.update_window_size()
        window.do_update_window_size.assert_not_called()
        window.check_enforced_size.assert_not_called()
        self.assertEqual(window.stop_event.waits, [1.0])

    def test_lazy_active_task_polls_at_configured_interval(self):
        window = self._window()
        with patch.object(hwnd_window, 'lazy_window_polling_enabled', return_value=True), \
                patch.object(hwnd_window, '_has_active_task', return_value=True), \
                patch.object(hwnd_window, 'window_poll_interval_seconds', return_value=0.5):
            window.update_window_size()
        window.do_update_window_size.assert_called_once()
        window.check_enforced_size.assert_called_once()
        self.assertEqual(window.stop_event.waits, [0.5])

    def test_legacy_default_polls_every_interval(self):
        window = self._window()
        with patch.object(hwnd_window, 'lazy_window_polling_enabled', return_value=False), \
                patch.object(hwnd_window, '_has_active_task', return_value=False), \
                patch.object(hwnd_window, 'window_poll_interval_seconds', return_value=0.2):
            window.update_window_size()
        window.do_update_window_size.assert_called_once()
        self.assertEqual(window.stop_event.waits, [0.2])

    def _frame_window(self):
        window = object.__new__(hwnd_window.HwndWindow)
        window.frame_width = 0
        window.frame_height = 0
        window.frame_aspect_ratio = 0
        window.hwnd = 123
        window._idle_refresh_pending = False
        window.do_update_window_size = Mock()
        return window

    def test_update_frame_size_skips_enumeration_while_idle(self):
        window = self._frame_window()
        with patch.object(hwnd_window, 'idle_polling_active', return_value=True):
            window.update_frame_size(1600, 900)
        window.do_update_window_size.assert_not_called()
        self.assertEqual(window.hwnd, 0)
        self.assertTrue(window._idle_refresh_pending)
        self.assertEqual((window.frame_width, window.frame_height), (1600, 900))

    def test_update_frame_size_enumerates_when_active(self):
        window = self._frame_window()
        with patch.object(hwnd_window, 'idle_polling_active', return_value=False):
            window.update_frame_size(1600, 900)
        window.do_update_window_size.assert_called_once()
        self.assertFalse(window._idle_refresh_pending)


class TestOverlayProcessCheckSwitch(unittest.TestCase):
    def test_default_is_same_pid_only(self):
        with _fake_basic_config({}):
            self.assertFalse(win32_window._overlay_process_check_enabled())
        with _fake_basic_config({'Verify Overlay Process': True}):
            self.assertTrue(win32_window._overlay_process_check_enabled())

    def _run(self, verify, pid_map):
        main = win32_window.HwndInfo(1, r'C:\Games\Game\Game.exe', 1920, 1080, 0, 0, 'Game', 'UnrealWindow', 1.0)
        overlay_hwnd = 2
        overlay_info = win32_window.HwndInfo(overlay_hwnd, r'C:\Games\Game\Game.exe', 800, 600, 0, 0, '', '#32770', 1.0)
        with patch.object(win32_window, '_overlay_process_check_enabled', return_value=verify), \
                patch.object(win32_window.win32gui, 'EnumWindows', lambda cb, extra: cb(overlay_hwnd, extra)), \
                patch.object(win32_window.win32gui, 'IsWindow', lambda h: True), \
                patch.object(win32_window.win32gui, 'IsWindowVisible', lambda h: True), \
                patch.object(win32_window.win32gui, 'IsWindowEnabled', lambda h: True), \
                patch.object(win32_window.win32gui, 'GetClassName', lambda h: '#32770'), \
                patch.object(win32_window.win32process, 'GetWindowThreadProcessId',
                             lambda h: (0, pid_map[h])), \
                patch.object(win32_window, 'get_exe_by_hwnd',
                             return_value=(GAME_EXE, r'C:\Games\Game\Game.exe', '')) as image_query, \
                patch.object(win32_window, 'hwnd_info', return_value=overlay_info), \
                patch.object(win32_window, 'expand_clickable_hwnds', lambda hwnds, main_hwnd=0, top_hwnd_class=None: hwnds), \
                patch.object(win32_window, 'sort_hwnds_top_to_bottom', lambda hwnds: hwnds):
            result = win32_window.find_overlay_hwnds(main, ['#32770'])
        return result, image_query

    def test_disabled_check_uses_same_pid_without_image_query(self):
        result, image_query = self._run(False, {1: 100, 2: 100})
        self.assertEqual([info.hwnd for info in result], [2, 1])
        image_query.assert_not_called()

    def test_disabled_check_rejects_other_process_dialog(self):
        result, image_query = self._run(False, {1: 100, 2: 200})
        self.assertEqual([info.hwnd for info in result], [1])
        image_query.assert_not_called()

    def test_enabled_check_keeps_image_path_matching(self):
        result, image_query = self._run(True, {1: 100, 2: 100})
        self.assertEqual([info.hwnd for info in result], [2, 1])
        image_query.assert_called_once_with(2)


if __name__ == '__main__':
    unittest.main()
