from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock, call, patch

import ssh_connect


class SSHConfigTests(unittest.TestCase):
    def test_main_exits_cleanly_on_keyboard_interrupt(self) -> None:
        standard_input = Mock()
        standard_input.isatty.return_value = True
        standard_output = Mock()
        standard_output.isatty.return_value = True

        with (
            patch.object(ssh_connect, "load_hosts", return_value=[]),
            patch.object(ssh_connect.sys, "stdin", standard_input),
            patch.object(ssh_connect.sys, "stdout", standard_output),
            patch.object(ssh_connect, "select_host", side_effect=KeyboardInterrupt),
        ):
            self.assertEqual(ssh_connect.main(), 0)

    def test_configured_terminal_uses_saved_supported_value(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            config = Path(temporary_directory) / "config"
            config.write_text("terminal=kitty\n", encoding="utf-8")

            with patch.object(ssh_connect, "APP_CONFIG", config):
                self.assertEqual(ssh_connect.configured_terminal(), "kitty")

    def test_configured_kitty_ssh_term_uses_opt_in_value(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            config = Path(temporary_directory) / "config"
            config.write_text(
                "terminal=kitty\nkitty_ssh_term=xterm-256color\n",
                encoding="utf-8",
            )

            with patch.object(ssh_connect, "APP_CONFIG", config):
                self.assertEqual(
                    ssh_connect.configured_kitty_ssh_term(), "xterm-256color"
                )

    def test_configured_kitty_ssh_term_ignores_unknown_value(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            config = Path(temporary_directory) / "config"
            config.write_text("kitty_ssh_term=xterm-kitty\n", encoding="utf-8")

            with patch.object(ssh_connect, "APP_CONFIG", config):
                self.assertIsNone(ssh_connect.configured_kitty_ssh_term())

    def test_terminal_commands(self) -> None:
        self.assertEqual(
            ssh_connect.terminal_command("konsole", "/usr/bin/ssh", "server"),
            ["konsole", "--new-tab", "-e", "/usr/bin/ssh", "server"],
        )
        self.assertEqual(
            ssh_connect.terminal_command("gnome-terminal", "/usr/bin/ssh", "server"),
            [
                "gnome-terminal",
                "--tab",
                "--active",
                "--title=SSH: server",
                "--",
                "/usr/bin/ssh",
                "server",
            ],
        )
        self.assertEqual(
            ssh_connect.terminal_command("kitty", "/usr/bin/ssh", "server"),
            ["kitty", "--title", "SSH: server", "/usr/bin/ssh", "server"],
        )
        self.assertEqual(
            ssh_connect.terminal_command(
                "kitty", "/usr/bin/ssh", "server", "xterm-256color"
            ),
            [
                "kitty",
                "--title",
                "SSH: server",
                "env",
                "TERM=xterm-256color",
                "/usr/bin/ssh",
                "server",
            ],
        )

    def test_kitty_opens_a_tab_in_the_current_window_via_remote_control(self) -> None:
        with (
            patch.dict("os.environ", {"KITTY_WINDOW_ID": "42"}, clear=True),
            patch.object(
                ssh_connect.subprocess,
                "run",
                return_value=CompletedProcess([], 0, stdout="12\n"),
            ) as run,
        ):
            self.assertTrue(
                ssh_connect.open_kitty_current_window_tab(
                    "/usr/bin/kitty", "/usr/bin/ssh", "production"
                )
            )

        run.assert_called_once_with(
            [
                "/usr/bin/kitty",
                "@",
                "launch",
                "--match",
                "window_id:42",
                "--source-window",
                "id:42",
                "--type=tab",
                "--cwd=current",
                "--title",
                "SSH: production",
                "/usr/bin/ssh",
                "production",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=ssh_connect.KITTY_REMOTE_CONTROL_TIMEOUT_SECONDS,
        )

    def test_kitty_tab_sets_opted_in_term(self) -> None:
        with (
            patch.dict("os.environ", {"KITTY_WINDOW_ID": "42"}, clear=True),
            patch.object(
                ssh_connect.subprocess,
                "run",
                return_value=CompletedProcess([], 0, stdout="12\n"),
            ) as run,
        ):
            self.assertTrue(
                ssh_connect.open_kitty_current_window_tab(
                    "/usr/bin/kitty",
                    "/usr/bin/ssh",
                    "production",
                    "xterm-256color",
                )
            )

        run.assert_called_once_with(
            [
                "/usr/bin/kitty",
                "@",
                "launch",
                "--match",
                "window_id:42",
                "--source-window",
                "id:42",
                "--type=tab",
                "--cwd=current",
                "--title",
                "SSH: production",
                "env",
                "TERM=xterm-256color",
                "/usr/bin/ssh",
                "production",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=ssh_connect.KITTY_REMOTE_CONTROL_TIMEOUT_SECONDS,
        )

    def test_kitty_remote_control_is_skipped_outside_kitty(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(
                ssh_connect.open_kitty_current_window_tab(
                    "/usr/bin/kitty", "/usr/bin/ssh", "production"
                )
            )

    def test_kitty_falls_back_when_remote_control_is_unavailable(self) -> None:
        with (
            patch.dict("os.environ", {"KITTY_WINDOW_ID": "42"}, clear=True),
            patch.object(
                ssh_connect.subprocess,
                "run",
                side_effect=FileNotFoundError,
            ),
        ):
            self.assertFalse(
                ssh_connect.open_kitty_current_window_tab(
                    "/usr/bin/kitty", "/usr/bin/ssh", "production"
                )
            )

    def test_konsole_opens_a_tab_in_the_current_window_via_dbus(self) -> None:
        replies = [
            CompletedProcess([], 0, stdout="()\n"),
            CompletedProcess([], 0, stdout="(int32 12,)\n"),
            CompletedProcess([], 0, stdout="()\n"),
        ]

        with (
            patch.dict(
                "os.environ",
                {
                    "KONSOLE_DBUS_SERVICE": ":1.42",
                    "KONSOLE_DBUS_WINDOW": "/Windows/2",
                    "KONSOLE_DBUS_SESSION": "/Sessions/4",
                },
                clear=False,
            ),
            patch.object(ssh_connect.shutil, "which", return_value="/usr/bin/gdbus"),
            patch.object(ssh_connect.subprocess, "run", side_effect=replies) as run,
        ):
            self.assertTrue(
                ssh_connect.open_konsole_current_window_tab(
                    "/usr/bin/ssh", "production"
                )
            )

        self.assertEqual(
            run.call_args_list,
            [
                call(
                    [
                        "/usr/bin/gdbus",
                        "call",
                        "--session",
                        "--dest",
                        ":1.42",
                        "--object-path",
                        "/Sessions/4",
                        "--method",
                        "org.kde.konsole.Session.sendText",
                        "",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=ssh_connect.KONSOLE_DBUS_TIMEOUT_SECONDS,
                ),
                call(
                    [
                        "/usr/bin/gdbus",
                        "call",
                        "--session",
                        "--dest",
                        ":1.42",
                        "--object-path",
                        "/Windows/2",
                        "--method",
                        "org.kde.konsole.Window.newSession",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=ssh_connect.KONSOLE_DBUS_TIMEOUT_SECONDS,
                ),
                call(
                    [
                        "/usr/bin/gdbus",
                        "call",
                        "--session",
                        "--dest",
                        ":1.42",
                        "--object-path",
                        "/Sessions/12",
                        "--method",
                        "org.kde.konsole.Session.runCommand",
                        "exec /usr/bin/ssh production",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=ssh_connect.KONSOLE_DBUS_TIMEOUT_SECONDS,
                ),
            ],
        )

    def test_konsole_dbus_is_skipped_outside_konsole(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(
                ssh_connect.open_konsole_current_window_tab(
                    "/usr/bin/ssh", "production"
                )
            )

    def test_load_hosts_reads_includes_and_skips_patterns(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "config"
            included_directory = Path(temporary_directory) / "conf.d"
            included_directory.mkdir()
            root.write_text(
                "Host production\n    HostName 10.0.0.10\n"
                "Host *\n    User ignored\n"
                "Include conf.d/*.conf\n",
                encoding="utf-8",
            )
            (included_directory / "staging.conf").write_text(
                "Host staging\n    HostName 10.0.0.20\n",
                encoding="utf-8",
            )

            with patch.object(ssh_connect, "SSH_CONFIG", root):
                self.assertEqual(
                    ssh_connect.load_hosts(),
                    [("production", "10.0.0.10"), ("staging", "10.0.0.20")],
                )

    def test_add_edit_and_delete_host(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "config"

            with patch.object(ssh_connect, "SSH_CONFIG", root):
                ssh_connect.add_host("server", "192.0.2.10", "alice")
                self.assertEqual(
                    ssh_connect.load_host_fields("server"),
                    ("server", "192.0.2.10", "alice"),
                )

                ssh_connect.edit_host("server", "new-server", "192.0.2.20", "bob")
                self.assertEqual(
                    ssh_connect.load_host_fields("new-server"),
                    ("new-server", "192.0.2.20", "bob"),
                )

                ssh_connect.delete_hosts({"new-server"})
                self.assertEqual(ssh_connect.load_hosts(), [])


if __name__ == "__main__":
    unittest.main()
