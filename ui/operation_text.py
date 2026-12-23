"""Подписи фоновых операций. Исходные сообщения остаются в журнале."""

import re
from string import Formatter

from ui.i18n import tr, translated_detail
from ui.strings_en import ENGLISH


_TEMPLATES = (
    "Готово. {0} пресетов проверено за {1} сек",
    "Обновление до {0} готово. Приложение перезапустится...",
    "Обновлено до {0}. Перезапускаем...",
    "Telegram Proxy установлен ({0})",
    "zapret обновлён до {0}",
    "zapret установлен: {0}",
    "Telegram Proxy не открыл порт {0} — подробности в logs/tgproxy.log",
    "Не удалось изменить DNS на адаптере: {0}",
    "Пресет не найден: {0}",
    "winws.exe не найден: {0}",
    "Нет ответа от сервера за {0} сек",
)
_PATTERNS = [
    (re.compile("".join(re.escape(literal) + ("(.+?)" if field is not None else "")
                        for literal, field, _, _ in Formatter().parse(template))), template)
    for template in _TEMPLATES
]
_CYRILLIC = re.compile("[а-яё]", re.IGNORECASE)


def operation_text(message: str, fallback: str = "Подробности в журнале.") -> str:
    if not message or not _CYRILLIC.search(message):
        return message
    if message.startswith(("✓ ", "✗ ")):
        return message[:2] + operation_text(message[2:], fallback)
    if message in ENGLISH:
        return tr(message)
    for pattern, template in _PATTERNS:
        match = pattern.fullmatch(message)
        if match:
            return tr(template, *match.groups())
    return translated_detail(message, fallback)
