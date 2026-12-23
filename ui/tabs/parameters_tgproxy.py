"""
ui/tabs/parameters_tgproxy.py
-----------------------------
Карточка «Telegram Proxy» во вкладке «Параметры»: состояние подключения
Telegram, кнопки «Подключить» / «Скопировать ссылку» и настройки сервера.

Слева — то, от чего зависит ссылка в Telegram (порт, секрет, доступ из
сети), справа под «Дополнительно» — всё остальное из настроек TG WS Proxy
(Cloudflare, дата-центры, производительность, лог). Настройки, которые у
exe автора относятся к его окну (язык, тема, автозапуск, проверка
обновлений, размер лога), здесь не нужны: этим занимается FlowZap.

Всё сохраняется сразу (config["tgproxy"]); работающий прокси
перезапускается — через DashboardTab.on_tg_settings_changed(), он же
владелец процесса и источник состояния (tg_connection_status, сигнал
tgStatusChanged).
"""

import io
import logging

from ui.i18n import join_text, localized, set_localized, set_text, tr
from PySide6.QtCore import QPoint, QRegularExpression, Qt, QTimer
from PySide6.QtGui import QPixmap, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QToolTip,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from core.system import winproc
from core.tgproxy import settings as tg_settings
from ui.tabs.dashboard import TG_DOT_COLORS
from ui.widgets.base import AutoHideLabel, button, divider, label, restyle, set_tone
from ui.widgets.controls import StatusDot, Switch
from ui.widgets.layout import SettingRow
from ui.widgets.popup import make_popup, show_popup_below

log = logging.getLogger(__name__)

# Пауза перед перезапуском прокси: несколько переключений подряд — один перезапуск
_APPLY_DELAY_MS = 600
_STATUS_HIDE_MS = 5000      # как STATUS_HIDE_MS в parameters.py


def _line_edit(width: int, placeholder: str = "", validator=None) -> QLineEdit:
    edit = QLineEdit()
    edit.setFixedWidth(width)
    edit.setMinimumHeight(36)
    set_localized(edit, "setPlaceholderText", placeholder)
    if validator is not None:
        edit.setValidator(validator)
    return edit


def _digits(count: int, parent) -> QRegularExpressionValidator:
    """Только цифры. Не QIntValidator: число вне диапазона (пусто, 0, буфер 3)
    он считает «недописанным», и editingFinished не приходит — значение молча
    не сохранялось, а сообщение _apply_* об ошибке не показывалось."""
    return QRegularExpressionValidator(QRegularExpression(rf"\d{{0,{count}}}"), parent)


def _mask(secret: str) -> str:
    return f"{secret[:4]}••••••••{secret[-4:]}" if len(secret) >= 8 else "—"


def _qr_pixmap(text: str, size: int, dpr: float) -> QPixmap:
    """QR-код примерно size×size логических пикселей, чёткий на HiDPI."""
    import segno
    qr = segno.make(text, error="m")
    modules = qr.symbol_size(scale=1, border=0)[0]
    scale = max(2, round(size * dpr / modules))
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=scale, border=0, dark="#111111", light="#ffffff")
    pixmap = QPixmap()
    pixmap.loadFromData(buf.getvalue(), "PNG")
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


class TgProxyCard(QFrame):
    """controller — DashboardTab: состояние, подключение, перезапуск."""

    def __init__(self, config: dict, save_config_fn, controller, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self._config = config
        self._save_config_fn = save_config_fn
        self._ctl = controller
        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(_APPLY_DELAY_MS)
        self._apply_timer.timeout.connect(self._ctl.on_tg_settings_changed)
        # Итог действия («✓ Сохранено») гаснет сам — как в разделах DNS и «Сайты»
        self._status_hide = QTimer(self)
        self._status_hide.setSingleShot(True)
        self._status_hide.setInterval(_STATUS_HIDE_MS)
        self._status_hide.timeout.connect(lambda: self._set_status(""))
        self._build()
        self._load()
        self._ctl.tgStatusChanged.connect(self._refresh_status)
        self._refresh_status()

    @property
    def _tg(self) -> dict:
        return self._config["tgproxy"]

    # ── UI ──────────────────────────────────────────

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 20, 22, 18)
        outer.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(6)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(label("Telegram Proxy", role="section"))
        titles.addWidget(label(tr("Настройки применяются сразу — работающий прокси перезапустится сам"),
                               role="muted", wrap=True))
        head.addLayout(titles, stretch=1)
        outer.addLayout(head)

        # Состояние Telegram и действия
        status = QHBoxLayout()
        status.setSpacing(10)
        self._dot = StatusDot(10)
        status.addWidget(self._dot, alignment=Qt.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        self._state = label("", role="strong")
        texts.addWidget(self._state)
        self._detail = label("", role="hint", wrap=True)
        texts.addWidget(self._detail)
        # При ошибке прокси — ссылка на лог прямо под причиной
        self._btn_log_error = button(tr("Открыть лог →"), variant="link")
        self._btn_log_error.clicked.connect(self._open_log)
        self._btn_log_error.hide()
        texts.addWidget(self._btn_log_error, alignment=Qt.AlignLeft)
        status.addLayout(texts, stretch=1)
        self._btn_qr = button(tr("QR-код"), variant="ghost")
        set_localized(self._btn_qr, "setToolTip", tr("Отсканируйте камерой телефона — Telegram предложит подключить прокси"))
        self._btn_qr.clicked.connect(self._show_qr)
        status.addWidget(self._btn_qr, alignment=Qt.AlignVCenter)
        self._btn_copy = button(tr("Скопировать ссылку"), variant="ghost")
        self._btn_copy.clicked.connect(self._copy_link)
        status.addWidget(self._btn_copy, alignment=Qt.AlignVCenter)
        self._btn_connect = button(tr("Подключить в Telegram"), variant="primary")
        set_localized(self._btn_connect, "setToolTip", tr("Telegram спросит «Подключить» — подтвердите"))
        self._btn_connect.clicked.connect(self._ctl.connect_telegram)
        status.addWidget(self._btn_connect, alignment=Qt.AlignVCenter)
        outer.addLayout(status)
        outer.addWidget(divider())

        columns = QHBoxLayout()
        columns.setSpacing(36)
        columns.addLayout(self._build_connection(), stretch=1)
        columns.addLayout(self._build_advanced(), stretch=1)
        outer.addLayout(columns)

        self._status = AutoHideLabel()
        self._status.setProperty("role", "hint")
        self._status.setWordWrap(True)
        set_text(self._status, "")
        outer.addWidget(self._status)

    @staticmethod
    def _column_head(caption: str, action: QWidget | None = None) -> QWidget:
        """Подпись колонки капсом; высота общая — подписи двух колонок на одной линии."""
        head = QWidget()
        head.setFixedHeight(30)
        row = QHBoxLayout(head)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(label(caption, role="caption"), alignment=Qt.AlignVCenter)
        row.addStretch(1)
        if action is not None:
            row.addWidget(action, alignment=Qt.AlignVCenter)
        return head

    def _build_connection(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(8)
        col.addWidget(self._column_head(tr("ПОДКЛЮЧЕНИЕ")))

        self._port = _line_edit(96, validator=_digits(5, self))
        self._port.editingFinished.connect(self._apply_port)
        col.addWidget(SettingRow(tr("Порт"), tr("Telegram подключается к этому порту"), self._port))
        col.addWidget(divider())

        secret_box = QWidget()
        secret_row = QHBoxLayout(secret_box)
        secret_row.setContentsMargins(0, 0, 0, 0)
        secret_row.setSpacing(10)
        self._secret = label("", role="muted")
        secret_row.addWidget(self._secret, alignment=Qt.AlignVCenter)
        btn_secret = button(tr("Новый"))
        set_localized(btn_secret, "setToolTip", tr("Сгенерировать новый секрет"))
        btn_secret.clicked.connect(self._new_secret)
        secret_row.addWidget(btn_secret, alignment=Qt.AlignVCenter)
        col.addWidget(SettingRow(tr("Секрет"), tr("Ключ доступа к прокси — как пароль"), secret_box))
        col.addWidget(divider())

        self._sw_lan = Switch()
        self._sw_lan.clicked.connect(self._apply_lan)
        col.addWidget(SettingRow(
            tr("Прокси для телефона"),
            tr(
                "Телефон в той же Wi-Fi сети сможет пользоваться прокси этого компьютера: нажмите "
                "«QR-код» вверху и отсканируйте его камерой телефона. Windows может спросить разрешение —"
                " разрешите для частных сетей"),
            self._sw_lan))
        col.addWidget(divider())

        self._sw_launch = Switch()
        self._sw_launch.clicked.connect(self._apply_launch)
        col.addWidget(SettingRow(
            tr("Запускать Telegram вместе с прокси"),
            tr(
                "Включили прокси на главной, а Telegram не запущен — FlowZap откроет его сам. Если прокси"
                " включился сам при запуске FlowZap — Telegram запустится свёрнутым в трей"),
            self._sw_launch))
        col.addStretch(1)
        return col

    def _build_advanced(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(8)
        self._btn_more = button(tr("Показать"), variant="link")
        self._btn_more.clicked.connect(self._toggle_advanced)
        col.addWidget(self._column_head(tr("ДОПОЛНИТЕЛЬНО"), self._btn_more))
        self._more_hint = label(tr("Cloudflare, дата-центры, производительность. Менять — только если Telegram через прокси работает плохо"), role="hint", wrap=True)
        col.addWidget(self._more_hint)

        self._advanced = QWidget()
        body = QVBoxLayout(self._advanced)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)

        self._sw_cf = Switch()
        self._sw_cf.clicked.connect(lambda: self._apply_flag("cfproxy", self._sw_cf))
        body.addWidget(SettingRow(
            tr("Запасной путь через Cloudflare"),
            tr("Если дата-центр Telegram недоступен напрямую — подключаться через Cloudflare"),
            self._sw_cf))
        body.addWidget(divider())

        self._cf_domains = _line_edit(230, tr("автоматически"))
        self._cf_domains.editingFinished.connect(
            lambda: self._apply_domains("cfproxy_domains", self._cf_domains))
        self._row_cf_domains = SettingRow(
            tr("Свои домены Cloudflare"), tr("Через запятую. Пусто — выбираются сами"), self._cf_domains)
        body.addWidget(self._row_cf_domains)
        body.addWidget(divider())

        self._worker = _line_edit(230, tr("не используются"))
        self._worker.editingFinished.connect(
            lambda: self._apply_domains("worker_domains", self._worker))
        body.addWidget(SettingRow(
            "Cloudflare Worker", tr("Свои Worker-домены (имя.аккаунт.workers.dev), через запятую"),
            self._worker))
        body.addWidget(divider())

        self._sw_h2 = Switch()
        self._sw_h2.clicked.connect(lambda: self._apply_flag("h2", self._sw_h2))
        self._row_h2 = SettingRow(
            tr("Медиа одним соединением (HTTP/2)"),
            tr("Фото и видео через Cloudflare — общим соединением. Нужны запасной путь и TLS"),
            self._sw_h2)
        body.addWidget(self._row_h2)
        body.addWidget(divider())

        self._sw_insecure = Switch()
        self._sw_insecure.clicked.connect(lambda: self._apply_flag("no_secure", self._sw_insecure))
        body.addWidget(SettingRow(
            tr("Cloudflare без TLS"),
            tr("Порт 80 вместо 443 для Cloudflare и Worker. Только если с TLS не работает"),
            self._sw_insecure))
        body.addWidget(divider())

        self._dc = _line_edit(300, tr("без правил"))
        self._dc.editingFinished.connect(self._apply_dc)
        body.addWidget(SettingRow(
            tr("IP дата-центров"),
            tr(
                "Номер дата-центра и его адрес, через запятую. Если фото и видео не грузятся, а запасной "
                "путь через Cloudflare включён, — попробуйте убрать 2:149.154.167.220 (совет автора "
                "прокси)"),
            self._dc))
        body.addWidget(divider())

        self._pool = _line_edit(72, validator=_digits(2, self))
        self._pool.editingFinished.connect(lambda: self._apply_int("pool_size", self._pool, 0, 64))
        body.addWidget(SettingRow(
            tr("Пул соединений"), tr("Готовых соединений на дата-центр (4). 0 — без прямого пути"), self._pool))
        body.addWidget(divider())

        self._buf = _line_edit(72, validator=_digits(4, self))
        self._buf.editingFinished.connect(lambda: self._apply_int("buf_kb", self._buf, 4, 4096))
        body.addWidget(SettingRow(tr("Буфер, КБ"), tr("Буфер на соединение (256)"), self._buf))
        body.addWidget(divider())

        self._sw_verbose = Switch()
        self._sw_verbose.clicked.connect(lambda: self._apply_flag("verbose", self._sw_verbose))
        log_box = QWidget()
        log_row = QHBoxLayout(log_box)
        log_row.setContentsMargins(0, 0, 0, 0)
        log_row.setSpacing(12)
        btn_log = button(tr("Открыть лог"))
        set_localized(btn_log, "setToolTip", tr("logs/tgproxy.log — что делает прокси, почему не подключается"))
        btn_log.clicked.connect(self._open_log)
        log_row.addWidget(btn_log, alignment=Qt.AlignVCenter)
        log_row.addWidget(self._sw_verbose, alignment=Qt.AlignVCenter)
        body.addWidget(SettingRow(tr("Подробный лог"), tr("Для поиска неполадок"), log_box))
        body.addWidget(divider())

        btn_reset = button(tr("Вернуть по умолчанию"), variant="ghost")
        set_localized(btn_reset, "setToolTip", tr("Порт, секрет и доступ из сети не меняются"))
        btn_reset.clicked.connect(self._reset)
        body.addWidget(btn_reset, alignment=Qt.AlignLeft)

        col.addWidget(self._advanced)
        self._advanced.hide()
        col.addStretch(1)
        return col

    def _toggle_advanced(self) -> None:
        shown = not self._advanced.isVisible()
        self._advanced.setVisible(shown)
        self._more_hint.setVisible(not shown)
        set_text(self._btn_more, tr("Скрыть") if shown else tr("Показать"))

    # ── Значения ────────────────────────────────────

    def _load(self) -> None:
        tg = self._tg
        self._port.setText(str(tg["port"]))
        self._secret.setText(_mask(tg["secret"]))
        self._sw_lan.setChecked(tg["lan"])
        self._btn_qr.setVisible(tg["lan"])
        self._sw_launch.setChecked(tg["launch_telegram"])
        self._sw_cf.setChecked(tg["cfproxy"])
        self._cf_domains.setText(", ".join(tg["cfproxy_domains"]))
        self._worker.setText(", ".join(tg["worker_domains"]))
        self._sw_h2.setChecked(tg["h2"])
        self._sw_insecure.setChecked(tg["no_secure"])
        self._dc.setText(", ".join(tg["dc_ip"]))
        self._pool.setText(str(tg["pool_size"]))
        self._buf.setText(str(tg["buf_kb"]))
        self._sw_verbose.setChecked(tg["verbose"])
        for edit in (self._cf_domains, self._worker, self._dc):
            edit.setCursorPosition(0)       # длинный список — видно начало, а не хвост
        self._sync_enabled()

    def _sync_enabled(self) -> None:
        """Как у автора: свои домены — только с запасным путём, HTTP/2 — ещё и с TLS."""
        tg = self._tg
        self._row_cf_domains.setEnabled(tg["cfproxy"])
        self._row_h2.setEnabled(tg["cfproxy"] and not tg["no_secure"])

    def _saved(self, message: str = tr("✓ Сохранено")) -> None:
        if self._save_config_fn:
            self._save_config_fn()
        if self._ctl.tg_proxy_running:
            message += tr(" — прокси перезапускается")
        self._set_status(message, "success")
        self._apply_timer.start()

    def _set_status(self, text: str, tone: str | None = None) -> None:
        set_text(self._status, text)
        set_tone(self._status, tone)
        if text:
            self._status_hide.start()
        else:
            self._status_hide.stop()

    def _field_error(self, edit: QLineEdit, text: str) -> None:
        """Ошибка — у самого поля: красная рамка и подсказка под ним. Строка
        статуса внизу карточки остаётся, но до неё часто не долистывают."""
        edit.setProperty("error", True)
        restyle(edit)
        QToolTip.showText(edit.mapToGlobal(QPoint(0, edit.height() + 2)), text, edit)
        self._set_status(text, "error")
        if not edit.property("_error_hooked"):
            edit.setProperty("_error_hooked", True)
            edit.textEdited.connect(lambda _t, e=edit: self._clear_field_error(e))

    @staticmethod
    def _clear_field_error(edit: QLineEdit) -> None:
        if edit.property("error"):
            edit.setProperty("error", False)
            restyle(edit)
            QToolTip.hideText()

    def _apply_port(self) -> None:
        text = self._port.text().strip()
        try:
            port = int(text)
        except ValueError:
            port = 0
        if not tg_settings.valid_port(port):
            self._field_error(self._port, tr("Порт — число от 1 до 65535"))
            self._port.setText(str(self._tg["port"]))
            return
        if port == self._tg["port"]:
            return
        self._tg["port"] = port
        self._saved(tr("✓ Порт изменён — ") + self._relink_hint())

    def _new_secret(self) -> None:
        reply = QMessageBox.question(
            self, "FlowZap — Telegram Proxy",
            localized(tr(
                "Сгенерировать новый секрет?\n\nПрокси, добавленный в Telegram, перестанет работать — после"
                " смены подключите Telegram заново.")))
        if reply != QMessageBox.Yes:
            return
        self._tg["secret"] = tg_settings.new_secret()
        log.info("TG Proxy: новый секрет — Telegram и телефоны нужно подключить заново")
        self._secret.setText(_mask(self._tg["secret"]))
        self._saved(tr("✓ Новый секрет — ") + self._relink_hint())

    def _relink_hint(self) -> str:
        """Telegram откроется сам (прокси работает, Telegram открыт) — или
        подсказка, где подключить. Телефоны — только заново по QR-коду."""
        if self._ctl.relink_telegram():
            return tr("Telegram сейчас спросит «Подключить», подтвердите")
        return tr("подключите Telegram заново кнопкой «Подключить в Telegram»")

    def _apply_lan(self) -> None:
        self._tg["lan"] = self._sw_lan.isChecked()
        self._btn_qr.setVisible(self._tg["lan"])
        self._saved(tr("✓ Прокси для телефона включён — нажмите «QR-код» и отсканируйте его телефоном")
                    if self._tg["lan"] else tr("✓ Прокси для телефона выключен"))

    def _apply_launch(self) -> None:
        # На работу прокси не влияет — сохраняем без перезапуска
        self._tg["launch_telegram"] = self._sw_launch.isChecked()
        if self._save_config_fn:
            self._save_config_fn()
        self._set_status(tr("✓ Сохранено"), "success")

    def _apply_flag(self, key: str, switch: Switch) -> None:
        self._tg[key] = switch.isChecked()
        self._sync_enabled()
        self._saved()

    def _apply_domains(self, key: str, edit: QLineEdit) -> None:
        try:
            domains = tg_settings.parse_domains(edit.text())
        except ValueError as e:
            self._field_error(edit, str(e))
            return
        edit.setText(", ".join(domains))
        edit.setCursorPosition(0)
        if domains == self._tg[key]:
            return
        self._tg[key] = domains
        self._saved()

    def _apply_dc(self) -> None:
        try:
            entries = tg_settings.parse_dc_ip(self._dc.text())
        except ValueError as e:
            self._field_error(self._dc, str(e))
            return
        self._dc.setText(", ".join(entries))
        self._dc.setCursorPosition(0)
        if entries == self._tg["dc_ip"]:
            return
        self._tg["dc_ip"] = entries
        self._saved()

    def _apply_int(self, key: str, edit: QLineEdit, low: int, high: int) -> None:
        try:
            value = int(edit.text().strip())
        except ValueError:
            value = None
        if value is None or not low <= value <= high:
            self._field_error(edit, tr("Нужно число от {0} до {1}", low, high))
            edit.setText(str(self._tg[key]))
            return
        if value == self._tg[key]:
            return
        self._tg[key] = value
        self._saved()

    def _reset(self) -> None:
        tg_settings.reset_advanced(self._tg)
        self._load()
        self._saved(tr("✓ Дополнительные настройки — по умолчанию"))

    # ── Действия ────────────────────────────────────

    def _refresh_status(self) -> None:
        kind, text, detail, tone = self._ctl.tg_connection_status()
        self._dot.set_color(TG_DOT_COLORS.get(kind, "text_muted"))
        set_text(self._state, text)
        set_text(self._detail, detail)
        set_tone(self._detail, tone)
        self._btn_log_error.setVisible(tone == "error")

    def _copy_link(self) -> None:
        QApplication.clipboard().setText(self._ctl.tg_manager.share_link())
        # Без сети ссылка — на 127.0.0.1: телефону она не подойдёт
        if self._tg["lan"] and self._ctl.tg_manager.phone_link():
            self._set_status(tr("✓ Ссылка скопирована — откройте её на телефоне в той же сети"), "success")
        else:
            self._set_status(tr("✓ Ссылка скопирована — она для Telegram на этом компьютере"), "success")

    def _show_qr(self) -> None:
        popup, layout = make_popup(self._btn_qr)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        link = self._ctl.tg_manager.phone_link()
        if not link:
            text = label(tr(
                "Компьютер не подключён к сети — QR-код не построить. Подключитесь к Wi-Fi или по кабелю "
                "и попробуйте снова"),
                         role="muted", wrap=True)
            text.setFixedWidth(260)
            layout.addWidget(text)
            show_popup_below(popup, self._btn_qr)
            return
        layout.addWidget(label(tr("Отсканируйте камерой телефона"), role="strong"))
        code = QLabel()
        code.setPixmap(_qr_pixmap(link, 220, self.devicePixelRatioF()))
        # Всегда тёмное на белом: на тёмной теме инвертированный код читают не все камеры
        code.setStyleSheet("background: #ffffff; border-radius: 10px; padding: 10px;")
        layout.addWidget(code, alignment=Qt.AlignHCenter)
        hints = [tr("Телефон должен быть в той же Wi-Fi сети, что и компьютер")]
        if not self._ctl.tg_proxy_running:
            hints.append(tr("Прокси сейчас выключен — включите его на главной"))
        hint = label(join_text(". ", hints), role="hint", wrap=True)
        hint.setFixedWidth(240)
        layout.addWidget(hint, alignment=Qt.AlignHCenter)
        show_popup_below(popup, self._btn_qr)

    def _open_log(self) -> None:
        path = self._ctl.tg_manager.log_file
        try:
            winproc.show_in_explorer(path)
        except OSError as exc:
            log.error(f"Не удалось открыть лог TG Proxy: {exc}")
