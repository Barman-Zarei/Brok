"""File-based internationalization for Brok.

Every language lives in its own JSON file under ``brok/locale/<code>.json``:

    {
      "language": {"code": "ru", "name": "Русский"},
      "strings": {
        "Chat": "Чат",
        "Reminder…": "Напоминание…"
      }
    }

The folder is scanned once at import time, so adding a language is just dropping
a new file in there — no code change. The available languages and their display
names come from the files; :func:`tr` looks a string up in the active language
and falls back to the English source string when a translation is missing.

The active language is chosen from **right-click / tray menu → under Settings →
Language** and persisted in ``config.ini`` under ``[settings] language``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from . import config_store, languages, paths

logger = logging.getLogger(__name__)

# Bundled locale files live next to this module (i18n.py is a package module, so
# __file__ keeps the brok/ prefix and resolves correctly in the frozen exe too).
LOCALE_DIR = Path(__file__).resolve().parent / "locale"

CONFIG_SECTION = "settings"
CONFIG_KEY = "language"
DEFAULT_LANGUAGE = "en"


def scan_locales() -> tuple[dict, dict]:
    """Read ``brok/locale/*.json`` -> ({code: display name}, {code: {en: text}})."""
    languages: dict = {}
    catalogs: dict = {}
    if LOCALE_DIR.is_dir():
        for path in sorted(LOCALE_DIR.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("Skipping locale %s: %s", path.name, exc)
                continue
            # A locale file is user-droppable: a wrong shape used to raise AttributeError at import and stop the whole
            # app, and an empty "" translation (a placeholder for "not translated yet") showed up as blank UI text.
            if not isinstance(data, dict):
                logger.warning("Skipping locale %s: not a JSON object", path.name)
                continue
            meta = data.get("language")
            meta = meta if isinstance(meta, dict) else {}
            code = str(meta.get("code") or path.stem)
            languages[code] = str(meta.get("name") or code)
            strings = data.get("strings")
            catalogs[code] = (
                {k: v for k, v in strings.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
                if isinstance(strings, dict)
                else {}
            )
    # English is the source language and always available, even with no file.
    languages.setdefault(DEFAULT_LANGUAGE, "English")
    catalogs.setdefault(DEFAULT_LANGUAGE, {})
    return languages, catalogs


def _ordered(found: dict) -> dict:
    """Menu order: the supported languages in their registry order, then any extra user-dropped locale files."""
    known = [c for c in languages.CODES if c in found]
    return {c: found[c] for c in known + sorted(c for c in found if c not in languages.CODES)}


LANGUAGES, CATALOGS = scan_locales()
LANGUAGES = _ordered(LANGUAGES)
active_code = DEFAULT_LANGUAGE
_listeners: list = []


def available_languages() -> dict:
    """``{code: display name}`` for every locale found in the folder."""
    return dict(LANGUAGES)


def current_language() -> str:
    return active_code


RTL_LANGUAGES = languages.RTL_CODES


def is_rtl(code: str | None = None) -> bool:
    return (code or active_code) in RTL_LANGUAGES


def apply_layout_direction(app) -> None:
    """Mirror every widget for right-to-left languages (Persian, Arabic, Hebrew, Urdu)."""
    app.setLayoutDirection(QtCore.Qt.RightToLeft if is_rtl() else QtCore.Qt.LeftToRight)


def tr(text: str) -> str:
    """Translate ``text`` into the active language, or return it unchanged."""
    return CATALOGS.get(active_code, {}).get(text, text)


def config_file() -> Path:
    return paths.config_file()


def load_language(config_path: Path | None = None) -> str:
    """Read the saved language from config and make it active."""
    global active_code
    config = config_store.read_config(config_path or config_file())
    if config is not None and config.has_option(CONFIG_SECTION, CONFIG_KEY):
        value = config.get(CONFIG_SECTION, CONFIG_KEY)
        if value in LANGUAGES:
            active_code = value
    return active_code


def add_listener(callback) -> None:
    """Call ``callback(code)`` after every language switch (open windows use it to retranslate without a restart)."""
    if callback not in _listeners:
        _listeners.append(callback)


def remove_listener(callback) -> None:
    if callback in _listeners:
        _listeners.remove(callback)


def set_language(code: str, config_path: Path | None = None) -> str:
    """Switch the active language, persist it, mirror the layout (RTL/LTR) and tell open windows - no restart."""
    global active_code
    if code in LANGUAGES:
        changed = code != active_code
        active_code = code
        config_store.write_section(CONFIG_SECTION, {CONFIG_KEY: code}, config_path or config_file())
        app = QtWidgets.QApplication.instance()
        if app is not None:
            apply_layout_direction(app)
            if changed:  # standard Qt hook: widgets that implement changeEvent(LanguageChange) retranslate themselves
                for widget in app.topLevelWidgets():
                    app.sendEvent(widget, QtCore.QEvent(QtCore.QEvent.Type.LanguageChange))
        if changed:
            for callback in _listeners:
                try:
                    callback(code)
                except Exception:  # noqa: BLE001 - one broken window must not stop the switch
                    logger.exception("language listener failed")
    return active_code


def placeholders(text: str) -> set:
    """The ``{name}`` / ``{name:.2f}`` fields of a format string - a translation must keep exactly these."""
    import string

    try:
        return {f[1].split(".")[0].split("[")[0] for f in string.Formatter().parse(text) if f[1] is not None}
    except ValueError:
        return set()


def missing_keys(code: str) -> list:
    """English source strings that have no translation in ``code`` (they fall back to English at run time)."""
    have = CATALOGS.get(code, {})
    return [k for k in CATALOGS.get(DEFAULT_LANGUAGE, {}) if k not in have]


def build_language_menu(config_path: Path | None = None, on_changed=None) -> QtWidgets.QMenu:
    """A "Language" submenu with one radio entry per available language.

    Meant to sit under the Settings entry in the cat / tray menu. Picking a
    language switches and persists it; ``on_changed`` (if given) is called so the
    caller can refresh anything already on screen.
    """
    menu = QtWidgets.QMenu(tr("Language"))
    group = QtGui.QActionGroup(menu)
    group.setExclusive(True)
    for code, name in LANGUAGES.items():
        action = menu.addAction(name)
        action.setCheckable(True)
        action.setChecked(code == active_code)
        group.addAction(action)

        def choose(checked, code=code):
            if checked:
                set_language(code, config_path)
                if callable(on_changed):
                    on_changed()

        action.triggered.connect(choose)
    return menu
