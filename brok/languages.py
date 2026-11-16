"""The twelve supported interface / conversation languages and their per-language settings.

One table feeds everything that depends on a language: the locale files, layout direction (RTL/LTR), the instruction
that tells the AI which language to answer in, the text-to-speech voice and the speech-recognition language code.
Adding a language means adding one row here plus one ``brok/locale/<code>.json`` file.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Language:
    code: str  # ISO 639-1; also the locale file name
    native: str  # shown in the language menu, in the language itself
    english: str  # used in prompts sent to the AI
    rtl: bool = False
    espeak: str = ""  # espeak-ng voice id (Linux TTS); defaults to ``code``
    stt: str = ""  # speech-recognition language code (Whisper / command STT); defaults to ``code``

    @property
    def tts_voice(self) -> str:
        return self.espeak or self.code

    @property
    def stt_code(self) -> str:
        return self.stt or self.code


# Menu order: the original six first, then the six added later.
SUPPORTED = (
    Language("fa", "فارسی", "Persian (Farsi)", rtl=True),
    Language("en", "English", "English"),
    Language("zh", "简体中文", "Simplified Chinese", espeak="cmn"),
    Language("ru", "Русский", "Russian"),
    Language("id", "Bahasa Indonesia", "Indonesian"),
    Language("ko", "한국어", "Korean"),
    Language("ja", "日本語", "Japanese"),
    Language("fr", "Français", "French"),
    Language("es", "Español", "Spanish"),
    Language("pt", "Português", "Portuguese"),
    Language("it", "Italiano", "Italian"),
    Language("tr", "Türkçe", "Turkish"),
)

BY_CODE = {lang.code: lang for lang in SUPPORTED}
CODES = tuple(lang.code for lang in SUPPORTED)
RTL_CODES = frozenset(lang.code for lang in SUPPORTED if lang.rtl) | {"ar", "he", "ur"}  # others: future-proofing


def get(code: str) -> Language | None:
    return BY_CODE.get(code)


def english_name(code: str) -> str:
    lang = BY_CODE.get(code)
    return lang.english if lang else code


def tts_voice(code: str) -> str:
    lang = BY_CODE.get(code)
    return lang.tts_voice if lang else code


def stt_code(code: str) -> str:
    lang = BY_CODE.get(code)
    return lang.stt_code if lang else code


def reply_instruction(code: str) -> str:
    """The system-prompt sentence that makes the AI answer in ``code`` while keeping code in English."""
    name = english_name(code)
    if code == "fa":  # historical wording kept: tests and users rely on the Persian behaviour
        return (
            "Reply in Persian (Farsi) by default, naturally, and keep code, identifiers, commands and error "
            "messages in their original English. Follow the user's language if they switch."
        )
    return (
        f"Reply in {name} by default, naturally, and keep code, identifiers, commands and error messages in their "
        "original English. Follow the user's language if they switch."
    )
