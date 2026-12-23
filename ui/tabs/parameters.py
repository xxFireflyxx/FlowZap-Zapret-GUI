"""
ui/tabs/parameters.py — Вкладка «Параметры» (PySide6): DNS-серверы, списки
zapret и Telegram Proxy.

Три раздела, на экране один — переключатель в шапке страницы (SECTIONS;
выбранный запоминается в config["ui"]["parameters_section"]): список
DNS-серверов (добавить / изменить / удалить / замерить; встроенные — только
замерить), списки сайтов zapret вкладками и карточка Telegram Proxy
(ui/tabs/parameters_tgproxy.py). Раньше всё стояло одной страницей, и
длинный список сайтов уводил Telegram Proxy за край окна. Спрятанные
разделы живут как обычно — сигналы и фоновые результаты обновляют их и
скрытыми.

Активный сервер — всегда config["dns"]["pairs"][0]; выбирается он на главной
(DashboardTab), здесь только помечен — одно действие, одно место.
"""

import html
import ipaddress
import logging
import re
import shutil
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from ui.i18n import join_text, localized, set_localized, set_text, tr
from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.system import winproc
from core.dns.builtin import builtin_names, is_builtin_dns
from ui.tabs.parameters_tgproxy import TgProxyCard
from ui.theme import theme
from ui.widgets.animation import cascade_in, page_steps
from ui.widgets.base import AutoHideLabel, Glyph, button, label, set_tone
from ui.widgets.controls import IconButton, SegmentedControl
from ui.widgets.layout import Page

log = logging.getLogger(__name__)

def _ip_error(value: str, version: int, what: str) -> str | None:
    """Пусто или IP нужной версии — None, иначе текст ошибки. Только IP:
    имя сервера (dns.google) Windows как DNS не принимает — раньше оно
    проходило здесь, а ошибка всплывала только при включении DNS."""
    if not value:
        return None
    try:
        if ipaddress.ip_address(value).version == version:
            return None
    except ValueError:
        pass
    return tr("{0}: «{1}» — не IPv{2}-адрес", what, value, version) + (tr(", например 1.1.1.1") if version == 4
                                                          else tr(", например 2606:4700:4700::1111"))

# Сайты для проверки через DNS — заблокированные/ограниченные в РФ
_CHECK_DOMAINS = ["intel.com", "chat.openai.com", "claude.ai"]


def _build_dns_query(domain: str) -> bytes:
    """Собрать DNS A-запрос для домена. Перенесено без изменений."""
    buf = b"\x04\xd2\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
    for part in domain.encode().split(b"."):
        buf += bytes([len(part)]) + part
    buf += b"\x00\x00\x01\x00\x01"
    return buf


def _dns_query_ping(server: str, timeout: float = 3.0) -> str:
    """Замерить RTT DNS-запроса к серверу. Перенесено без изменений."""
    import socket
    import time

    total_ms = 0
    success = 0
    family = socket.AF_INET6 if ":" in server else socket.AF_INET     # пара только с IPv6 — тоже замеряется
    for domain in _CHECK_DOMAINS:
        query = _build_dns_query(domain)
        try:
            sock = socket.socket(family, socket.SOCK_DGRAM)
            sock.settimeout(timeout)
            t0 = time.perf_counter()
            sock.sendto(query, (server, 53))
            data, _ = sock.recvfrom(512)
            ms = int((time.perf_counter() - t0) * 1000)
            sock.close()
            ancount = (data[6] << 8) | data[7] if len(data) > 7 else 0
            if ancount > 0:
                total_ms += ms
                success += 1
        except Exception:
            pass
    if success == 0:
        return tr("— (не отвечает)")
    return tr("{0} мс", total_ms // success)


# ── Списки zapret (list-general-user.txt и т.д.) ────────────────────────

# (файл, понятное название, пояснение). Только свои списки пользователя
# (*-user.txt): списки Flowseal (вкладка «Core» до 1.1.2 — ipset-exclude.txt)
# здесь не правятся — обновление zapret всё равно вернуло бы их как были.
STATUS_HIDE_MS = 5000                       # сколько видна строка «✓ Добавлено» и т.п.
RESULT_TONES = ("success", "warning", "error")  # итог действия; без tone — подсказка поиска

LIST_FILES = [
    ("list-general-user.txt",  tr("Обходить"),
     tr("Сайты, к которым применяется обход — вдобавок к встроенным спискам.")),
    ("list-exclude-user.txt",  tr("Не трогать"),
     tr("Сайты, которые обход не трогает: банки, госуслуги и всё, что ломается.")),
    ("ipset-exclude-user.txt", tr("IP-исключения"),
     tr("IP-адреса и подсети (например 1.2.3.0/24), которые обход не трогает.")),
]

CONFLICT_PAIRS = [
    ("list-general-user.txt", "list-exclude-user.txt"),
]

# Домен для списков; IP и подсети (/24 и т.п.) — _valid_ip_entry. Зона —
# буквы или punycode (xn--p1ai — это .рф)
_RE_LIST_DOMAIN = re.compile(
    r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?\.)+(?:[a-zA-Z]{2,}|xn--[a-zA-Z0-9\-]{2,59})$"
)


def _valid_ip_entry(value: str) -> bool:
    """IPv4/IPv6 или подсеть. Не регулярка «цифры через точку»: 999.1.1.1
    проходил, а с таким адресом в списке winws может не запуститься."""
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        return False
    return network.prefixlen > 0        # /0 — весь интернет: в исключениях обход выключился бы целиком


def _valid_list_entry(filename: str, value: str) -> bool:
    """ipset-* winws сверяет с IP-адресом, остальные списки — с именем сайта:
    домен в IP-исключениях (и IP в списке сайтов) ни на что бы не влиял."""
    if filename.startswith("ipset"):
        return _valid_ip_entry(value)
    return bool(_RE_LIST_DOMAIN.match(value))


def _display(value: str) -> str:
    """Как запись видит человек: xn--…-метки домена — обратно в буквы
    (xn--c1aapkosapc.xn--p1ai → госуслуги.рф). В файле остаётся punycode —
    так имя сайта видит winws."""
    if "xn--" not in value:
        return value
    labels = []
    for part in value.split("."):
        if part.startswith("xn--"):
            try:
                part = part.encode("ascii").decode("idna")
            except UnicodeError:
                pass        # не настоящий punycode — показываем как есть
        labels.append(part)
    return ".".join(labels)


def _ping_addr(pair: dict) -> str:
    """Какой адрес пары замерять: основной IPv4, а у пары только с IPv6 — его."""
    return pair.get("ipv4_main") or pair.get("ipv6_main") or ""


def _shown(values) -> str:
    return ", ".join(_display(v) for v in values)


def _is_comment(line: str) -> bool:
    return line.startswith(("#", ";", "//"))


def _list_meta(filename: str) -> tuple:
    return next((m for m in LIST_FILES if m[0] == filename), (filename, filename, ""))


class _AddDnsDialog(QDialog):
    """Модальный диалог добавления DNS-сервера; с pair — изменение существующего."""

    def __init__(self, parent=None, pair: dict | None = None, reserved: set[str] = frozenset(),
                 taken: set[str] = frozenset()):
        super().__init__(parent)
        self._reserved = reserved      # имена встроенных серверов (нижний регистр)
        self._taken = taken            # основные IPv4 других серверов — повтор видно сразу, в окне
        set_localized(self, "setWindowTitle", tr("Изменить DNS") if pair else tr("Добавить DNS"))
        self.setMinimumWidth(420)
        self.result_pair: dict | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)
        layout.addWidget(label(tr("Изменить DNS-сервер") if pair else tr("Новый DNS-сервер"), role="section"))
        layout.addWidget(label(tr("Достаточно основного IPv4-адреса, остальные поля — по желанию."),
                               role="muted", wrap=True))

        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._name = QLineEdit()
        set_localized(self._name, "setPlaceholderText", tr("Например: Мой DNS"))
        self._ipv4_main = QLineEdit()
        set_localized(self._ipv4_main, "setPlaceholderText", "1.1.1.1")
        self._ipv4_backup = QLineEdit()
        set_localized(self._ipv4_backup, "setPlaceholderText", "1.0.0.1")
        self._ipv6_main = QLineEdit()
        self._ipv6_backup = QLineEdit()
        form.addRow(label(tr("Название"), role="muted"), self._name)
        form.addRow(label(tr("IPv4 основной"), role="muted"), self._ipv4_main)
        form.addRow(label(tr("IPv4 запасной"), role="muted"), self._ipv4_backup)
        form.addRow(label(tr("IPv6 основной"), role="muted"), self._ipv6_main)
        form.addRow(label(tr("IPv6 запасной"), role="muted"), self._ipv6_backup)
        layout.addLayout(form)
        if pair:
            for field, key in ((self._name, "name"), (self._ipv4_main, "ipv4_main"),
                               (self._ipv4_backup, "ipv4_backup"), (self._ipv6_main, "ipv6_main"),
                               (self._ipv6_backup, "ipv6_backup")):
                field.setText(pair.get(key, ""))

        self._error = label("", role="hint", tone="error", wrap=True)
        self._error.setVisible(False)
        layout.addWidget(self._error)

        buttons = QDialogButtonBox()
        save = buttons.addButton(tr("Сохранить"), QDialogButtonBox.AcceptRole)
        save.setProperty("variant", "primary")
        cancel = buttons.addButton(tr("Отмена"), QDialogButtonBox.RejectRole)
        for b in (save, cancel):
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumWidth(110)
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _fail(self, text: str) -> None:
        set_text(self._error, text)
        self._error.setVisible(True)

    def _on_save(self) -> None:
        ipv4_m = self._ipv4_main.text().strip()
        ipv4_b = self._ipv4_backup.text().strip()
        ipv6_m = self._ipv6_main.text().strip()
        ipv6_b = self._ipv6_backup.text().strip()

        if not ipv4_m and not ipv6_m:
            self._fail(tr("Укажите основной адрес — IPv4 или IPv6."))
            return
        for value, version, what in ((ipv4_m, 4, tr("IPv4 основной")), (ipv4_b, 4, tr("IPv4 запасной")),
                                     (ipv6_m, 6, tr("IPv6 основной")), (ipv6_b, 6, tr("IPv6 запасной"))):
            error = _ip_error(value, version, what)
            if error:
                self._fail(error)
                return

        if ipv4_m and ipv4_m in self._taken:
            self._fail(tr("Сервер с адресом {0} уже есть в списке.", ipv4_m))
            return
        name = self._name.text().strip() or ipv4_m or ipv6_m
        if name.lower() in self._reserved:
            self._fail(tr("Имя «{0}» занято встроенным сервером — выберите другое.", name))
            return
        self.result_pair = {
            "name": name,
            "ipv4_main": ipv4_m, "ipv4_backup": ipv4_b,
            "ipv6_main": ipv6_m, "ipv6_backup": ipv6_b,
        }
        self.accept()


def _section_card(title: str, subtitle: str) -> tuple[QFrame, QHBoxLayout, QVBoxLayout]:
    """Карточка колонки: заголовок + подзаголовок слева, действия справа, тело.
    Возвращает (карточка, раскладка действий, тело)."""
    card = QFrame()
    card.setObjectName("card")
    outer = QVBoxLayout(card)
    outer.setContentsMargins(22, 20, 22, 18)
    outer.setSpacing(14)
    head = QHBoxLayout()
    head.setSpacing(6)
    titles = QVBoxLayout()
    titles.setSpacing(2)
    titles.addWidget(label(title, role="section"))
    titles.addWidget(label(subtitle, role="muted", wrap=True))
    head.addLayout(titles, stretch=1)
    actions = QHBoxLayout()
    actions.setSpacing(6)
    head.addLayout(actions)
    outer.addLayout(head)
    body = QVBoxLayout()
    body.setSpacing(12)
    outer.addLayout(body, stretch=1)
    return card, actions, body


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


class _DnsPairRow(QFrame):
    """Строка DNS-сервера: имя (+ «активный»), адреса, время ответа, изменить/удалить.
    Встроенный сервер вместо кнопок помечен «встроенный» — он прописан в приложении.
    Выбор активного сервера — только на главной: одно действие, одно место."""

    editRequested = Signal()
    removeRequested = Signal()

    def __init__(self, pair: dict, active: bool, ping: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("listRow")
        self.setMinimumHeight(62)
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 8, 0, 8)
        row.setSpacing(12)

        col = QVBoxLayout()
        col.setSpacing(2)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name = pair.get("name") or pair.get("ipv4_main") or pair.get("ipv6_main") or "—"
        name_row.addWidget(label(name, role="strong"))
        if active:
            name_row.addWidget(label(tr("активный"), role="pill", tone="accent"))
        name_row.addStretch(1)
        col.addLayout(name_row)
        addrs = [a for a in (pair.get("ipv4_main"), pair.get("ipv4_backup"),
                             pair.get("ipv6_main"), pair.get("ipv6_backup")) if a]
        details = label(" · ".join(addrs) or "—", role="hint")
        set_localized(details, "setToolTip", "\n".join(addrs))
        col.addWidget(details)
        row.addLayout(col, stretch=1)

        self.ping_label = label("", role="strong")
        self.ping_label.setFixedWidth(96)
        self.ping_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.ping_label)
        self.set_ping(ping)

        # Колонка действий одной ширины во всех строках — время ответа не скачет.
        holder = QWidget()
        holder.setFixedWidth(92)
        actions = QHBoxLayout(holder)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        actions.addStretch(1)
        if is_builtin_dns(pair):
            builtin = label(tr("встроенный"), role="pill")
            set_localized(builtin, "setToolTip", tr(
                "Прописан в FlowZap — удалить или изменить нельзя.\nСписок встроенных серверов обновляется"
                " автоматически."))
            actions.addWidget(builtin, alignment=Qt.AlignVCenter)
        else:
            edit = IconButton(Glyph.EDIT, tr("Изменить"), size=36)
            edit.clicked.connect(self.editRequested.emit)
            actions.addWidget(edit)
            remove = IconButton(Glyph.DELETE, tr("Удалить"), size=36, danger=True)
            remove.clicked.connect(self.removeRequested.emit)
            actions.addWidget(remove)
        row.addWidget(holder)

    def set_ping(self, text: str) -> None:
        """Время ответа цветом и словом: зелёное — быстро, жёлтое — медленнее, красное — нет ответа."""
        tone = None
        if tr("не отвечает") in text:
            tone, text = "error", tr("нет ответа")
        elif text.endswith(tr("мс")):
            try:
                tone = "success" if int(text.split()[0]) <= 60 else "warning"
            except ValueError:
                pass
        elif text:
            tone = "muted"
        set_text(self.ping_label, text)
        set_tone(self.ping_label, tone)


class _EntryRow(QFrame):
    """Строка записи списка: значение (совпадение с поиском выделено) и удалить."""

    removeRequested = Signal(str)

    def __init__(self, value: str, query: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("listRow")
        self.setFixedHeight(44)
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 0, 0, 0)
        row.setSpacing(8)
        text = QLabel()
        text.setTextFormat(Qt.RichText)
        shown, query = _display(value), _display(query)
        if query and query in shown:
            i = shown.index(query)
            accent = theme.palette.accent
            text.setText(f"{html.escape(shown[:i])}<b style='color:{accent}'>{html.escape(query)}</b>"
                         f"{html.escape(shown[i + len(query):])}")
        else:
            text.setText(html.escape(shown))
        row.addWidget(text, stretch=1)
        remove = IconButton(Glyph.CLOSE, tr("Удалить {0}", shown), size=36, danger=True)
        remove.clicked.connect(lambda: self.removeRequested.emit(value))
        row.addWidget(remove)


class ParametersTab(QWidget):
    """Вкладка «Параметры»: список DNS-серверов и пользовательские списки zapret."""

    _pingUpdated = Signal(str, object)  # (ipv4_main, переводимая подпись)
    MAX_SHOWN = 200                  # длиннее — показываем начало и просим уточнить поиск
    VISIBLE_ROWS = 7                 # пока размер окна неизвестен (см. _fit_entries)
    MIN_ROWS = 3                     # ниже не ужимаем — в совсем низком окне листается и страница
    ROW_HEIGHT = 44                  # _EntryRow

    def __init__(self, parent=None, manager=None, config: dict = None,
                 save_config_fn=None, on_dns_changed=None, on_lists_changed=None, tg_controller=None):
        super().__init__(parent)
        self.manager = manager
        self._config = config or {}
        self._save_config_fn = save_config_fn
        self._on_dns_changed = on_dns_changed
        self._on_lists_changed = on_lists_changed     # главная перезапустит работающий обход
        self._tg_controller = tg_controller   # DashboardTab — владелец TG Proxy
        self._core_updating = False
        self._ping_pending = 0
        self._pairs: list[dict] = []
        self._ping_cache: dict[str, str] = {}
        self._rows: list[_DnsPairRow] = []
        self._list_file = LIST_FILES[0][0]

        # Path(x) всегда truthy (даже Path("")), поэтому `Path(...) or Path(...)`
        # никогда не уходил на запасной вариант — or применяем к строке ДО Path().
        _app_dir = Path(self._config.get("_app_dir") or Path(__file__).resolve().parents[2])
        # Та же папка zapret, что у главной (zapret.presets_dir), — иначе правки
        # списков не доходили бы до winws, если папка задана не по умолчанию
        self._lists_dir: Path = _app_dir / self._config.get("zapret", {}).get("presets_dir", "zapret") / "lists"

        self._pingUpdated.connect(self._on_ping_updated)

        # «✓ Добавлено», «✓ Удалено» и т.п. — на несколько секунд; подсказки
        # поиска (без tone) живут, пока в поле есть текст
        self._status_tone: str | None = None
        self._list_status_tone: str | None = None
        self._status_hide = QTimer(self)
        self._status_hide.setSingleShot(True)
        self._status_hide.setInterval(STATUS_HIDE_MS)
        self._status_hide.timeout.connect(lambda: self._set_status(""))
        self._list_status_hide = QTimer(self)
        self._list_status_hide.setSingleShot(True)
        self._list_status_hide.setInterval(STATUS_HIDE_MS)
        self._list_status_hide.timeout.connect(lambda: self._set_list_status(""))

        self._build()
        self._load_dns_from_config()
        self._on_file_select(self._list_file)

    # ── Конфиг ──────────────────────────────────────

    def _load_dns_from_config(self) -> None:
        pairs_raw = self._config.get("dns", {}).get("pairs", [])
        self._pairs = []
        for entry in pairs_raw:
            if isinstance(entry, dict):
                self._pairs.append({
                    **({"builtin": entry["builtin"]} if entry.get("builtin") else {}),
                    "name":        entry.get("name", entry.get("main", "")),
                    "ipv4_main":   entry.get("ipv4_main", entry.get("main", "")),
                    "ipv4_backup": entry.get("ipv4_backup", entry.get("backup", "")),
                    "ipv6_main":   entry.get("ipv6_main", ""),
                    "ipv6_backup": entry.get("ipv6_backup", ""),
                })
        self._render_pairs()

    def reload_dns(self) -> None:
        """Перечитать пары из конфига — после того как их изменили снаружи
        (выбор на главной, обновление встроенных DNS в MainWindow)."""
        self._load_dns_from_config()

    def _save_dns(self) -> None:
        # "main"/"backup" — legacy-ключи, которые dashboard/core.dns.manager
        # читают как fallback, если ipv4_main/ipv4_backup вдруг нет.
        self._config.setdefault("dns", {})["pairs"] = [
            {**pair, "main": pair["ipv4_main"], "backup": pair["ipv4_backup"]}
            for pair in self._pairs
        ]
        if self._save_config_fn:
            self._save_config_fn()

    # ── UI ──────────────────────────────────────────

    SECTIONS = [("dns", "DNS"), ("lists", tr("Сайты")), ("tg", "Telegram Proxy")]

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        page = Page(tr("Параметры"), tr("DNS-серверы, сайты для обхода и Telegram Proxy"))
        root.addWidget(page)
        self._page = page
        page.scroll.viewport().installEventFilter(self)     # см. eventFilter
        self._sections: dict[str, QWidget] = {
            "dns": self._build_dns_block(),
            "lists": self._build_lists_block(),
        }
        if self._tg_controller is not None:
            self._sections["tg"] = TgProxyCard(self._config, self._save_config_fn, self._tg_controller)
        for card in self._sections.values():
            page.body.addWidget(card)
        self._section_tabs = SegmentedControl([(k, t) for k, t in self.SECTIONS if k in self._sections])
        self._section_tabs.setFixedWidth(120 * len(self._sections))
        self._section_tabs.changed.connect(lambda key: self.show_section(key, remember=True))
        page.header_actions.addWidget(self._section_tabs, alignment=Qt.AlignVCenter)
        saved = self._config.get("ui", {}).get("parameters_section", "")
        self._section = ""
        self.show_section(saved if saved in self._sections else "dns")

    def show_section(self, key: str, remember: bool = False) -> None:
        """Показать раздел key («dns» / «lists» / «tg»), остальные спрятать.
        remember — выбор пользователя: запомнить до следующего запуска."""
        if key not in self._sections:
            return
        changed = key != self._section
        if changed and self._section:
            self._clear_results()
        self._section = key
        for k, card in self._sections.items():
            card.setVisible(k == key)
        self._section_tabs.set_current(key)
        if remember and self._config.get("ui", {}).get("parameters_section") != key:
            self._config.setdefault("ui", {})["parameters_section"] = key
            if self._save_config_fn:
                self._save_config_fn()
        if key == "lists":
            QTimer.singleShot(0, self._fit_entries)     # после раскладки
        # Новый раздел всплывает, как блоки при переходе на вкладку
        if changed and remember and self.isVisible():
            cascade_in(page_steps(self))

    def _build_dns_block(self) -> QFrame:
        card, actions, body = _section_card(
            tr("DNS-серверы"), tr("Здесь список, а активный сервер выбирается на главной"))
        self._btn_ping = button(tr("Замерить"), variant="ghost")
        set_localized(self._btn_ping, "setToolTip", tr("Замерить время ответа всех серверов"))
        self._btn_ping.clicked.connect(self._on_ping_all)
        actions.addWidget(self._btn_ping, alignment=Qt.AlignTop)
        add_btn = button(tr("Добавить"), variant="primary")
        add_btn.clicked.connect(self._on_add_pair)
        actions.addWidget(add_btn, alignment=Qt.AlignTop)

        self._rows_layout = QVBoxLayout()
        self._rows_layout.setSpacing(0)
        body.addLayout(self._rows_layout)

        self._status_lbl = AutoHideLabel()
        self._status_lbl.setProperty("role", "hint")
        set_text(self._status_lbl, "")
        body.addWidget(self._status_lbl)
        body.addStretch(1)
        body.addWidget(label(tr("Время — средний ответ на запросы к заблокированным сайтам. Чем меньше, тем лучше."), role="hint", wrap=True))
        return card

    def _render_pairs(self) -> None:
        _clear(self._rows_layout)
        self._rows = []

        if not self._pairs:
            empty = label(tr("Нет серверов — нажмите «Добавить»."), role="muted")
            empty.setAlignment(Qt.AlignCenter)
            empty.setMinimumHeight(56)
            self._rows_layout.addWidget(empty)
            return

        for i, pair in enumerate(self._pairs):
            ping = self._ping_cache.get(_ping_addr(pair), "")
            row = _DnsPairRow(pair, active=(i == 0), ping=ping)
            row.editRequested.connect(lambda idx=i: self._on_edit_pair(idx))
            row.removeRequested.connect(lambda idx=i: self._on_remove(idx))
            self._rows_layout.addWidget(row)
            self._rows.append(row)

    def _set_status(self, text: str, tone: str | None = None) -> None:
        set_text(self._status_lbl, text)
        set_tone(self._status_lbl, tone)
        self._status_tone = tone if text else None
        if text and tone in RESULT_TONES:
            self._status_hide.start()
        else:
            self._status_hide.stop()

    def _clear_results(self) -> None:
        """Ушли с вкладки или из раздела — итог прошлого действия больше не к месту."""
        if self._status_tone in RESULT_TONES:
            self._set_status("")
        if self._list_status_tone in RESULT_TONES:
            self._set_list_status("")

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if not event.spontaneous():     # сворачивание окна — не уход с вкладки
            self._clear_results()

    # ── DNS: действия ───────────────────────────────

    def _index_of(self, pair: dict) -> Optional[int]:
        """Где пара сейчас. Пока было открыто окно, список могли перечитать
        (обновились встроенные DNS) — номер, запомненный до окна, указал бы
        уже на другую пару."""
        key = (pair.get("name"), pair.get("ipv4_main"))
        return next((i for i, p in enumerate(self._pairs) if (p.get("name"), p.get("ipv4_main")) == key), None)

    def _on_remove(self, idx: int) -> None:
        if idx >= len(self._pairs) or is_builtin_dns(self._pairs[idx]):
            return
        pair = self._pairs[idx]
        name = pair.get("name") or pair.get("ipv4_main") or tr("этот сервер")
        reply = QMessageBox.question(self, "FlowZap — DNS", localized(tr("Удалить DNS «{0}»?", name)))
        idx = self._index_of(pair)
        if reply != QMessageBox.Yes or idx is None:
            return
        self._pairs.pop(idx)
        self._render_pairs()
        self._save_dns()
        self._set_status(tr("✓ Удалено"), "success")
        if idx == 0 and self._on_dns_changed:
            self._on_dns_changed()

    def _ask_pair(self, pair: Optional[dict] = None) -> Optional[dict]:
        taken = {p.get("ipv4_main") for p in self._pairs if p is not pair and p.get("ipv4_main")}
        dlg = _AddDnsDialog(self, pair=pair, reserved=builtin_names(self._config), taken=taken)
        try:
            return dlg.result_pair if dlg.exec() == QDialog.Accepted else None
        finally:
            dlg.deleteLater()

    def _duplicate(self, new_pair: dict, skip: Optional[int] = None) -> bool:
        ipv4 = new_pair["ipv4_main"]
        if ipv4 and any(p.get("ipv4_main") == ipv4 for i, p in enumerate(self._pairs) if i != skip):
            QMessageBox.warning(self, "FlowZap — DNS", localized(tr("Такой DNS уже есть.")))
            return True
        return False

    def _on_add_pair(self) -> None:
        new_pair = self._ask_pair()
        if not new_pair or self._duplicate(new_pair):
            return

        was_empty = not self._pairs
        self._pairs.append(new_pair)
        self._render_pairs()
        self._save_dns()
        self._set_status(tr("✓ Добавлено"), "success")
        if was_empty and self._on_dns_changed:
            self._on_dns_changed()   # первая пара сразу стала активной — обновить главную

    def _on_edit_pair(self, idx: int) -> None:
        if idx >= len(self._pairs) or is_builtin_dns(self._pairs[idx]):
            return
        pair = self._pairs[idx]
        new_pair = self._ask_pair(pair)
        idx = self._index_of(pair)
        # Тот же адрес, что у другой пары (например, встроенной), — при следующем
        # запуске apply_builtin_dns молча сделал бы эту пару встроенной
        if not new_pair or idx is None or self._duplicate(new_pair, skip=idx):
            return
        self._pairs[idx] = new_pair
        self._render_pairs()
        self._save_dns()
        self._set_status(tr("✓ Сохранено"), "success")
        if idx == 0 and self._on_dns_changed:
            self._on_dns_changed()   # изменили активный — переприменить, если DNS включён

    def _on_ping_all(self) -> None:
        addrs = list(dict.fromkeys(a for a in map(_ping_addr, self._pairs) if a))
        if not addrs:
            return
        self._set_status(tr("Замеряю…"), "accent")
        self._btn_ping.setEnabled(False)
        self._ping_pending = len(addrs)
        for row, pair in zip(self._rows, self._pairs):
            if _ping_addr(pair):
                row.set_ping("…")
        for addr in addrs:
            threading.Thread(target=self._ping_worker, args=(addr,), daemon=True, name="dns-ping").start()

    def _ping_worker(self, addr: str) -> None:
        result = _dns_query_ping(addr)
        # Из фонового потока — только через Signal, как договорено для
        # всех колбэков, которые могут прилететь не из UI-потока.
        self._pingUpdated.emit(addr, result)

    def _on_ping_updated(self, addr: str, text: str) -> None:
        self._ping_cache[addr] = text
        for row, pair in zip(self._rows, self._pairs):
            if _ping_addr(pair) == addr:
                row.set_ping(text)
        self._ping_pending = max(0, self._ping_pending - 1)
        if self._ping_pending == 0:
            self._btn_ping.setEnabled(True)
            self._set_status("")

    # ──────────────────────────────────────────
    #  Списки zapret
    # ──────────────────────────────────────────

    def _build_lists_block(self) -> QFrame:
        card, actions, body = _section_card(
            tr("Списки сайтов"), tr("Работающий обход перезапустится сам и подхватит изменения"))
        open_folder_btn = button(tr("Открыть папку"), variant="ghost")
        open_folder_btn.clicked.connect(self._open_lists_folder)
        actions.addWidget(open_folder_btn, alignment=Qt.AlignTop)

        self._list_tabs = SegmentedControl([(f, t) for f, t, _ in LIST_FILES])
        self._list_tabs.changed.connect(self._on_file_select)
        body.addWidget(self._list_tabs)

        self._list_desc = label("", role="muted", wrap=True)
        body.addWidget(self._list_desc)

        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        self._list_entry = QLineEdit()
        self._list_entry.setClearButtonEnabled(True)
        set_localized(self._list_entry, "setPlaceholderText", tr("Найти или добавить: ссылка, домен или IP"))
        self._list_entry.setMinimumHeight(44)
        self._list_entry.returnPressed.connect(self._add_entries)
        self._list_entry.textChanged.connect(self._on_list_text)
        # Поиск по мере ввода — после паузы, а не на каждую букву: каждый раз
        # перечитывается файл и пересоздаются до 200 строк
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(150)
        self._render_timer.timeout.connect(self._render_entries)
        input_row.addWidget(self._list_entry, stretch=1)
        self._btn_list_add = button(tr("Добавить"), variant="primary")
        self._btn_list_add.setMinimumHeight(44)
        self._btn_list_add.clicked.connect(self._add_entries)
        input_row.addWidget(self._btn_list_add)
        body.addLayout(input_row)

        status_row = QHBoxLayout()
        self._lists_status = label("", role="hint", wrap=True)
        status_row.addWidget(self._lists_status, stretch=1)
        self._lists_count = label("", role="hint")
        status_row.addWidget(self._lists_count, alignment=Qt.AlignTop)
        body.addLayout(status_row)

        # Записи — в своей прокрутке, высотой по окну (_fit_entries): длинный
        # список иначе растягивал карточку и страницу.
        self._entries_scroll = QScrollArea()
        self._entries_scroll.setWidgetResizable(True)
        self._entries_scroll.setFrameShape(QFrame.NoFrame)
        self._entries_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        entries = QWidget()
        entries.setObjectName("pageContent")        # прозрачный фон, как у страниц
        self._entries_layout = QVBoxLayout(entries)
        self._entries_layout.setContentsMargins(0, 0, 0, 0)
        self._entries_layout.setSpacing(0)
        self._entries_layout.addStretch(1)
        self._entries_scroll.setWidget(entries)
        body.addWidget(self._entries_scroll)
        body.addStretch(1)
        body.addWidget(label(tr("Можно вставить ссылку целиком — домен выделится сам. Несколько — через запятую."),
                             role="hint", wrap=True))
        return card

    def _current_list_file(self) -> str:
        return self._list_file

    def _on_file_select(self, filename: str) -> None:
        if not filename:
            return
        self._list_file = filename
        self._list_tabs.set_current(filename)
        _, _, desc = _list_meta(filename)
        set_text(self._list_desc, desc)
        self._clearing_entry = True     # textChanged от clear() — второй раз не рисовать
        self._list_entry.clear()
        self._clearing_entry = False
        self._set_list_status("")
        self._render_timer.stop()
        self._render_entries()

    def _query(self) -> str:
        entries = self._parse_list_input()
        return entries[0] if len(entries) == 1 else ""

    def _render_entries(self) -> None:
        """Список записей текущего файла, отфильтрованный по тексту в поле:
        ввод сразу ищет, а «Добавить» добавляет то, чего ещё нет."""
        _clear(self._entries_layout)
        self._entries_layout.addStretch(1)          # _clear убирает и её; строки встают перед ней
        all_lines = self._read_list(self._list_file)
        query = self._query()
        # Ищем и в punycode, и в буквах: «госус» — начало «госуслуги.рф»,
        # а его punycode — не начало xn--c1aapkosapc
        shown_query = _display(query)
        found = [v for v in all_lines if query in v or shown_query in _display(v)] if query else all_lines
        exact = bool(query) and query in all_lines
        self._btn_list_add.setEnabled(not exact)

        if self._list_entry.text().strip():
            if exact:
                self._set_list_status(tr("Уже есть в этом списке"))
            elif query and not found:
                self._set_list_status(tr("«{0}» нет в списке — нажмите «Добавить»", shown_query))
            else:
                self._set_list_status("")

        set_text(self._lists_count, tr("Найдено {0} из {1}", len(found), len(all_lines)) if query else tr("Всего {0}", len(all_lines)))
        shown = found[:self.MAX_SHOWN]
        add = lambda w: self._entries_layout.insertWidget(self._entries_layout.count() - 1, w)   # перед растяжкой
        for value in shown:
            row = _EntryRow(value, query)
            row.removeRequested.connect(self._remove_value)
            add(row)
        extra = 0
        if len(found) > self.MAX_SHOWN:
            add(label(tr("Показаны первые {0} — уточните поиск", self.MAX_SHOWN), role="hint"))
            extra = 28
        if not found:
            empty = label(tr("Ничего не найдено") if query else tr("Список пуст"), role="muted")
            empty.setAlignment(Qt.AlignCenter)
            empty.setMinimumHeight(56)
            add(empty)
        self._entries_shown, self._entries_extra = (len(shown) if found else 0), extra
        self._fit_entries()
        QTimer.singleShot(0, self._fit_entries)     # и ещё раз, когда раскладка уляжется
        self._entries_scroll.verticalScrollBar().setValue(0)

    def _fit_entries(self) -> None:
        """Высота списка записей — по высоте окна: карточка «Сайты» помещается
        без прокрутки страницы, листается только сам список. Иначе колесо,
        докрутив список до конца, уводило вниз и страницу. Пока окно не
        показано — VISIBLE_ROWS строк."""
        count = getattr(self, "_entries_shown", 0)
        if not count:
            self._entries_scroll.setFixedHeight(56)
            return
        rows = min(count, self.VISIBLE_ROWS)
        scroll = self._page.scroll
        if self._section == "lists" and scroll.isVisible():
            # Место до низа окна: верх карточки (он не двигается) + её нужная
            # высота при нынешнем списке. Нужную высоту — из раскладки карточки,
            # а не card.height(): размер на экране обновится только позже, и
            # расчёт по нему раз за разом прибавлял бы то же место.
            content = scroll.widget()
            card = self._sections["lists"]
            top = card.mapTo(content, QPoint(0, 0)).y()
            need = card.heightForWidth(card.width()) if card.hasHeightForWidth() \
                else card.sizeHint().height()
            spare = scroll.viewport().height() - content.layout().contentsMargins().bottom() - top - need
            fit = (self._entries_scroll.height() + spare) // self.ROW_HEIGHT
            rows = min(count, max(fit, self.MIN_ROWS))
        height = rows * self.ROW_HEIGHT + (self._entries_extra if count <= rows else 0)
        if height != self._entries_scroll.height():
            self._entries_scroll.setFixedHeight(height)

    def eventFilter(self, obj, event) -> bool:
        # Видимая область страницы сменила размер: окно потянули, или у
        # страницы появилась/пропала полоса прокрутки (меняется ширина, а с
        # ней переносы строк в карточке)
        if obj is self._page.scroll.viewport() and event.type() == QEvent.Resize \
                and getattr(self, "_section", "") == "lists":
            QTimer.singleShot(0, self._fit_entries)
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if getattr(self, "_section", "") == "lists":
            QTimer.singleShot(0, self._fit_entries)

    def _on_list_text(self, _text: str) -> None:
        if getattr(self, "_clearing_entry", False):
            return
        self._set_list_status("")
        self._render_timer.start()

    def _open_lists_folder(self) -> None:
        self._lists_dir.mkdir(parents=True, exist_ok=True)
        try:
            winproc.show_in_explorer(self._lists_dir)
        except OSError as exc:
            log.error(f"Не удалось открыть папку списков: {exc}")
            QMessageBox.critical(self, "FlowZap", localized(tr("Не удалось открыть папку")))

    def _parse_list_input(self) -> list[str]:
        raw = self._list_entry.text().strip()
        parts = re.split(r"[,\n]+", raw)
        result = []
        for part in parts:
            v = part.strip()
            if not v:
                continue
            if "://" in v:
                # Вставили полную ссылку — берём только хост.
                host = urlparse(v).hostname
                if host:
                    v = host
            v = v.lower()
            if v.startswith("www."):
                v = v[4:]
            if "/" in v and _valid_ip_entry(v):
                v = str(ipaddress.ip_network(v, strict=False))     # подсеть: 1.2.3.4/24 → 1.2.3.0/24
            else:
                v = v.split("/")[0]                                 # ссылка: site.com/page → site.com
            if not v.isascii():
                # госуслуги.рф → xn--…: в таком виде имя сайта видит winws
                try:
                    v = v.encode("idna").decode("ascii")
                except UnicodeError:
                    pass        # не домен — проверка формата скажет об этом
            result.append(v)
        return result

    def _read_lines(self, filename: str) -> list[str]:
        """Непустые строки файла. utf-8-sig — у файла с BOM (Блокнот) первая
        запись иначе не находилась; чужая кодировка не роняет вкладку."""
        path = self._lists_dir / filename
        if not path.exists():
            return []
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            log.error(f"Не удалось прочитать {filename}: {exc}")
            return []
        return [l.strip() for l in text.splitlines() if l.strip()]

    def _read_list(self, filename: str) -> list[str]:
        """Записи списка — без комментариев (# …): это не сайты."""
        return [l for l in self._read_lines(filename) if not _is_comment(l)]

    def set_core_updating(self, busy: bool) -> None:
        """Не менять списки в момент подготовки и замены установки zapret."""
        self._core_updating = busy
        self._sections["lists"].setEnabled(not busy)

    def _write_list(self, filename: str, lines: list[str]) -> bool:
        """Записать список. False — не вышло (файл занят, нет прав): причина —
        в строке статуса, а не окном «непредвиденная ошибка»."""
        if self._core_updating:
            return False  # в том числе из диалога, открытого до начала обновления
        path = self._lists_dir / filename
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            comments = [l for l in self._read_lines(filename) if _is_comment(l)]
            if path.exists():
                shutil.copy2(path, path.with_suffix(".bak"))
            # Комментарии — сверху, как были; записи — по алфавиту
            sorted_lines = sorted(set(lines), key=str.lower)
            path.write_text("\n".join(comments + sorted_lines) + "\n", encoding="utf-8")
        except OSError as exc:
            log.error(f"Не удалось записать {filename}: {exc}")
            self._set_list_status(tr("Не удалось сохранить список: {0}", exc.strerror or exc), "error")
            return False
        if self._on_lists_changed:
            self._on_lists_changed()
        return True

    def _set_list_status(self, text: str, tone: str | None = None) -> None:
        set_text(self._lists_status, text)
        set_tone(self._lists_status, tone)
        self._list_status_tone = tone if text else None
        if text and tone in RESULT_TONES:
            self._list_status_hide.start()
        else:
            self._list_status_hide.stop()

    def _add_entries(self) -> None:
        entries = self._parse_list_input()
        if not entries:
            self._set_list_status(tr("Введите сайт или IP."), "warning")
            return

        filename = self._current_list_file()

        invalid = [e for e in entries if not _valid_list_entry(filename, e)]
        if invalid:
            need = tr("IP-адрес или подсеть") if filename.startswith("ipset") else tr("домен сайта")
            self._set_list_status(tr("Некорректный формат: {0} — здесь нужен {1}.", _shown(invalid), need), "error")
            return

        current = self._read_list(filename)
        current_set = set(current)

        warnings = []
        for a, b in CONFLICT_PAIRS:
            other = b if filename == a else (a if filename == b else None)
            if other:
                conflicts = [v for v in entries if v in set(self._read_list(other))]
                if conflicts:
                    warnings.append(tr("{0} — уже есть в «{1}»", _shown(conflicts), _list_meta(other)[1]))
        if warnings:
            reply = QMessageBox.question(
                self, localized(tr("FlowZap — конфликт списков")),
                localized(join_text("\n", warnings) + tr("\n\nВсё равно добавить?")),
            )
            if reply != QMessageBox.Yes:
                return

        to_add = [v for v in entries if v not in current_set]
        duplicates = [v for v in entries if v in current_set]
        if to_add and not self._write_list(filename, current + to_add):
            return      # ошибка уже в строке статуса, введённое остаётся в поле
        # Не blockSignals: поле само прячет свой крестик «очистить» по
        # textChanged — с заглушёнными сигналами он оставался на пустом поле
        self._clearing_entry = True
        self._list_entry.clear()
        self._clearing_entry = False
        if to_add:
            text = tr("✓ Добавлено: {0}", _shown(to_add))
            if duplicates:
                text += tr(" · уже были: {0}", _shown(duplicates))
            self._set_list_status(text, "success")
        else:
            self._set_list_status(tr("Уже есть: {0}", _shown(duplicates)), "warning")
        self._render_entries()

    def _remove_value(self, value: str) -> None:
        filename = self._current_list_file()
        current = self._read_list(filename)
        if value not in current:
            return
        if not self._write_list(filename, [l for l in current if l != value]):
            return
        self._set_list_status(tr("✓ Удалено: {0}", _display(value)), "success")
        self._render_entries()
