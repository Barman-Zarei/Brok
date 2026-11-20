"""Breeze TTS integration: Brok's handling of the official breeze-tts code.

Real: subprocesses, argument building, the helper protocol, failure/restart behaviour, fallback, config.
NOT covered (no GPU/checkpoint here): the real model's output, quality, latency and CUDA behaviour.
"""

import json
import os
import signal
import sys
import time
import wave
from pathlib import Path

import pytest
from fake_breeze_repo import make_repo

from brok import paths
from brok.config import VoiceConfig
from brok.voice import breeze_tts
from brok.voice.breeze_tts import BreezeTTS, FallbackTTS, build_tts
from brok.voice.providers import SystemTTS, TTSProvider, VoiceUnavailable


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("FAKE_STATE", str(state))
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path / "cfg")
    real_which = breeze_tts.shutil.which
    monkeypatch.setattr(
        breeze_tts.shutil, "which", lambda n: "/usr/bin/nvidia-smi" if n == "nvidia-smi" else real_which(n)
    )
    monkeypatch.setattr(breeze_tts.platform, "system", lambda: "Linux")

    def make(**kw):
        args = {"repo_dir": str(repo), "checkpoint_dir": str(tmp_path / "checkpoint"), "python": sys.executable}
        args.update(kw)
        return BreezeTTS(**args)

    class E:
        pass

    e = E()
    e.make, e.repo, e.state, e.tmp = make, repo, state, tmp_path
    e.loads = lambda: len((state / "loads").read_text()) if (state / "loads").exists() else 0
    e.calls = lambda: [json.loads(x) for x in (state / "calls.jsonl").read_text().splitlines()]
    return e


def wav_seconds(path):
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


# ------------------------------------------------------------------ requirements


def test_unconfigured_provider_lists_everything_that_is_missing(monkeypatch):
    monkeypatch.setattr(breeze_tts.shutil, "which", lambda n: None)
    monkeypatch.setattr(breeze_tts.platform, "system", lambda: "Windows")
    p = BreezeTTS()
    text = " ".join(p.problems())
    for needle in ("Linux", "repository folder", "checkpoint", "NVIDIA GPU"):
        assert needle in text
    assert not p.available()
    with pytest.raises(VoiceUnavailable) as exc:
        p.synthesize("hi", "/tmp/x.wav")
    assert "not ready" in str(exc.value)


def test_ready_when_repo_checkpoint_python_and_gpu_tool_exist(env):
    assert env.make().problems() == [] and env.make().available()


def test_reference_audio_and_transcript_must_come_together(env):
    assert any("reference transcript" in p for p in env.make(ref_audio="a.wav").problems())
    assert any("reference transcript" in p for p in env.make(ref_text="hello").problems())
    assert any("reference audio file" in p for p in env.make(ref_audio="/no/such.wav", ref_text="x").problems())


def test_only_english_and_chinese_are_supported(env):
    p = env.make()
    assert p.supports("en") and p.supports("zh") and not p.supports("fa") and not p.supports("ja")
    with pytest.raises(VoiceUnavailable):
        p.speak("سلام", "fa")


# ------------------------------------------------------------------ CLI mode (exact infer.py interface)


def test_cli_argv_uses_only_documented_flags(env):
    ref = env.tmp / "ref.wav"
    ref.write_bytes(b"x")
    p = env.make(ref_audio=str(ref), ref_text="the transcript", instruction="calm", cfg_scale=4.0, fast_all=True)
    argv = p.cli_argv("Hello", "/tmp/o.wav")
    assert argv[:3] == [sys.executable, str(env.repo / "infer.py"), str(env.tmp / "checkpoint")]
    assert argv[3:5] == ["--text", "Hello"]
    for flag in ("--output", "--seed", "--cfg-scale", "--instruction", "--ref-audio", "--ref-text", "--fast-all"):
        assert flag in argv
    assert "--cfg-scale" in argv and argv[argv.index("--cfg-scale") + 1] == "4.0"


def test_cli_mode_runs_infer_py_in_the_repo_and_produces_a_wav(env, tmp_path):
    out = tmp_path / "o.wav"
    p = env.make(keep_loaded=False, instruction="warm voice")
    assert p.synthesize("Hello there", str(out)) == str(out)
    assert wav_seconds(out) > 0
    call = env.calls()[0]
    assert call["cwd"] == str(env.repo) and "--instruction" in call["argv"]


def test_cli_failure_is_reported_with_the_real_message(env, tmp_path):
    with pytest.raises(VoiceUnavailable) as exc:
        env.make(keep_loaded=False).synthesize("please FAIL now", str(tmp_path / "o.wav"))
    assert "fake failure" in str(exc.value)


def test_missing_interpreter_is_a_clear_error(env, tmp_path):
    p = env.make(python="/no/such/python", keep_loaded=False)
    assert any("interpreter" in x for x in p.problems())
    with pytest.raises(VoiceUnavailable):
        p.synthesize("hi", str(tmp_path / "o.wav"))


# ------------------------------------------------------------------ persistent helper (model loaded once)


def test_worker_loads_the_model_once_for_many_replies(env, tmp_path):
    p = env.make()
    try:
        for i in range(3):
            out = tmp_path / f"o{i}.wav"
            p.synthesize(f"reply number {i}", str(out))
            assert wav_seconds(out) > 0
        assert env.loads() == 1
    finally:
        p.close()


def test_worker_survives_a_failed_request(env, tmp_path):
    p = env.make()
    try:
        with pytest.raises(VoiceUnavailable) as exc:
            p.synthesize("this will FAIL", str(tmp_path / "a.wav"))
        assert "boom" in str(exc.value)
        p.synthesize("this works", str(tmp_path / "b.wav"))
        assert env.loads() == 1  # same loaded model, no restart
    finally:
        p.close()


def test_worker_is_restarted_after_it_dies(env, tmp_path):
    p = env.make()
    try:
        p.synthesize("first", str(tmp_path / "a.wav"))
        os.kill(p._proc.pid, signal.SIGKILL)
        p._proc.wait(timeout=5)
        p.synthesize("second", str(tmp_path / "b.wav"))
        assert env.loads() == 2
    finally:
        p.close()


def test_close_stops_the_helper_and_is_repeatable(env, tmp_path):
    p = env.make()
    p.synthesize("hello", str(tmp_path / "a.wav"))
    proc = p._proc
    p.close()
    p.close()
    assert proc.poll() is not None and p._proc is None


def test_helper_that_cannot_import_breeze_reports_it(env, tmp_path):
    (env.repo / "breeze_infer" / "runtime.py").write_text("raise ImportError('torch is not installed')\n")
    p = env.make()
    with pytest.raises(VoiceUnavailable) as exc:
        p.synthesize("hello", str(tmp_path / "a.wav"))
    assert "helper stopped" in str(exc.value)
    assert p._proc is None


def test_empty_text_is_refused_and_long_text_is_capped(env, tmp_path):
    p = env.make(keep_loaded=False)
    with pytest.raises(VoiceUnavailable):
        p.synthesize("   ", str(tmp_path / "a.wav"))
    p.synthesize("word " * 1000, str(tmp_path / "b.wav"))
    sent = env.calls()[0]["argv"][env.calls()[0]["argv"].index("--text") + 1]
    assert len(sent) <= breeze_tts.MAX_TEXT_CHARS


# ------------------------------------------------------------------ speaking


def test_speak_plays_the_wav_and_removes_the_temp_file(env):
    played = []
    p = env.make(keep_loaded=False, player=lambda path: played.append((path, Path(path).is_file())))
    p.speak("Hello", "en")
    p.speak("你好", "zh")
    assert [ok for _p, ok in played] == [True, True]
    assert not any(Path(path).exists() for path, _ in played)


# ------------------------------------------------------------------ fallback to the system voice


class Recorder(TTSProvider):
    name = "rec"

    def __init__(self, ok=True):
        self.ok, self.spoken = ok, []

    def available(self):
        return self.ok

    def speak(self, text, language="en"):
        self.spoken.append((text, language))


def test_unsupported_language_uses_the_system_voice(env):
    system = Recorder()
    t = FallbackTTS(env.make(keep_loaded=False, player=lambda p: None), system)
    t.speak("سلام", "fa")
    assert system.spoken == [("سلام", "fa")]


def test_breeze_failure_falls_back_and_records_why(env):
    system = Recorder()
    t = FallbackTTS(env.make(keep_loaded=False, player=lambda p: None), system)
    t.speak("this will FAIL", "en")
    assert system.spoken and "fake failure" in t.last_error


def test_breeze_success_does_not_touch_the_system_voice(env):
    system = Recorder()
    t = FallbackTTS(env.make(keep_loaded=False, player=lambda p: None), system)
    t.speak("fine", "en")
    assert system.spoken == [] and t.last_error == ""


def test_fallback_availability(env):
    assert FallbackTTS(env.make(), Recorder(False)).available()  # Breeze is ready
    assert FallbackTTS(BreezeTTS(), Recorder(True)).available()  # only the system voice
    assert not FallbackTTS(BreezeTTS(), Recorder(False)).available()


def test_build_tts_follows_the_config(env):
    assert isinstance(build_tts(VoiceConfig()), SystemTTS)
    cfg = VoiceConfig(
        tts="breeze",
        breeze_repo=str(env.repo),
        breeze_checkpoint=str(env.tmp / "checkpoint"),
        breeze_instruction="calm",
        breeze_cfg_scale=4.0,
        breeze_keep_loaded=False,
    )
    t = build_tts(cfg)
    assert isinstance(t, FallbackTTS) and t.primary.repo_dir == str(env.repo)
    assert t.primary.instruction == "calm" and t.primary.cfg_scale == 4.0 and t.primary.keep_loaded is False


def test_config_defaults_are_empty_and_nothing_is_assumed():
    v = VoiceConfig()
    assert v.tts == "system" and v.breeze_repo == "" and v.breeze_checkpoint == "" and v.breeze_keep_loaded is True


def test_worker_source_mirrors_the_official_imports():
    """If the official module names change, this is the first thing to update (see docs/breezeblue.md)."""
    for needle in (
        "from breeze_infer.runtime import",
        "load_runtime",
        "from breeze_infer.templates import",
        "from models.fast_streaming import",
        "FastBreezeStreamingRuntime",
        "iter_audio_chunks",
        "prepare_inputs",
        "select_template_name",
    ):
        assert needle in breeze_tts.WORKER_SOURCE


def test_timing_sanity_worker_reply_is_prompt(env, tmp_path):
    p = env.make()
    try:
        p.synthesize("warm up", str(tmp_path / "w.wav"))
        t0 = time.time()
        p.synthesize("second reply", str(tmp_path / "x.wav"))
        assert time.time() - t0 < 5
    finally:
        p.close()
