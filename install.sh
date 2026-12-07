#!/usr/bin/env bash
# Install Conn SSH and add it to the desktop application menu.

set -Eeuo pipefail

readonly PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly DESKTOP_FILE="$PROJECT_DIR/desktop/io.github.ivansitnikov1.connssh.desktop"
readonly CLI_DESKTOP_FILE="$PROJECT_DIR/desktop/io.github.ivansitnikov1.connssh-cli.desktop"
readonly DATA_HOME="${XDG_DATA_HOME:-"$HOME/.local/share"}"
readonly APPLICATIONS_DIR="$DATA_HOME/applications"
readonly CONFIG_HOME="${XDG_CONFIG_HOME:-"$HOME/.config"}"
readonly CONFIG_DIR="$CONFIG_HOME/conn-ssh"
readonly CONFIG_FILE="$CONFIG_DIR/config"
readonly LEGACY_DESKTOP_FILE="$APPLICATIONS_DIR/io.github.ivansitnikov1.sshconnect.desktop"

fail() {
    printf 'Ошибка: %s\n' "$*" >&2
    exit 1
}

command -v python3 >/dev/null 2>&1 || fail 'Не найден Python 3.'
command -v pipx >/dev/null 2>&1 || fail \
    'Не найден pipx. Установите его через менеджер пакетов (например, sudo pacman -S python-pipx).'
command -v ssh >/dev/null 2>&1 || fail 'Не найден клиент OpenSSH (ssh).'
[[ -f $DESKTOP_FILE ]] || fail "Не найден ярлык приложения: $DESKTOP_FILE"
[[ -f $CLI_DESKTOP_FILE ]] || fail "Не найден ярлык приложения: $CLI_DESKTOP_FILE"
[[ -t 0 && -t 1 ]] || fail \
    'Для выбора терминала запустите install.sh в интерактивном терминале.'

choose_terminal() {
    local choice

    while true; do
        printf '\nВыберите терминал для SSH-подключений:\n'
        printf '  1) GNOME Terminal\n'
        printf '  2) Konsole\n'
        printf '  3) Kitty\n'
        read -r -p 'Ваш выбор [1-3]: ' choice

        case "$choice" in
            1)
                SELECTED_TERMINAL='gnome-terminal'
                return 0
                ;;
            2)
                SELECTED_TERMINAL='konsole'
                return 0
                ;;
            3)
                SELECTED_TERMINAL='kitty'
                return 0
                ;;
            *)
                printf 'Введите 1, 2 или 3.\n' >&2
                ;;
        esac
    done
}

configure_konsole_dbus() {
    local answer

    [[ $SELECTED_TERMINAL == 'konsole' ]] || return 0
    command -v gdbus >/dev/null 2>&1 || fail \
        'Для работы с вкладкой текущего окна Konsole не найдена команда gdbus (пакет glib2).'

    printf '\nЧтобы Conn SSH открывал подключение во вкладке текущего окна Konsole,\n'
    printf 'нужно включить чувствительный к безопасности D-Bus API Konsole.\n'
    printf 'Это позволит программам вашей пользовательской D-Bus-сессии отправлять\n'
    printf 'команды в Konsole. Включать его следует только осознанно.\n'

    while true; do
        read -r -p 'Включить эту возможность? [y/N]: ' answer
        case "$answer" in
            [YyДд]|[Yy][Ee][Ss]|[Дд][Аа])
                command -v kwriteconfig6 >/dev/null 2>&1 || fail \
                    'Не найдена команда kwriteconfig6, необходимая для настройки Konsole.'
                kwriteconfig6 --file konsolerc --group KonsoleWindow \
                    --key EnableSecuritySensitiveDBusAPI true
                KONSOLE_DBUS_ENABLED='true'
                return 0
                ;;
            ''|[Nn]|[Nn][Oo]|[Нн][Ее][Тт])
                printf 'Без этого Conn SSH не сможет гарантированно открыть вкладку в текущем окне Konsole.\n'
                return 0
                ;;
            *)
                printf 'Введите y или n.\n' >&2
                ;;
        esac
    done
}

print_kitty_remote_control_hint() {
    [[ $SELECTED_TERMINAL == 'kitty' ]] || return 0

    printf '\nЧтобы Conn SSH открывал SSH во вкладке текущего окна Kitty, добавьте\n'
    printf 'в ~/.config/kitty/kitty.conf следующую строку и перезапустите Kitty:\n'
    printf '  allow_remote_control yes\n'
}

configure_kitty_ssh_term() {
    local answer

    [[ $SELECTED_TERMINAL == 'kitty' ]] || return 0

    printf '\nДля SSH-сеансов, открываемых через Kitty, можно установить\n'
    printf 'TERM=xterm-256color. Это также добавит в конфигурацию текущей\n'
    printf "%s\n" "оболочки alias ssh='TERM=xterm-256color ssh'."

    while true; do
        read -r -p 'Включить эту настройку? [y/N]: ' answer
        case "$answer" in
            [YyДд]|[Yy][Ee][Ss]|[Дд][Аа])
                KITTY_SSH_TERM='xterm-256color'
                return 0
                ;;
            ''|[Nn]|[Nn][Oo]|[Нн][Ее][Тт])
                return 0
                ;;
            *)
                printf 'Введите y или n.\n' >&2
                ;;
        esac
    done
}

shell_config_for_current_shell() {
    case "${SHELL:-}" in
        */zsh|zsh)
            printf '%s\n' "${ZDOTDIR:-"$HOME"}/.zshrc"
            ;;
        */bash|bash)
            printf '%s\n' "$HOME/.bashrc"
            ;;
        *)
            return 1
            ;;
    esac
}

install_ssh_term_alias() {
    local shell_config
    local alias_line="alias ssh='TERM=xterm-256color ssh'"

    [[ -n $KITTY_SSH_TERM ]] || return 0
    if ! shell_config=$(shell_config_for_current_shell); then
        printf 'Не удалось определить конфигурационный файл текущей оболочки;\n' >&2
        printf 'добавьте вручную: %s\n' "$alias_line" >&2
        return 0
    fi

    if [[ -f $shell_config ]] && grep -Fqx "$alias_line" "$shell_config"; then
        return 0
    fi
    if [[ -f $shell_config ]] && grep -Eq '^[[:space:]]*alias[[:space:]]+ssh=' "$shell_config"; then
        printf 'В %s уже задан alias ssh; существующее значение не изменено.\n' \
            "$shell_config" >&2
        return 0
    fi

    mkdir -p "$(dirname -- "$shell_config")"
    printf '\n# Added by Conn SSH for Kitty SSH sessions.\n%s\n' "$alias_line" \
        >> "$shell_config"
}

SELECTED_TERMINAL=''
KONSOLE_DBUS_ENABLED='false'
KITTY_SSH_TERM=''
choose_terminal
command -v "$SELECTED_TERMINAL" >/dev/null 2>&1 || fail \
    "Не найден выбранный терминал: $SELECTED_TERMINAL"
configure_konsole_dbus
print_kitty_remote_control_hint
configure_kitty_ssh_term

# Remove only the previous package name introduced by an earlier development
# version, so the user receives just the conn-ssh command after this install.
pipx uninstall ssh-connect-app >/dev/null 2>&1 || true

# Recreate our managed environment instead of using ``pipx install --force``.
# With pipx's uv backend, --force can try to create a virtual environment over
# the existing one and fail before the package is installed.
pipx uninstall conn-ssh >/dev/null 2>&1 || true
pipx install "$PROJECT_DIR"

mkdir -p "$APPLICATIONS_DIR"
install -m 644 "$DESKTOP_FILE" "$APPLICATIONS_DIR/$(basename -- "$DESKTOP_FILE")"
install -m 644 "$CLI_DESKTOP_FILE" "$APPLICATIONS_DIR/$(basename -- "$CLI_DESKTOP_FILE")"
rm -f -- "$LEGACY_DESKTOP_FILE"

mkdir -p "$CONFIG_DIR"
config_temporary_file=$(mktemp "$CONFIG_DIR/.config.XXXXXX")
trap 'rm -f -- "$config_temporary_file"' EXIT
printf 'terminal=%s\n' "$SELECTED_TERMINAL" > "$config_temporary_file"
if [[ -n $KITTY_SSH_TERM ]]; then
    printf 'kitty_ssh_term=%s\n' "$KITTY_SSH_TERM" >> "$config_temporary_file"
fi
chmod 600 "$config_temporary_file"
mv -- "$config_temporary_file" "$CONFIG_FILE"
trap - EXIT
install_ssh_term_alias

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPLICATIONS_DIR" >/dev/null 2>&1 || true
fi

printf 'Conn SSH установлен. Терминал: %s. Запуск: conn-ssh (GUI), conn-ssh --cli или через меню приложений.\n' \
    "$SELECTED_TERMINAL"
if [[ $KONSOLE_DBUS_ENABLED == 'true' ]]; then
    printf 'Перезапустите Konsole, чтобы подключение открывалось в его текущем окне.\n'
fi
