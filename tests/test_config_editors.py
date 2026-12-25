import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication

from Mon.ui.qt.tasks.config_editors import DropDownEditor


def _make_png(path, color):
    pm = QPixmap(32, 32)
    pm.fill(QColor(color))
    pm.save(path, "PNG")


class _FakeConfig(dict):
    def get_default(self, key):
        return self.get(key)


class TestDropDownEditorIcons(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def test_single_and_dual_icons_and_missing_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "a.png")
            p2 = os.path.join(tmp, "b.png")
            _make_png(p1, "#ff0000")
            _make_png(p2, "#00ff00")

            cfg = _FakeConfig(zone="z1")
            editor = DropDownEditor(
                {"zone": "desc"},
                ["z1", "z2", "z3"],
                cfg,
                "zone",
                option_icons={
                    "z1": [p1, p2],
                    "z2": [p1],
                    "z3": [os.path.join(tmp, "missing.png")],
                },
            )
            self.assertEqual(editor.combo_box.iconSize(), QSize(48, 22))
            self.assertFalse(editor.combo_box.itemIcon(0).isNull())
            self.assertFalse(editor.combo_box.itemIcon(1).isNull())
            self.assertTrue(editor.combo_box.itemIcon(2).isNull())

    def test_single_icon_width(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "a.png")
            _make_png(p1, "#3366ff")
            cfg = _FakeConfig(mat="m1")
            editor = DropDownEditor(
                {"mat": "desc"},
                ["m1", "m2"],
                cfg,
                "mat",
                option_icons={"m1": p1, "m2": [p1]},
            )
            self.assertEqual(editor.combo_box.iconSize(), QSize(22, 22))
            self.assertFalse(editor.combo_box.itemIcon(0).isNull())

    def test_option_labels_preserves_underlying_config_value(self):
        cfg = _FakeConfig(boss="alpha")
        editor = DropDownEditor(
            {"boss": "desc"},
            ["alpha", "beta"],
            cfg,
            "boss",
            option_labels={"alpha": "Alpha · Drop A", "beta": "Beta · Drop B"},
        )
        self.assertEqual(editor.combo_box.itemText(0), "Alpha · Drop A")
        self.assertEqual(editor.combo_box.itemText(1), "Beta · Drop B")
        editor.combo_box.setCurrentIndex(1)
        self.assertEqual(cfg["boss"], "beta")


if __name__ == "__main__":
    unittest.main()
