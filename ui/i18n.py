"""Перевод интерфейса и обновление подписей на существующих виджетах."""

from weakref import WeakValueDictionary

from ui.strings_en import ENGLISH

LANGUAGES = {"ru": "Русский", "en": "English"}
_language = "ru"
_targets = WeakValueDictionary()


class _Text(str):
    """Исходная строка и её английский вариант до передачи в Qt."""

    def __new__(cls, source: str, english: str):
        obj = super().__new__(cls, source)
        obj.english = english
        return obj

    def __add__(self, other):
        if not isinstance(other, str):
            return NotImplemented
        return _Text(str(self) + str(other), self.english + _english(other))

    def __radd__(self, other):
        if not isinstance(other, str):
            return NotImplemented
        return _Text(str(other) + str(self), _english(other) + self.english)


def _english(text):
    return text.english if isinstance(text, _Text) else text


def tr(source: str, *args, **kwargs) -> str:
    english = ENGLISH.get(source, source)
    if args or kwargs:
        return _Text(
            source.format(*args, **kwargs),
            english.format(*map(_english, args), **{key: _english(value) for key, value in kwargs.items()}),
        )
    return _Text(source, english)


def join_text(separator: str, parts) -> str:
    parts = tuple(parts)
    return _Text(separator.join(parts), separator.join(map(_english, parts)))


def translated_detail(source: str, fallback: str) -> str:
    return _Text(source, ENGLISH[fallback])


def localized(text) -> str:
    return _english(text) if _language == "en" else text


def set_localized(target, setter: str, text: str) -> None:
    """Запомнить только переводимую подпись. Обычная строка заменяет привязку."""
    bindings = getattr(target, "_flowzap_translations", None)
    if isinstance(text, _Text):
        if bindings is None:
            bindings = target._flowzap_translations = {}
        bindings[setter] = text
        # Элементы списков Qt поддерживают слабые ссылки, но не хешируются.
        _targets[id(target)] = target
    elif bindings:
        bindings.pop(setter, None)
    getattr(target, setter)(localized(text))


def set_text(target, text: str) -> None:
    set_localized(target, "setText", text)


def original_text(target) -> str:
    return getattr(target, "_flowzap_translations", {}).get("setText", target.text())


def variants(text: str) -> tuple[str, ...]:
    """Раскладка резервирует место для обеих подписей до смены языка."""
    if isinstance(text, _Text):
        return str(text), text.english
    return (text,)


def text_variants(target) -> tuple[str, ...]:
    return variants(original_text(target))


def caption_width(target, metrics) -> float:
    return max(metrics.horizontalAdvance(text) for text in text_variants(target))


def language_for(config: dict) -> str:
    from PySide6.QtCore import QLocale

    language = config.get("ui", {}).get("language")
    if isinstance(language, str) and language in LANGUAGES:
        return language
    return "ru" if QLocale.system().language() == QLocale.Language.Russian else "en"


def set_language(language: str) -> None:
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    global _language
    app = QApplication.instance()
    if app is not None:
        _set_qt_language(app, language)
    if language == _language:
        return
    _language = language
    for target in list(_targets.values()):
        if not isValid(target):
            continue
        for setter, text in tuple(target._flowzap_translations.items()):
            getattr(target, setter)(localized(text))
        if hasattr(target, "updateGeometry"):
            target.updateGeometry()
    app = QApplication.instance()
    if app is not None:
        for window in app.allWidgets():
            if window.isVisible():
                window.update()


def _set_qt_language(app, language: str) -> None:
    import logging
    import sys
    from pathlib import Path

    from PySide6.QtCore import QLibraryInfo, QTranslator

    translator = getattr(app, "_flowzap_qt_translator", None)
    if language == "en":
        if translator is not None and app._flowzap_qt_russian:
            app.removeTranslator(translator)
            app._flowzap_qt_russian = False
        return
    if translator is None:
        translator = QTranslator(app)
        folders = [QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)]
        if getattr(sys, "frozen", False):
            folders.append(str(Path(sys._MEIPASS) / "PySide6" / "translations"))
        if not any(translator.load("qtbase_ru", folder) for folder in folders):
            logging.getLogger("flowzap").warning("Перевод Qt (qtbase_ru.qm) не найден")
        app._flowzap_qt_translator = translator
        app._flowzap_qt_russian = False
    if not translator.isEmpty() and not app._flowzap_qt_russian:
        app._flowzap_qt_russian = app.installTranslator(translator)
