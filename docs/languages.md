# Languages

Brok ships twelve interface and conversation languages. The table lives in `brok/languages.py`; each language also has a
catalog `brok/locale/<code>.json`.

| Code | Language | Direction |
|------|----------|-----------|
| `fa` | فارسی (Persian) | RTL |
| `en` | English | LTR |
| `zh` | 简体中文 (Simplified Chinese) | LTR |
| `ru` | Русский | LTR |
| `id` | Bahasa Indonesia | LTR |
| `ko` | 한국어 | LTR |
| `ja` | 日本語 | LTR |
| `fr` | Français | LTR |
| `es` | Español | LTR |
| `pt` | Português | LTR |
| `it` | Italiano | LTR |
| `tr` | Türkçe | LTR |

> History: earlier releases advertised Indonesian but shipped no `id.json`; it was added together with the six new languages.

## What is localised
Menus, settings, dialogs, notifications and errors go through `i18n.tr()`; there are no hard-coded user-facing strings
(a test fails when a string used in code is missing from any catalog). Missing keys fall back to the English source text.

## Switching without a restart
`i18n.set_language(code)` persists the choice, mirrors the layout direction (Persian is right-to-left; all others
left-to-right), sends Qt's `LanguageChange` event to every open top-level window, and calls listeners registered with
`i18n.add_listener()`. Menus are built each time they open, so they are always current. Dialogs that are already open keep
the text they were built with until they are reopened, unless they implement `changeEvent(LanguageChange)`.

## AI conversations and voice
* The system prompt tells the model to answer in the selected language (`languages.reply_instruction`) and to keep code,
  identifiers and error messages in English. The debugger and learning assistants follow the same setting.
* Speech output: Linux `espeak-ng` uses the per-language voice (`zh` → `cmn`); Windows and macOS use the system default
  voice, so a matching system voice must be installed. Speech input passes the ISO code to Whisper / the command STT.
  Optional Breeze TTS covers English and Chinese only (other languages use the system voice). Voice quality per language has **not** been verified on real audio hardware.

## Adding or fixing a translation
Edit `brok/locale/<code>.json` (keep `{placeholders}`, line breaks and leading/trailing spaces) and run
`pytest tests/test_languages.py`, which checks completeness, placeholders, scripts and RTL/LTR behaviour.
The translations were written by the maintainers' tooling, not by professional translators: native-speaker review is welcome.
