# Breezeblue AI (Breeze TTS 2) — local speech output

**What it is.** BreezeBlue's product is a text-to-speech (TTS) system: *Breeze TTS 2*, an open-weight model with
open-source inference code (https://github.com/breezeblue-ai/breeze-tts, Apache-2.0; the model weights are licensed for
**research and non-commercial use only**). It is **not** a chat model. Brok therefore uses it as the voice that speaks the
AI's replies (Video Talk, voice replies) — and it uses BreezeBlue's own code **locally**, not their web API.

> Correction: an earlier Brok build contained a "Breezeblue chat provider" that guessed an OpenAI-style API. That was a
> wrong assumption and has been removed.

## How Brok uses the code
1. You clone `breeze-tts`, install its requirements and download the Breeze TTS 2 checkpoint (see the official README).
2. Menu → **Breezeblue AI…** → set *Repository folder*, *Model checkpoint folder* and the *Python interpreter* of the
   environment where you installed the requirements; tick *Use Breeze TTS for spoken replies*; press **Test**.
3. By default Brok starts a helper process **inside your Breeze environment**. The helper imports the official
   `breeze_infer` / `models` modules (the same calls as `infer.py`), loads the 3B model **once**, then synthesises each reply.
   Untick *Keep the model loaded* to run `python infer.py <checkpoint> --text …` for every reply instead (exact documented CLI;
   reloads the model each time, so it is slow).
4. Optional: reference audio + its exact transcript (voice clone), a voice description (voice design / direction),
   `breeze_cfg_scale` (use 4 to strengthen instruction following), `breeze_fast_all`.

```json
{"voice": {"tts": "breeze", "breeze_repo": "/home/me/breeze-tts", "breeze_checkpoint": "/home/me/breeze-tts-2",
           "breeze_python": "/home/me/breeze-env/bin/python", "breeze_keep_loaded": true}}
```

## Requirements (imposed by the Breeze code, not by Brok)
Linux, Python ≥ 3.10 in the Breeze environment, a CUDA NVIDIA GPU (≈ 12 GB for eager inference, ≈ 24 GB for `--fast-all`),
the checkpoint, and `pip install -r requirements.txt` there. **English and Chinese only** — for every other language
(and whenever Breeze fails) Brok speaks with the system voice and shows nothing worse than the fallback.

## Privacy and licence
Everything runs on your machine; no text or audio is sent to BreezeBlue. Reference audio is only passed to the local code —
you are responsible for having the rights/consent for any voice you clone. The model weights are non-commercial.

## Verification status
Tests (`tests/test_breeze_tts.py`) run Brok's real subprocess handling, argument building, helper protocol, failure/restart
and fallback against a **stand-in repository with the same CLI and module names** — there is no GPU or checkpoint here.
They do **not** prove the real model's output, quality or latency. The embedded helper mirrors the official `infer.py`
(read from the repository); if BreezeBlue renames those modules, update `WORKER_SOURCE` in `brok/voice/breeze_tts.py`.
