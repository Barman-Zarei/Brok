"""Video Talk session: state machine, controls, turn pipeline and guaranteed cleanup."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..ai.messages import ImageInput, Message
from ..ai.transport import ProviderError
from ..voice.providers import STTProvider, TTSProvider, VoiceUnavailable
from .consent import CAMERA, MICROPHONE, SEND_AUDIO, SEND_FRAMES, ConsentError, ConsentManager
from .devices import CameraDevice, DeviceError, MicrophoneDevice, frame_to_base64

logger = logging.getLogger(__name__)

IDLE, STARTING, LISTENING, THINKING, SPEAKING, STOPPED, ERROR = (
    "idle",
    "starting",
    "listening",
    "thinking",
    "speaking",
    "stopped",
    "error",
)
HISTORY_LIMIT = 12  # messages kept for context; frames are never kept in history


@dataclass
class Capabilities:
    """What this session can REALLY do right now - the UI shows this instead of implying more."""

    camera: bool = False
    microphone: bool = False
    speech_recognition: bool = False
    speech_output: bool = False
    vision: bool = False  # the primary AI provider accepts images
    continuous_video: bool = False  # always False: frames are single stills attached to a turn


@dataclass
class SessionStatus:
    state: str = IDLE
    camera_on: bool = False
    mic_on: bool = False
    muted: bool = False
    error: str = ""
    notes: list[str] = field(default_factory=list)
    capabilities: Capabilities = field(default_factory=Capabilities)


@dataclass
class TurnResult:
    heard: str = ""
    answer: str = ""
    used_frame: bool = False
    spoken: bool = False
    error: str = ""
    notes: list[str] = field(default_factory=list)


def _discard(path: str) -> None:
    try:
        from ..voice.providers import _discard_recording

        _discard_recording(path)
    except Exception:  # noqa: BLE001 - a leftover temp file must never break the session
        logger.exception("could not delete recording")


class VideoTalkSession:
    def __init__(
        self,
        consent: ConsentManager,
        camera: CameraDevice | None,
        mic: MicrophoneDevice | None,
        stt: STTProvider | None,
        tts: TTSProvider | None,
        orchestrator: Any,
        language: str = "en",
        on_state: Callable[[SessionStatus], None] | None = None,
        on_turn: Callable[[TurnResult], None] | None = None,
    ) -> None:
        self.consent, self.camera, self.mic, self.stt, self.tts = consent, camera, mic, stt, tts
        self.orch, self.language = orchestrator, language
        self.on_state, self.on_turn = on_state, on_turn
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._history: list[Message] = []
        self._camera_wanted = True
        self._status = SessionStatus()

    # ------------------------------------------------------------------ status
    def capabilities(self) -> Capabilities:
        primary = None
        try:
            chain = self.orch.chain()
            primary = chain[0] if chain else None
        except Exception:  # noqa: BLE001
            primary = None
        return Capabilities(
            camera=bool(self.camera and self.camera.available()),
            microphone=bool(self.mic and self.mic.available()),
            speech_recognition=bool(self.stt and self.stt.available()),
            speech_output=bool(self.tts and self.tts.available()),
            vision=bool(primary is not None and getattr(primary, "supports_vision", False)),
            continuous_video=False,
        )

    def status(self) -> SessionStatus:
        with self._lock:
            st = SessionStatus(
                self._status.state,
                self._status.camera_on,
                self._status.mic_on,
                self._status.muted,
                self._status.error,
                list(self._status.notes),
                self.capabilities(),
            )
        return st

    def _set(self, **changes: Any) -> None:
        with self._lock:
            for k, v in changes.items():
                setattr(self._status, k, v)
        if self.on_state:
            try:
                self.on_state(self.status())
            except Exception:  # noqa: BLE001 - UI callback bugs must not kill the session
                logger.exception("on_state failed")

    def _note(self, text: str) -> None:
        with self._lock:
            if text not in self._status.notes:
                self._status.notes.append(text)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> bool:
        """Open devices the user allowed. Returns False (state=error) when a conversation is impossible."""
        with self._lock:
            if self._status.state not in (IDLE, STOPPED, ERROR):
                return True
            self._stop.clear()
            self._status = SessionStatus(state=STARTING, muted=self._status.muted)  # a mute set earlier survives
        try:
            self.consent.require(MICROPHONE)
        except ConsentError:
            self._set(state=ERROR, error="Microphone permission has not been granted.")
            return False
        if not (self.mic and self.mic.available()):
            self._set(state=ERROR, error="No microphone is available.")
            return False
        if not (self.stt and self.stt.available()):
            self._set(state=ERROR, error="Speech recognition is not available (install the voice extra).")
            return False
        self._set(mic_on=True)
        self._open_camera_if_allowed()
        if not (self.tts and self.tts.available()):
            self._note("Spoken replies are unavailable; answers are shown as text.")
        self._set(state=LISTENING)
        return True

    def _open_camera_if_allowed(self) -> None:
        if not self._camera_wanted or self.camera is None:
            return
        if not self.consent.allowed(CAMERA):
            self._note("Camera is off because permission has not been granted.")
            return
        try:
            self.camera.open()
            self._set(camera_on=True)
        except DeviceError as exc:  # audio-only is still a working conversation
            self._set(camera_on=False)
            self._note(f"Camera unavailable: {exc}")

    def stop(self) -> None:
        """Idempotent. Stops the loop and ALWAYS releases the camera and microphone."""
        self._stop.set()
        try:
            self.orch.cancel()
        except Exception:  # noqa: BLE001
            pass
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None
        self._release_devices()
        self._set(state=STOPPED, camera_on=False, mic_on=False)

    def _release_devices(self) -> None:
        for dev in (self.camera, self.mic):
            if dev is None:
                continue
            try:
                dev.close()
            except Exception:  # noqa: BLE001 - keep releasing the others
                logger.exception("closing %s failed", getattr(dev, "name", "device"))

    # ------------------------------------------------------------------ controls
    def set_muted(self, muted: bool) -> None:
        self._set(muted=bool(muted))

    def set_camera_enabled(self, enabled: bool) -> None:
        self._camera_wanted = bool(enabled)
        if enabled:
            if self._status.state in (LISTENING, THINKING, SPEAKING) and not self._status.camera_on:
                self._open_camera_if_allowed()
        elif self.camera is not None:
            try:
                self.camera.close()
            finally:
                self._set(camera_on=False)

    def preview_frame(self) -> bytes | None:
        """Latest frame for the LOCAL preview widget. Never leaves the machine."""
        if self.camera is None or not self._status.camera_on:
            return None
        try:
            return self.camera.read_frame()
        except Exception:  # noqa: BLE001
            logger.exception("preview frame failed")
            return None

    # ------------------------------------------------------------------ the turn pipeline
    def run_turn(self) -> TurnResult:
        """One blocking turn: listen -> transcribe -> (frame) -> answer -> speak. Run it off the UI thread."""
        res = TurnResult()
        if self.mic is None or self.stt is None:
            res.error = "Voice input is unavailable."
            return res
        self._set(state=LISTENING)
        audio = ""
        try:
            audio = self.mic.record_utterance()
            if self._stop.is_set():
                return res
            if getattr(self.stt, "is_cloud", False):
                self.consent.require(SEND_AUDIO)  # a cloud recogniser would receive the recording
            res.heard = self.stt.transcribe(audio, self.language).strip()
        except ConsentError as exc:
            res.error = "A required permission is off."
            logger.info("Video Talk: %s permission is off", exc.kind)
            return res
        except (DeviceError, VoiceUnavailable) as exc:
            res.error = str(exc)
            return res
        except Exception as exc:  # noqa: BLE001 - transcription backend bug
            logger.exception("transcription failed")
            res.error = f"Speech recognition failed: {exc}"
            return res
        finally:
            if audio:
                _discard(audio)
        if not res.heard or self._stop.is_set():
            return res

        message = Message("user", res.heard)
        if self.consent.allowed(SEND_FRAMES) and self._status.camera_on and self.camera is not None:
            if self.capabilities().vision:
                frame = self.preview_frame()
                if frame:
                    message.images = [ImageInput(frame_to_base64(frame), "image/jpeg")]
                    res.used_frame = True
            else:
                res.notes.append("The current AI provider cannot analyse images, so the camera view was not used.")
        elif self._status.camera_on:
            res.notes.append("Camera view not shared with the AI (permission is off).")

        self._set(state=THINKING)
        history = self._history[-HISTORY_LIMIT:]
        parts: list[str] = []
        try:
            for ev in self.orch.stream(history + [message], mode="CHAT", language=self.language):
                if ev.kind == "text":
                    parts.append(ev.text)
                if self._stop.is_set():
                    break
        except ProviderError as exc:
            res.error = str(exc)
            return res
        except Exception as exc:  # noqa: BLE001
            logger.exception("answer failed")
            res.error = f"{type(exc).__name__}: {exc}"
            return res
        res.answer = "".join(parts).strip()
        if self._stop.is_set() or not res.answer:
            return res
        self._history += [Message("user", res.heard), Message("assistant", res.answer)]
        del self._history[: -2 * HISTORY_LIMIT]  # memory stays bounded in long sessions

        if self.tts is not None and self.tts.available():
            self._set(state=SPEAKING)
            try:
                self.tts.speak(res.answer, self.language)
                res.spoken = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("Video Talk voice output failed: %s", exc)
                res.notes.append("Voice output failed; showing text only.")
        return res

    def start_loop(self) -> None:
        """Run turns on a background thread until :meth:`stop`. Safe to call from the UI thread."""
        if not self.start():
            return
        if self._thread is not None and self._thread.is_alive():
            return

        def loop() -> None:
            while not self._stop.is_set():
                if self._status.muted:
                    self._stop.wait(0.2)
                    continue
                result = self.run_turn()
                self._stop.wait(0.05)  # a turn is never faster than this: no busy loop, bounded event rate
                if self.on_turn and (result.heard or result.error):
                    try:
                        self.on_turn(result)
                    except Exception:  # noqa: BLE001
                        logger.exception("on_turn failed")
                if result.error:
                    self._stop.wait(1.0)  # do not spin on a persistent failure
                    if "permission" in result.error.lower():
                        break
            if self._status.state not in (STOPPED, ERROR):
                self._set(state=STOPPED)

        self._thread = threading.Thread(target=loop, daemon=True, name="brok-video-talk")
        self._thread.start()
