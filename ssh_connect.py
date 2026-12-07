#!/usr/bin/env python3
"""Select a host from ~/.ssh/config and open it in the configured terminal."""

from __future__ import annotations

import argparse
import curses
import glob
import fcntl
import hashlib
import math
import os
import re
import socket
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import stat
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path


SSH_CONFIG = Path.home() / ".ssh" / "config"
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
APP_CONFIG = CONFIG_HOME / "conn-ssh" / "config"
__version__ = "1.1.2"
PATTERN_CHARACTERS = "*?!"
CARD_HEIGHT = 4
CARD_GAP = 1
MIN_CARD_WIDTH = 18

COLOR_TITLE = 1
COLOR_BORDER = 2
COLOR_HOST = 3
COLOR_DETAIL = 4
COLOR_SELECTED = 5
COLOR_SELECTED_DETAIL = 6
COLOR_HINT = 7
COLOR_ERROR = 8
COLOR_AVAILABLE = 9
COLOR_SELECTED_AVAILABLE = 10
COLOR_SELECTED_UNAVAILABLE = 11

SUPPORTED_TERMINALS = {"gnome-terminal", "konsole", "kitty"}
KONSOLE_DBUS_TIMEOUT_SECONDS = 5
KITTY_REMOTE_CONTROL_TIMEOUT_SECONDS = 5


class KonsoleDBusError(RuntimeError):
    """Raised when a new tab cannot be created in the current Konsole window."""


class SessionError(RuntimeError):
    """Raised when an SSH session cannot be opened in the configured terminal.

    The message is meant to be shown to the user as is.
    """


def configured_terminal() -> str:
    """Return the terminal selected during installation.

    The fallback preserves compatibility with installations made before the
    terminal selection file was introduced.
    """

    try:
        lines = APP_CONFIG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return "gnome-terminal"

    for line in lines:
        key, separator, value = line.partition("=")
        if separator and key.strip() == "terminal":
            terminal = value.strip()
            if terminal in SUPPORTED_TERMINALS:
                return terminal
    return "gnome-terminal"


def configured_kitty_ssh_term() -> str | None:
    """Return the optional TERM override for SSH sessions opened in Kitty."""

    try:
        lines = APP_CONFIG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None

    for line in lines:
        key, separator, value = line.partition("=")
        if (
            separator
            and key.strip() == "kitty_ssh_term"
            and value.strip() == "xterm-256color"
        ):
            return "xterm-256color"
    return None


def terminal_command(
    terminal: str, ssh: str, host: str, kitty_ssh_term: str | None = None,
    *, new_window: bool = False,
) -> list[str]:
    """Build the command that opens an SSH session in the selected terminal."""

    if terminal == "gnome-terminal":
        return [
            terminal,
            "--window" if new_window else "--tab",
            "--active",
            f"--title=SSH: {host}",
            "--",
            ssh,
            host,
        ]
    if terminal == "konsole":
        if new_window:
            return [terminal, "-e", ssh, host]
        return [terminal, "--new-tab", "-e", ssh, host]
    if terminal == "kitty":
        command = [terminal, "--title", f"SSH: {host}"]
        if kitty_ssh_term:
            command.extend(["env", f"TERM={kitty_ssh_term}"])
        return [*command, ssh, host]
    raise ValueError(f"Неподдерживаемый терминал: {terminal}")


def _gdbus_call(
    gdbus: str,
    service: str,
    object_path: str,
    method: str,
    *arguments: str,
) -> str:
    """Call a Konsole D-Bus method and return its textual reply."""

    result = subprocess.run(
        [
            gdbus,
            "call",
            "--session",
            "--dest",
            service,
            "--object-path",
            object_path,
            "--method",
            method,
            *arguments,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=KONSOLE_DBUS_TIMEOUT_SECONDS,
    )
    return result.stdout


def _dbus_session_id(reply: str) -> int | None:
    """Extract the numeric session ID returned by ``Window.newSession``."""

    match = re.search(r"\(\s*(?:u?int(?:8|16|32|64)\s+)?(\d+)", reply)
    if match is None:
        return None

    session_id = int(match.group(1))
    return session_id if session_id > 0 else None


def open_konsole_current_window_tab(ssh: str, host: str) -> bool:
    """Open ``ssh host`` in a tab of the Konsole window running this app.

    Konsole provides the D-Bus identifiers of the current window and session to
    child processes. Its ``--new-tab`` command-line flag cannot reliably pick
    that window, especially when Konsole uses a process per window.

    ``False`` means the program was not started inside Konsole, so the caller
    may fall back to the regular command-line invocation.
    """

    service = os.environ.get("KONSOLE_DBUS_SERVICE")
    window = os.environ.get("KONSOLE_DBUS_WINDOW")
    current_session = os.environ.get("KONSOLE_DBUS_SESSION")
    if not service or not window or not current_session:
        return False

    gdbus = shutil.which("gdbus")
    if gdbus is None:
        raise KonsoleDBusError(
            "Не найдена команда gdbus, необходимая для открытия вкладки "
            "в текущем окне Konsole."
        )

    if not window.startswith("/"):
        window = f"/{window}"
    if not current_session.startswith("/"):
        current_session = f"/{current_session}"

    try:
        # Check permission before creating a tab: this avoids leaving an empty
        # tab behind when Konsole's security-sensitive D-Bus API is disabled.
        _gdbus_call(
            gdbus,
            service,
            current_session,
            "org.kde.konsole.Session.sendText",
            "",
        )
        reply = _gdbus_call(
            gdbus,
            service,
            window,
            "org.kde.konsole.Window.newSession",
        )
        new_session_id = _dbus_session_id(reply)
        if new_session_id is None:
            raise KonsoleDBusError(
                "Konsole вернул некорректный идентификатор новой вкладки."
            )

        _gdbus_call(
            gdbus,
            service,
            f"/Sessions/{new_session_id}",
            "org.kde.konsole.Session.runCommand",
            shlex.join(["exec", ssh, host]),
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise KonsoleDBusError(
            "Не удалось открыть вкладку в текущем окне Konsole. "
            "Включите в настройках Konsole пункт «Разрешить чувствительные "
            "к безопасности части D-Bus API», затем перезапустите Konsole."
        ) from error

    return True


def open_kitty_current_window_tab(
    kitty: str, ssh: str, host: str, kitty_ssh_term: str | None = None,
    *, focus: bool = False,
) -> bool:
    """Open ``ssh host`` in a tab of the Kitty window running this app.

    Kitty exposes the current window identifier to child processes. The remote
    control command targets that exact window, so the tab is created in the
    right Kitty OS window even when another Kitty window has focus.

    ``False`` means the program was not started inside Kitty or remote control
    is unavailable, so the caller may fall back to opening a separate Kitty
    window.
    """

    window_id = os.environ.get("KITTY_WINDOW_ID")
    if not window_id:
        return False

    command = [
        kitty,
        "@",
        "launch",
        "--match",
        f"window_id:{window_id}",
        "--source-window",
        f"id:{window_id}",
        "--type=tab",
        "--cwd=current",
        "--title",
        f"SSH: {host}",
    ]
    if kitty_ssh_term:
        # Kitty sets TERM for a launched window after applying --env. Run env
        # as the child process instead, so it overrides Kitty's default only
        # for the SSH command.
        command.extend(["env", f"TERM={kitty_ssh_term}"])
    command.extend([ssh, host])

    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=KITTY_REMOTE_CONTROL_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False

    if focus:
        target = result.stdout.strip()
        try:
            if not target.isdecimal():
                raise ValueError("Некорректный идентификатор окна Kitty")
            subprocess.run(
                [kitty, "@", "focus-window", "--match", f"id:{target}"],
                check=True, capture_output=True, timeout=KITTY_REMOTE_CONTROL_TIMEOUT_SECONDS,
            )
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            raise SessionError("Вкладка SSH открыта, но не удалось передать фокус Kitty.") from error

    return True


def _read_config(path: Path, visited: set[Path]) -> list[tuple[str, str]]:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path.expanduser().absolute()

    if resolved in visited or not resolved.is_file():
        return []
    visited.add(resolved)

    try:
        lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    hosts: dict[str, str] = {}
    current_hosts: list[str] = []
    for line in lines:
        try:
            parts = shlex.split(line, comments=True, posix=True)
        except ValueError:
            continue
        if not parts:
            continue

        keyword = parts[0].lower()
        if keyword == "host":
            current_hosts = [
                alias
                for alias in parts[1:]
                if alias
                and not alias.startswith("!")
                and not any(character in alias for character in PATTERN_CHARACTERS)
            ]
            for alias in current_hosts:
                hosts.setdefault(alias, "")
        elif keyword == "hostname" and len(parts) > 1:
            for alias in current_hosts:
                if not hosts[alias]:
                    hosts[alias] = parts[1]
        elif keyword == "include":
            for pattern in parts[1:]:
                include = Path(os.path.expandvars(pattern)).expanduser()
                if not include.is_absolute():
                    include = resolved.parent / include
                for included_path in sorted(glob.glob(str(include))):
                    for alias, hostname in _read_config(Path(included_path), visited):
                        if alias not in hosts or not hosts[alias]:
                            hosts[alias] = hostname
    return list(hosts.items())


def load_hosts() -> list[tuple[str, str]]:
    hosts = dict(_read_config(SSH_CONFIG, set()))
    return sorted(hosts.items(), key=lambda item: item[0].casefold())


def _atomic_write(path: Path, content: str) -> None:
    path = path.expanduser()
    if path.is_symlink():
        path = path.resolve()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    temporary_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as temporary:
            temporary.write(content)
            temporary_name = temporary.name
        os.chmod(temporary_name, mode)
        os.replace(temporary_name, path)
    finally:
        if temporary_name and os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _validate_host_fields(
    alias: str, hostname: str, user: str, excluded_alias: str | None = None
) -> None:
    if not alias or any(character.isspace() for character in alias):
        raise ValueError("Название не должно быть пустым или содержать пробелы")
    if alias.startswith("!") or any(character in alias for character in PATTERN_CHARACTERS):
        raise ValueError("Название не должно содержать !, *, ?")
    if not hostname or any(character.isspace() for character in hostname):
        raise ValueError("HostName не должен быть пустым или содержать пробелы")
    if not user or any(character.isspace() for character in user):
        raise ValueError("Пользователь не должен быть пустым или содержать пробелы")
    existing_aliases = {
        name.casefold()
        for name, _ in load_hosts()
        if excluded_alias is None or name.casefold() != excluded_alias.casefold()
    }
    if alias.casefold() in existing_aliases:
        raise ValueError(f"Подключение «{alias}» уже существует")


def add_host(alias: str, hostname: str, user: str) -> None:
    _validate_host_fields(alias, hostname, user)

    try:
        current = SSH_CONFIG.read_text(encoding="utf-8")
    except FileNotFoundError:
        current = ""
    if not current or current.endswith("\n\n"):
        separator = ""
    elif current.endswith("\n"):
        separator = "\n"
    else:
        separator = "\n\n"
    block = f"Host {alias}\n    HostName {hostname}\n    User {user}\n"
    _atomic_write(SSH_CONFIG, current + separator + block)


def _included_config_paths(path: Path, visited: set[Path]) -> list[Path]:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path.expanduser().absolute()
    if resolved in visited or not resolved.is_file():
        return []
    visited.add(resolved)
    paths = [resolved]
    try:
        lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return paths
    for line in lines:
        try:
            parts = shlex.split(line, comments=True, posix=True)
        except ValueError:
            continue
        if not parts or parts[0].lower() != "include":
            continue
        for pattern in parts[1:]:
            include = Path(os.path.expandvars(pattern)).expanduser()
            if not include.is_absolute():
                include = resolved.parent / include
            for included_path in sorted(glob.glob(str(include))):
                paths.extend(_included_config_paths(Path(included_path), visited))
    return paths


def _remove_hosts_from_content(content: str, aliases: set[str]) -> tuple[str, bool]:
    lines = content.splitlines(keepends=True)
    indexes_to_delete: set[int] = set()
    replacements: dict[int, str] = {}
    index = 0
    while index < len(lines):
        try:
            parts = shlex.split(lines[index], comments=True, posix=True)
        except ValueError:
            index += 1
            continue
        if not parts or parts[0].lower() != "host":
            index += 1
            continue

        end = index + 1
        while end < len(lines):
            try:
                next_parts = shlex.split(lines[end], comments=True, posix=True)
            except ValueError:
                next_parts = []
            if next_parts and next_parts[0].lower() in ("host", "match"):
                break
            end += 1

        remaining = [item for item in parts[1:] if item.casefold() not in aliases]
        if len(remaining) != len(parts) - 1:
            if remaining:
                indent = lines[index][: len(lines[index]) - len(lines[index].lstrip())]
                newline = "\n" if lines[index].endswith("\n") else ""
                replacements[index] = indent + "Host " + " ".join(remaining) + newline
            else:
                indexes_to_delete.update(range(index, end))
        index = end

    if not indexes_to_delete and not replacements:
        return content, False
    updated = "".join(
        replacements.get(line_index, line)
        for line_index, line in enumerate(lines)
        if line_index not in indexes_to_delete
    )
    return updated, True


def delete_hosts(aliases: set[str]) -> None:
    folded_aliases = {alias.casefold() for alias in aliases}
    for path in _included_config_paths(SSH_CONFIG, set()):
        content = path.read_text(encoding="utf-8", errors="replace")
        updated, changed = _remove_hosts_from_content(content, folded_aliases)
        if changed:
            _atomic_write(path, updated)


def _find_host_block(alias: str) -> tuple[Path, str, int, int, list[str]]:
    folded_alias = alias.casefold()
    for path in _included_config_paths(SSH_CONFIG, set()):
        content = path.read_text(encoding="utf-8", errors="replace")
        lines = content.splitlines(keepends=True)
        for start, line in enumerate(lines):
            try:
                parts = shlex.split(line, comments=True, posix=True)
            except ValueError:
                continue
            if (
                not parts
                or parts[0].lower() != "host"
                or folded_alias not in {item.casefold() for item in parts[1:]}
            ):
                continue
            end = start + 1
            while end < len(lines):
                try:
                    next_parts = shlex.split(lines[end], comments=True, posix=True)
                except ValueError:
                    next_parts = []
                if next_parts and next_parts[0].lower() in ("host", "match"):
                    break
                end += 1
            return path, content, start, end, parts[1:]
    raise ValueError(f"Не удалось найти блок Host для «{alias}»")


def load_host_fields(alias: str) -> tuple[str, str, str]:
    _, content, start, end, _ = _find_host_block(alias)
    hostname = ""
    user = ""
    for line in content.splitlines(keepends=True)[start + 1 : end]:
        try:
            parts = shlex.split(line, comments=True, posix=True)
        except ValueError:
            continue
        if len(parts) < 2:
            continue
        if parts[0].lower() == "hostname" and not hostname:
            hostname = parts[1]
        elif parts[0].lower() == "user" and not user:
            user = parts[1]
    return alias, hostname, user


def _edited_host_block(
    block: list[str], alias: str, hostname: str, user: str
) -> list[str]:
    updated = list(block)
    host_indent = updated[0][: len(updated[0]) - len(updated[0].lstrip())]
    updated[0] = f"{host_indent}Host {alias}\n"
    found_hostname = False
    found_user = False
    for index in range(1, len(updated)):
        try:
            parts = shlex.split(updated[index], comments=True, posix=True)
        except ValueError:
            continue
        if not parts:
            continue
        indent = updated[index][: len(updated[index]) - len(updated[index].lstrip())]
        if parts[0].lower() == "hostname" and not found_hostname:
            updated[index] = f"{indent}HostName {hostname}\n"
            found_hostname = True
        elif parts[0].lower() == "user" and not found_user:
            updated[index] = f"{indent}User {user}\n"
            found_user = True

    insert_at = len(updated)
    while insert_at > 1 and not updated[insert_at - 1].strip():
        insert_at -= 1
    additions: list[str] = []
    if not found_hostname:
        additions.append(f"    HostName {hostname}\n")
    if not found_user:
        additions.append(f"    User {user}\n")
    updated[insert_at:insert_at] = additions
    return updated


def edit_host(old_alias: str, alias: str, hostname: str, user: str) -> None:
    _validate_host_fields(alias, hostname, user, excluded_alias=old_alias)
    path, content, start, end, block_aliases = _find_host_block(old_alias)
    lines = content.splitlines(keepends=True)
    block = lines[start:end]
    remaining_aliases = [
        item for item in block_aliases if item.casefold() != old_alias.casefold()
    ]
    edited_block = _edited_host_block(block, alias, hostname, user)

    if remaining_aliases:
        indent = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
        lines[start] = indent + "Host " + " ".join(remaining_aliases) + "\n"
        lines[end:end] = ["\n"] + edited_block
    else:
        lines[start:end] = edited_block
    _atomic_write(path, "".join(lines))


def _grid_size(
    hosts: list[tuple[str, str]], width: int, visible_rows: int
) -> tuple[int, int]:
    max_columns = max(1, (width + CARD_GAP) // (MIN_CARD_WIDTH + CARD_GAP))
    square_columns = math.ceil(math.sqrt(len(hosts)))
    columns_needed_to_fit = math.ceil(len(hosts) / visible_rows)
    columns = min(max_columns, max(square_columns, columns_needed_to_fit))
    columns = min(columns, len(hosts))
    available_width = width - CARD_GAP * (columns - 1)
    card_width = min(36, available_width // columns)
    return card_width, columns


def _ssh_endpoint(alias: str, fallback_hostname: str) -> tuple[str, int]:
    ssh = shutil.which("ssh")
    if ssh is None:
        return fallback_hostname or alias, 22
    try:
        result = subprocess.run(
            [ssh, "-G", alias],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return fallback_hostname or alias, 22

    options: dict[str, str] = {}
    for line in result.stdout.splitlines():
        key, separator, value = line.partition(" ")
        if separator:
            options.setdefault(key.lower(), value.strip())
    hostname = options.get("hostname") or fallback_hostname or alias
    try:
        port = int(options.get("port", "22"))
    except ValueError:
        port = 22
    return hostname, port


def _check_host_available(alias: str, hostname: str) -> bool:
    target, port = _ssh_endpoint(alias, hostname)
    try:
        with socket.create_connection((target, port), timeout=2):
            return True
    except OSError:
        return False


def check_host_available(alias: str, hostname: str) -> bool:
    """Public wrapper around the availability probe, used by the Qt interface."""

    return _check_host_available(alias, hostname)


def _start_host_checks(
    hosts: list[tuple[str, str]],
) -> tuple[ThreadPoolExecutor | None, dict[str, Future[bool]], dict[str, bool | None]]:
    statuses = {alias: None for alias, _ in hosts}
    if not hosts:
        return None, {}, statuses
    executor = ThreadPoolExecutor(max_workers=min(8, len(hosts)))
    futures = {
        alias: executor.submit(_check_host_available, alias, hostname)
        for alias, hostname in hosts
    }
    return executor, futures, statuses


def _collect_host_checks(
    futures: dict[str, Future[bool]], statuses: dict[str, bool | None]
) -> None:
    for alias, future in futures.items():
        if statuses.get(alias) is not None or not future.done():
            continue
        try:
            statuses[alias] = future.result()
        except Exception:
            statuses[alias] = False


def _stop_host_checks(executor: ThreadPoolExecutor | None) -> None:
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)


def _init_colors() -> None:
    if not curses.has_colors():
        return

    curses.start_color()
    try:
        curses.use_default_colors()
        background = -1
    except curses.error:
        background = curses.COLOR_BLACK

    curses.init_pair(COLOR_TITLE, curses.COLOR_CYAN, background)
    curses.init_pair(COLOR_BORDER, curses.COLOR_BLUE, background)
    curses.init_pair(COLOR_HOST, curses.COLOR_WHITE, background)
    curses.init_pair(COLOR_DETAIL, curses.COLOR_CYAN, background)
    curses.init_pair(COLOR_SELECTED, curses.COLOR_WHITE, curses.COLOR_BLUE)
    curses.init_pair(COLOR_SELECTED_DETAIL, curses.COLOR_YELLOW, curses.COLOR_BLUE)
    curses.init_pair(COLOR_HINT, curses.COLOR_CYAN, background)
    curses.init_pair(COLOR_ERROR, curses.COLOR_RED, background)
    curses.init_pair(COLOR_AVAILABLE, curses.COLOR_GREEN, background)
    curses.init_pair(
        COLOR_SELECTED_AVAILABLE, curses.COLOR_BLACK, curses.COLOR_GREEN
    )
    curses.init_pair(
        COLOR_SELECTED_UNAVAILABLE, curses.COLOR_WHITE, curses.COLOR_RED
    )


def _style(color: int, attributes: int = 0) -> int:
    if curses.has_colors():
        return curses.color_pair(color) | attributes
    return attributes


def _fit_text(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text.ljust(width)
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def _draw_text(
    screen: curses.window, y: int, x: int, text: str, width: int, style: int = 0
) -> None:
    height, screen_width = screen.getmaxyx()
    if y < 0 or y >= height or x < 0 or x >= screen_width or width <= 0:
        return
    try:
        screen.addnstr(y, x, text, min(width, screen_width - x), style)
    except curses.error:
        # Some curses implementations reject writing the lower-right cell.
        pass


def _draw_card(
    screen: curses.window,
    y: int,
    x: int,
    width: int,
    alias: str,
    hostname: str,
    selected: bool,
    available: bool | None,
) -> None:
    inner_width = max(0, width - 2)
    if selected and available:
        border_style = _style(COLOR_SELECTED_AVAILABLE, curses.A_BOLD)
        alias_style = _style(COLOR_SELECTED_AVAILABLE, curses.A_BOLD)
        detail_style = _style(COLOR_SELECTED_AVAILABLE)
    elif selected and available is False:
        border_style = _style(COLOR_SELECTED_UNAVAILABLE, curses.A_BOLD)
        alias_style = _style(COLOR_SELECTED_UNAVAILABLE, curses.A_BOLD)
        detail_style = _style(COLOR_SELECTED_UNAVAILABLE)
    elif selected:
        border_style = _style(COLOR_SELECTED, curses.A_BOLD)
        alias_style = _style(COLOR_SELECTED, curses.A_BOLD)
        detail_style = _style(COLOR_SELECTED_DETAIL)
    elif available:
        border_style = _style(COLOR_AVAILABLE, curses.A_BOLD)
        alias_style = _style(COLOR_AVAILABLE, curses.A_BOLD)
        detail_style = _style(COLOR_AVAILABLE, curses.A_DIM)
    elif available is False:
        border_style = _style(COLOR_ERROR, curses.A_BOLD)
        alias_style = _style(COLOR_ERROR, curses.A_BOLD)
        detail_style = _style(COLOR_ERROR, curses.A_DIM)
    else:
        border_style = _style(COLOR_BORDER)
        alias_style = _style(COLOR_HOST, curses.A_BOLD)
        detail_style = _style(COLOR_DETAIL, curses.A_DIM)

    _draw_text(screen, y, x, "┌" + "─" * inner_width + "┐", width, border_style)
    status_marker = "●" if available else "×" if available is False else "◌"
    marker = f"{status_marker} "
    alias_line = _fit_text(marker + alias, inner_width)
    detail = hostname or "адрес из SSH config"
    detail_line = _fit_text("  " + detail, inner_width)
    _draw_text(screen, y + 1, x, "│", 1, border_style)
    _draw_text(screen, y + 1, x + 1, alias_line, inner_width, alias_style)
    _draw_text(screen, y + 1, x + width - 1, "│", 1, border_style)
    _draw_text(screen, y + 2, x, "│", 1, border_style)
    _draw_text(screen, y + 2, x + 1, detail_line, inner_width, detail_style)
    _draw_text(screen, y + 2, x + width - 1, "│", 1, border_style)
    _draw_text(screen, y + 3, x, "└" + "─" * inner_width + "┘", width, border_style)


def _show_message(screen: curses.window, message: str, error: bool = False) -> None:
    height, width = screen.getmaxyx()
    box_width = min(max(28, len(message) + 4), max(1, width - 4))
    y = max(1, height // 2 - 1)
    x = max(0, (width - box_width) // 2)
    style = _style(COLOR_ERROR if error else COLOR_TITLE, curses.A_BOLD)
    _draw_text(screen, y, x, "┌" + "─" * (box_width - 2) + "┐", box_width, style)
    _draw_text(screen, y + 1, x, "│", 1, style)
    _draw_text(
        screen, y + 1, x + 1, _fit_text(" " + message, box_width - 2), box_width - 2
    )
    _draw_text(screen, y + 1, x + box_width - 1, "│", 1, style)
    _draw_text(screen, y + 2, x, "└" + "─" * (box_width - 2) + "┘", box_width, style)
    screen.refresh()
    screen.getch()


def _host_form_page(
    screen: curses.window, original_alias: str | None = None
) -> str | None:
    labels = ("Название подключения", "HostName / IP-адрес", "Пользователь")
    values = (
        list(load_host_fields(original_alias))
        if original_alias is not None
        else ["", "", ""]
    )
    active = 0
    error = ""
    try:
        curses.curs_set(1)
    except curses.error:
        pass

    while True:
        screen.erase()
        height, width = screen.getmaxyx()
        if height < 15 or width < 34:
            _draw_text(screen, 0, 0, "Увеличьте окно терминала", width - 1)
            screen.refresh()
            key = screen.getch()
            if key == 27:
                return None
            continue

        page_title = (
            "Редактирование SSH-подключения"
            if original_alias is not None
            else "Новое SSH-подключение"
        )
        page_description = (
            "Измените параметры выбранного подключения"
            if original_alias is not None
            else "Заполните параметры, которые будут добавлены в ~/.ssh/config"
        )
        _draw_text(
            screen, 0, 1, page_title, width - 2, _style(COLOR_TITLE, curses.A_BOLD)
        )
        _draw_text(
            screen,
            1,
            1,
            page_description,
            width - 2,
            curses.A_DIM,
        )
        field_width = min(58, width - 6)
        field_x = max(3, (width - field_width) // 2)
        for field_index, (label, value) in enumerate(zip(labels, values)):
            y = 3 + field_index * 3
            label_style = _style(COLOR_TITLE, curses.A_BOLD) if field_index == active else 0
            _draw_text(screen, y, field_x, label, field_width, label_style)
            border_style = (
                _style(COLOR_SELECTED, curses.A_BOLD)
                if field_index == active
                else _style(COLOR_BORDER)
            )
            _draw_text(screen, y + 1, field_x, "[", 1, border_style)
            visible_value = value[-(field_width - 4) :]
            _draw_text(
                screen,
                y + 1,
                field_x + 1,
                _fit_text(visible_value, field_width - 2),
                field_width - 2,
                curses.A_REVERSE if field_index == active else 0,
            )
            _draw_text(screen, y + 1, field_x + field_width - 1, "]", 1, border_style)

        if error:
            _draw_text(screen, height - 3, 2, error, width - 4, _style(COLOR_ERROR, curses.A_BOLD))
        buttons = "[ Enter  Далее / Сохранить ]    [ Esc  Отмена ]"
        _draw_text(screen, height - 1, 2, buttons, width - 4, _style(COLOR_HINT))
        cursor_x = field_x + 1 + min(len(values[active]), field_width - 3)
        try:
            screen.move(4 + active * 3, cursor_x)
        except curses.error:
            pass
        screen.refresh()

        try:
            key = screen.get_wch()
        except curses.error:
            continue
        error = ""
        if key in (27, "\x1b"):
            return None
        if key in (curses.KEY_UP, curses.KEY_BTAB):
            active = (active - 1) % len(values)
        elif key in (curses.KEY_DOWN, "\t"):
            active = (active + 1) % len(values)
        elif key in (curses.KEY_ENTER, "\n", "\r"):
            if active < len(values) - 1:
                active += 1
                continue
            try:
                alias, hostname, user = (value.strip() for value in values)
                if original_alias is None:
                    add_host(alias, hostname, user)
                else:
                    edit_host(original_alias, alias, hostname, user)
            except (OSError, ValueError) as exception:
                error = str(exception)
                continue
            return alias
        elif key in (curses.KEY_BACKSPACE, "\b", "\x7f"):
            values[active] = values[active][:-1]
        elif key == "\x15":
            values[active] = ""
        elif isinstance(key, str) and key.isprintable():
            values[active] += key


def _delete_hosts_page(screen: curses.window, hosts: list[tuple[str, str]]) -> bool:
    selected_row = 0
    offset = 0
    marked: set[str] = set()
    try:
        curses.curs_set(0)
    except curses.error:
        pass

    while True:
        screen.erase()
        height, width = screen.getmaxyx()
        if height < 9 or width < 30:
            _draw_text(screen, 0, 0, "Увеличьте окно терминала", width - 1)
            screen.refresh()
            if screen.getch() == 27:
                return False
            continue

        visible_rows = max(1, height - 6)
        if selected_row < offset:
            offset = selected_row
        elif selected_row >= offset + visible_rows:
            offset = selected_row - visible_rows + 1

        _draw_text(
            screen, 0, 1, "Удаление подключений", width - 2, _style(COLOR_TITLE, curses.A_BOLD)
        )
        _draw_text(
            screen,
            1,
            1,
            "Space — отметить несколько хостов",
            width - 2,
            curses.A_DIM,
        )
        for display_index, (alias, hostname) in enumerate(
            hosts[offset : offset + visible_rows]
        ):
            index = offset + display_index
            is_active = index == selected_row
            checkbox = "[✓]" if alias in marked else "[ ]"
            line = f" {checkbox}  {alias:<22}  {hostname or 'адрес из SSH config'}"
            style = (
                _style(COLOR_SELECTED, curses.A_BOLD)
                if is_active
                else _style(COLOR_HOST if alias in marked else COLOR_DETAIL)
            )
            _draw_text(screen, 3 + display_index, 1, _fit_text(line, width - 2), width - 2, style)

        status = f"Отмечено: {len(marked)}"
        _draw_text(screen, height - 2, 2, status, width - 4, _style(COLOR_HINT, curses.A_BOLD))
        footer = "[ Space  Отметить ]  [ Enter  Удалить ]  [ Esc  Назад ]"
        _draw_text(screen, height - 1, 2, footer, width - 4, _style(COLOR_HINT))
        screen.refresh()
        key = screen.getch()

        if key in (27, ord("q"), ord("Q")):
            return False
        if key in (curses.KEY_UP, ord("k")):
            selected_row = max(0, selected_row - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            selected_row = min(len(hosts) - 1, selected_row + 1)
        elif key == ord(" "):
            alias = hosts[selected_row][0]
            if alias in marked:
                marked.remove(alias)
            else:
                marked.add(alias)
        elif key in (curses.KEY_ENTER, 10, 13) and marked:
            prompt = f"Удалить выбранные подключения ({len(marked)})? [y/N]"
            _draw_text(
                screen,
                height - 2,
                2,
                prompt,
                width - 4,
                _style(COLOR_ERROR, curses.A_BOLD),
            )
            screen.refresh()
            if screen.getch() not in (ord("y"), ord("Y"), ord("д"), ord("Д")):
                continue
            try:
                delete_hosts(marked)
            except OSError as exception:
                _show_message(screen, str(exception), error=True)
                continue
            return True


def _select_host(screen: curses.window, hosts: list[tuple[str, str]]) -> str | None:
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    screen.keypad(True)
    screen.timeout(150)
    _init_colors()
    executor, check_futures, host_statuses = _start_host_checks(hosts)
    selected = 0
    offset_row = 0

    while True:
        _collect_host_checks(check_futures, host_statuses)
        screen.erase()
        height, width = screen.getmaxyx()
        if height < 9 or width < 12:
            screen.addnstr(0, 0, "Увеличьте окно терминала", max(0, width - 1))
            screen.refresh()
            if screen.getch() in (ord("q"), ord("Q"), 27):
                _stop_host_checks(executor)
                return None
            continue

        visible_rows = max(1, (height - 4) // (CARD_HEIGHT + CARD_GAP))
        if hosts:
            card_width, columns = _grid_size(hosts, width, visible_rows)
        else:
            card_width, columns = min(36, width), 1
        selected = min(selected, max(0, len(hosts) - 1))
        selected_row = selected // columns

        if selected_row < offset_row:
            offset_row = selected_row
        elif selected_row >= offset_row + visible_rows:
            offset_row = selected_row - visible_rows + 1

        title = " Выберите SSH-хост"
        counter = f"{selected + 1} / {len(hosts)} " if hosts else "0 хостов "
        _draw_text(screen, 0, 0, title, width - 1, _style(COLOR_TITLE, curses.A_BOLD))
        if len(counter) < width:
            _draw_text(
                screen,
                0,
                width - len(counter) - 1,
                counter,
                len(counter),
                _style(COLOR_HINT, curses.A_BOLD),
            )
        _draw_text(
            screen,
            1,
            1,
            "● доступен   ◌ проверка   × недоступен",
            width - 2,
            curses.A_DIM,
        )

        if hosts:
            for display_row in range(visible_rows):
                host_row = offset_row + display_row
                for column in range(columns):
                    index = host_row * columns + column
                    if index >= len(hosts):
                        break
                    x = column * (card_width + CARD_GAP)
                    alias, hostname = hosts[index]
                    _draw_card(
                        screen,
                        3 + display_row * (CARD_HEIGHT + CARD_GAP),
                        x,
                        card_width,
                        alias,
                        hostname,
                        index == selected,
                        host_statuses.get(alias),
                    )
        else:
            empty_text = "Подключений пока нет — добавьте первое"
            _draw_text(
                screen,
                height // 2,
                max(0, (width - len(empty_text)) // 2),
                empty_text,
                min(len(empty_text), width - 1),
                curses.A_DIM,
            )

        actions = "[ A  Добавить ]   [ E  Редактировать ]   [ D  Удалить ]"
        _draw_text(screen, height - 2, 1, actions, width - 2, _style(COLOR_TITLE, curses.A_BOLD))
        footer = "←↑↓→ / hjkl  выбор   Enter  подключиться   q  выход"
        _draw_text(screen, height - 1, 1, footer, width - 2, _style(COLOR_HINT))

        screen.refresh()
        try:
            key = screen.get_wch()
        except curses.error:
            continue

        if key in ("q", "Q", "й", "Й", 27, "\x1b"):
            _stop_host_checks(executor)
            return None
        if key in ("a", "A", "ф", "Ф"):
            screen.timeout(-1)
            saved_alias = _host_form_page(screen)
            screen.timeout(150)
            if saved_alias is not None:
                hosts[:] = load_hosts()
                _stop_host_checks(executor)
                executor, check_futures, host_statuses = _start_host_checks(hosts)
                selected = next(
                    index
                    for index, (alias, _) in enumerate(hosts)
                    if alias == saved_alias
                )
                offset_row = 0
            try:
                curses.curs_set(0)
            except curses.error:
                pass
        elif key in ("e", "E", "у", "У") and hosts:
            screen.timeout(-1)
            saved_alias = _host_form_page(screen, hosts[selected][0])
            screen.timeout(150)
            if saved_alias is not None:
                hosts[:] = load_hosts()
                _stop_host_checks(executor)
                executor, check_futures, host_statuses = _start_host_checks(hosts)
                selected = next(
                    index
                    for index, (alias, _) in enumerate(hosts)
                    if alias == saved_alias
                )
                offset_row = 0
            try:
                curses.curs_set(0)
            except curses.error:
                pass
        elif key in ("d", "D", "в", "В") and hosts:
            screen.timeout(-1)
            if _delete_hosts_page(screen, hosts):
                hosts[:] = load_hosts()
                _stop_host_checks(executor)
                executor, check_futures, host_statuses = _start_host_checks(hosts)
                selected = min(selected, max(0, len(hosts) - 1))
                offset_row = 0
            screen.timeout(150)
        elif key in (curses.KEY_UP, "k") and hosts:
            selected = max(0, selected - columns)
        elif key in (curses.KEY_DOWN, "j") and hosts:
            selected = min(len(hosts) - 1, selected + columns)
        elif key in (curses.KEY_LEFT, "h") and hosts and selected % columns:
            selected -= 1
        elif (
            key in (curses.KEY_RIGHT, "l")
            and hosts
            and selected % columns < columns - 1
            and selected + 1 < len(hosts)
        ):
            selected += 1
        elif key in (curses.KEY_HOME, "g") and hosts:
            selected = 0
        elif key in (curses.KEY_END, "G") and hosts:
            selected = len(hosts) - 1
        elif key in (curses.KEY_ENTER, "\n", "\r") and hosts:
            _stop_host_checks(executor)
            return hosts[selected][0]


def select_host(hosts: list[tuple[str, str]]) -> str | None:
    return curses.wrapper(_select_host, hosts)


def _open_gui_kitty(terminal: str, ssh: str, host: str, term: str | None, token: str | None) -> None:
    """Share one Kitty window between graphical launches in this desktop session."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
    directory = runtime / f"conn-ssh-{os.getuid()}"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SessionError("Каталог управления Kitty должен принадлежать пользователю и иметь режим 0700.")
    display = os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY", "")
    session = hashlib.sha256(display.encode()).hexdigest()[:12]
    endpoint = directory / f"{session}.sock"
    address = f"unix:{endpoint}"
    child = (["env", f"TERM={term}"] if term else []) + [ssh, host]
    with (directory / f"{session}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with socket.socket(socket.AF_UNIX) as probe:
            try:
                probe.connect(str(endpoint))
            except (FileNotFoundError, ConnectionRefusedError):
                endpoint.unlink(missing_ok=True)
            else:
                kitten = Path(__file__).with_name("conn_ssh_kitty_tab.py")
                result = subprocess.run(
                    [terminal, "@", "--to", address, "kitten", str(kitten),
                     token or "", f"SSH: {host}", *child],
                    capture_output=True, text=True, timeout=KITTY_REMOTE_CONTROL_TIMEOUT_SECONDS,
                )
                if result.returncode or result.stdout.strip() != "opened":
                    raise SessionError(result.stderr.strip() or "Kitty не подтвердила открытие вкладки.")
                return

        env = os.environ.copy()
        if token:
            env["XDG_ACTIVATION_TOKEN"] = token
        process = subprocess.Popen(
            [terminal, "--listen-on", address, "-o", "allow_remote_control=socket-only",
             "--session", "none", "--title", f"SSH: {host}", *child],
            env=env, start_new_session=True,
        )
        deadline = time.monotonic() + KITTY_REMOTE_CONTROL_TIMEOUT_SECONDS
        while not endpoint.exists():
            if process.poll() is not None or time.monotonic() >= deadline:
                raise SessionError("Kitty не открыла сокет для SSH-вкладок.")
            time.sleep(0.025)


def open_session(host: str, *, foreground: bool = False, activation_token: str | None = None) -> None:
    """Open ``ssh host`` in a new tab of the terminal chosen during installation.

    Raises :class:`SessionError` with a user-facing message when the session
    cannot be opened.
    """

    configured = configured_terminal()
    terminal = shutil.which(configured)
    ssh = shutil.which("ssh")
    if terminal is None or ssh is None:
        if terminal is None:
            raise SessionError(
                f"Не найден настроенный терминал: {configured}. "
                "Запустите install.sh повторно и выберите доступный терминал."
            )
        raise SessionError("Команда ssh не найдена.")

    if configured == "konsole" and not foreground:
        try:
            if open_konsole_current_window_tab(ssh, host):
                return
        except KonsoleDBusError as error:
            raise SessionError(str(error)) from error

    kitty_ssh_term = configured_kitty_ssh_term() if configured == "kitty" else None
    if configured == "kitty" and foreground:
        try:
            _open_gui_kitty(terminal, ssh, host, kitty_ssh_term, activation_token)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SessionError(f"Не удалось открыть вкладку Kitty: {error}") from error
        return
    if configured == "kitty":
        if open_kitty_current_window_tab(terminal, ssh, host, kitty_ssh_term, focus=foreground):
            return

    launch_env = os.environ | {"XDG_ACTIVATION_TOKEN": activation_token} if activation_token else None
    try:
        subprocess.Popen(
            terminal_command(configured, ssh, host, kitty_ssh_term),
            start_new_session=True,
            env=launch_env,
        )
    except OSError as error:
        raise SessionError(f"Не удалось открыть вкладку: {error}") from error


def run_cli() -> int:
    """Run the original curses interface."""

    hosts = load_hosts()

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("Интерактивный выбор необходимо запускать в терминале.")
        return 1

    while True:
        try:
            host = select_host(hosts)
        except KeyboardInterrupt:
            return 0
        except curses.error as error:
            print(f"Не удалось открыть интерактивный список: {error}")
            return 1
        if host is None:
            return 0

        try:
            open_session(host)
        except SessionError as error:
            print(error)
            return 1


def run_gui() -> int:
    """Run the Qt interface. Imported lazily to keep the CLI free of Qt."""

    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        print(
            "Не найден графический дисплей (DISPLAY/WAYLAND_DISPLAY).\n"
            "Запустите conn-ssh в графической сессии или используйте conn-ssh --cli."
        )
        return 1

    try:
        from conn_ssh_gui import run
    except ImportError as error:
        print(
            f"Не удалось загрузить графический интерфейс: {error}\n"
            "Установите зависимости (PySide6) или запустите conn-ssh --cli."
        )
        return 1
    return run()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="conn-ssh",
        description="Выбор SSH-хоста из ~/.ssh/config и подключение к нему.",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="использовать прежний интерфейс на базе curses",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    arguments = parser.parse_args(argv)

    if arguments.cli:
        return run_cli()
    return run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
