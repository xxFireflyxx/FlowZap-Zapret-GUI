from functools import partial
from pathlib import Path
import logging
import sys
import threading

from ui.i18n import LANGUAGES, language_for, localized, set_language, set_localized, set_text, tr
from PySide6.QtCore import QAbstractAnimation, QCoreApplication, QEasingCurve, QEvent, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QMainWindow,
    QWidget,
    QHBoxLayout,
    QVBoxLayout,
    QStackedWidget,
    QLabel,
    QSystemTrayIcon,
    QMenu,
    QApplication,
    QMessageBox,
)

from ui.theme import DEFAULT_THEME, theme
from ui.widgets.animation import IntroSplash, cascade_hide, cascade_in, cascade_settle_ms, page_steps
from ui.widgets.base import Glyph, button, dot_icon, label, set_tone
from ui.widgets.navigation import TabBar
from ui.widgets.popup import open_options
from ui.widgets.aurora import AuroraBackground
from ui.widgets.garland import GarlandHeader
from ui.widgets.winter_intro import create_winter_intro
from ui.widgets.winter_visit import WinterVisit
from core.updates.app import find_exe_asset
from core.updates.releases import FLOWZAP_REPO, get_latest_release
from core.updates.tgproxy import TG_PROXY_REPO, get_installed_tg_proxy_version
from core.updates.zapret import CORE_REPO, SUPPORTED_CORE_VERSIONS, get_installed_core_version, recent_core_versions
from core.version import GUI_VERSION
from ui.tabs.dashboard import DashboardTab
from ui.tabs.parameters import ParametersTab
from ui.tabs.updates import UpdatesTab, gui_update_available
from ui.tabs.settings import SettingsTab

log = logging.getLogger(__name__)

TABS = [tr("Главная"), tr("Параметры"), tr("Обновления"), tr("Настройки")]
_UPDATES_TAB = 2
_SETTINGS_TAB = 3

# Автопроверка обновлений — раз в 3 часа (кэш релизов для неё — чуть моложе,
# см. _do_check_updates).
UPDATE_CHECK_INTERVAL_MS = 3 * 60 * 60 * 1000
ANNOUNCEMENTS_INTERVAL_MS = 15 * 60 * 1000
INACTIVE_IDLE_MS = 30_000      # окно не активно столько — сияние на паузе
UPDATE_CHECK_STARTUP_DELAY_MS = 3000
# DNS, отложенный до конца проверки обновлений, включается не позже этого
# (GitHub не отвечает — не держать пользователя без своего DNS)
DNS_RESTORE_MAX_WAIT_MS = 10000
TRAY_REFRESH_MS = 2000          # подсказка на значке в трее — состояние плиток


def _asset_path(root: Path, name: str) -> Path:
    """assets/<name>: в сборке PyInstaller (onedir) лежит в sys._MEIPASS (папка _internal),
    рядом с exe его нет; в dev-режиме — <root>/assets."""
    bundled = Path(getattr(sys, "_MEIPASS", root)) / "assets" / name
    return bundled if bundled.exists() else root / "assets" / name


class MainWindow(QMainWindow):
    _updatesFound = Signal(bool)   # (есть ли обновление GUI/Core/TG Proxy) — из _do_check_updates
    _releasesFetched = Signal(object)  # {"gui"/"core"/"tg": release} — из _do_check_updates
    _builtinDnsFetched = Signal(object)  # ((version, entries) | None) — из fetch_builtin_dns_async
    _announcementsFetched = Signal(object)  # (объявления, исправления): (номер файла, list) | None — из start_announcements_fetch

    def __init__(self, root: Path, config: dict = None, config_path: Path = None, manager=None):
        super().__init__()
        self.root = root
        self.config = config or {}
        self.config_path = config_path
        self.manager = manager
        self._language = language_for(self.config)
        set_language(self._language)

        self.setWindowTitle("FlowZap")
        # Уже 1000 блок «Пресеты» (строка «ЛУЧШИЙ» с чипами сервисов) не
        # сжимается, а прокрутки вбок нет — правый край главной обрезался
        self.setMinimumSize(1000, 640)
        self.resize(1120, 760)

        self.minimize_to_tray = self.config.get("ui", {}).get("tray_enabled", True)

        icon_path = _asset_path(self.root, "icon.ico")
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        ui_cfg = self.config.get("ui", {})
        theme.aurora = ui_cfg.get("aurora", True)
        theme.animations = ui_cfg.get("animations", True)
        self._build_ui()
        self.apply_theme(ui_cfg.get("theme", DEFAULT_THEME))
        self.aurora.set_effects(theme.aurora, theme.animations)
        self._build_tray()

        # Окно появляется прозрачным и проявляется после первого кадра Qt
        # (_reveal): иначе Windows ~0,25 с показывает белое окно, пока Qt
        # готовит первую отрисовку.
        self.setWindowOpacity(0.0)
        self.aurora.installEventFilter(self)

        # Реальный выход (tray «Выход», закрытие без трея, QApplication.quit()) —
        # сбросить DNS, остановить zapret и TG Proxy. Сворачивание в трей сюда не попадает.
        QApplication.instance().aboutToQuit.connect(self.dashboard.shutdown)

        self._updatesFound.connect(self._set_updates_dot)
        # Результат фоновой проверки — сразу в карточки вкладки «Обновления»,
        # чтобы при входе на неё было видно, что именно обновлять.
        self._releasesFetched.connect(self.updates.apply_background_check)
        self._builtinDnsFetched.connect(self._on_builtin_dns_fetched)
        self._announcementsFetched.connect(self._on_announcements_fetched)
        self._ui_settled = False                # заставка и каскад закончились
        self._pending_announcements = None      # пришли раньше — ждут _on_ui_settled
        self._announcement_cache = {}
        self._announcement_items = None
        self._seen_announcement_ids = set()
        self._announcement_fetch_running = False
        self._prefer_announcement_mirror = False
        self._announcement_timer = QTimer(self)
        self._announcement_timer.setInterval(ANNOUNCEMENTS_INTERVAL_MS)
        self._announcement_timer.timeout.connect(self._fetch_announcements)
        self._start_update_autocheck()

    def save_config(self) -> bool:
        if not self.config_path:
            return False
        if self.config.get("_config_readonly"):
            # При запуске config.toml не прочитался — настройки по умолчанию
            # затёрли бы настоящие (см. load_config в main.py)
            logging.getLogger(__name__).warning("config.toml не сохранён: при запуске он не прочитался")
            return False
        import os
        import time
        import tomli_w
        data = {k: v for k, v in self.config.items() if not k.startswith("_")}
        # Через временный файл: выключение или падение посреди записи не
        # оставит обрезанный config.toml (с ним пропали бы все настройки)
        tmp = self.config_path.with_name(self.config_path.name + ".tmp")
        try:
            with open(tmp, "wb") as f:
                tomli_w.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            # Антивирус, редактор или синхронизация могут на миг держать файл
            for attempt in range(4):
                try:
                    os.replace(tmp, self.config_path)
                    return True
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.15)
        except Exception:
            logging.getLogger(__name__).exception("Ошибка сохранения конфига")
            try:
                tmp.unlink()
            except OSError:
                pass
        return False

    def start_announcements_fetch(self) -> None:
        self._fetch_announcements(include_repairs=True)
        self._announcement_timer.start()

    def _fetch_announcements(self, *, include_repairs: bool = False) -> None:
        from core import announcements, repairs

        if self._announcement_fetch_running:
            return
        self._announcement_fetch_running = True
        seen_items, seen_fixes = self._seen_serial("announcements"), self._seen_serial("repairs")
        prefer_mirror = self._prefer_announcement_mirror
        self._prefer_announcement_mirror = not prefer_mirror

        def _worker() -> None:
            got_items, got_fixes = None, None
            try:
                got_items = announcements.fetch(seen_items, prefer_mirror=prefer_mirror,
                                                cache=self._announcement_cache)
                if include_repairs:
                    got_fixes = repairs.fetch(seen_fixes)
            except Exception:
                log.exception("Ошибка проверки объявлений")
            finally:
                self._announcementsFetched.emit((got_items, got_fixes))
        threading.Thread(target=_worker, daemon=True, name="announcements").start()

    def _seen_serial(self, section: str) -> int:
        value = self.config.get(section, {}).get("serial", 0)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    def _on_announcements_fetched(self, result) -> None:
        from core import announcements, repairs
        from core.version import GUI_VERSION
        self._announcement_fetch_running = False
        got_items, got_fixes = result
        changed = False
        for section, got in (("announcements", got_items), ("repairs", got_fixes)):
            if got and got[0] > self._seen_serial(section):
                self.config.setdefault(section, {})["serial"] = got[0]
                changed = True
        if changed:
            self.save_config()
        items = got_items[1] if got_items is not None else self._announcement_items
        items_changed = items != self._announcement_items
        self._announcement_items = items
        dismissed = set(self.config.get("announcements", {}).get("dismissed", []))
        shown = announcements.relevant(items, GUI_VERSION, dismissed) if items else []
        ids = {item["id"] for item in shown}
        if ids - self._seen_announcement_ids and self.isVisible() and not self.isActiveWindow():
            QApplication.alert(self)
        self._seen_announcement_ids.update(ids)

        shown_fixes = None
        if got_fixes is not None:
            done = set(self.config.get("repairs", {}).get("done", []))
            beta = self.config.get("updater", {}).get("beta", False) is True
            shown_fixes = repairs.relevant(got_fixes[1], GUI_VERSION, done, beta)
        if not items_changed and shown_fixes is None:
            return
        if shown_fixes is None and self._pending_announcements is not None:
            shown_fixes = self._pending_announcements[1]
        shown = (shown, shown_fixes)
        # Окно ещё не показано (запуск в трей) или идёт заставка — подождать,
        # пока блоки встанут на места; без анимаций ждать нечего
        if getattr(self, "_ui_settled", False) or not theme.animations:
            self._show_announcements(shown)
        else:
            self._pending_announcements = shown

    def _show_announcements(self, shown: tuple) -> None:
        # Анимация — только если главная на экране; иначе плашки уже стоят,
        # когда на неё перейдут (и всплывут вместе с каскадом вкладки)
        items, fixes = shown
        animate = self.isVisible() and self.stack.currentWidget() is self.dashboard
        self.dashboard.show_announcements(items, animate=animate, repairs=fixes)

    def start_builtin_dns_sync(self) -> None:
        """Скачать список встроенных DNS в фоне (вызывается при запуске)."""
        from core.dns.builtin import fetch_builtin_dns_async
        fetch_builtin_dns_async(lambda result: self._builtinDnsFetched.emit(result))

    def _on_builtin_dns_fetched(self, result) -> None:
        """Конфиг меняем здесь, в GUI-потоке. Если поменялась активная пара
        (её адреса или она сама — удалённую заменяет следующая), а DNS
        включён, новые адреса сразу применяются в системе."""
        from core.dns.builtin import apply_builtin_dns
        from core.dns.manager import get_active_pair
        if not result:
            return
        active_before = get_active_pair(self.config)
        if not apply_builtin_dns(self.config, result[1], result[0]):
            return
        self.save_config()
        # Параметры держат свою копию пар и при сохранении перезаписали бы новые адреса.
        self.parameters.reload_dns()
        if get_active_pair(self.config) != active_before:
            self.dashboard.on_dns_changed()

    def set_tray_enabled(self, enabled: bool) -> None:
        """Вызывается вкладкой «Настройки»: закрытие окна сворачивает в трей (True) или завершает приложение (False).
        Иконка в трее остаётся в любом случае, как и раньше."""
        self.minimize_to_tray = enabled

    def apply_theme(self, name: str) -> None:
        """Применить тему ко всему приложению сразу, без перезапуска
        (вызывается при старте и из вкладки «Настройки»)."""
        theme.set_theme(name)
        theme.apply(QApplication.instance())
        self._apply_title_bar()

    def set_effects(self, aurora: bool, animations: bool) -> None:
        """Переключатели «Северное сияние» и «Анимации интерфейса» во вкладке «Настройки».
        Сияние меняет и QSS (полупрозрачные карточки), поэтому тему переприменяем."""
        theme.animations = animations
        if theme.aurora != aurora:
            theme.aurora = aurora
            theme.apply(QApplication.instance())
        self.aurora.set_effects(aurora, animations)
        self._winter_visit.reset()
        self._topbar.update()

    def changeEvent(self, event) -> None:
        # Свёрнутое окно — сияние на паузе (в трее окно скрыто — это hideEvent самого фона).
        if event.type() == event.Type.WindowStateChange:
            self.aurora.pause(self.isMinimized())
            if not self.isMinimized() and getattr(self, "dashboard", None) is not None:
                self.dashboard.poll_now()   # свёрнутым TG Proxy опрашивался редко
        elif event.type() == event.Type.ActivationChange:
            # Не активно дольше INACTIVE_IDLE_MS — тоже пауза: окно может часами
            # стоять открытым под игрой, а сияние перерисовывает его целиком
            if self.isActiveWindow():
                self._inactive_timer.stop()
                self._set_idle(False)
            else:
                self._inactive_timer.start()
        super().changeEvent(event)

    def _set_idle(self, idle: bool) -> None:
        """Окно давно не активно (под игрой) — сияние и пульс точки на вкладке на паузе."""
        self.aurora.set_idle(idle)
        self._tabs.set_idle(idle)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_mode()        # в трее надпись не обновлялась (_refresh_mode)
        if not getattr(self, "_shown_once", False):
            self._shown_once = True
            if theme.animations:
                # Шапку и блоки прячем сразу, до первого кадра. Приветствие:
                # заставка с логотипом по центру окна (только сияние вокруг),
                # а пока она тает — проявляется шапка и всплывают блоки
                # (медленнее и мягче, чем при смене вкладок). Ступени каскада
                # считаем тогда же: к этому времени раскладка окончательная.
                cascade_hide([[self._topbar]] + page_steps(self.stack.currentWidget()))
                icon = QIcon(str(_asset_path(self.root, "icon.ico")))
                intro = create_winter_intro(
                    self.aurora, icon, self._intro_fade_out,
                    str(_asset_path(self.root, "winter-sleigh.png")))
                self._intro = intro if intro is not None else IntroSplash(
                    self.aurora, icon, on_fade_out=self._intro_fade_out)
                # Стартует в _reveal — когда окно станет видно

    _INTRO_CASCADE = dict(first_delay_ms=280, step_ms=330, duration_ms=2300, lift=42)

    def _intro_fade_out(self) -> None:
        """Заставка тает — собирается интерфейс: шапка, затем блоки страницы."""
        cascade_in([[self._topbar]], first_delay_ms=0, duration_ms=1400, lift=10)
        steps = page_steps(self.stack.currentWidget())
        cascade_in(steps, **self._INTRO_CASCADE)
        c = self._INTRO_CASCADE
        # Объявления — когда блоки встали на места (не поверх заставки)
        settle = cascade_settle_ms(len(steps), c["first_delay_ms"], c["step_ms"], c["duration_ms"])
        QTimer.singleShot(settle + 250, self._on_ui_settled)

    def _on_ui_settled(self) -> None:
        self._ui_settled = True
        items, self._pending_announcements = self._pending_announcements, None
        if items:
            self._show_announcements(items)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.aurora and event.type() == QEvent.Paint and self.windowOpacity() < 1.0                 and not getattr(self, "_revealing", False):
            self._revealing = True
            self.aurora.removeEventFilter(self)
            QTimer.singleShot(0, self._reveal)      # после того, как этот кадр дорисуется
        return super().eventFilter(obj, event)

    def _reveal(self) -> None:
        """Первый кадр готов — проявить окно и начать приветствие."""
        intro = getattr(self, "_intro", None)
        if intro is not None:
            intro.start()
        if not theme.animations:
            self.setWindowOpacity(1.0)
            return
        anim = QVariantAnimation(self)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(160)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.valueChanged.connect(lambda v: self.setWindowOpacity(float(v)))
        self._reveal_anim = anim
        anim.start()

    def _apply_title_bar(self) -> None:
        """Тёмная системная рамка окна в тёмных темах (Windows 10 1809+ / 11).
        DWMWA_USE_IMMERSIVE_DARK_MODE = 20; на старых сборках вызов просто не сработает."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            value = ctypes.c_int(1 if theme.palette.is_dark else 0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                int(self.winId()), 20, ctypes.byref(value), ctypes.sizeof(value)
            )
        except Exception:
            log.debug("Не удалось переключить цвет рамки окна", exc_info=True)

    def _build_ui(self):
        central = AuroraBackground()
        self.aurora = central
        self._inactive_timer = QTimer(self)
        self._inactive_timer.setSingleShot(True)
        self._inactive_timer.setInterval(INACTIVE_IDLE_MS)
        self._inactive_timer.timeout.connect(lambda: self._set_idle(True))
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._topbar = self._build_topbar()
        central.seasonal_frame.connect(self._topbar.advance_lights)
        layout.addWidget(self._topbar)

        self.stack = QStackedWidget()

        self.dashboard = DashboardTab(manager=self.manager, config=self.config, save_config_fn=self.save_config)
        self.stack.addWidget(self.dashboard)

        self.parameters = ParametersTab(
            manager=self.manager,
            config=self.config,
            save_config_fn=self.save_config,
            on_dns_changed=self.dashboard.on_dns_changed,
            on_lists_changed=self.dashboard.on_lists_changed,
            tg_controller=self.dashboard,
        )
        self.stack.addWidget(self.parameters)
        self.dashboard.coreUpdatingChanged.connect(self.parameters.set_core_updating)
        # Выбор активной пары на главной — Параметры перечитывают список.
        self.dashboard.on_pairs_changed = self.parameters.reload_dns
        self.dashboard.on_open_parameters = self._open_dns_parameters

        self.updates = UpdatesTab(
            config=self.config, manager=self.manager, dashboard=self.dashboard,
            save_config_fn=self.save_config, on_autocheck_changed=self.set_update_autocheck,
        )
        # Точку ставит только фоновая проверка — после ручного обновления она
        # горела бы до следующей (до 3 ч)
        # (автопроверка выключена — точки и так нет, а в сеть сами не ходим)
        self.updates.updated.connect(
            lambda _block: self.config.get("updater", {}).get("check_on_start", True) and self._check_updates_bg())
        self.stack.addWidget(self.updates)

        self.settings = SettingsTab(
            config=self.config,
            save_config_fn=self.save_config,
            on_tray_changed=self.set_tray_enabled,
            on_theme_changed=self.apply_theme,
            on_effects_changed=self.set_effects,
            manager=self.manager,
            on_relaunch_admin=self.relaunch_as_admin,
            # Новая версия службы — та же мигающая точка, что у «Обновлений»
            on_service_outdated=lambda v: self._tabs.set_badge(_SETTINGS_TAB, v),
            on_service_changed=self._after_service_change,
            is_testing=lambda: self.dashboard.is_testing_presets,
        )
        self.stack.addWidget(self.settings)
        layout.addWidget(self.stack, stretch=1)

        self.setCentralWidget(central)
        self._winter_visit = WinterVisit(
            self.dashboard, _asset_path(self.root, "winter-sleigh.png"))

    def _build_topbar(self) -> GarlandHeader:
        """Шапка: логотип слева, вкладки по центру, права администратора справа.
        Боковые колонки одной ширины — вкладки стоят ровно по центру окна."""
        bar = GarlandHeader()
        bar.setObjectName("topbar")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(theme.metrics.padding_lg, 16, theme.metrics.padding_lg, 4)
        layout.setSpacing(16)

        side_w = 190
        brand = QWidget()
        brand.setFixedWidth(side_w)
        brand_l = QHBoxLayout(brand)
        brand_l.setContentsMargins(0, 0, 0, 0)
        brand_l.setSpacing(10)
        icon_path = _asset_path(self.root, "icon.ico")
        if icon_path.exists():
            logo = QLabel()
            logo.setPixmap(QIcon(str(icon_path)).pixmap(28, 28))
            brand_l.addWidget(logo)
        title = QLabel("FlowZap")
        title.setObjectName("brand")
        brand_l.addWidget(title)
        brand_l.addStretch(1)
        layout.addWidget(brand)

        layout.addStretch(1)
        self._tabs = TabBar(TABS)
        self._tabs.currentChanged.connect(self.show_tab)
        layout.addWidget(self._tabs)
        # Точка «есть новая версия службы» на «Настройках» — сразу при старте
        QTimer.singleShot(0, lambda: self.settings.refresh_service_status())
        layout.addStretch(1)

        right = QWidget()
        right.setFixedWidth(side_w)
        right_l = QHBoxLayout(right)
        right_l.setContentsMargins(0, 0, 0, 0)
        right_l.setSpacing(6)
        right_l.addStretch(1)
        self._mode_box = QWidget()
        mode_l = QHBoxLayout(self._mode_box)
        mode_l.setContentsMargins(0, 0, 0, 0)
        mode_l.setSpacing(5)
        self._mode_icon = label("", role="glyph")
        self._mode_text = label("", role="hint", wrap=True)
        self._mode_text.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        mode_l.addWidget(self._mode_icon)
        mode_l.addWidget(self._mode_text)
        right_l.addWidget(self._mode_box)

        self._language_button = button("", variant="language")
        self._language_button.setFixedWidth(60)
        self._language_button.clicked.connect(self._open_languages)
        self._update_language_button()
        right_l.addWidget(self._language_button)
        layout.addWidget(right)
        # Пока службы нет, проверяем раз в 3 с: её ставят по первому включению
        # обхода или DNS, и надпись должна смениться сразу, а не после перезапуска.
        self._mode_timer = QTimer(self)
        self._mode_timer.setInterval(3000)
        self._mode_timer.timeout.connect(self._refresh_mode)
        self._refresh_mode()
        return bar

    def _update_language_button(self) -> None:
        self._language_button.setText(self._language.upper() + "  ▾")
        tip = tr("Язык интерфейса")
        set_localized(self._language_button, "setToolTip", tip)
        set_localized(self._language_button, "setAccessibleName", tip)

    def _open_languages(self) -> None:
        options = [(code, name, "", None) for code, name in LANGUAGES.items()]
        open_options(self._language_button, options, self._language, self._change_language,
                     width=144, align_right=True)

    def _change_language(self, language: str) -> None:
        if language == self._language:
            return
        self._language = language
        self.config.setdefault("ui", {})["language"] = language
        set_language(language)
        self._update_language_button()
        self._tabs.refresh_indicator()
        self._refresh_tray()
        if self.config_path and not self.save_config():
            QMessageBox.warning(self, "FlowZap", localized(tr("Не удалось сохранить выбранный язык.")))

    def _refresh_mode(self) -> None:
        """Надпись в правом углу шапки: как FlowZap получает права для обхода и DNS."""
        from core.service import client as service_client
        if not self.isVisible() and self._mode_timer.isActive():
            return      # в трее надпись не видна — обновится при показе окна (showEvent)
        # Служба установлена — обход и DNS идут через неё и у администратора
        via_service = service_client.service_installed()
        admin = not via_service and service_client.is_admin()
        ok = admin or via_service
        set_text(self._mode_icon, Glyph.SHIELD if ok else Glyph.WARNING)
        set_tone(self._mode_icon, "muted" if ok else "warning")
        set_text(self._mode_text, tr("Администратор") if admin else (tr("Фоновая служба") if via_service
                                                                else tr("Без прав администратора")))
        set_tone(self._mode_text, None if ok else "warning")
        if via_service:
            set_localized(self._mode_box, "setToolTip", tr("Обход и DNS работают через фоновую службу FlowZap — права администратора не нужны."))
        elif not admin:
            set_localized(self._mode_box, "setToolTip", tr("Нужна фоновая служба FlowZap: «Настройки» → «Фоновая служба» → «Установить»."))
        else:
            set_localized(self._mode_box, "setToolTip", "")
        if ok:
            self._mode_timer.stop()
        elif not self._mode_timer.isActive():
            self._mode_timer.start()

    def _after_service_change(self, action: str, resume_bat, ok: bool) -> None:
        # Таймер надписи останавливается, когда служба есть, — после удаления
        # службы шапка показывала бы «Фоновая служба» до перезапуска
        self._refresh_mode()
        self.dashboard.after_service_change(action, resume_bat, ok)

    def _open_dns_parameters(self) -> None:
        """С главной (нет DNS-серверов) — «Параметры», раздел DNS."""
        self.parameters.show_section("dns")
        self.show_tab(1)

    def show_tab(self, index: int):
        changed = index != self.stack.currentIndex()
        self.stack.setCurrentIndex(index)
        prepared = []
        # Блоки новой страницы всплывают по очереди (каскад, как в макете)
        if changed and self.isVisible():
            page = self.stack.currentWidget()
            # Прокрутка и переносимый текст уточняют размеры на всех страницах.
            # Обрабатываем только раскладку, без ввода и таймеров, до снимков.
            QCoreApplication.sendPostedEvents(None, QEvent.LayoutRequest)
            QCoreApplication.sendPostedEvents(None, QEvent.LayoutRequest)
            prepared = cascade_in(page_steps(page), prepare_snapshots=page.property("cascade") == "together")
        # Сначала отрисовать новую страницу (~10 мс), потом запускать «таблетку»
        # вкладок — иначе первый кадр её анимации пропадает и она дёргается.
        if self.isVisible():
            self.centralWidget().repaint()
        # Снимки Настроек уже готовы: время их подготовки не должно
        # съедать начало появления карточек и движения индикатора.
        for group in prepared:
            group.start(QAbstractAnimation.DeleteWhenStopped)
        self._tabs.set_current(index)

    # ── Автопроверка обновлений ─────────────────────

    def _start_update_autocheck(self) -> None:
        """updater.check_on_start управляет и первой проверкой (через 3 с
        после старта, чтобы не тормозить открытие окна), и периодической
        (раз в 3 часа). Выключено — значит фоновых сетевых запросов к
        GitHub нет вообще, только проверка руками на вкладке
        «Обновления». Результат фоновой проверки ставит точку на кнопке
        и сразу уходит в карточки вкладки (_releasesFetched)."""
        self._update_timer = QTimer(self)
        self._update_timer.timeout.connect(self._check_updates_bg)
        if not self.config.get("updater", {}).get("check_on_start", True):
            return
        if self.dashboard.dns_restore_pending:
            # DNS ждёт проверки (DashboardTab._restore_dns): проверяем сразу,
            # без DNS-прокси GitHub не упирается в общий лимит запросов.
            # Конец проверки — _releasesFetched; не дождались — включаем так.
            self._releasesFetched.connect(self._on_startup_check_done)
            QTimer.singleShot(DNS_RESTORE_MAX_WAIT_MS, self.dashboard.restore_dns_now)
            self._check_updates_bg()
        else:
            QTimer.singleShot(UPDATE_CHECK_STARTUP_DELAY_MS, self._check_updates_bg)
        self._update_timer.start(UPDATE_CHECK_INTERVAL_MS)

    def _on_startup_check_done(self, _releases) -> None:
        """Проверка обновлений закончилась — отложенный DNS можно включать
        (метод окна, а не lambda: сигнал из фонового потока — так слот
        гарантированно выполнится в GUI-потоке)."""
        self.dashboard.restore_dns_now()

    def set_update_autocheck(self, enabled: bool) -> None:
        """Переключатель «Проверять автоматически» на вкладке «Обновления»."""
        if enabled:
            self._update_timer.start(UPDATE_CHECK_INTERVAL_MS)
            self._check_updates_bg()
        else:
            self._update_timer.stop()

    def _check_updates_bg(self) -> None:
        threading.Thread(target=self._do_check_updates, daemon=True, name="update-checker").start()

    def _do_check_updates(self) -> None:
        """Проверяет три репозитория (GUI, Core, TG Proxy) и решает, надо
        ли показывать точку на кнопке «Обновления». Синхронные вызовы
        get_latest_release — сами уже в фоновом потоке (_check_updates_bg),
        свой отдельный поток на каждый репозиторий не нужен. Ошибка по
        любому из трёх не должна прятать обновление по остальным."""
        has_update = False
        unknown = False     # что-то не проверилось (нет сети) — найденную раньше точку не гасить
        releases = {}
        # Кэш релизов чуть моложе интервала: с тем же сроком (3 ч) каждый второй
        # тик попадал в ещё свежий кэш, и в сеть ходили раз в 6 ч
        max_age = UPDATE_CHECK_INTERVAL_MS / 1000 - 300

        try:
            release = get_latest_release(FLOWZAP_REPO, max_age=max_age)
            releases["gui"] = release
            unknown |= release is None
            if release:
                tag = release.get("tag_name", "")
                if gui_update_available(GUI_VERSION, tag) and find_exe_asset(release) is not None:
                    has_update = True
        except Exception:
            unknown = True
            log.exception("Автопроверка обновлений: ошибка при проверке FlowZap")

        try:
            # Точку показываем только для установленного Core, как и для TG
            # Proxy: отсутствие компонента — не обновление (он скачается при
            # первом запуске обхода или кнопкой «Установить»).
            installed = (get_installed_core_version(self.dashboard.zapret_dir) or "").lstrip("vV")
            if installed:
                release = get_latest_release(CORE_REPO, max_age=max_age)
                releases["core"] = release
                unknown |= release is None
                if release and installed != SUPPORTED_CORE_VERSIONS[0]:
                    has_update = True
        except Exception:
            unknown = True
            log.exception("Автопроверка обновлений: ошибка при проверке Core")

        try:
            # Только если TG Proxy установлен — см. Core выше.
            tg_dir = self.root / "tgproxy"
            installed = (get_installed_tg_proxy_version(tg_dir) or "").lstrip("vV")
            if installed:
                release = get_latest_release(TG_PROXY_REPO, max_age=max_age)
                releases["tg"] = release
                unknown |= release is None
                if release and installed != release.get("tag_name", "").lstrip("vV"):
                    has_update = True
        except Exception:
            unknown = True
            log.exception("Автопроверка обновлений: ошибка при проверке TG Proxy")

        try:
            releases["core_versions"] = recent_core_versions()
        except (OSError, ValueError):
            log.info("Не удалось получить список версий Zapret с GitHub", exc_info=True)

        # Не проверилось и нового не нашлось — точку оставляем как есть: карточки
        # «Обновлений» тоже пропускают пустой ответ и показывают прошлый результат
        if has_update or not unknown:
            self._updatesFound.emit(has_update)
        self._releasesFetched.emit(releases)

    def _set_updates_dot(self, visible: bool) -> None:
        self._tabs.set_badge(_UPDATES_TAB, visible)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(self)
        icon_path = _asset_path(self.root, "icon.ico")
        if icon_path.exists():
            self.tray.setIcon(QIcon(str(icon_path)))

        # «Открыть» сверху, «Выход» отдельно внизу; между ними — три плитки
        # главной: точка — состояние, справа пресет / сервер, щелчок нажимает
        # тумблер плитки
        self._tray_menu = QMenu()
        open_action = self._tray_menu.addAction("")
        set_text(open_action, tr("Открыть FlowZap"))
        open_action.triggered.connect(self._restore_from_tray)
        self._tray_menu.addSeparator()
        self._tray_actions = {}
        for key in ("zapret", "dns", "tg"):
            action = self._tray_menu.addAction("")
            action.triggered.connect(partial(self._on_tray_toggle, key))
            self._tray_actions[key] = action
        self._tray_menu.addSeparator()
        quit_action = self._tray_menu.addAction("")
        set_text(quit_action, tr("Выход"))
        quit_action.triggered.connect(self._quit)
        self._tray_menu.aboutToShow.connect(self._refresh_tray)
        self.tray.setContextMenu(self._tray_menu)

        self.tray.activated.connect(self._on_tray_activated)
        self._refresh_tray()
        self.tray.show()
        # Подсказка на значке — состояние плиток; строки дешёвые, раз в 2 с хватает
        self._tray_timer = QTimer(self)
        self._tray_timer.setInterval(TRAY_REFRESH_MS)
        self._tray_timer.timeout.connect(self._refresh_tray_tooltip)
        self._tray_timer.start()

    def _refresh_tray(self) -> None:
        p = theme.palette
        colors = {"on": p.success, "off": p.text_muted, "busy": p.accent, "pending": p.accent, "error": p.error}
        for key, title, detail, state in self.dashboard.tray_items():
            action = self._tray_actions[key]
            set_text(action, title + "\t" + detail)    # после \t — колонкой справа
            action.setIcon(dot_icon(colors[state], 12))
            action.setEnabled(state != "busy")
        self._refresh_tray_tooltip()

    def _refresh_tray_tooltip(self) -> None:
        tip = self.dashboard.tray_tooltip()
        if localized(tip) != self.tray.toolTip():
            set_localized(self.tray, "setToolTip", tip)

    def _on_tray_toggle(self, key: str, _checked: bool = False) -> None:
        if not self.dashboard.tray_toggle(key):
            # Включать нечего — пресетов или DNS-серверов нет: показать главную
            self.show_tab(0)
            self._restore_from_tray()
        self._refresh_tray()

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._restore_from_tray()

    def _restore_from_tray(self):
        # Не showNormal(): развёрнутое окно возвращалось бы уменьшенным
        self.setWindowState((self.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        self.show()
        self.activateWindow()
        self.raise_()

    def wake(self) -> None:
        """Поднять окно поверх остальных — вызывается из main.py, когда
        второй запущенный экземпляр FlowZap достучался до этого через
        сокет single-instance (порт 58392, см. main.py)."""
        self._restore_from_tray()

    def relaunch_as_admin(self) -> None:
        """Запасной режим: перезапустить FlowZap с правами администратора
        (окно UAC) — обход тогда запускается напрямую, без службы. Новый
        экземпляр (--relaunched) дождётся, пока этот закроется."""
        import ctypes
        import subprocess
        if getattr(sys, "frozen", False):
            exe, args = sys.executable, ["--relaunched"]
        else:
            exe, args = sys.executable, [str(Path(sys.argv[0]).resolve()), "--relaunched"]
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, subprocess.list2cmdline(args), str(Path(exe).parent), 1)
        if ret > 32:
            self._quit()
        else:
            log.warning(f"Перезапуск от администратора не удался ({ret})")

    def _quit(self):
        from core.updates.zapret import is_installing
        from core.updates.tgproxy import is_installing as tg_installing
        if is_installing() or self.dashboard._installing_core or tg_installing() or getattr(self.dashboard, "_tg_installing", False):
            answer = QMessageBox.question(
                self, localized(tr("Обновление")),
                localized(tr("Идёт обновление. Прервать его и выйти?")),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        self.tray.hide()
        QApplication.quit()

    def closeEvent(self, event):
        if self.minimize_to_tray:
            event.ignore()
            self.hide()
        else:
            event.ignore()
            self._quit()
