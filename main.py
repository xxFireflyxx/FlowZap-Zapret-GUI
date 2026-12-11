"""
main.py
-------
Точка входа FlowZap.
"""

import sys
import io

# sys.stdout/stderr отсутствуют в noconsole-сборке PyInstaller — многие
# библиотеки не переживают print() в None, поэтому подменяем их пустым
# буфером. _HAS_CONSOLE запоминает, был ли поток настоящим, ДО подмены:
# используется ниже в setup_logging(), чтобы не вешать на этот буфер
# StreamHandler — иначе он копил бы в памяти каждую строку лога на всё
# время работы приложения в трее без предела.
_HAS_CONSOLE = sys.stdout is not None
if sys.stdout is None:
    sys.stdout = io.StringIO()
if sys.stderr is None:
    sys.stderr = io.StringIO()

# Скрытый процесс сервера TG WS Proxy (core/tgproxy/host.py) — тот же exe,
# но без интерфейса: PySide6 и всё остальное ниже ему не нужны.
if len(sys.argv) > 1 and sys.argv[1] in ("--tgproxy", "--tgproxy-probe"):
    from core.tgproxy.host import run as _run_tgproxy
    sys.exit(_run_tgproxy(sys.argv[1:]))

import faulthandler
import logging
import threading
import time
import tomllib
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtNetwork import QHostAddress, QTcpServer, QTcpSocket

if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).parent
else:
    ROOT = Path(__file__).parent

CONFIG_PATH = ROOT / "config.toml"

# Порт-«замок» single-instance (см. _acquire_single_instance) — только
# 127.0.0.1, наружу не смотрит.
SINGLE_INSTANCE_PORT = 58392

_crash_log_file = None  # держим открытым на всё время работы — нужен faulthandler.enable(file=...)
_error_dialog_shown = False  # не более одного окна с ошибкой за сессию


class _ErrorDialog(QObject):
    """Окно «непредвиденная ошибка» — только из GUI-потока: виджет, созданный
    в фоновом потоке (DNS, TG Proxy, загрузки…), мог уронить весь FlowZap
    вместо сообщения. Объект живёт в главном потоке, сигнал из любого потока
    доставляется туда очередью."""
    requested = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.requested.connect(self._show)

    @Slot(str)
    def _show(self, crash_log_path: str) -> None:
        QMessageBox.critical(
            None, "FlowZap — ошибка",
            "Произошла непредвиденная ошибка. Подробности сохранены "
            f"в {crash_log_path}.\n\n"
            "Приложение может продолжить работу, но лучше его "
            "перезапустить.",
        )


_error_dialog: "_ErrorDialog | None" = None


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "flowzap.log"
    level = logging.INFO if getattr(sys, "frozen", False) else logging.DEBUG
    # С ограничением: без него flowzap.log рос без конца (~300 КБ в день).
    # Прежние части — в logs/archive/, в logs/ только текущие файлы
    from core.system.logfiles import ArchivedLogHandler, FlowZapFormatter, tidy_old_backups
    tidy_old_backups(log_dir)
    file_handler = ArchivedLogHandler(log_file, max_bytes=2 * 1024 * 1024, backups=2)
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(FlowZapFormatter())
    handlers = [file_handler]
    if _HAS_CONSOLE:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(FlowZapFormatter())
        handlers.append(console)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )


def setup_crash_handling(log_dir: Path) -> None:
    """faulthandler — на случай падения самого интерпретатора (сегфолт и
    т.п.), которое sys.excepthook не ловит. sys.excepthook и
    threading.excepthook — на обычные необработанные исключения в
    главном потоке и в фоновых threading.Thread. Диалог с ошибкой
    показывается не более одного раза за сессию — иначе повторяющееся
    исключение (например, в таймере) засыпало бы окнами."""
    global _crash_log_file, _error_dialog
    _error_dialog = _ErrorDialog()
    log_dir.mkdir(parents=True, exist_ok=True)
    crash_log_path = log_dir / "crash.log"
    # Без предела crash.log рос бы вечно: прежний — в logs/archive/ (как у flowzap.log)
    try:
        if crash_log_path.stat().st_size > 1024 * 1024:
            from core.system.logfiles import ARCHIVE_DIR
            (log_dir / ARCHIVE_DIR).mkdir(exist_ok=True)
            crash_log_path.replace(log_dir / ARCHIVE_DIR / "crash.1.log")
    except OSError:
        pass
    _crash_log_file = open(crash_log_path, "a", encoding="utf-8")
    faulthandler.enable(file=_crash_log_file)
    last_trace = [""]

    def _report(exc_type, exc_value, exc_tb) -> None:
        global _error_dialog_shown
        logging.getLogger("flowzap.crash").error(
            "Необработанное исключение", exc_info=(exc_type, exc_value, exc_tb)
        )
        import traceback
        trace = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        # Одно и то же исключение в таймере (раз в секунду) — в crash.log один раз
        if trace != last_trace[0]:
            last_trace[0] = trace
            _crash_log_file.write(trace)
            _crash_log_file.flush()

        if not _error_dialog_shown and QApplication.instance() is not None:
            _error_dialog_shown = True
            _error_dialog.requested.emit(str(crash_log_path))

    def _excepthook(exc_type, exc_value, exc_tb) -> None:
        _report(exc_type, exc_value, exc_tb)

    def _thread_excepthook(args) -> None:
        _report(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook


def _try_wake_existing_instance() -> bool:
    """Стучится в уже запущенный экземпляр по SINGLE_INSTANCE_PORT.
    True — тот ответил и поднял своё окно, этот экземпляр может выходить."""
    sock = QTcpSocket()
    sock.connectToHost(QHostAddress.LocalHost, SINGLE_INSTANCE_PORT)
    if not sock.waitForConnected(500):
        return False
    sock.write(b"WAKEUP")
    sock.waitForBytesWritten(500)
    # Первый экземпляр отвечает из цикла событий — после сборки окна. При
    # медленном старте Windows (автозапуск + двойной щелчок) секунды не хватало
    if not sock.waitForReadyRead(5000):
        sock.close()
        return False
    reply = bytes(sock.readAll())
    sock.close()
    return reply == b"OK"


def _just_updated_from_old_version() -> bool:
    """Нас только что поставил скрипт обновления FlowZap до 1.0 (.bat): он
    запускает новую версию сразу, не дожидаясь, пока старая закроется (она
    выходит через ~2 с после «готово»). Будить старую нельзя — она вот-вот
    закроется, и не останется ни одной. Признак — свежая запись «Update
    applied» в logs/update.log: .bat пишет её прямо перед запуском."""
    log = ROOT / "logs" / "update.log"
    try:
        if time.time() - log.stat().st_mtime > 60:
            return False
        lines = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        return bool(lines) and "Update applied" in lines[-1]
    except OSError:
        return False


def _acquire_single_instance() -> "QTcpServer | None":
    """None — этот процесс должен завершиться (либо разбудил уже
    запущенный экземпляр, либо порт занят кем-то ещё и достучаться не
    удалось). Иначе — сервер, который слушает WAKEUP от следующих
    запусков; ссылку на него нужно держать живой, пока работает app.

    --relaunched — FlowZap перезапустил сам себя от администратора: старый
    экземпляр как раз закрывается (сбрасывает DNS, останавливает обход) —
    ждём его, а не будим."""
    server = QTcpServer()
    if server.listen(QHostAddress.LocalHost, SINGLE_INSTANCE_PORT):
        return server
    if "--relaunched" in sys.argv or _just_updated_from_old_version():
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            time.sleep(0.25)
            if server.listen(QHostAddress.LocalHost, SINGLE_INSTANCE_PORT):
                return server

    if _try_wake_existing_instance():
        return None

    QMessageBox.warning(
        None, "FlowZap",
        "FlowZap уже запущен, но не отвечает (или порт "
        f"{SINGLE_INSTANCE_PORT} занят другой программой).\n\n"
        "Закройте существующий процесс FlowZap в Диспетчере задач "
        "и запустите программу снова.",
    )
    return None


_ZAPRET_DIR_DEFAULT = "zapret"
_WINWS_DEFAULT = str(Path("zapret") / "bin" / "winws.exe")


def _portable_path(value, default: str) -> str:
    """Путь из config.toml — относительно папки FlowZap. До 1.1.2 туда писался
    полный путь к своей же папке, и после переноса FlowZap он вёл в старое
    место. Полный путь, который кончается так же, как путь по умолчанию, —
    тот самый, заменяем; другой полный путь — чей-то свой выбор, оставляем."""
    path = Path(str(value or default))
    tail = Path(default).parts
    if path.is_absolute() and [p.lower() for p in path.parts[-len(tail):]] == [p.lower() for p in tail]:
        return default
    return str(path)


def _read_config_file(config_path: Path) -> dict:
    """Антивирус или синхронизация могут на миг держать config.toml —
    несколько попыток, а не сразу настройки по умолчанию."""
    for attempt in range(5):
        try:
            with open(config_path, "rb") as f:
                return tomllib.load(f)
        except FileNotFoundError:
            return {}
        except OSError:
            if attempt == 4:
                raise
            time.sleep(0.2)
    return {}


def load_config(config_path: Path) -> dict:
    from core.dns.builtin import apply_builtin_dns
    from ui.theme import DEFAULT_THEME     # без Qt — модуль только с цветами
    defaults = {
        "zapret": {
            "exe_path": _WINWS_DEFAULT,
            "presets_dir": _ZAPRET_DIR_DEFAULT,
            "last_preset": "general",
            "autostart": False,
        },
        "ui":      {"theme": DEFAULT_THEME},
        "updater": {"check_on_start": True},
        "dns": {"pairs": []},
    }
    try:
        user_cfg = _read_config_file(config_path)
        for section, values in user_cfg.items():
            if section not in defaults:
                defaults[section] = values
            elif isinstance(values, dict):
                defaults[section].update(values)
            # иначе опечатка при ручной правке (zapret = 1) — раздел по умолчанию
        # dns.servers — формат до списка пар; адреса из него были адресами
        # xbox-dns, а он теперь встроенный — ключ просто убираем
        defaults.get("dns", {}).pop("servers", None)
        # Ключи прежних версий, которые больше нигде не читаются
        for section, key in (("zapret", "args"), ("ui", "remember_tab"), ("updater", "repo")):
            defaults[section].pop(key, None)
        defaults.pop("last_state", None)
    except OSError as exc:
        # Файл есть, но не читается — не затирать его настройками по умолчанию
        defaults["_config_readonly"] = True
        logging.getLogger(__name__).error(f"config.toml не читается: {exc} — FlowZap запущен с настройками "
                                          "по умолчанию и не будет сохранять их до перезапуска")
    except Exception as exc:
        # Дальше FlowZap работает с настройками по умолчанию и при первом
        # сохранении перезапишет файл — испорченный (обрезан, опечатка после
        # ручной правки) откладываем в сторону, иначе пропали бы секрет TG,
        # DNS-серверы и списки
        backup = config_path.with_name(f"config.broken-{time.strftime('%Y%m%d-%H%M%S')}.toml")
        try:
            config_path.replace(backup)
            note = f" — файл сохранён как {backup.name}, FlowZap начал с настроек по умолчанию"
            defaults["_config_broken"] = backup.name
        except OSError:
            note = " — отложить его не вышло, FlowZap не будет сохранять настройки до перезапуска"
            defaults["_config_readonly"] = True
        logging.getLogger(__name__).error(f"Ошибка чтения config.toml: {exc}{note}")
    zapret_cfg = defaults["zapret"]
    zapret_cfg["presets_dir"] = _portable_path(zapret_cfg.get("presets_dir"), _ZAPRET_DIR_DEFAULT)
    zapret_cfg["exe_path"] = _portable_path(zapret_cfg.get("exe_path"), _WINWS_DEFAULT)
    # Встроенные DNS прописаны в приложении (core/dns/builtin.py): пропавшие
    # возвращаются, новые из этой версии добавляются, удалённые — убираются
    apply_builtin_dns(defaults)
    # TG Proxy: недостающие настройки; новый секрет — сохранить сразу (main())
    from core.tgproxy.settings import ensure_config
    if ensure_config(defaults):
        defaults["_tgproxy_new_secret"] = True
    return defaults


def _migrate_win_autostart_async() -> None:
    """Задача Планировщика от FlowZap до 1.0 → запись в реестре (если сейчас
    хватает прав её удалить; иначе это сделает установка фоновой службы).
    В фоне: schtasks может думать несколько секунд."""

    def _worker() -> None:
        try:
            from core.system.autostart import migrate_legacy_autostart, repair_autostart_path
            migrate_legacy_autostart()
            repair_autostart_path()
        except Exception:
            logging.getLogger("flowzap").exception("Ошибка миграции автозапуска Windows")

    threading.Thread(target=_worker, daemon=True, name="autostart-migrate").start()


def _install_qt_translation(app: QApplication) -> None:
    """Стандартные окна и меню Qt — по-русски: без перевода QMessageBox.question
    показывал «Yes / No», а меню поля ввода — «Copy / Paste». В сборке —
    только qtbase_ru.qm (FlowZap.spec, _QT_KEEP)."""
    from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
    folders = [QLibraryInfo.path(QLibraryInfo.TranslationsPath)]
    if getattr(sys, "frozen", False):
        folders.append(str(Path(getattr(sys, "_MEIPASS", ROOT)) / "PySide6" / "translations"))
    translator = QTranslator(app)
    for folder in folders:
        if translator.load(QLocale(QLocale.Russian, QLocale.Russia), "qtbase", "_", folder):
            app.installTranslator(translator)
            return
    logging.getLogger("flowzap").warning("Перевод Qt (qtbase_ru.qm) не найден — стандартные кнопки по-английски")


GC_INTERVAL_MS = 1000
# Полная сборка — раз в 10 минут: каждая обходит все объекты (20+ мс в
# главном потоке), а раз в минуту — 1440 раз в сутки и в трее
GC_FULL_EVERY = 600


def _collect_garbage_on_gui_thread(app: QApplication) -> None:
    """Сборщик мусора Python срабатывает в том потоке, где набралось
    объектов, — часто в фоновом (опрос TG Proxy, загрузки). Если в мусоре
    оказывается объект Qt, он удаляется не из главного потока, пока тот
    рисует окно, — FlowZap падает (access violation, crash.log: «Garbage-
    collecting» в фоновом потоке). Поэтому автоматическая сборка выключена,
    а собирает таймер в главном потоке."""
    import gc
    from PySide6.QtCore import QTimer

    gc.disable()
    young = gc.get_threshold()[0]
    ticks = 0

    def _collect() -> None:
        nonlocal ticks
        ticks += 1
        if ticks % GC_FULL_EVERY == 0:
            gc.collect()
        elif gc.get_count()[0] > young:
            gc.collect(0)

    timer = QTimer(app)
    timer.timeout.connect(_collect)
    timer.start(GC_INTERVAL_MS)


def _log_environment(core_dir: Path) -> None:
    from core.service import client
    from core.system.logfiles import log_block
    from core.updates.tgproxy import get_installed_tg_proxy_version
    from core.updates.zapret import get_installed_core_version
    from core.version import GUI_VERSION

    windows = sys.getwindowsversion()
    system = "Windows 11" if windows.major == 10 and windows.build >= 22000 else f"Windows {windows.major}"
    if windows.product_type != 1:
        system = "Windows Server"
    if client.service_installed():
        mode = "фоновая служба " + client.version_text(client.installed_version())
    else:
        mode = "от администратора" if client.is_admin() else "без службы и прав администратора"
    core = get_installed_core_version(core_dir) or "нет данных"
    proxy = get_installed_tg_proxy_version(ROOT / "tgproxy") or "нет данных"
    logging.getLogger("flowzap").info(log_block(f"Запуск FlowZap {GUI_VERSION}", [
        f"{system}, сборка {windows.build}",
        f"Режим запуска: {mode}",
        f"Zapret Core: {core}",
        f"Telegram Proxy: {proxy}",
    ]))


def main() -> None:
    setup_logging(ROOT / "logs")
    setup_crash_handling(ROOT / "logs")
    log = logging.getLogger("flowzap")
    log.debug("Запуск FlowZap")

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # закрытие окна сворачивает в трей, не завершает процесс
    _collect_garbage_on_gui_thread(app)
    _install_qt_translation(app)

    # Single-instance — до создания manager/MainWindow: если это второй
    # запуск и первый экземпляр отозвался, второму дальше делать нечего.
    instance_server = _acquire_single_instance()
    if instance_server is None:
        sys.exit(0)

    # Если прошлое обновление прошло успешно (раз мы вообще дошли сюда
    # единственным экземпляром), .old-хвосты больше не нужны — откатывать
    # уже нечего.
    from core.updates.app import cleanup_old_update_leftovers
    cleanup_old_update_leftovers(ROOT)

    config = load_config(CONFIG_PATH)
    config["_app_dir"] = str(ROOT)

    # Вернуть прежнюю папку после прерванной замены до чтения пресетов и
    # запуска фоновых задач. Здесь только переименования, без копирования.
    from core.updates.zapret import recover_interrupted_update
    from core.updates.tgproxy import recover_interrupted_update as recover_tg_update
    core_dir = ROOT / config["zapret"]["presets_dir"]
    try:
        recover_interrupted_update(core_dir)
    except Exception:
        log.exception("Не удалось восстановить прерванное обновление zapret")
        QMessageBox.warning(None, "FlowZap", "Не удалось восстановить zapret после обновления. Подробности в логе.")
        sys.exit(1)

    try:
        recover_tg_update(ROOT / "tgproxy")
    except Exception:
        log.exception("Не удалось восстановить прерванное обновление Telegram Proxy")
        QMessageBox.warning(None, "FlowZap", "Не удалось восстановить Telegram Proxy после обновления. Подробности в логе.")
        sys.exit(1)

    try:
        _log_environment(core_dir)
    except Exception:
        log.warning("Не удалось собрать сведения о запуске", exc_info=True)

    from ui.theme import DEFAULT_THEME, theme
    theme.set_theme(config.get("ui", {}).get("theme", DEFAULT_THEME))

    from core.updates.releases import set_github_token
    gh_token = config.get("github", {}).get("token", "")
    if gh_token:
        set_github_token(gh_token)
        log.info("GitHub токен установлен")
    # Бета-канал — только строкой в config.toml (core/updates/releases.py)
    from core.updates.releases import set_beta_channel
    set_beta_channel(config.get("updater", {}).get("beta", False) is True)

    from core.zapret.manager import ZapretManager
    _exe_raw = Path(config["zapret"]["exe_path"])
    zapret_exe = _exe_raw if _exe_raw.is_absolute() else ROOT / _exe_raw
    manager = ZapretManager(zapret_exe=zapret_exe)

    from ui.main_window import MainWindow
    window = MainWindow(root=ROOT, config=config, config_path=CONFIG_PATH, manager=manager)
    broken = config.pop("_config_broken", None)
    if broken:
        QMessageBox.warning(
            None, "FlowZap",
            "Файл настроек config.toml повреждён или в нём ошибка — FlowZap запущен "
            "с настройками по умолчанию.\n\n"
            f"Прежний файл сохранён рядом как {broken}: "
            "из него можно вернуть свои DNS-серверы и секрет TG Proxy.",
        )
    if config.pop("_tgproxy_new_secret", False):
        # Иначе при следующем запуске секрет был бы другим, и прокси,
        # добавленный в Telegram, перестал бы подключаться
        window.save_config()

    _migrate_win_autostart_async()
    window.start_builtin_dns_sync()
    window.start_announcements_fetch()

    def _on_wake_request() -> None:
        """Второй экземпляр достучался через single-instance порт —
        поднимаем окно и отвечаем ему, чтобы он мог спокойно выйти."""
        while instance_server.hasPendingConnections():
            conn = instance_server.nextPendingConnection()
            if conn.waitForReadyRead(500) and bytes(conn.readAll()) == b"WAKEUP":
                conn.write(b"OK")
                conn.waitForBytesWritten(500)
                window.wake()
            conn.disconnectFromHost()
            conn.deleteLater()

    instance_server.newConnection.connect(_on_wake_request)

    # Вместе с Windows (core/system/autostart.AUTOSTART_ARG) — сразу в трей, без
    # окна, если так выбрано в «Настройках» (ui.start_in_tray)
    from core.system.autostart import AUTOSTART_ARG
    if AUTOSTART_ARG in sys.argv and config.get("ui", {}).get("start_in_tray", True):
        log.info("Запуск вместе с Windows — FlowZap в трее")
    else:
        window.show()

    # Игровые списки (Game Filter) качает главная при создании — только если фильтр включён
    log.debug("Интерфейс готов, запуск цикла событий")
    sys.exit(app.exec())


if __name__ == "__main__":
    main()


