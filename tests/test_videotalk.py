"""Video Talk tests. Devices, STT/TTS and the AI are test doubles (no camera or microphone exists in CI), so these
verify the session logic: consent gating, controls, cleanup, honest vision handling. Real-hardware behaviour of
QtCameraDevice / MicrophoneRecorder is NOT covered here."""

import threading
import time

from brok.ai.messages import StreamEvent
from brok.ai.transport import ProviderError
from brok.videotalk.consent import (
    CAMERA,
    MICROPHONE,
    SEND_AUDIO,
    SEND_FRAMES,
    ConsentError,
    ConsentManager,
    PrivacySettings,
)
from brok.videotalk.devices import CameraDevice, DeviceError, MicrophoneDevice
from brok.videotalk.session import ERROR, LISTENING, STOPPED, VideoTalkSession


class FakeCamera(CameraDevice):
    def __init__(self, fail=None, present=True):
        self.fail, self.present, self.opened, self.closed = fail, present, 0, 0

    def available(self):
        return self.present

    def open(self):
        if self.fail:
            raise DeviceError(self.fail)
        self.opened += 1

    def read_frame(self):
        return b"\xff\xd8JPEGDATA"

    def close(self):
        self.closed += 1


class FakeMic(MicrophoneDevice):
    def __init__(self, present=True):
        self.present, self.records, self.closed = present, 0, 0

    def available(self):
        return self.present

    def record_utterance(self):
        self.records += 1
        return ""  # no file: nothing to delete

    def close(self):
        self.closed += 1


class FakeSTT:
    def __init__(self, text="hello", cloud=False, ok=True):
        self.text, self.is_cloud, self.ok = text, cloud, ok

    def available(self):
        return self.ok

    def transcribe(self, path, language="en"):
        return self.text


class FakeTTS:
    def __init__(self, ok=True):
        self.ok, self.spoken = ok, []

    def available(self):
        return self.ok

    def speak(self, text, language="en"):
        self.spoken.append(text)


class FakeProvider:
    def __init__(self, vision):
        self.supports_vision = vision


class FakeOrch:
    def __init__(self, vision=False, answer="hi there", error=None):
        self.vision, self.answer, self.error = vision, answer, error
        self.seen = []
        self.cancelled = 0

    def chain(self):
        return [FakeProvider(self.vision)]

    def cancel(self):
        self.cancelled += 1

    def stream(self, messages, mode="CHAT", tools=None, language=""):
        self.seen.append(messages)
        if self.error:
            raise self.error
        yield StreamEvent("text", text=self.answer)
        yield StreamEvent("done")


def consent(**kw):
    return ConsentManager(path=None, settings=PrivacySettings(**kw))


def session(c=None, camera=None, mic=None, stt=None, tts=None, orch=None):
    return VideoTalkSession(
        c or consent(allow_microphone=True, allow_camera=True, send_frames_to_provider=True),
        camera if camera is not None else FakeCamera(),
        mic if mic is not None else FakeMic(),
        stt if stt is not None else FakeSTT(),
        tts if tts is not None else FakeTTS(),
        orch or FakeOrch(),
    )


# ------------------------------------------------------------------ consent


def test_everything_is_off_by_default(tmp_path):
    cm = ConsentManager(path=tmp_path / "p.json")
    assert not any(cm.allowed(k) for k in (CAMERA, MICROPHONE, SEND_FRAMES, SEND_AUDIO))
    for kind in (CAMERA, MICROPHONE, SEND_FRAMES, SEND_AUDIO):
        try:
            cm.require(kind)
            raise AssertionError("must be refused")
        except ConsentError:
            pass


def test_sending_frames_also_needs_the_camera_permission():
    assert not consent(send_frames_to_provider=True).allowed(SEND_FRAMES)
    assert consent(allow_camera=True, send_frames_to_provider=True).allowed(SEND_FRAMES)


def test_choices_persist_only_when_remember_is_set(tmp_path):
    p = tmp_path / "p.json"
    cm = ConsentManager(p, PrivacySettings(allow_microphone=True, remember=False))
    cm.save()
    assert not p.exists() and not ConsentManager(p).settings.allow_microphone
    cm.settings.remember = True
    cm.save()
    assert ConsentManager(p).settings.allow_microphone
    cm.settings.remember = False
    cm.save()  # turning "remember" off erases the stored choices
    assert not p.exists()


def test_corrupt_privacy_file_means_everything_off(tmp_path):
    p = tmp_path / "p.json"
    p.write_text("{not json")
    assert not ConsentManager(p).settings.allow_microphone


# ------------------------------------------------------------------ lifecycle / device errors


def test_start_requires_microphone_permission():
    s = session(consent(allow_camera=True))
    assert not s.start()
    st = s.status()
    assert st.state == ERROR and "Microphone permission" in st.error
    assert s.camera.opened == 0  # nothing was opened without consent


def test_start_fails_cleanly_without_a_microphone():
    s = session(mic=FakeMic(present=False))
    assert not s.start() and "No microphone" in s.status().error


def test_start_fails_without_speech_recognition():
    s = session(stt=FakeSTT(ok=False))
    assert not s.start() and "Speech recognition" in s.status().error


def test_camera_failure_falls_back_to_audio_only():
    s = session(camera=FakeCamera(fail="camera is busy"))
    assert s.start()
    st = s.status()
    assert st.state == LISTENING and not st.camera_on and st.mic_on
    assert any("camera is busy" in n for n in st.notes)


def test_camera_not_opened_without_camera_consent():
    cam = FakeCamera()
    s = session(consent(allow_microphone=True), camera=cam)
    assert s.start() and cam.opened == 0 and not s.status().camera_on


def test_stop_releases_all_devices_and_is_idempotent():
    s = session()
    s.start()
    s.stop()
    s.stop()
    assert s.camera.closed >= 1 and s.mic.closed >= 1
    st = s.status()
    assert st.state == STOPPED and not st.camera_on and not st.mic_on


def test_devices_are_released_even_if_one_close_fails():
    class Boom(FakeCamera):
        def close(self):
            super().close()
            raise RuntimeError("driver crash")

    s = session(camera=Boom())
    s.start()
    s.stop()
    assert s.mic.closed == 1


def test_camera_toggle_opens_and_closes():
    s = session()
    s.start()
    s.set_camera_enabled(False)
    assert not s.status().camera_on and s.camera.closed == 1
    s.set_camera_enabled(True)
    assert s.status().camera_on and s.camera.opened == 2


# ------------------------------------------------------------------ turns


def test_turn_transcribes_answers_and_speaks():
    s = session()
    s.start()
    r = s.run_turn()
    assert (r.heard, r.answer, r.spoken, r.error) == ("hello", "hi there", True, "")
    assert s.tts.spoken == ["hi there"]


def test_frame_attached_only_when_consented_and_provider_supports_vision():
    orch = FakeOrch(vision=True)
    s = session(orch=orch)
    s.start()
    r = s.run_turn()
    assert r.used_frame and orch.seen[0][-1].images and orch.seen[0][-1].images[0].media_type == "image/jpeg"


def test_no_frame_without_send_permission():
    orch = FakeOrch(vision=True)
    s = session(consent(allow_microphone=True, allow_camera=True), orch=orch)  # camera on, sharing NOT allowed
    s.start()
    r = s.run_turn()
    assert not r.used_frame and not orch.seen[0][-1].images
    assert any("not shared" in n for n in r.notes)


def test_vision_is_not_pretended_when_provider_cannot_see():
    orch = FakeOrch(vision=False)
    s = session(orch=orch)
    s.start()
    r = s.run_turn()
    assert not r.used_frame and not orch.seen[0][-1].images
    assert any("cannot analyse images" in n for n in r.notes)
    assert s.capabilities().vision is False and s.capabilities().continuous_video is False


def test_cloud_stt_requires_audio_consent():
    s = session(stt=FakeSTT(cloud=True))
    s.start()
    r = s.run_turn()
    assert r.error == "A required permission is off." and not r.heard
    s2 = session(consent(allow_microphone=True, send_audio_to_stt=True), stt=FakeSTT(cloud=True))
    s2.start()
    assert s2.run_turn().heard == "hello"


def test_provider_error_is_reported_not_raised():
    s = session(orch=FakeOrch(error=ProviderError("HTTP 503")))
    s.start()
    r = s.run_turn()
    assert "503" in r.error and not r.answer and not r.spoken


def test_missing_tts_gives_text_only_with_a_note():
    s = session(tts=FakeTTS(ok=False))
    s.start()
    r = s.run_turn()
    assert r.answer and not r.spoken
    assert any("Spoken replies are unavailable" in n for n in s.status().notes)


def test_silence_produces_no_ai_call():
    orch = FakeOrch()
    s = session(stt=FakeSTT(text="   "), orch=orch)
    s.start()
    assert s.run_turn().heard == "" and orch.seen == []


def test_history_is_kept_without_images():
    orch = FakeOrch(vision=True)
    s = session(orch=orch)
    s.start()
    s.run_turn()
    s.run_turn()
    assert len(orch.seen[1]) == 3  # 2 history messages + the new one
    assert all(not m.images for m in orch.seen[1][:2])


# ------------------------------------------------------------------ background loop


def test_loop_runs_turns_and_stops_cleanly():
    got = []
    s = session()
    s.on_turn = got.append
    s.start_loop()
    deadline = time.time() + 3
    while not got and time.time() < deadline:
        time.sleep(0.02)
    s.stop()
    assert got and got[0].answer == "hi there"
    assert s.camera.closed >= 1 and s.status().state == STOPPED
    assert not any(t.name == "brok-video-talk" and t.is_alive() for t in threading.enumerate())


def test_muted_session_does_not_record():
    mic = FakeMic()
    s = session(mic=mic)
    s.set_muted(True)
    s.start_loop()
    time.sleep(0.4)
    s.stop()
    assert mic.records == 0


def test_win7_build_has_no_camera_but_audio_only_talk_still_works():
    """WIN7 (Qt 5): camera capture is a documented capability boundary, not a silent failure."""
    from brok.videotalk.devices import QtCameraDevice

    cam = QtCameraDevice()
    assert cam.available() is False
    s = session(camera=cam)
    assert s.start()
    st = s.status()
    assert not st.camera_on and st.mic_on and any("Camera unavailable" in n for n in st.notes)

def test_missing_qt_multimedia_means_audio_only_not_a_crash(monkeypatch):
    """pyside6-essentials (LITE) ships no QtMultimedia: the camera must report 'unavailable' and talking still works."""
    import sys

    from brok.videotalk.devices import QtCameraDevice

    for mod in ("PySide6.QtMultimedia", "PySide2.QtMultimedia"):
        monkeypatch.setitem(sys.modules, mod, None)  # makes `import` raise ImportError
    cam = QtCameraDevice()
    assert cam.available() is False
    try:
        cam.open()
        raise AssertionError("open() must fail without Qt Multimedia")
    except DeviceError:
        pass
    s = session(camera=cam)
    assert s.start() and not s.status().camera_on
    assert s.run_turn().answer == "hi there"
    s.stop()
