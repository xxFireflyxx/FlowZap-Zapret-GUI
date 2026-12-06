"""
core/announcements.py
---------------------
Объявления от автора: плашка на главной. Нужны, когда пользователям надо
что-то сказать, а обновление до них не дойдёт или само сломано (пример —
0.5.2: обновиться можно было только вручную, а сказать об этом было негде).

Файл announcements.toml в корне репозитория + announcements.toml.sig
(подпись автора, release/signing.py sign-file). FlowZap скачивает их при
запуске: GitHub, при неудаче GitLab. Без верной подписи файл игнорируется
целиком — иначе чужой доступ к репозиторию позволял бы показывать любые
«объявления» со ссылками от имени FlowZap.

Номер файла (serial, подписан вместе с ним) растёт с каждой публикацией;
файл с номером меньше уже полученного не принимается — старую подписанную
версию (с давно снятым объявлением или исправлением) не подать снова.
Файлы без номера (до 1.1.3) считаются номером 0.

    serial = 3                       # ставит release/announce.py, вручную не трогать

    [[announcement]]
    id = "2026-10-manual-update"     # постоянный; закрытое пользователем не вернётся
    title = "Обновите FlowZap вручную"
    text = "В версии 1.0.0 сломано обновление кнопкой. Скачайте 1.0.1 со страницы проекта."
    tone = "warning"                 # info (по умолчанию) или warning
    link = "https://github.com/xxFireflyxx/FlowZap-Zapret-GUI/releases"
    link_text = "Открыть страницу"   # по умолчанию «Подробнее»
    min_version = "1.0.0"            # показывать с этой версии (включительно)
    max_version = "1.0.0"            # и до этой (включительно)
    until = "2026-12-31"             # не показывать после этой даты
"""

import datetime
import logging
import re
import tomllib
import urllib.error
import urllib.request
from typing import Callable, Optional, TypeVar

from core.updates import signing

logger = logging.getLogger(__name__)

FILE_NAME = "announcements.toml"
_TONES = ("info", "warning")
_MAX_ITEMS = 5          # больше плашек на главной — уже не объявления
T = TypeVar("T")


def _version(text: str) -> tuple[int, ...]:
    m = re.match(r"\s*[vV]?(\d+(?:\.\d+)*)", text or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def parse(data: bytes) -> list[dict]:
    """Объявления из TOML. Битые записи пропускаются (с предупреждением в
    логе), чтобы ошибка в одной не прятала остальные."""
    raw = tomllib.loads(data.decode("utf-8"))
    result, seen = [], set()
    for item in raw.get("announcement", []):
        if not isinstance(item, dict):
            continue
        aid = str(item.get("id", "")).strip()
        text = str(item.get("text", "")).strip()
        if not aid or not text or aid in seen:
            logger.warning(f"{FILE_NAME}: объявление без id/текста или повтор id: {item!r}")
            continue
        link = str(item.get("link", "")).strip()
        if link and not link.startswith("https://"):
            logger.warning(f"{FILE_NAME}: «{aid}» — ссылка не https, убираю: {link!r}")
            link = ""
        until = item.get("until")
        if isinstance(until, str):
            try:
                until = datetime.date.fromisoformat(until)
            except ValueError:
                logger.warning(f"{FILE_NAME}: «{aid}» — непонятная дата until={until!r}")
                until = None
        if isinstance(until, datetime.datetime):
            until = until.date()
        seen.add(aid)
        result.append({
            "id": aid,
            "title": str(item.get("title", "")).strip(),
            "text": text,
            "tone": item.get("tone") if item.get("tone") in _TONES else "info",
            "link": link,
            "link_text": str(item.get("link_text", "")).strip() or "Подробнее",
            "min_version": str(item.get("min_version", "")).strip(),
            "max_version": str(item.get("max_version", "")).strip(),
            "until": until if isinstance(until, datetime.date) else None,
        })
    return result


def relevant(items: list[dict], gui_version: str, dismissed,
             today: Optional[datetime.date] = None) -> list[dict]:
    """Что показать этой версии: не закрытое, не просроченное, версия в диапазоне."""
    today = today or datetime.date.today()
    current = _version(gui_version)
    shown = []
    for item in items:
        if item["id"] in dismissed:
            continue
        if item["until"] and today > item["until"]:
            continue
        if item["min_version"] and current < _version(item["min_version"]):
            continue
        if item["max_version"] and current > _version(item["max_version"]):
            continue
        shown.append(item)
    return shown[:_MAX_ITEMS]


def _urls(path: str) -> tuple[str, ...]:
    from core.updates.releases import FLOWZAP_REPO
    return (f"https://raw.githubusercontent.com/{FLOWZAP_REPO}/main/{path}",
            f"https://gitlab.com/xx_firefly_xx/flowzap/-/raw/main/{path}")


def _get(url: str, cache: dict[str, tuple[str, bytes]] | None = None) -> bytes:
    from core.updates.releases import ssl_context

    headers = {"User-Agent": "FlowZap/1.0"}
    cached = cache.get(url) if cache is not None else None
    if cache is not None:
        headers["Cache-Control"] = "no-cache"
        if cached:
            headers["If-None-Match"] = cached[0]
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10, context=ssl_context()) as response:
            data = response.read(256 * 1024 + 1)
            if len(data) > 256 * 1024:
                raise ValueError("Файл слишком большой")
            if cache is not None:
                etag = response.headers.get("ETag")
                if etag:
                    cache[url] = (etag, data)
                else:
                    cache.pop(url, None)
            return data
    except urllib.error.HTTPError as error:
        if error.code == 304 and cached:
            error.close()
            return cached[1]
        raise


def serial(data: bytes) -> int:
    """Номер файла (serial = N в начале); нет или не число — 0."""
    try:
        value = tomllib.loads(data.decode("utf-8")).get("serial", 0)
    except (UnicodeError, tomllib.TOMLDecodeError):
        return 0
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def fetch_signed(name: str, parse: Callable[[bytes], T], what: str,
                 min_serial: int = 0, *, prefer_mirror: bool = False,
                 cache: dict[str, tuple[str, bytes]] | None = None) -> Optional[tuple[int, T]]:
    """Файл name из корня репозитория: GitHub, при неудаче GitLab. Берётся
    только с верной подписью автора (name + .sig), с номером не меньше
    min_serial (уже полученного раньше) и только если parse его разобрал;
    иначе пробуем следующий адрес. (номер, разобранное); None — не
    получилось нигде. what — как назвать файл в логе («Объявления», «Исправления»)."""
    sources = list(zip(_urls(name), _urls(name + signing.SIGNATURE_SUFFIX)))
    if prefer_mirror:
        sources.reverse()
    for data_url, sig_url in sources:
        try:
            if cache is None:
                data, sig = _get(data_url), _get(sig_url)
            else:
                data, sig = _get(data_url, cache), _get(sig_url, cache)
        except Exception as exc:
            logger.debug(f"{what}: {data_url} — {exc}")
            continue
        try:
            signing.verify_file(data, name, sig)
        except signing.SignatureError as exc:
            # Подменённый файл — повод насторожиться, а не просто сбой сети
            if cache is not None:
                cache.pop(data_url, None)
                cache.pop(sig_url, None)
            logger.warning(f"{what}: подпись не прошла проверку ({exc}) — {data_url}")
            continue
        number = serial(data)
        if number < min_serial:
            # Подпись верна, но файл старее уже полученного — его подали снова
            logger.warning(f"{what}: файл №{number} старее полученного раньше №{min_serial} — {data_url}")
            continue
        try:
            result = parse(data)
        except Exception as exc:
            logger.warning(f"{what}: файл не разобран — {exc}")
            continue
        logger.info(f"{what}: {len(result)} шт., файл №{number} ({data_url.split('/')[2]})")
        return number, result
    return None


def fetch(min_serial: int = 0, *, prefer_mirror: bool = False,
          cache: dict[str, tuple[str, bytes]] | None = None) -> Optional[tuple[int, list[dict]]]:
    """Скачать и проверить объявления: (номер файла, объявления). None — не
    удалось (нет файла, сеть, подпись не сошлась, файл старее min_serial);
    пустой список — файл есть, объявлений нет."""
    return fetch_signed(FILE_NAME, parse, "Объявления", min_serial,
                        prefer_mirror=prefer_mirror, cache=cache)
