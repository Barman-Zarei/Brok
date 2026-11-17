# Breezeblue AI

Breezeblue is integrated as a provider adapter (`brok/ai/providers/breezeblue.py`) next to Claude, Ollama and OpenAI.

## Status: adapter complete, real service NOT verified
No official Breezeblue API documentation or credentials were available, so **nothing about its wire format is assumed**:

* no default endpoint, authentication scheme or model name is built in;
* the only protocol the adapter can speak is `openai-compatible` (Chat Completions style `/models` and
  `/chat/completions`, Bearer key). **Select it only if Breezeblue's own documentation says it is compatible.**
* the connection state is honest: `not configured` → `configured` (set, untested) → `connected` only after a real
  successful request → `error` with the real message. Without a protocol, `chat()` raises a clear
  "not configured / missing: …" error.

All tests use a mocked transport (`tests/test_breezeblue.py`); they prove the adapter's behaviour, not that a real
Breezeblue service works.

## Missing integration requirements
1. Official API documentation: base URL, authentication scheme, request/response and streaming formats.
2. Model identifiers.
3. An API key to run a real integration test.
4. Whether it accepts images (the adapter reports `supports_vision = False` until documented).

## Configure
Menu → **Breezeblue AI…** (base URL, model, protocol, key, *Test*), or `config.json`:
```json
{"ai": {"breezeblue_base_url": "https://…", "breezeblue_model": "…", "breezeblue_protocol": "openai-compatible"}}
```
The key is read from the OS keyring (`breezeblue_api_key`, needs `brok[secure]`) or `BREEZEBLUE_API_KEY`; it is never
written to config files or logs. Breezeblue is a cloud provider: it is labelled CLOUD AI and excluded in local-only mode.

Timeouts come from the shared transport; retries (`breezeblue_retries`, default 2) use exponential backoff, only before
the first streamed token, never after a non-retryable error (bad key/request), and stop immediately on Stop.
