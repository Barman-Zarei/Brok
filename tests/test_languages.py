"""Twelve-language localisation: catalogs, placeholders, RTL/LTR, switching without restart, AI/voice mapping."""

import json
import re
import string
from pathlib import Path

import pytest
from PySide6 import QtCore, QtWidgets

from brok import i18n, languages
from brok.ai.personality import Personality

ROOT = Path(__file__).resolve().parent.parent / "brok"
LOCALES = ROOT / "locale"
CODES = ["fa", "en", "zh", "ru", "id", "ko", "ja", "fr", "es", "pt", "it", "tr"]


def load(code):
    return json.loads((LOCALES / f"{code}.json").read_text(encoding="utf-8"))


def fields(text):
    return {f[1].split(".")[0].split("[")[0] for f in string.Formatter().parse(text) if f[1] is not None}


def code_strings():
    found = set()
    for f in ROOT.glob("*.py"):
        for m in re.finditer(r'\btr\(\s*(["\'])((?:\\.|(?!\1).)*)\1\s*[,)]', f.read_text(encoding="utf-8")):
            found.add(m.group(2))
    return found


def test_exactly_the_twelve_supported_languages_exist():
    assert list(languages.CODES) == CODES
    assert sorted(p.stem for p in LOCALES.glob("*.json")) == sorted(CODES)
    assert list(i18n.available_languages()) == CODES  # menu order follows the registry


@pytest.mark.parametrize("code", CODES)
def test_locale_metadata_matches_registry(code):
    meta = load(code)["language"]
    assert meta["code"] == code and meta["name"] == languages.BY_CODE[code].native


@pytest.mark.parametrize("code", CODES)
def test_every_english_string_is_translated(code):
    en = load("en")["strings"]
    have = load(code)["strings"]
    missing = [k for k in en if k not in have or not have[k].strip()]
    assert missing == [], f"{code}: {len(missing)} missing, e.g. {missing[:3]}"


@pytest.mark.parametrize("code", [c for c in CODES if c != "en"])
def test_placeholders_and_whitespace_are_preserved(code):
    for src, text in load(code)["strings"].items():
        if src not in load("en")["strings"]:
            continue  # stale keys kept for old releases
        assert fields(src) == fields(text), f"{code}: placeholder mismatch in {src!r} -> {text!r}"
        assert src[:1].isspace() == text[:1].isspace() and src[-1:].isspace() == text[-1:].isspace(), (code, src)
        assert src.count("\n") == text.count("\n"), f"{code}: line breaks differ in {src!r}"
        assert src.count("<br>") == text.count("<br>"), (code, src)


@pytest.mark.parametrize("code", CODES)
def test_every_string_used_in_code_exists_in_every_language(code):
    have = load(code)["strings"]
    missing = sorted(s for s in code_strings() if s not in have and "\\" not in s)
    assert missing == [], f"{code} lacks: {missing[:5]}"


SCRIPT = {
    "fa": r"[\u0600-\u06FF]",
    "ru": r"[\u0400-\u04FF]",
    "ko": r"[\uAC00-\uD7AF]",
    "zh": r"[\u4E00-\u9FFF]",
    "ja": r"[\u3040-\u30FF\u4E00-\u9FFF]",
}


@pytest.mark.parametrize("code,pattern", sorted(SCRIPT.items()))
def test_non_latin_languages_use_their_own_script(code, pattern):
    strings = load(code)["strings"]
    hits = sum(1 for v in strings.values() if re.search(pattern, v))
    assert hits > 0.9 * len(strings)


@pytest.mark.parametrize("code", ["id", "fr", "es", "pt", "it", "tr"])
def test_latin_languages_are_really_translated(code):
    en, tr_ = load("en")["strings"], load(code)["strings"]
    same = [k for k in en if tr_[k] == k and len(k) > 25]
    assert len(same) < 8, f"{code}: long strings left in English: {same[:3]}"


def test_turkish_keeps_dotless_i_and_other_letters():
    text = " ".join(load("tr")["strings"].values())
    assert all(ch in text for ch in "ıİşğüöç")


def test_rtl_only_for_persian():
    assert [c for c in CODES if languages.BY_CODE[c].rtl] == ["fa"]
    assert i18n.is_rtl("fa") and not any(i18n.is_rtl(c) for c in CODES if c != "fa")


def test_switching_language_changes_direction_without_restart(qapp, tmp_path):
    cfg = tmp_path / "config.ini"
    seen = []
    i18n.add_listener(seen.append)
    try:
        i18n.set_language("fa", cfg)
        assert qapp.layoutDirection() == QtCore.Qt.RightToLeft
        assert i18n.tr("Settings") == load("fa")["strings"]["Settings"]
        i18n.set_language("ja", cfg)
        assert qapp.layoutDirection() == QtCore.Qt.LeftToRight
        assert i18n.tr("Settings") == "設定"
        i18n.set_language("tr", cfg)
        assert i18n.tr("Settings") == "Ayarlar"
        assert seen == ["fa", "ja", "tr"]
        assert i18n.load_language(cfg) == "tr"  # persisted
    finally:
        i18n.remove_listener(seen.append)
        i18n.set_language("en", tmp_path / "c2.ini")


def test_open_windows_receive_a_language_change_event(qapp, tmp_path):
    class W(QtWidgets.QWidget):
        events = 0

        def changeEvent(self, e):  # noqa: N802
            if e.type() == QtCore.QEvent.Type.LanguageChange:
                W.events += 1
            super().changeEvent(e)

    w = W()
    w.show()
    try:
        i18n.set_language("fr", tmp_path / "c.ini")
        i18n.set_language("es", tmp_path / "c.ini")
        assert W.events == 2
    finally:
        w.close()
        i18n.set_language("en", tmp_path / "c.ini")


def test_missing_translation_falls_back_to_english_source():
    assert i18n.tr("A string nobody translated ✓") == "A string nobody translated ✓"
    i18n.CATALOGS["xx"] = {}
    i18n.LANGUAGES["xx"] = "xx"
    try:
        prev = i18n.active_code
        i18n.active_code = "xx"
        assert i18n.tr("Settings") == "Settings"
        assert "Settings" in i18n.missing_keys("xx")
    finally:
        i18n.active_code = prev
        i18n.CATALOGS.pop("xx")
        i18n.LANGUAGES.pop("xx")


def test_language_menu_lists_all_twelve_in_native_names(qapp, tmp_path):
    menu = i18n.build_language_menu(tmp_path / "c.ini")
    names = [a.text() for a in menu.actions()]
    assert names == [languages.BY_CODE[c].native for c in CODES]


def test_placeholders_helper():
    assert i18n.placeholders("{a} and {b:.2f} {a}") == {"a", "b"}
    assert i18n.placeholders("no fields") == set()


# ------------------------------------------------------------------ AI + voice integration


@pytest.mark.parametrize("code", CODES)
def test_ai_is_told_to_answer_in_the_selected_language(code):
    prompt = Personality().system_prompt("CHAT", code)
    assert languages.english_name(code).split(" ")[0] in prompt
    assert "keep code" in prompt.lower()


def test_persian_prompt_keeps_historical_wording():
    assert "Persian (Farsi) by default" in Personality().system_prompt("CHAT", "fa")


@pytest.mark.parametrize("code", CODES)
def test_voice_codes_exist_for_every_language(code):
    assert languages.tts_voice(code) and languages.stt_code(code)
    assert languages.stt_code(code) == code  # Whisper uses ISO 639-1 codes
    assert languages.tts_voice("zh") == "cmn"


def test_system_tts_uses_the_per_language_voice(monkeypatch):
    from brok.voice import providers

    monkeypatch.setattr(providers.platform, "system", lambda: "Linux")
    monkeypatch.setattr(providers.shutil, "which", lambda n: "/usr/bin/espeak-ng" if n == "espeak-ng" else None)
    assert providers.SystemTTS()._argv("你好", "zh")[:3] == ["espeak-ng", "-v", "cmn"]
    assert providers.SystemTTS()._argv("こんにちは", "ja")[:3] == ["espeak-ng", "-v", "ja"]


def test_debugger_and_learning_prompts_follow_the_language():
    from brok.agent.learning import learning_prompt

    assert "Japanese" in learning_prompt("explain", "loops", "ja")
    assert "French" in learning_prompt("explain", "loops", "fr")
