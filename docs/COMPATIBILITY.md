# Branch compatibility matrix

Verified = the full automated suite was run with that branch's target interpreter and Qt (headless, Linux).
"Frozen" = a PyInstaller one-file build was produced and started headless. **No branch was tested on Windows, macOS,
Android, iOS or Windows 7 itself, and no camera/microphone hardware or real Breezeblue service was available.**

| Branch | Target | Verified on | Languages | Approvals / audit | Project intelligence + memory | Breeze TTS (local) | Video Talk |
|---|---|---|---|---|---|---|---|
| `brok-migration` | Py 3.8+ (docs say 3.10+) | 3.12 and 3.8 + PySide6 6.6.3.1; frozen | 12 | yes | yes | yes (needs Linux + CUDA GPU) | full (camera needs Qt Multimedia) |
| `PYTHON38` | Py 3.8+ | 3.8 + PySide6 6.6.3.1 and 3.12 | 12 | yes | yes | yes (Linux + CUDA GPU) | full |
| `LEGACY` | Py 3.9, pinned PySide6 6.6.3.1 | 3.9 + 6.6.3.1 and 3.12 | 12 | yes | yes | yes (Linux + CUDA GPU) | full |
| `WIN7` | Py 3.8–3.10, PySide2 5.15 | 3.8 + PySide2 5.15.2.1; frozen (PyInstaller 5) | 12 | yes | yes | yes (Linux + CUDA GPU) | **audio-only** (no Qt 5 camera backend) |
| `LITE` | `pyside6-essentials` | 3.12 and 3.8; frozen | 12 | yes | yes | yes (Linux + CUDA GPU) | **audio-only** (essentials has no Qt Multimedia) |
| `NO_GPU` | software rendering | 3.12 and 3.8 | 12 | yes | yes | yes (Linux + CUDA GPU) | full (software Qt) |
| `LOW-END` | ~15 fps avatar | 3.12 and 3.8 | 12 | yes | yes | yes (Linux + CUDA GPU) | full; the preview polls at 5 fps |
| `OFFLINE` | Ollama only | 3.12 and 3.8; frozen | 12 | yes | yes | yes — fully local, so compatible with OFFLINE | full; frames/audio never leave the machine |
| `EXPERIMENTAL` | unstable | 3.12 and 3.8 | 12 | yes | yes | yes (Linux + CUDA GPU) | full |
| `ANDROID` | Py 3.10+, experimental | 3.12 (desktop Qt only) | 12 | core logic | core logic; desktop windows are not reachable from the mobile entry | yes (Linux + CUDA GPU) | not exposed; **not tested on a device** |
| `IOS` | Py 3.10+, experimental | 3.12 (desktop Qt only) | 12 | core logic | core logic; iOS forbids spawning test processes, so verification cannot run there | yes (Linux + CUDA GPU) | not exposed; **not tested on a device** |

## Known limitations
* Translations were produced by the maintainers' tooling and have had no native-speaker review.
* Breeze TTS: the integration is complete but the real model was never run (no GPU or checkpoint here); the tests use a stand-in repository with the same CLI and module names. English/Chinese only; weights are non-commercial.
* `QtCameraDevice` and the microphone recorder were never run on real hardware.
* Project verification maps changed files to tests only for Python projects; other ecosystems run their whole test command.
* `brok-migration` declares `requires-python >=3.8` while the README says 3.10+; raising the floor needs a lint-target change
  (16 `UP` findings) and is left as a maintainer decision.
