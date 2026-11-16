"""i18n: folder-scanned catalogs, translation lookup, persistence and the menu."""

from __future__ import annotations

import configparser
import json

from brok import i18n


def test_locales_scanned_from_folder():
    langs = i18n.available_languages()
    assert langs.get("en") == "English"
    assert "zh" in langs and "ru" in langs


def test_default_language_is_english(monkeypatch):
    monkeypatch.setattr(i18n, "active_code", "en")
    assert i18n.current_language() == "en"
    assert i18n.tr("Close") == "Close"
    assert i18n.tr("No such string") == "No such string"


def test_tr_translates_in_active_language(monkeypatch):
    monkeypatch.setattr(i18n, "active_code", "zh")
    assert i18n.tr("Chat") == i18n.CATALOGS["zh"]["Chat"] != "Chat"
    # Untranslated strings fall through to the English source.
    assert i18n.tr("No such string") == "No such string"


def test_set_language_persists_to_config(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "active_code", "en")
    cfg = tmp_path / "config.ini"
    i18n.set_language("zh", cfg)
    config = configparser.ConfigParser()
    config.read(cfg)
    assert config["settings"]["language"] == "zh"


def test_load_language_restores_persisted(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "active_code", "en")
    cfg = tmp_path / "config.ini"
    i18n.set_language("ru", cfg)
    monkeypatch.setattr(i18n, "active_code", "en")
    assert i18n.load_language(cfg) == "ru"


def test_set_language_ignores_unknown_code(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "active_code", "en")
    i18n.set_language("xx", tmp_path / "config.ini")  # not a supported language (fr is now one)
    assert i18n.current_language() == "en"


def test_build_language_menu_lists_all_languages(qapp):
    menu = i18n.build_language_menu(config_path=None)
    labels = {action.text() for action in menu.actions()}
    assert labels == set(i18n.available_languages().values())


def test_scan_locales_parses_meta_and_strings(tmp_path, monkeypatch):
    (tmp_path / "xx.json").write_text(
        json.dumps({"language": {"code": "xx", "name": "Testish"}, "strings": {"Chat": "ZZ"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(i18n, "LOCALE_DIR", tmp_path)
    langs, catalogs = i18n.scan_locales()
    assert langs["xx"] == "Testish"
    assert catalogs["xx"]["Chat"] == "ZZ"
    assert langs["en"] == "English"  # English is always available


def test_every_locale_covers_every_english_string():
    import json
    from pathlib import Path

    loc = Path(__file__).resolve().parent.parent / "brok" / "locale"
    en = set(json.loads((loc / "en.json").read_text(encoding="utf-8"))["strings"])
    for f in loc.glob("*.json"):
        have = set(json.loads(f.read_text(encoding="utf-8"))["strings"])
        assert not en - have, f"{f.name} is missing {sorted(en - have)[:5]}"
