"""
core/dns/manager.py
-------------------
Логика применения DNS + определение активной пары из конфига.
Чистая логика без UI — используется и dashboard.py (кнопка DNS), и
parameters.py (сразу после выбора новой активной пары).

Контракт активной пары: она всегда config["dns"]["pairs"][0]. Выбор другой
пары — это перестановка списка, а не отдельное поле вроде "active_pair".

Служба и прямой запуск от администратора используют один механизм
сохранения и восстановления DNS в FlowZapService.exe.

Ни один из синхронных вызовов не создаёт свой фоновый поток — для UI есть
apply_dns_async(), как и у остальных core-модулей.
"""

import ipaddress
import json
import logging
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional, TypeVar

from core.system.logfiles import log_block
from core.zapret import runner
from core.service import client as service_client
from core.service.client import ServiceError

logger = logging.getLogger(__name__)

_DNS_TIMEOUT = 45
NO_ACTIVE_CONNECTION = "Нет активного сетевого подключения"

# Что включил пользователь (для retry_without_dns): пара или None — выключен;
# _generation растёт при каждом переключении через apply_dns().
_state_lock = threading.Lock()
_active_pair: Optional[dict] = None
_generation = 0
# Повтор без DNS (retry_without_dns) — одно окно на все загрузки: кто упёрся
# в лимит, пока DNS уже выключен для другой, повторяет заодно; включает
# обратно последний. _bypass_pair/_bypass_generation — что было до окна.
_bypass_lock = threading.Lock()
_bypass_users = 0
_bypass_pair: Optional[dict] = None
_bypass_generation = 0
_bypass = threading.local()
# apply_dns и повторное включение после обрыва связи со службой — по очереди:
# иначе включение по старому состоянию могло бы перебить выключение
_apply_lock = threading.Lock()
# Уведомить интерфейс об ошибке повторного включения DNS.
on_restore_failed: Optional[Callable[[str], None]] = None

T = TypeVar("T")


def get_active_pair(config: dict) -> dict | None:
    """Активная DNS-пара — всегда первая в config['dns']['pairs'].
    Возвращает нормализованный dict с гарантированными ключами
    ipv4_main/ipv4_backup/ipv6_main/ipv6_backup/name, или None, если пар
    нет или у первой пары нет ни одного IP-адреса."""
    pairs = config.get("dns", {}).get("pairs", [])
    if not pairs or not isinstance(pairs[0], dict):
        return None
    return normalize_pair(pairs[0])


def normalize_pair(pair: dict) -> dict | None:
    """Привести адреса старых и новых записей к общему формату."""
    ipv4_main = pair.get("ipv4_main", pair.get("main", ""))
    ipv6_main = pair.get("ipv6_main", "")
    if not ipv4_main and not ipv6_main:
        return None
    return {
        "name":        pair.get("name", ipv4_main or ipv6_main),
        "ipv4_main":   ipv4_main,
        "ipv4_backup": pair.get("ipv4_backup", pair.get("backup", "")),
        "ipv6_main":   ipv6_main,
        "ipv6_backup": pair.get("ipv6_backup", ""),
    }


def _pair_addresses(pair: dict) -> list[str]:
    """IP-адреса пары по порядку: основной/запасной IPv4, затем IPv6.
    Некорректные (например, имя хоста вместо IP) пропускаются — Windows
    принимает в качестве DNS только IP-адреса."""
    result = []
    for key, version in (("ipv4_main", 4), ("ipv4_backup", 4), ("ipv6_main", 6), ("ipv6_backup", 6)):
        value = (pair.get(key) or "").strip()
        if not value:
            continue
        try:
            if ipaddress.ip_address(value).version == version:
                result.append(value)
                continue
        except ValueError:
            pass
        logger.warning(f"DNS: {key} = {value!r} — не IPv{version}-адрес, пропускаю")
    return result


def apply_dns(enable: bool, pair: dict | None, allow_install: bool = False,
              engine_dir: Optional[Path] = None) -> str:
    """Включить DNS пары / восстановить прежние настройки.
    После смены чистит DNS-кэш Windows — иначе старые ответы живут ещё
    минуты. Возвращает пустую строку при успехе или текст ошибки для
    пользователя.

    allow_install — по нажатию пользователя: нет службы и прав → предложить
    установить службу (окно UAC); engine_dir — zapret/bin для неё (может
    ещё не быть — служба встанет без winws).

    Выполняется синхронно — для UI есть apply_dns_async()."""
    global _active_pair, _generation
    with _apply_lock:
        error = _set_dns(enable, pair, allow_install, engine_dir)
        if not error:
            with _state_lock:
                _active_pair = pair.copy() if enable and pair else None
                _generation += 1
    return error


def has_active_dns() -> bool:
    """Учитывает результат фоновой операции до обработки сигнала в интерфейсе."""
    with _state_lock:
        return _active_pair is not None


def applied_pair() -> dict | None:
    """Последняя успешно применённая пара, независимо от выбора в настройках."""
    with _state_lock:
        return _active_pair.copy() if _active_pair else None


def _restore_pair(pair: dict) -> str:
    """Вызывается под _apply_lock после временного отключения DNS."""
    global _active_pair, _generation
    try:
        error = _set_dns(True, pair)
    except Exception as exc:
        logger.exception("Ошибка восстановления DNS")
        error = str(exc) or "Не удалось восстановить DNS"
    if error:
        with _state_lock:
            _active_pair = None
            _generation += 1
    return error


def _restore_after_reconnect() -> None:
    """Связь со службой оборвалась и восстановилась (core/service/client.py
    ServiceSession.on_reconnect): служба сочла FlowZap отключившимся и
    сбросила его DNS. Включаем то, что включал пользователь. Не вышло — UI
    показывает DNS выключенным (on_restore_failed)."""
    with _apply_lock:
        with _state_lock:
            pair = _active_pair
        with _bypass_lock:
            if pair is None or _bypass_users:
                return
        error = _restore_pair(pair)
        if not error:
            logger.info("DNS включён снова после обрыва связи со службой")
            return
    logger.error(f"После обрыва связи со службой DNS не включился: {error}")
    if on_restore_failed:
        on_restore_failed(error)


service_client.session.on_reconnect.append(_restore_after_reconnect)


def check_service_link() -> None:
    """Пока DNS включён через службу — убедиться, что связь с ней жива.
    Служба могла перезапуститься, пока FlowZap ничего у неё не спрашивал
    (включён только DNS): она тогда сбросила DNS, а узнали бы мы об этом лишь
    при следующем действии пользователя. Первый запрос после обрыва
    упадёт, второй переподключится — и DNS включится снова
    (_restore_after_reconnect). Синхронно, для фонового потока."""
    with _state_lock:
        enabled = _active_pair is not None
    if not enabled or not service_client.service_installed():
        return
    for _ in range(2):
        try:
            service_client.session.status()
            return
        except ServiceError:
            continue


_link_check_running = threading.Lock()


def check_service_link_async() -> None:
    """check_service_link() в фоне. DNS выключен — поток даже не создаём (таймер
    главной тикает всегда); прошлая проверка ещё ждёт службу (запрос стоит в
    очереди за долгим — загрузкой winws) — новую не начинаем, иначе ждущие
    потоки копились бы."""
    with _state_lock:
        if _active_pair is None:
            return
    if not _link_check_running.acquire(blocking=False):
        return

    def _worker() -> None:
        try:
            check_service_link()
        finally:
            _link_check_running.release()

    threading.Thread(target=_worker, daemon=True, name="service-link").start()


def _set_dns(enable: bool, pair: dict | None, allow_install: bool = False,
             engine_dir: Optional[Path] = None) -> str:
    """apply_dns() без учёта состояния — им же retry_without_dns() временно
    выключает DNS, не меняя того, что включил пользователь."""
    addresses = _pair_addresses(pair or {}) if enable else []
    if enable and not addresses:
        return "У выбранного сервера нет корректных IP-адресов"
    try:
        runner.ensure_backend(engine_dir or Path(), allow_install)
    except ServiceError as e:
        return str(e)
    if service_client.service_installed():
        return _apply_via_service(enable, pair, addresses)
    return _apply_direct(enable, pair, addresses)


def _apply_via_service(enable: bool, pair: dict | None, addresses: list[str]) -> str:
    # Служба ставит DNS через Windows API (доли секунды), а если не вышло —
    # через PowerShell (до 30 с), поэтому ждём дольше обычных 20 с.
    try:
        if "dns-restore" not in (service_client.session.status().get("features") or []):
            return "Обновите фоновую службу в настройках FlowZap"
        if enable:
            reply = service_client.session.request({"op": "dns-set", "servers": addresses}, timeout=_DNS_TIMEOUT)
        else:
            reply = service_client.session.request({"op": "dns-reset"}, timeout=_DNS_TIMEOUT)
    except ServiceError as e:
        logger.error(f"DNS через службу: {e}")
        return str(e)
    via = "через службу (PowerShell)" if reply.get("method") == "powershell" else "через службу"
    return _dns_result(reply, enable, pair, addresses, via)


def _apply_direct(enable: bool, pair: dict | None, addresses: list[str]) -> str:
    cmd = [str(service_client.bundled_service_exe()), "--dns-direct"]
    if enable:
        cmd.append(",".join(addresses))
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=_DNS_TIMEOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        reply = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        logger.error(f"Ошибка DNS: {e}")
        return "Не удалось изменить DNS — подробности в логе"
    return _dns_result(reply, enable, pair, addresses, "напрямую")


def _dns_result(reply: dict, enable: bool, pair: dict | None, addresses: list[str], via: str) -> str:
    lines = list(reply.get("diagnostics") or [])
    title = "Применение DNS" if enable else "Восстановление DNS"
    if enable:
        lines.insert(0, f"{(pair or {}).get('name', '?')} ({', '.join(addresses)})")
    if reply.get("no_adapter"):
        error = NO_ACTIVE_CONNECTION
        logger.error(log_block(f"{title} {via}", lines + [error]))
        return error

    done = reply.get("adapters") or []
    failed = reply.get("failed") or []
    if not reply.get("diagnostics"):
        lines.extend(f"{item.get('name', '?')}: {item.get('error')}" for item in failed)
    lines.append("Успешно: " + (", ".join(done) or "—"))
    if failed:
        names = ", ".join(item.get("name", "?") for item in failed)
        lines.append("Ошибка: " + names)
        logger.error(log_block(f"{title} {via}", lines))
        if not done or not enable:
            return f"Не удалось изменить DNS на адаптере: {names}"
    else:
        logger.info(log_block(f"{title} {via}", lines))
    return ""


def apply_dns_async(
    enable: bool,
    pair: Optional[dict],
    on_done: Callable[[bool, str], None],
    allow_install: bool = False,
    engine_dir: Optional[Path] = None,
) -> None:
    """Асинхронная обёртка над apply_dns() — сама создаёт поток и зовёт
    on_done(ok, error) по завершении. Вызывающий UI-код (dashboard) только
    оборачивает on_done в Signal.emit."""

    def _worker() -> None:
        try:
            error = apply_dns(enable, pair, allow_install, engine_dir)
        except Exception as e:      # иначе on_done не придёт и плитка DNS зависнет
            logger.exception("DNS: непредвиденная ошибка")
            error = str(e) or "Непредвиденная ошибка — подробности в логе"
        on_done(not error, error)

    threading.Thread(target=_worker, daemon=True, name="dns-apply").start()


def retry_without_dns(attempt: Callable[[], T], should_retry: Callable[[Exception], bool],
                      log: Optional[Callable[[str], None]] = None) -> T:
    """Загрузка с GitHub через сторонний DNS часто упирается в лимит
    запросов: у DNS-прокси один IP на многих пользователей. Поэтому: сначала
    attempt() как есть; не удалось (should_retry(ошибка)) и DNS включён
    FlowZap — DNS на время повтора возвращается к прежним настройкам (через
    службу это доли секунды) и включается обратно. Если пользователь сам
    переключил DNS за это время — обратно не включаем. Несколько загрузок
    сразу (проверка FlowZap, zapret и TG Proxy) повторяют в одно общее
    выключение DNS, а не по очереди. Вложенный вызов внутри повтора не
    повторяет ещё раз — DNS и так выключен."""
    global _bypass_users, _bypass_pair, _bypass_generation
    try:
        return attempt()
    except Exception as e:
        if getattr(_bypass, "active", False) or not should_retry(e):
            raise
        with _state_lock:
            pair, generation = _active_pair, _generation
        if pair is None:
            raise
        first = e
    (log or logger.info)("С включённым DNS не удалось скачать — повторяю без него")
    with _apply_lock, _bypass_lock:
        with _state_lock:
            if generation != _generation:
                raise first
        if _bypass_users == 0:
            error = _set_dns(False, None)
            if error:
                logger.error(f"DNS не выключился для повтора загрузки: {error}")
                raise first
            _bypass_pair, _bypass_generation = pair, generation
        _bypass_users += 1
    _bypass.active = True
    try:
        result = attempt()
        logger.info("Без DNS получилось")
        return result
    finally:
        _bypass.active = False
        restore_error = ""
        with _apply_lock, _bypass_lock:
            _bypass_users -= 1
            if _bypass_users == 0:
                with _state_lock:
                    untouched = _generation == _bypass_generation
                if untouched:
                    restore_error = _restore_pair(_bypass_pair)
                    if not restore_error:
                        logger.info("DNS включён обратно после загрузки")
        if restore_error:
            logger.error(f"DNS не включился обратно после загрузки: {restore_error}")
            if on_restore_failed:
                on_restore_failed(restore_error)
