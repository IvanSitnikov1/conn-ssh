#!/usr/bin/env bash
# Remove Conn SSH and its desktop launcher for the current user.

set -Eeuo pipefail

readonly DESKTOP_FILE_NAME="io.github.ivansitnikov1.connssh.desktop"
readonly CLI_DESKTOP_FILE_NAME="io.github.ivansitnikov1.connssh-cli.desktop"
readonly LEGACY_DESKTOP_FILE_NAME="io.github.ivansitnikov1.sshconnect.desktop"
readonly DATA_HOME="${XDG_DATA_HOME:-"$HOME/.local/share"}"
readonly APPLICATIONS_DIR="$DATA_HOME/applications"
readonly INSTALLED_DESKTOP_FILE="$APPLICATIONS_DIR/$DESKTOP_FILE_NAME"
readonly INSTALLED_CLI_DESKTOP_FILE="$APPLICATIONS_DIR/$CLI_DESKTOP_FILE_NAME"
readonly LEGACY_DESKTOP_FILE="$APPLICATIONS_DIR/$LEGACY_DESKTOP_FILE_NAME"

if command -v pipx >/dev/null 2>&1; then
    pipx uninstall conn-ssh >/dev/null 2>&1 || true
fi

rm -f -- "$INSTALLED_DESKTOP_FILE"
rm -f -- "$INSTALLED_CLI_DESKTOP_FILE"
rm -f -- "$LEGACY_DESKTOP_FILE"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPLICATIONS_DIR" >/dev/null 2>&1 || true
fi

printf 'Conn SSH удалён. Ваши файлы ~/.ssh/config не изменялись.\n'
