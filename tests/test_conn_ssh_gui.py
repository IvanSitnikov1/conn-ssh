from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication, QDialog

    import conn_ssh_gui as gui
    import ssh_connect as core

    QT_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the environment
    QT_AVAILABLE = False


SAMPLE_CONFIG = (
    "Host production\n    HostName 10.0.0.10\n    User root\n"
    "Host staging\n    HostName 192.0.2.20\n    User deploy\n"
    "Host *\n    User ignored\n"
)


if QT_AVAILABLE:

    def key_press(text: str = "", key: Qt.Key = Qt.Key.Key_unknown) -> QKeyEvent:
        return QKeyEvent(
            QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text
        )


@unittest.skipUnless(QT_AVAILABLE, "PySide6 не установлен")
class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Path(self.directory.name) / "config"
        self.config.write_text(SAMPLE_CONFIG, encoding="utf-8")

        patches = [
            patch.object(core, "SSH_CONFIG", self.config),
            patch.object(core, "check_host_available", lambda alias, hostname: alias == "production"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

        self.window = gui.MainWindow()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)

    def test_cards_are_created_for_real_hosts_only(self) -> None:
        self.assertEqual([alias for alias, _ in self.window._hosts], ["production", "staging"])
        self.assertEqual(len(self.window._cards), 2)
        self.assertEqual(self.window._counter.text(), "1 / 2")
        self.assertTrue(self.window._empty_label.isHidden())

    def test_empty_config_disables_actions(self) -> None:
        self.config.write_text("", encoding="utf-8")
        self.window.reload()
        self.assertFalse(self.window._empty_label.isHidden())
        self.assertEqual(self.window._counter.text(), "0 хостов")
        self.assertFalse(self.window._edit_button.isEnabled())
        self.assertFalse(self.window._delete_button.isEnabled())
        self.assertFalse(self.window._connect_button.isEnabled())

    def test_exact_fit_cards_share_a_row(self) -> None:
        width = gui.CARD_MIN_WIDTH * 2 + gui.CARD_GAP
        self.window._reflow_cards(width)
        self.assertEqual(self.window._area.columns, 2)
        self.assertEqual(self.window._area.heightForWidth(width), gui.CARD_HEIGHT)

    def test_arrow_keys_move_the_selection(self) -> None:
        self.window._reflow_cards(1000)
        columns = self.window._area.columns
        self.assertGreaterEqual(columns, 2)

        self.window.keyPressEvent(key_press(key=Qt.Key.Key_Right))
        self.assertEqual(self.window.selected_alias(), "staging")

        self.window.keyPressEvent(key_press(key=Qt.Key.Key_Left))
        self.assertEqual(self.window.selected_alias(), "production")

        self.window.keyPressEvent(key_press(key=Qt.Key.Key_Down))
        self.assertEqual(self.window.selected_alias(), "staging")

        self.window.keyPressEvent(key_press(key=Qt.Key.Key_Home))
        self.assertEqual(self.window.selected_alias(), "production")

    def test_hotkeys_work_in_both_keyboard_layouts(self) -> None:
        with patch.object(self.window, "_add_host") as add_host:
            self.window.keyPressEvent(key_press("ф"))
        add_host.assert_called_once_with()

        with patch.object(self.window, "_edit_host") as edit_host:
            self.window.keyPressEvent(key_press("E"))
        edit_host.assert_called_once_with()

        with patch.object(self.window, "_delete_hosts") as delete_hosts:
            self.window.keyPressEvent(key_press("в"))
        delete_hosts.assert_called_once_with()

        with patch.object(self.window, "_connect") as connect:
            self.window.keyPressEvent(key_press(key=Qt.Key.Key_Return))
        connect.assert_called_once_with()

    def test_vim_keys_work_in_both_keyboard_layouts(self) -> None:
        self.window._reflow_cards(1000)
        self.assertEqual(self.window._area.columns, 2)

        self.window.keyPressEvent(key_press("д"))  # l
        self.assertEqual(self.window.selected_alias(), "staging")

        self.window.keyPressEvent(key_press("р"))  # h
        self.assertEqual(self.window.selected_alias(), "production")

        self.window.keyPressEvent(key_press("о"))  # j
        self.assertEqual(self.window.selected_alias(), "staging")

        self.window.keyPressEvent(key_press("л"))  # k
        self.assertEqual(self.window.selected_alias(), "production")

        self.window.keyPressEvent(key_press("G"))
        self.assertEqual(self.window.selected_alias(), "staging")

        self.window.keyPressEvent(key_press("g"))
        self.assertEqual(self.window.selected_alias(), "production")

    def test_availability_result_reaches_the_card(self) -> None:
        self.window._on_check_finished("staging", False, self.window._generation)
        statuses = {card.alias: card._available for card in self.window._cards}
        self.assertEqual(statuses["staging"], False)
        self.assertEqual(statuses["production"], None)

    def test_stale_availability_results_are_ignored(self) -> None:
        generation = self.window._generation
        self.window._on_check_finished("staging", True, generation - 1)
        self.assertIsNone(self.window._statuses["staging"])

    def test_connect_reports_session_errors(self) -> None:
        with (
            patch.object(core, "open_session", side_effect=core.SessionError("boom")),
            patch.object(gui.QMessageBox, "critical") as critical,
        ):
            self.window._connect()
        critical.assert_called_once()

    def test_form_dialog_adds_a_host(self) -> None:
        dialog = gui.HostFormDialog(self.window)
        for field, value in zip(dialog._fields, ("backup", "192.0.2.30", "backup")):
            field.setText(value)
        dialog._save()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.saved_alias, "backup")
        self.assertIn("backup", dict(core.load_hosts()))

    def test_form_dialog_shows_validation_errors(self) -> None:
        dialog = gui.HostFormDialog(self.window)
        dialog._fields[0].setText("production")
        dialog._fields[1].setText("192.0.2.40")
        dialog._fields[2].setText("root")
        dialog._save()
        self.assertFalse(dialog._error_label.isHidden())
        self.assertIsNone(dialog.saved_alias)

    def test_form_dialog_loads_existing_values(self) -> None:
        dialog = gui.HostFormDialog(self.window, original_alias="staging")
        self.assertEqual(
            [field.text() for field in dialog._fields],
            ["staging", "192.0.2.20", "deploy"],
        )

    def test_delete_dialog_tracks_marked_hosts(self) -> None:
        dialog = gui.DeleteHostsDialog(self.window._hosts, self.window)
        self.assertEqual(dialog._list.count(), 2)
        self.assertFalse(dialog._delete_button.isEnabled())

        dialog._list.item(0).setCheckState(Qt.CheckState.Checked)
        self.assertEqual(dialog.marked_aliases(), {"production"})
        self.assertTrue(dialog._delete_button.isEnabled())

    def test_delete_dialog_removes_hosts_after_confirmation(self) -> None:
        dialog = gui.DeleteHostsDialog(self.window._hosts, self.window)
        dialog._list.item(1).setCheckState(Qt.CheckState.Checked)
        with patch.object(gui.QMessageBox, "question", return_value=gui.QMessageBox.StandardButton.Yes):
            dialog._delete()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual([alias for alias, _ in core.load_hosts()], ["production"])

    def test_delete_dialog_keeps_hosts_when_declined(self) -> None:
        dialog = gui.DeleteHostsDialog(self.window._hosts, self.window)
        dialog._list.item(1).setCheckState(Qt.CheckState.Checked)
        with patch.object(gui.QMessageBox, "question", return_value=gui.QMessageBox.StandardButton.No):
            dialog._delete()
        self.assertEqual([alias for alias, _ in core.load_hosts()], ["production", "staging"])

    def test_clicking_a_card_selects_it(self) -> None:
        self.window._cards[1].clicked.emit(1)
        self.assertEqual(self.window.selected_alias(), "staging")


if __name__ == "__main__":
    unittest.main()
