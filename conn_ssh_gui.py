"""Qt interface for Conn SSH.

The module mirrors the curses interface: a grid of host cards with a background
availability check, plus add / edit / delete actions available both as buttons
and as hotkeys. SSH sessions are still opened by the terminal configured during
installation.
"""

from __future__ import annotations

import ctypes
import sys

import shiboken6
from collections.abc import Iterable

from PySide6.QtCore import (
    QEventLoop,
    QTimer,
    QMargins,
    QObject,
    QPoint,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import QFont, QFontMetrics, QPalette, QColor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

import ssh_connect as core


BACKGROUND = "#14161a"
CARD_BACKGROUND = "#1c2028"
BORDER = "#3a5f8a"
TITLE = "#4fc3f7"
HOST = "#ffffff"
DETAIL = "#4dd0e1"
AVAILABLE = "#4caf50"
UNAVAILABLE = "#e53935"
SELECTED_BACKGROUND = "#1f4f96"
SELECTED_BORDER = "#3584e4"
SELECTED_DETAIL = "#ffd54f"
SELECTED_AVAILABLE_BACKGROUND = "#1f6b3a"
SELECTED_UNAVAILABLE_BACKGROUND = "#8e2a1f"
HINT = "#4fc3f7"
ERROR = "#ff6b6b"

CARD_MIN_WIDTH = 180
CARD_MAX_WIDTH = 360
CARD_HEIGHT = 64
CARD_GAP = 12
MAX_WORKERS = 8

STATUS_MARKERS = {True: "●", False: "×", None: "◌"}

STYLESHEET = f"""
QWidget {{
    background-color: {BACKGROUND};
    color: {HOST};
}}
QLabel#title {{
    color: {TITLE};
    font-size: 16pt;
    font-weight: bold;
}}
QLabel#counter, QLabel#legend, QLabel#hint {{
    color: {HINT};
}}
QLabel#counter {{
    font-weight: bold;
}}
QLabel#legend, QLabel#hint {{
    color: #9aa7b4;
}}
QLabel#error {{
    color: {ERROR};
    font-weight: bold;
}}
QLabel#empty {{
    color: #9aa7b4;
    font-size: 12pt;
}}
QPushButton {{
    background-color: {CARD_BACKGROUND};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 6px 14px;
    color: {HOST};
}}
QPushButton:hover {{
    border-color: {SELECTED_BORDER};
    color: {TITLE};
}}
QPushButton:pressed {{
    background-color: {SELECTED_BACKGROUND};
}}
QPushButton:disabled {{
    color: #5c6672;
    border-color: #2a3440;
}}
QPushButton#primary {{
    background-color: {SELECTED_BACKGROUND};
    border-color: {SELECTED_BORDER};
    font-weight: bold;
}}
QPushButton#primary:hover {{
    background-color: #2a63b8;
    color: {HOST};
}}
QPushButton#danger {{
    border-color: {UNAVAILABLE};
    color: #ff9d9d;
}}
QPushButton#danger:hover {{
    background-color: {SELECTED_UNAVAILABLE_BACKGROUND};
    color: {HOST};
}}
QLineEdit {{
    background-color: {CARD_BACKGROUND};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 6px 8px;
    selection-background-color: {SELECTED_BACKGROUND};
}}
QLineEdit:focus {{
    border-color: {SELECTED_BORDER};
}}
QListWidget {{
    background-color: {CARD_BACKGROUND};
    border: 1px solid {BORDER};
    border-radius: 6px;
    outline: none;
}}
QListWidget::item {{
    padding: 4px 6px;
}}
QListWidget::item:selected {{
    background-color: {SELECTED_BACKGROUND};
    color: {HOST};
}}
QScrollArea {{
    border: none;
}}
QScrollBar:vertical {{
    background: {BACKGROUND};
    width: 10px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: #2f3b4a;
    border-radius: 5px;
    min-height: 30px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
"""


def apply_theme(application: QApplication) -> None:
    """Apply the dark, terminal-like look shared by every window."""

    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BACKGROUND))
    palette.setColor(QPalette.ColorRole.Base, QColor(CARD_BACKGROUND))
    palette.setColor(QPalette.ColorRole.Text, QColor(HOST))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(HOST))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(SELECTED_BACKGROUND))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(HOST))
    application.setPalette(palette)
    application.setStyleSheet(STYLESHEET)


class FlowLayout(QLayout):
    """Left-to-right layout that wraps items onto new rows."""

    def __init__(
        self,
        parent: QWidget | None = None,
        margins: QMargins | None = None,
        horizontal_spacing: int = CARD_GAP,
        vertical_spacing: int = CARD_GAP,
    ) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._horizontal_spacing = horizontal_spacing
        self._vertical_spacing = vertical_spacing
        self.setContentsMargins(margins or QMargins(0, 0, 0, 0))

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._layout(rect, apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )

    def _layout(self, rect: QRect, apply: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x = effective.x()
        y = effective.y()
        row_height = 0

        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._horizontal_spacing
            if x + hint.width() > effective.x() + effective.width() and row_height:
                x = effective.x()
                y += row_height + self._vertical_spacing
                next_x = x + hint.width() + self._horizontal_spacing
                row_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            row_height = max(row_height, hint.height())

        return y + row_height - rect.y() + margins.bottom()


class _CheckSignals(QObject):
    finished = Signal(str, bool, int)


class _CheckWorker(QRunnable):
    """Probe a single host without blocking the interface."""

    def __init__(
        self, alias: str, hostname: str, generation: int, signals: _CheckSignals
    ) -> None:
        super().__init__()
        self._alias = alias
        self._hostname = hostname
        self._generation = generation
        self._signals = signals

    def run(self) -> None:
        try:
            available = core.check_host_available(self._alias, self._hostname)
        except Exception:
            available = False
        self._signals.finished.emit(self._alias, available, self._generation)


class HostCard(QFrame):
    """A single host card: status marker, alias and resolved address."""

    clicked = Signal(int)
    activated = Signal(int)

    def __init__(self, index: int, alias: str, hostname: str) -> None:
        super().__init__()
        self.index = index
        self.alias = alias
        self.hostname = hostname
        self._selected = False
        self._available: bool | None = None

        self.setObjectName("card")
        self.setFixedHeight(CARD_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(2)

        self._alias_label = QLabel()
        self._alias_label.setFont(_monospace_font(bold=True))
        layout.addWidget(self._alias_label)

        self._detail_label = QLabel()
        self._detail_label.setFont(_monospace_font())
        layout.addWidget(self._detail_label)

        self._apply_state()

    def set_selected(self, selected: bool) -> None:
        if self._selected == selected:
            return
        self._selected = selected
        self._apply_state()

    def set_available(self, available: bool | None) -> None:
        if self._available == available:
            return
        self._available = available
        self._apply_state()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_texts()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.index)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.index)
            self.activated.emit(self.index)
        super().mouseDoubleClickEvent(event)

    def _update_texts(self) -> None:
        width = max(0, self.width() - 20)
        marker = STATUS_MARKERS[self._available]
        metrics = QFontMetrics(self._alias_label.font())
        self._alias_label.setText(
            metrics.elidedText(f"{marker} {self.alias}", Qt.TextElideMode.ElideRight, width)
        )
        detail_metrics = QFontMetrics(self._detail_label.font())
        detail = self.hostname or "адрес из SSH config"
        self._detail_label.setText(
            detail_metrics.elidedText(
                f"  {detail}", Qt.TextElideMode.ElideRight, width
            )
        )

    def _apply_state(self) -> None:
        if self._selected and self._available:
            border, background = AVAILABLE, SELECTED_AVAILABLE_BACKGROUND
            alias_color, detail_color = HOST, "#d7f5dd"
        elif self._selected and self._available is False:
            border, background = UNAVAILABLE, SELECTED_UNAVAILABLE_BACKGROUND
            alias_color, detail_color = HOST, "#ffd0d0"
        elif self._selected:
            border, background = SELECTED_BORDER, SELECTED_BACKGROUND
            alias_color, detail_color = HOST, SELECTED_DETAIL
        elif self._available:
            border, background = AVAILABLE, CARD_BACKGROUND
            alias_color, detail_color = AVAILABLE, DETAIL
        elif self._available is False:
            border, background = UNAVAILABLE, CARD_BACKGROUND
            alias_color, detail_color = UNAVAILABLE, DETAIL
        else:
            border, background = BORDER, CARD_BACKGROUND
            alias_color, detail_color = HOST, DETAIL

        width = 2 if self._selected else 1
        self.setStyleSheet(
            f"QFrame#card {{ border: {width}px solid {border};"
            f" border-radius: 8px; background-color: {background}; }}"
            f"QFrame#card QLabel {{ background-color: transparent; }}"
            f"QLabel {{ color: {alias_color}; }}"
        )
        self._alias_label.setStyleSheet(
            f"color: {alias_color}; font-weight: bold;"
        )
        self._detail_label.setStyleSheet(f"color: {detail_color};")
        self._update_texts()


class HostFormDialog(QDialog):
    """Add or edit a single SSH connection."""

    LABELS = ("Название подключения", "HostName / IP-адрес", "Пользователь")

    def __init__(
        self, parent: QWidget | None = None, original_alias: str | None = None
    ) -> None:
        super().__init__(parent)
        self._original_alias = original_alias
        self.saved_alias: str | None = None

        self.setWindowTitle(
            "Редактирование SSH-подключения"
            if original_alias is not None
            else "Новое SSH-подключение"
        )
        self.setMinimumWidth(420)

        if original_alias is not None:
            try:
                values = list(core.load_host_fields(original_alias))
                self._initial_error = ""
            except (OSError, ValueError) as error:
                values = ["", "", ""]
                self._initial_error = str(error)
        else:
            values = ["", "", ""]
            self._initial_error = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        title = QLabel(self.windowTitle())
        title.setObjectName("title")
        layout.addWidget(title)

        description = QLabel(
            "Измените параметры выбранного подключения"
            if original_alias is not None
            else "Заполните параметры, которые будут добавлены в ~/.ssh/config"
        )
        description.setObjectName("legend")
        description.setWordWrap(True)
        layout.addWidget(description)

        self._fields: list[QLineEdit] = []
        for label_text, value in zip(self.LABELS, values):
            label = QLabel(label_text)
            layout.addWidget(label)
            field = QLineEdit(value)
            layout.addWidget(field)
            self._fields.append(field)

        self._error_label = QLabel(self._initial_error)
        self._error_label.setObjectName("error")
        self._error_label.setWordWrap(True)
        self._error_label.setVisible(bool(self._initial_error))
        layout.addWidget(self._error_label)

        buttons = QDialogButtonBox()
        save_button = buttons.addButton(
            "Сохранить", QDialogButtonBox.ButtonRole.AcceptRole
        )
        save_button.setDefault(True)
        save_button.setObjectName("primary")
        cancel_button = buttons.addButton(
            "Отмена", QDialogButtonBox.ButtonRole.RejectRole
        )
        cancel_button.setObjectName("danger")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._fields[0].setFocus()

    def _save(self) -> None:
        alias, hostname, user = (field.text().strip() for field in self._fields)
        try:
            if self._original_alias is None:
                core.add_host(alias, hostname, user)
            else:
                core.edit_host(self._original_alias, alias, hostname, user)
        except (OSError, ValueError) as error:
            self._error_label.setText(str(error))
            self._error_label.setVisible(True)
            return
        self.saved_alias = alias
        self.accept()


class DeleteHostsDialog(QDialog):
    """Pick several connections and delete them after confirmation."""

    def __init__(self, hosts: Iterable[tuple[str, str]], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Удаление подключений")
        self.setMinimumSize(460, 320)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        title = QLabel("Удаление подключений")
        title.setObjectName("title")
        layout.addWidget(title)

        hint = QLabel("Отметьте подключения, которые нужно удалить")
        hint.setObjectName("legend")
        layout.addWidget(hint)

        self._list = QListWidget()
        self._list.setFont(_monospace_font())
        for alias, hostname in hosts:
            item = QListWidgetItem(f"{alias:<22}  {hostname or 'адрес из SSH config'}")
            item.setData(Qt.ItemDataRole.UserRole, alias)
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            item.setCheckState(Qt.CheckState.Unchecked)
            self._list.addItem(item)
        if self._list.count():
            self._list.setCurrentRow(0)
        self._list.itemChanged.connect(self._update_state)
        layout.addWidget(self._list, stretch=1)

        self._status = QLabel("Отмечено: 0")
        self._status.setObjectName("hint")
        layout.addWidget(self._status)

        buttons = QDialogButtonBox()
        self._delete_button = buttons.addButton(
            "Удалить", QDialogButtonBox.ButtonRole.AcceptRole
        )
        self._delete_button.setObjectName("danger")
        self._delete_button.setEnabled(False)
        buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._delete)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def marked_aliases(self) -> set[str]:
        aliases: set[str] = set()
        for row in range(self._list.count()):
            item = self._list.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                aliases.add(item.data(Qt.ItemDataRole.UserRole))
        return aliases

    def _update_state(self) -> None:
        count = len(self.marked_aliases())
        self._status.setText(f"Отмечено: {count}")
        self._delete_button.setEnabled(count > 0)

    def _delete(self) -> None:
        aliases = self.marked_aliases()
        if not aliases:
            return
        answer = QMessageBox.question(
            self,
            "Подтверждение",
            f"Удалить выбранные подключения ({len(aliases)})?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            core.delete_hosts(aliases)
        except OSError as error:
            QMessageBox.critical(self, "Ошибка", str(error))
            return
        self.accept()


class _CardArea(QWidget):
    """Scrollable area that keeps the cards in an adaptive grid."""

    def __init__(self, on_reflow) -> None:
        super().__init__()
        self._on_reflow = on_reflow
        self.columns = 1
        self._layout = FlowLayout(self)
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.MinimumExpanding
        )

    def card_layout(self) -> FlowLayout:
        return self._layout

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._layout.heightForWidth(width)

    def sizeHint(self) -> QSize:
        width = self.width() or CARD_MIN_WIDTH
        return QSize(width, self.heightForWidth(width))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._on_reflow(self.width())


def _activation_token(window: QWidget) -> str | None:
    """Get a fresh Wayland launch token from the Qt window handling the input."""
    if not QApplication.platformName().startswith("wayland") or not window.windowHandle():
        return None

    # PySide exposes the input serial but does not bind Qt's Wayland window
    # token request. Resolve the versioned window interface in the loaded Qt.
    try:
        serial = QApplication.instance().nativeInterface().lastInputSerial()
        resolve = ctypes.CDLL("libQt6Gui.so.6")._ZNK7QWindow16resolveInterfaceEPKci
        request = ctypes.CDLL("libQt6WaylandClient.so.6")._ZN15QtWaylandClient14QWaylandWindow25requestXdgActivationTokenEj
    except (AttributeError, OSError):
        return None
    resolve.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    resolve.restype = ctypes.c_void_p
    ptr = resolve(shiboken6.getCppPointer(window.windowHandle())[0], b"QWaylandWindow", 1)
    if not ptr or not serial:
        return None
    native = shiboken6.wrapInstance(ptr, QObject)
    if native.metaObject().className() != "QtWaylandClient::QWaylandWindow":
        return None
    request.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    request.restype = None

    loop = QEventLoop()
    timeout = QTimer(loop)
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    token = None

    def received(value: str) -> None:
        nonlocal token
        token = value
        loop.quit()

    connection = native.xdgActivationTokenCreated.connect(received)
    try:
        request(ptr, serial)
        if token is None:
            timeout.start(1000)
            loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
    finally:
        QObject.disconnect(connection)
    return token or None


class MainWindow(QWidget):
    """Main window: host cards plus action buttons."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Conn SSH")
        self.resize(900, 620)
        self.setMinimumSize(480, 320)

        self._hosts: list[tuple[str, str]] = []
        self._cards: list[HostCard] = []
        self._statuses: dict[str, bool | None] = {}
        self._selected = 0
        self._generation = 0
        self._signals = _CheckSignals()
        self._signals.finished.connect(self._on_check_finished)
        self._pool = QThreadPool(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("Выберите SSH-хост")
        title.setObjectName("title")
        header.addWidget(title)
        header.addStretch(1)
        self._counter = QLabel("0 хостов")
        self._counter.setObjectName("counter")
        header.addWidget(self._counter)
        root.addLayout(header)

        legend = QLabel("● доступен   ◌ проверка   × недоступен")
        legend.setObjectName("legend")
        root.addWidget(legend)

        self._scroll = QScrollArea()
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._area = _CardArea(self._reflow_cards)
        self._scroll.setWidget(self._area)
        root.addWidget(self._scroll, stretch=1)

        self._empty_label = QLabel("Подключений пока нет — добавьте первое")
        self._empty_label.setObjectName("empty")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setVisible(False)
        root.addWidget(self._empty_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._add_button = self._make_button(
            "Добавить", "A / Ф", self._add_host, object_name=None
        )
        self._edit_button = self._make_button(
            "Редактировать", "E / У", self._edit_host, object_name=None
        )
        self._delete_button = self._make_button(
            "Удалить", "D / В", self._delete_hosts, object_name="danger"
        )
        actions.addWidget(self._add_button)
        actions.addWidget(self._edit_button)
        actions.addWidget(self._delete_button)
        actions.addStretch(1)
        self._connect_button = self._make_button(
            "Подключиться", "Enter", self._connect, object_name="primary"
        )
        actions.addWidget(self._connect_button)
        root.addLayout(actions)

        hint = QLabel(
            "←↑↓→ / hjkl  выбор   Enter  подключиться   "
            "A  добавить   E  изменить   D  удалить   Q  выход"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.reload()

    # -- data -----------------------------------------------------------

    def reload(self, select_alias: str | None = None) -> None:
        try:
            self._hosts = core.load_hosts()
        except OSError as error:
            self._hosts = []
            QMessageBox.critical(self, "Ошибка", f"Не удалось прочитать SSH config: {error}")

        self._statuses = {alias: None for alias, _ in self._hosts}
        self._rebuild_cards()

        if select_alias is not None:
            for index, (alias, _) in enumerate(self._hosts):
                if alias == select_alias:
                    self._selected = index
                    break
        self._selected = min(self._selected, max(0, len(self._hosts) - 1))
        self._update_selection()
        self._start_checks()

    def _rebuild_cards(self) -> None:
        layout = self._area.card_layout()
        while layout.count():
            layout.takeAt(0).widget().deleteLater()
        self._cards = []

        for index, (alias, hostname) in enumerate(self._hosts):
            card = HostCard(index, alias, hostname)
            card.clicked.connect(self._select_index)
            card.activated.connect(lambda _index: self._connect())
            layout.addWidget(card)
            self._cards.append(card)

        self._empty_label.setVisible(not self._hosts)
        self._scroll.setVisible(bool(self._hosts))
        self._reflow_cards(self._area.width())
        self._update_counter()
        self._edit_button.setEnabled(bool(self._hosts))
        self._delete_button.setEnabled(bool(self._hosts))
        self._connect_button.setEnabled(bool(self._hosts))

    def _reflow_cards(self, width: int) -> None:
        if not self._cards:
            self._area.columns = 1
            return
        usable = max(CARD_MIN_WIDTH, width)
        columns = max(1, (usable + CARD_GAP) // (CARD_MIN_WIDTH + CARD_GAP))
        columns = min(columns, len(self._cards))
        card_width = min(
            CARD_MAX_WIDTH, (usable - CARD_GAP * (columns - 1)) // columns
        )
        self._area.columns = columns
        for card in self._cards:
            card.setFixedWidth(card_width)
        self._area.card_layout().invalidate()

    def _update_counter(self) -> None:
        if self._hosts:
            self._counter.setText(f"{self._selected + 1} / {len(self._hosts)}")
        else:
            self._counter.setText("0 хостов")

    # -- availability checks ---------------------------------------------

    def _start_checks(self) -> None:
        self._generation += 1
        generation = self._generation
        self._pool.clear()
        if not self._hosts:
            return
        self._pool.setMaxThreadCount(min(MAX_WORKERS, len(self._hosts)))
        for alias, hostname in self._hosts:
            self._pool.start(_CheckWorker(alias, hostname, generation, self._signals))

    def _on_check_finished(self, alias: str, available: bool, generation: int) -> None:
        if generation != self._generation or alias not in self._statuses:
            return
        self._statuses[alias] = available
        for card in self._cards:
            if card.alias == alias:
                card.set_available(available)

    # -- selection --------------------------------------------------------

    def _select_index(self, index: int) -> None:
        if not self._hosts:
            return
        self._selected = max(0, min(index, len(self._hosts) - 1))
        self._update_selection()

    def _update_selection(self) -> None:
        for card in self._cards:
            card.set_selected(card.index == self._selected)
        if 0 <= self._selected < len(self._cards):
            self._scroll.ensureWidgetVisible(self._cards[self._selected])
        self._update_counter()

    def _move(self, delta: int) -> None:
        if not self._hosts:
            return
        self._select_index(self._selected + delta)

    def selected_alias(self) -> str | None:
        if not self._hosts:
            return None
        return self._hosts[self._selected][0]

    # -- actions ----------------------------------------------------------

    def _add_host(self) -> None:
        dialog = HostFormDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.saved_alias:
            self.reload(select_alias=dialog.saved_alias)

    def _edit_host(self) -> None:
        alias = self.selected_alias()
        if alias is None:
            return
        dialog = HostFormDialog(self, original_alias=alias)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.saved_alias:
            self.reload(select_alias=dialog.saved_alias)

    def _delete_hosts(self) -> None:
        if not self._hosts:
            return
        dialog = DeleteHostsDialog(self._hosts, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.reload()

    def _connect(self) -> None:
        alias = self.selected_alias()
        if alias is None:
            return
        try:
            core.open_session(alias, foreground=True, activation_token=_activation_token(self))
        except core.SessionError as error:
            QMessageBox.critical(self, "Не удалось подключиться", str(error))

    # -- input ------------------------------------------------------------

    def keyPressEvent(self, event) -> None:
        key = event.key()
        text = event.text()
        columns = max(1, self._area.columns)

        if key == Qt.Key.Key_Left or text in ("h", "H", "р", "Р"):
            if self._selected % columns:
                self._move(-1)
        elif key == Qt.Key.Key_Right or text in ("l", "L", "д", "Д"):
            if self._selected % columns < columns - 1:
                self._move(1)
        elif key == Qt.Key.Key_Up or text in ("k", "K", "л", "Л"):
            self._move(-columns)
        elif key == Qt.Key.Key_Down or text in ("j", "J", "о", "О"):
            self._move(columns)
        elif key == Qt.Key.Key_Home or text in ("g", "п"):
            self._select_index(0)
        elif key == Qt.Key.Key_End or text in ("G", "П"):
            self._select_index(len(self._hosts) - 1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._connect()
        elif text in ("a", "A", "ф", "Ф"):
            self._add_host()
        elif text in ("e", "E", "у", "У"):
            self._edit_host()
        elif text in ("d", "D", "в", "В") or key == Qt.Key.Key_Delete:
            self._delete_hosts()
        elif key == Qt.Key.Key_Escape or text in ("q", "Q", "й", "Й"):
            self.close()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self._generation += 1
        self._pool.clear()
        self._pool.waitForDone()
        super().closeEvent(event)

    # -- helpers ----------------------------------------------------------

    def _make_button(
        self, text: str, shortcut: str, slot, object_name: str | None
    ) -> QPushButton:
        button = QPushButton(text)
        button.setToolTip(f"Горячая клавиша: {shortcut}")
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if object_name:
            button.setObjectName(object_name)
        button.clicked.connect(slot)
        return button


def _monospace_font(bold: bool = False) -> QFont:
    font = QFont("Monospace")
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setBold(bold)
    return font


def run(argv: list[str] | None = None) -> int:
    """Create the application, show the main window and start the event loop."""

    application = QApplication.instance()
    if application is None:
        application = QApplication(argv if argv is not None else sys.argv)
    application.setApplicationName("Conn SSH")
    application.setApplicationVersion(core.__version__)
    apply_theme(application)

    window = MainWindow()
    window.show()
    return application.exec()
