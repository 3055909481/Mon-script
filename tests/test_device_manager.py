import unittest
from unittest.mock import Mock, patch

from Mon.device.DeviceManager import DeviceManager, resolve_emulator_window_exe


class TestEmulatorWindowExe(unittest.TestCase):
    def test_resolves_mumu_15_instance_window(self):
        launcher = r'C:\Program Files\Netease\MuMu\nx_main\MuMuNxMain.exe'

        result = resolve_emulator_window_exe(launcher, 'MuMuPlayer-15.0-1')

        self.assertEqual(
            r'C:\Program Files\Netease\MuMu\nx_device\15.0\shell\MuMuNxDevice.exe',
            result)

    def test_resolves_mumu_12_instance_window(self):
        launcher = r'C:\MuMu\nx_main\MuMuNxMain.exe'

        result = resolve_emulator_window_exe(launcher, 'MuMuPlayer-12.0-0')

        self.assertEqual(
            r'C:\MuMu\nx_device\12.0\shell\MuMuNxDevice.exe', result)

    def test_keeps_other_emulator_executable(self):
        executable = r'C:\LDPlayer\dnplayer.exe'

        self.assertEqual(
            executable,
            resolve_emulator_window_exe(executable, 'leidian0'))


class TestPreferredCapture(unittest.TestCase):
    def _manager(self, kind, capture, methods):
        manager = Mock()
        manager.config = {'capture': capture}
        manager.windows_capture_config = {'capture_method': methods}
        manager.get_preferred_device.return_value = {'device': kind}
        manager.available_capture_methods = (
            lambda device=None: DeviceManager.available_capture_methods(manager, device))
        return manager

    def test_falls_back_when_saved_capture_belongs_to_another_device(self):
        manager = self._manager('windows', 'browser', ['WGC', 'BitBlt'])
        self.assertEqual('WGC', DeviceManager.get_preferred_capture(manager))

    def test_keeps_saved_capture_when_available(self):
        manager = self._manager('windows', 'BitBlt', ['WGC', 'BitBlt'])
        self.assertEqual('BitBlt', DeviceManager.get_preferred_capture(manager))

    def test_browser_device_reports_browser_capture(self):
        manager = self._manager('browser', 'WGC', [])
        self.assertEqual('browser', DeviceManager.get_preferred_capture(manager))

    def test_unavailable_wgc_is_removed_logged_and_reflected_in_preferred_capture(self):
        import Mon as ok_module
        windows_config = {'capture_method': ['WGC', 'WGC_HDR', 'BitBlt_RenderFull']}
        wgc_check = Mock(return_value=False)

        with patch.object(ok_module.logger, 'warning') as warning:
            available = ok_module._filter_windows_capture_methods(windows_config, wgc_check)

        self.assertEqual(['BitBlt_RenderFull'], available)
        self.assertEqual(['BitBlt_RenderFull'], windows_config['capture_method'])
        wgc_check.assert_called_once_with()
        warning.assert_called_once()
        self.assertIn('WGC', warning.call_args.args[0])
        self.assertIn('BitBlt_RenderFull', warning.call_args.args[0])

        manager = self._manager('windows', 'WGC', windows_config['capture_method'])
        self.assertEqual('BitBlt_RenderFull', DeviceManager.get_preferred_capture(manager))

    def test_available_wgc_is_kept_without_warning(self):
        import Mon as ok_module
        windows_config = {'capture_method': ['WGC', 'BitBlt_RenderFull']}

        with patch.object(ok_module.logger, 'warning') as warning:
            available = ok_module._filter_windows_capture_methods(windows_config, lambda: True)

        self.assertEqual(['WGC', 'BitBlt_RenderFull'], available)
        self.assertEqual(['WGC', 'BitBlt_RenderFull'], windows_config['capture_method'])
        warning.assert_not_called()


class TestDeviceManagerPcWindows(unittest.TestCase):
    def make_manager(self):
        manager = DeviceManager.__new__(DeviceManager)
        manager.windows_capture_config = {
            'title': 'Game',
            'exe': ['game.exe'],
        }
        manager.config = {
            'selected_exe': '',
            'selected_hwnd': 0,
            'pc_full_path': '',
        }
        manager.device_dict = {
            'phone': {'imei': 'phone', 'device': 'adb'},
            'pc_101': {'imei': 'pc_101', 'device': 'windows', 'real_hwnd': 101},
        }
        return manager

    def test_update_pc_device_replaces_window_with_new_hwnd(self):
        manager = self.make_manager()
        found_window = ('Game', 202, r'C:\Game\game.exe', 0, 0, 1920, 1080, [])

        with patch('Mon.device.DeviceManager.find_hwnd', return_value=found_window):
            manager.update_pc_device()

        self.assertEqual({'phone', 'pc_202'}, set(manager.device_dict))
        self.assertEqual(202, manager.device_dict['pc_202']['real_hwnd'])

    def test_update_pc_device_removes_old_hwnd_when_window_closes(self):
        manager = self.make_manager()
        missing_window = (None, 0, None, 0, 0, 0, 0, [])

        with patch('Mon.device.DeviceManager.find_hwnd', return_value=missing_window):
            manager.update_pc_device()

        self.assertEqual({'phone', 'pc'}, set(manager.device_dict))
        self.assertFalse(manager.device_dict['pc']['connected'])

    def test_get_exe_path_uses_calculated_path_when_saved_path_is_empty(self):
        manager = self.make_manager()
        calculate = Mock(return_value=r'C:\Game\game.exe')
        manager.windows_capture_config['calculate_pc_exe_path'] = calculate
        device = {'device': 'windows', 'full_path': ''}

        with patch('Mon.device.DeviceManager.os.path.exists', return_value=True):
            with patch('Mon.device.DeviceManager.logger.info') as log:
                path = manager.get_exe_path(device)

        calculate.assert_called_once_with(None)
        log.assert_any_call(
            r'calculate_pc_exe_path caller path None, result C:\Game\game.exe')
        self.assertEqual(r'C:\Game\game.exe', path)

    def test_get_exe_path_returns_none_when_calculated_path_does_not_exist(self):
        manager = self.make_manager()
        calculate = Mock(return_value=r'C:\Game\missing.exe')
        manager.windows_capture_config['calculate_pc_exe_path'] = calculate
        device = {'device': 'windows', 'full_path': None}

        with patch('Mon.device.DeviceManager.os.path.exists', return_value=False):
            path = manager.get_exe_path(device)

        calculate.assert_called_once_with(None)
        self.assertIsNone(path)

    def test_get_exe_path_returns_none_when_calculation_raises(self):
        manager = self.make_manager()
        calculate = Mock(side_effect=RuntimeError('registry lookup failed'))
        manager.windows_capture_config['calculate_pc_exe_path'] = calculate
        device = {'device': 'windows', 'full_path': None}

        path = manager.get_exe_path(device)

        calculate.assert_called_once_with(None)
        self.assertIsNone(path)


class TestManagedAdbCleanup(unittest.TestCase):
    def _make_manager(self, adb_client=None, managed_exe=None):
        manager = DeviceManager.__new__(DeviceManager)
        manager.hwnd_window = None
        manager.capture_method = None
        manager.child_session_config = None
        manager._adb = adb_client
        manager._managed_adb_exe = managed_exe
        return manager

    def test_close_stops_bundled_adb_when_matching_exe_is_running(self):
        exe = r'D:\AppRuntime\python\Lib\site-packages\adbutils\binaries\adb.exe'
        adb_client = Mock()
        manager = self._make_manager(adb_client=adb_client, managed_exe=exe)
        fake_proc = Mock()
        fake_proc.info = {'exe': exe}

        with patch('psutil.process_iter', return_value=[fake_proc]), \
                patch('Mon.device.DeviceManager.kill_exe') as mock_kill:
            manager.close()
            manager.close()

        adb_client.server_kill.assert_called_once_with()
        mock_kill.assert_called_once_with(abs_path=exe)

    def test_close_skips_external_adb_with_different_exe_path(self):
        exe = r'D:\AppRuntime\python\Lib\site-packages\adbutils\binaries\adb.exe'
        external_exe = r'C:\Android\platform-tools\adb.exe'
        adb_client = Mock()
        manager = self._make_manager(adb_client=adb_client, managed_exe=exe)
        fake_proc = Mock()
        fake_proc.info = {'exe': external_exe}

        with patch('psutil.process_iter', return_value=[fake_proc]), \
                patch('Mon.device.DeviceManager.kill_exe') as mock_kill:
            manager.close()

        adb_client.server_kill.assert_not_called()
        mock_kill.assert_not_called()

    def test_close_is_noop_when_adb_never_initialized(self):
        manager = self._make_manager(adb_client=None, managed_exe=None)

        with patch('Mon.device.DeviceManager.kill_exe') as mock_kill:
            manager.close()

        mock_kill.assert_not_called()

    def test_device_property_skips_adb_connect_for_pc_device(self):
        manager = DeviceManager.__new__(DeviceManager)
        manager._device = None
        manager.get_preferred_device = Mock(return_value={'device': 'windows', 'address': ''})
        manager.adb_connect = Mock()

        self.assertIsNone(manager.device)
        manager.adb_connect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
