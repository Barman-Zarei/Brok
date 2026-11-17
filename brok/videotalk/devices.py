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
    """Qt 6 Multimedia camera. NOT verified on real hardware in this repository's tests (no camera is available in
    CI); it is exercised on a developer machine. Qt 5 (PySide2) branches do not provide it - see docs."""

    name = "qt-camera"

    def __init__(self) -> None:
        self._camera: Any = None  # Qt types are imported lazily (Qt Multimedia is optional)
        self._session: Any = None
        self._sink: Any = None

    def available(self) -> bool:
        try:
            from PySide6.QtMultimedia import QMediaDevices

            return len(QMediaDevices.videoInputs()) > 0
        except Exception:  # noqa: BLE001 - module missing (e.g. minimal install) or no backend
            return False

    def open(self) -> None:
        try:
            from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices, QVideoSink
        except ImportError as exc:
            raise DeviceError("Qt Multimedia is not installed, so the camera cannot be used.") from exc
        inputs = QMediaDevices.videoInputs()
        if not inputs:
            raise DeviceError("No camera was found.")
        self._camera = QCamera(inputs[0])
        self._session = QMediaCaptureSession()
        self._sink = QVideoSink()
        self._session.setCamera(self._camera)
        self._session.setVideoSink(self._sink)
        self._camera.start()
        if not self._camera.isActive() and self._camera.error() != self._camera.Error.NoError:
            msg = self._camera.errorString() or "unknown error"
            self.close()
            raise DeviceError("The camera could not be started: " + msg)

    def read_frame(self) -> bytes | None:
        if self._sink is None:
            return None
        frame = self._sink.videoFrame()
        if not frame.isValid():
            return None
        image = frame.toImage()
        if image.isNull():
            return None
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice

        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        image.scaledToWidth(640).save(buf, "JPEG", 70)  # small: a frame is a hint, not a video stream
        return bytes(data.data())

    def close(self) -> None:
        try:
            if self._camera is not None:
                self._camera.stop()
        except Exception:  # noqa: BLE001
            logger.exception("camera stop failed")
        self._camera = self._session = self._sink = None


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
