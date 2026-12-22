import importlib
import os
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtWidgets import QApplication, QLineEdit

from Mon import OK, og
from Mon.util.config import Config, ConfigOption
from Mon.util.GlobalConfig import (ENABLE_MCP_SERVER, GlobalConfig, MCP_APPLY, MCP_HOST,
                                   MCP_PASSWORD, MCP_PORT, register_basic_options)
from Mon.ui.qt.settings.config_section import ConfigSection, group_config_keys
from Mon.ui.qt.tasks.config_editors import LineEditEditor


@pytest.fixture
def setting(tmp_path, monkeypatch):
    qt_app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Config, 'config_folder', str(tmp_path))
    monkeypatch.setattr(og, 'app', SimpleNamespace(tr=lambda text: text))
    runtime = object.__new__(OK)
    runtime.config = {'mcp': {'port': 0}}
    runtime._mcp_server = None
    runtime.global_config = GlobalConfig(None)
    config = register_basic_options(runtime.global_config)
    monkeypatch.setattr(og, 'ok', runtime)
    server_class = Mock()
    server_class.return_value._thread = None
    monkeypatch.setattr('Mon.core.mcp_server.LocalMcpServer', server_class)
    dialog = Mock()
    dialog.return_value.exec.return_value = True
    module = importlib.import_module('Mon.ui.qt.tasks.config_editors')
    monkeypatch.setattr(module, 'Dialog', dialog)
    card = ConfigSection(config, runtime.global_config.config_options['Basic Options'])
    widget = card.config_widget_by_key[ENABLE_MCP_SERVER]
    yield SimpleNamespace(runtime=runtime, config=config, server=server_class,
                          dialog=dialog, widget=widget, card=card, qt_app=qt_app)
    card.deleteLater()


def test_enable_requires_confirmation_before_starting_or_persisting(setting):
    s = setting
    assert not s.config[ENABLE_MCP_SERVER]
    assert not s.widget.switch_button.isChecked()
    s.runtime.start_mcp_server()
    s.server.assert_not_called()

    def confirm():
        s.server.assert_not_called()
        assert not s.config[ENABLE_MCP_SERVER]
        return True
    s.dialog.return_value.exec.side_effect = confirm
    s.widget.switch_button.setChecked(True)

    s.server.return_value.start.assert_called_once_with()
    assert s.runtime._mcp_server is s.server.return_value
    assert s.config[ENABLE_MCP_SERVER]
    assert s.runtime.config['mcp'] == {'port': 0, 'enabled': True}


def test_cancel_leaves_server_disabled(setting):
    s = setting
    s.dialog.return_value.exec.return_value = False
    s.widget.switch_button.setChecked(True)
    s.server.assert_not_called()
    assert not s.config[ENABLE_MCP_SERVER]
    assert not s.widget.switch_button.isChecked()
    assert s.runtime.config['mcp'] == {'port': 0}


def test_failed_start_rolls_back_setting_and_shows_error(setting):
    s = setting
    s.server.return_value.start.side_effect = RuntimeError('The required MCP dependency is missing')
    s.widget.switch_button.setChecked(True)
    assert not s.config[ENABLE_MCP_SERVER]
    assert not s.widget.switch_button.isChecked()
    assert s.runtime._mcp_server is None
    assert s.runtime.config['mcp'] == {'port': 0}
    assert s.dialog.call_count == 2
    assert s.dialog.call_args.args[2] == 'The required MCP dependency is missing'


@pytest.mark.parametrize('reset', [False, True])
def test_disable_and_reset_stop_server_immediately(setting, reset):
    s = setting
    s.widget.switch_button.setChecked(True)
    s.dialog.reset_mock()
    if reset:
        s.card.reset_clicked()
    else:
        s.widget.switch_button.setChecked(False)
    s.server.return_value.stop.assert_called_once_with()
    s.server.return_value.join.assert_called_once_with()
    s.dialog.assert_not_called()
    assert s.runtime._mcp_server is None
    assert not s.config[ENABLE_MCP_SERVER]
    assert not s.widget.switch_button.isChecked()


def test_saved_opt_in_starts_on_next_launch(setting):
    s = setting
    s.widget.switch_button.setChecked(True)
    s.runtime.stop_mcp_server()
    s.runtime.config = {}  # The next launch has no CLI/config opt-in.
    s.runtime.global_config = GlobalConfig(None)
    register_basic_options(s.runtime.global_config)
    s.server.reset_mock()
    s.runtime.start_mcp_server()
    s.server.return_value.start.assert_called_once_with()
    assert s.runtime._mcp_server is s.server.return_value


def test_deferred_gui_start_is_handed_to_the_window_once(setting):
    s = setting
    s.runtime._mcp_start_deferred = True
    assert not s.runtime.take_deferred_mcp_start()  # not enabled: nothing to start

    s.runtime.config['mcp']['enabled'] = True
    s.runtime._mcp_start_deferred = True
    assert s.runtime.take_deferred_mcp_start()
    assert not s.runtime.take_deferred_mcp_start()
    s.server.assert_not_called()

    s.runtime.start_mcp_server()
    s.runtime._mcp_start_deferred = True
    assert not s.runtime.take_deferred_mcp_start()  # already running


def test_mcp_option_is_added_to_application_defined_basic_options(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, 'config_folder', str(tmp_path))
    custom = ConfigOption('Basic Options', {'Custom Setting': True})
    global_config = GlobalConfig([custom])
    config = register_basic_options(global_config)
    assert config['Custom Setting']
    assert config.get_default(ENABLE_MCP_SERVER) is False
    assert config[ENABLE_MCP_SERVER] is False
    assert custom.config_type[ENABLE_MCP_SERVER]['type'] == 'mcp_server'
    assert config[MCP_HOST] == '127.0.0.1'
    assert config[MCP_PORT] == 8765
    assert config[MCP_PASSWORD] == ''
    assert custom.config_type[MCP_PASSWORD]['password'] is True
    assert custom.config_type[MCP_APPLY]['type'] == 'button'
    groups = dict(group_config_keys(config, custom.config_type))
    assert set(groups['Developer']) == {
        ENABLE_MCP_SERVER, MCP_HOST, MCP_PORT, MCP_PASSWORD, MCP_APPLY,
    }
    assert MCP_APPLY not in groups.get('Other', [])


def test_start_mcp_uses_basic_options_and_explicit_overrides(setting):
    s = setting
    s.config[MCP_HOST] = '0.0.0.0'
    s.config[MCP_PORT] = 9100
    s.config[MCP_PASSWORD] = 'saved-pass'
    s.runtime.config = {'mcp': {'enabled': True, 'port': 9200}}
    s.runtime.start_mcp_server()
    passed = s.server.call_args.args[1]
    assert passed['host'] == '0.0.0.0'
    assert passed['port'] == 9200  # explicit config['mcp'] wins
    assert passed['password'] == 'saved-pass'
    # Original config dict is not mutated with Basic Options defaults.
    assert s.runtime.config['mcp'] == {'enabled': True, 'port': 9200}


def test_apply_mcp_settings_restarts_running_server(setting):
    s = setting
    assert s.runtime.apply_mcp_settings() is None
    s.widget.switch_button.setChecked(True)
    s.server.reset_mock()
    s.config[MCP_HOST] = '0.0.0.0'
    s.config[MCP_PASSWORD] = 'new-pass'
    s.server.return_value._connection = {'url': 'http://0.0.0.0:8765/mcp'}
    conn = s.runtime.apply_mcp_settings()
    assert conn == {'url': 'http://0.0.0.0:8765/mcp'}
    s.server.return_value.stop.assert_called_once_with()
    s.server.return_value.join.assert_called_once_with()
    assert s.server.call_args.args[1]['host'] == '0.0.0.0'
    assert s.server.call_args.args[1]['password'] == 'new-pass'


def test_non_loopback_enable_dialog_includes_warning(setting):
    s = setting
    s.config[MCP_HOST] = '0.0.0.0'
    s.widget.switch_button.setChecked(True)
    message = s.dialog.call_args.args[2]
    assert '0.0.0.0' in message
    assert 'MCP Password' in message


def test_line_edit_password_mode_masks_and_toggles(setting):
    s = setting
    editor = LineEditEditor({}, s.config, MCP_PASSWORD, {'type': 'line_edit', 'password': True})
    try:
        assert editor.line_edit.echoMode() == QLineEdit.EchoMode.Password
        assert editor.line_edit._is_hotkey_input is False
        editor.toggle_password_button.click()
        assert editor.line_edit.echoMode() == QLineEdit.EchoMode.Normal
        editor.toggle_password_button.click()
        assert editor.line_edit.echoMode() == QLineEdit.EchoMode.Password
    finally:
        editor.deleteLater()
