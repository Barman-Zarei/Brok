# Brok Video Talk

Menu → **Video Talk…** opens a camera + microphone conversation: you speak, Brok transcribes, answers and speaks.

## What it is (and is not)
* **Turn-based, near-real-time**: record an utterance → transcribe → answer → speak. It is *not* a continuous video
  understanding stream.
* A single camera **frame** is attached to a turn only when (1) you allowed the camera, (2) you ticked *Share a camera
  frame with the AI provider*, and (3) the active provider reports vision support. Otherwise the turn is text-only and the
  window says why. Frames are never kept in the conversation history.
* The live preview is local and never leaves your computer.

## Privacy
Every permission is **off by default** and set only by you in the window: camera, microphone, sharing frames with the
provider, and (for cloud speech recognition only) sending recordings. Choices last for the session unless you tick
*Remember these choices*. Closing the window or pressing Stop releases the camera and microphone.
Indicators show camera/microphone/state; **Mute**, **Camera** and **Stop** work at any time.

## Requirements
* Microphone: `pip install "brok[voice]"` (sounddevice + a speech recognition backend).
* Camera: Qt 6 Multimedia (`QtCameraDevice`). **LITE** (`pyside6-essentials`) does not include Qt Multimedia (it is in
  `PySide6-Addons`) and **WIN7** (Qt 5/PySide2) has no camera backend, so on those branches Video Talk is audio-only and says so.
* Spoken replies: system TTS (`espeak-ng` on Linux), or **Breeze TTS 2** (local code, English/Chinese, CUDA GPU) — see [breezeblue.md](breezeblue.md).

## Verification status
Session logic is covered by tests with device/AI doubles (`tests/test_videotalk.py`, `tests/test_new_ui.py`): consent gating,
controls, cleanup, vision handling, error paths. `QtCameraDevice` and the microphone recorder were **not** tested on real
hardware (none is available in CI). Treat them as untested until you try them on your machine.

## Extending
Implement `CameraDevice` / `MicrophoneDevice` (`brok/videotalk/devices.py`) or pass another `STTProvider`/`TTSProvider`
to `VideoTalkSession`; the session logic does not change.
