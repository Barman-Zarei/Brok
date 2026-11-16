"""Privacy settings and consent for Video Talk. Nothing is captured or transmitted without an explicit opt-in."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from .. import paths

logger = logging.getLogger(__name__)

CAMERA, MICROPHONE, SEND_FRAMES, SEND_AUDIO = "camera", "microphone", "send_frames", "send_audio"


class ConsentError(PermissionError):
    """An action needs a permission the user has not granted."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass
class PrivacySettings:
    """Every flag defaults to OFF. They are set by the user in the Video Talk dialog, never by code or the model."""

    allow_camera: bool = False  # open the camera at all (local preview)
    allow_microphone: bool = False  # open the microphone and transcribe locally/with the chosen STT
    send_frames_to_provider: bool = False  # attach a camera frame to the message sent to the (cloud) AI provider
    send_audio_to_stt: bool = False  # allow a CLOUD speech-to-text service to receive the recording
    remember: bool = False  # persist these choices; when False they last for the current session only


class ConsentManager:
    def __init__(self, path: Path | None = None, settings: PrivacySettings | None = None) -> None:
        self.path = Path(path) if path else paths.config_dir() / "video_talk_privacy.json"
        self.settings = settings or self._load()

    def _load(self) -> PrivacySettings:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("remember") is True:
                known = PrivacySettings.__dataclass_fields__
                return PrivacySettings(**{k: bool(v) for k, v in data.items() if k in known})
        except (OSError, ValueError, TypeError):
            pass
        return PrivacySettings()  # nothing persisted (or unreadable): everything off

    def save(self) -> None:
        """Persist only when the user chose ``remember``; otherwise delete any older saved choices."""
        try:
            if not self.settings.remember:
                self.path.unlink()
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(asdict(self.settings), indent=2), encoding="utf-8")
            try:
                os.chmod(str(self.path), 0o600)
            except OSError:
                pass
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("could not save Video Talk privacy settings: %s", exc)

    def allowed(self, kind: str) -> bool:
        s = self.settings
        return {
            CAMERA: s.allow_camera,
            MICROPHONE: s.allow_microphone,
            SEND_FRAMES: s.allow_camera and s.send_frames_to_provider,  # sending requires the camera permission too
            SEND_AUDIO: s.allow_microphone and s.send_audio_to_stt,
        }.get(kind, False)

    def require(self, kind: str) -> None:
        if not self.allowed(kind):
            raise ConsentError(kind)
