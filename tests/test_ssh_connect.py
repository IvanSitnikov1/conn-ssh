from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import call, patch

import ssh_connect


class SSHConfigTests(unittest.TestCase):
    def test_configured_terminal_uses_saved_supported_value(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            config = Path(temporary_directory) / "config"
            config.write_text("terminal=konsole\n", encoding="utf-8")

            with patch.object(ssh_connect, "APP_CONFIG", config):
                self.assertEqual(ssh_connect.configured_terminal(), "konsole")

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
