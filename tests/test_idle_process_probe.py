"""Idle-time process probing guards: QUERY_LIMITED image lookup, lazy cmdline, PC ADB skip."""
import unittest
from unittest.mock import Mock, patch

from Mon.device.DeviceManager import DeviceManager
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
        manager.do_refresh()
        manager.refresh_emulators.assert_not_called()
        manager.refresh_phones.assert_not_called()
        manager.update_pc_device.assert_called_once()
        manager.update_browser_device.assert_called_once()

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


if __name__ == '__main__':
    unittest.main()
