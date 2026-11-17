"""Camera / microphone device interfaces.

Sessions depend only on these small interfaces, so real hardware back-ends and test doubles are interchangeable and
other vision/speech providers can be added later without touching the session logic.
"""

from __future__ import annotations

import base64
import logging
from abc import ABC, abstractmethod
from typing import Any

logger = logging.getLogger(__name__)


class DeviceError(Exception):
    """A device is missing, busy, or refused access. The message is user-presentable."""


class CameraDevice(ABC):
    name = "camera"

    @abstractmethod
    def available(self) -> bool: ...

    @abstractmethod
    def open(self) -> None:
        """Start capturing. Raises :class:`DeviceError` (no camera / permission denied / busy)."""

    @abstractmethod
    def read_frame(self) -> bytes | None:
        """Latest frame as JPEG bytes, or None when nothing has arrived yet."""

    @abstractmethod
    def close(self) -> None:
        """Release the device. Must be safe to call twice and when never opened."""


class MicrophoneDevice(ABC):
    name = "microphone"

    @abstractmethod
    def available(self) -> bool: ...

    @abstractmethod
    def record_utterance(self) -> str:
        """Record one utterance and return the path of an audio file (the caller deletes it)."""

    def close(self) -> None:  # most recorders hold nothing between utterances
        return None


def frame_to_base64(jpeg: bytes) -> str:
    return base64.b64encode(jpeg).decode("ascii")


class QtCameraDevice(CameraDevice):
    """Camera capture is NOT available in this Qt 5 / PySide2 (Windows 7) build.

    Qt 5's camera API (QCamera + QCameraViewfinder) is a different design from the Qt 6 capture-session API used by the
    main branch, and it was not implemented or tested here. Video Talk therefore runs audio-only on this branch: the
    camera is reported as unavailable and the session continues without it.
    """

    name = "qt-camera"

    def available(self) -> bool:
        return False

    def open(self) -> None:
        raise DeviceError("Camera capture is not available in this Windows 7 (Qt 5) build.")

    def read_frame(self) -> bytes | None:
        return None

    def close(self) -> None:
        return None


class MicrophoneRecorder(MicrophoneDevice):
    """Adapter over the existing :class:`brok.voice.providers.MicRecorder` (sounddevice, optional extra)."""

    name = "microphone"

    def __init__(self, seconds: float = 8.0) -> None:
        from ..voice.providers import MicRecorder

        self._rec = MicRecorder(seconds)

    def available(self) -> bool:
        return bool(self._rec.available())

    def record_utterance(self) -> str:
        try:
            return str(self._rec())
        except Exception as exc:  # noqa: BLE001
            raise DeviceError(f"Recording failed: {exc}") from exc
