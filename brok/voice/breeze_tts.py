"""Breeze TTS 2 (BreezeBlue) as Brok's speech output - BreezeBlue's own open-source code, locally, no web API.

What "Breezeblue AI" is: a text-to-speech system (https://github.com/breezeblue-ai/breeze-tts, Apache-2.0 code; the
model weights are research / non-commercial only). Brok drives the official inference code that YOU cloned:

* ``keep_loaded`` (default): a helper process runs in your Breeze environment, imports the official ``breeze_infer`` /
  ``models`` modules once, loads the 3B model once, and then synthesises each reply (this mirrors ``infer.py``);
* otherwise ``python infer.py <checkpoint> --text ...`` is executed for every reply (exact documented CLI; reloads the
  model each time, so it is slow).

Hard requirements of the Breeze code itself (nothing here can lift them): Linux, Python >= 3.10 in the Breeze
environment, a CUDA NVIDIA GPU (about 12 GB), the downloaded checkpoint, and `pip install -r requirements.txt`.
It speaks English and Chinese only; other languages fall back to the system voice (:class:`FallbackTTS`).
"""

from __future__ import annotations

import json
import logging
import os
import platform
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from ..config import VoiceConfig
from .providers import SystemTTS, TTSProvider, VoiceUnavailable

logger = logging.getLogger(__name__)

SUPPORTED_LANGUAGES = frozenset({"en", "zh"})
MAX_TEXT_CHARS = 2000
LOAD_TIMEOUT = 600.0  # loading a 3B model can take minutes
SYNTH_TIMEOUT = 300.0

# The helper that runs INSIDE the Breeze environment. It is embedded as text (not shipped as a file) so it also works
# from a frozen/installed Brok, and it mirrors the official ``infer.py`` step by step. Protocol: one JSON object per
# line on stdin; one JSON reply per line on the real stdout (library prints are redirected to stderr).
WORKER_SOURCE = r"""
import json
import sys
from dataclasses import replace
from pathlib import Path

proto = sys.stdout
sys.stdout = sys.stderr  # anything the libraries print must not corrupt the protocol

import soundfile as sf
from breeze_infer.runtime import (
    load_runtime,
    resolve_device,
    set_all_seeds,
    update_generation_config_for_breeze,
)
from breeze_infer.templates import get_template, prepare_inputs, select_template_name
from models.fast_streaming import FastBreezeStreamingRuntime, FastStreamingConfig
from models.warmup_profile import load_warmup_profile

REPO_ROOT = Path.cwd()
FAST_CONFIG = REPO_ROOT / "configs" / "fast.json"


def reply(obj):
    proto.write(json.dumps(obj) + "\n")
    proto.flush()


def main():
    model_dir = Path(sys.argv[1])
    fast_all = "--fast-all" in sys.argv[2:]
    tokenizer, model, audio_tokenizer = load_runtime(model_dir, device=resolve_device(), attn_implementation="eager")
    update_generation_config_for_breeze(model)
    config = FastStreamingConfig(
        max_new_tokens=1500,
        max_seq_len=2048,
        fast_all=True if fast_all else None,
        fast_text_encoder=False,
        fast_backbone_prefill=False,
        fast_backbone_decode=False,
        fast_depth_decoder=False,
        fast_codec=False,
        repetition_penalty=1.1,
    )
    runtime = FastBreezeStreamingRuntime(model, audio_tokenizer, config, tokenizer=tokenizer)
    if runtime.fast_enabled:
        profile = load_warmup_profile(FAST_CONFIG)
        profile = replace(profile, codec_chunk_frames=runtime.codec_chunk_frames)
        runtime.warmup_from_profile(profile)
    reply({"ready": True})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            job = json.loads(line)
            request = {"id": "brok", "text": job["text"], "speaker": "S0"}
            if job.get("instruction"):
                request["instruction"] = job["instruction"]
            if job.get("ref_audio"):
                request["ref_audio_path"] = job["ref_audio"]
                request["ref_text"] = job["ref_text"]
            template_name = select_template_name(request)
            seed = int(job.get("seed", 42))
            set_all_seeds(seed)
            inputs = prepare_inputs(
                tokenizer, audio_tokenizer, model, [request], get_template(template_name),
                guidance_scale=float(job.get("cfg_scale", 1.0)), guidance_scale_ref=None, guidance_scale_ins=None,
            )
            out = Path(job["output"])
            out.parent.mkdir(parents=True, exist_ok=True)
            with sf.SoundFile(out, mode="w", samplerate=runtime.sample_rate, channels=1, subtype="PCM_16") as fh:
                for chunk in runtime.iter_audio_chunks(inputs, request_id="brok", seed=seed):
                    fh.write(chunk.audio)
            reply({"ok": True, "output": str(out)})
        except Exception as exc:  # one bad request must not kill the loaded model
            reply({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


main()
"""


def _play_wav(path: str) -> None:
    """Play a WAV with whatever the OS has (the first one found); raises VoiceUnavailable when there is none."""
    candidates: list[list[str]] = []
    if platform.system() == "Darwin" and shutil.which("afplay"):
        candidates.append(["afplay", path])
    if platform.system() == "Windows" and shutil.which("powershell"):
        candidates.append(
            ["powershell", "-NoProfile", "-Command", "(New-Object Media.SoundPlayer $env:BROK_WAV).PlaySync()"]
        )
    for exe, args in (("paplay", []), ("aplay", ["-q"]), ("ffplay", ["-nodisp", "-autoexit", "-loglevel", "quiet"])):
        if shutil.which(exe):
            candidates.append([exe, *args, path])
    if not candidates:
        raise VoiceUnavailable("no audio player found (install pulseaudio-utils, alsa-utils or ffmpeg)")
    env = {**os.environ, "BROK_WAV": path}
    subprocess.run(candidates[0], check=False, timeout=300, stdin=subprocess.DEVNULL, capture_output=True, env=env)


class BreezeTTS(TTSProvider):
    name = "breeze"

    def __init__(
        self,
        repo_dir: str = "",
        checkpoint_dir: str = "",
        python: str = "",
        ref_audio: str = "",
        ref_text: str = "",
        instruction: str = "",
        cfg_scale: float = 1.0,
        keep_loaded: bool = True,
        fast_all: bool = False,
        seed: int = 42,
        player: Callable[[str], None] | None = None,
    ) -> None:
        self.repo_dir, self.checkpoint_dir = repo_dir.strip(), checkpoint_dir.strip()
        self.python = python.strip() or sys.executable
        self.ref_audio, self.ref_text = ref_audio.strip(), ref_text.strip()
        self.instruction = instruction.strip()
        self.cfg_scale, self.keep_loaded, self.fast_all, self.seed = cfg_scale, keep_loaded, fast_all, seed
        self._player = player or _play_wav
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.Lock()
        self._worker_file: str = ""

    # ------------------------------------------------------------------ requirements
    def problems(self) -> list[str]:
        """What is still missing for Breeze TTS to run (empty = everything checkable here is in place)."""
        out: list[str] = []
        if platform.system() != "Linux":
            out.append("Linux (the Breeze TTS code requires it)")
        if not self.repo_dir or not (Path(self.repo_dir) / "infer.py").is_file():
            out.append("the cloned breeze-tts repository folder (it must contain infer.py)")
        if not self.checkpoint_dir or not Path(self.checkpoint_dir).is_dir():
            out.append("the downloaded Breeze TTS 2 checkpoint folder")
        if not shutil.which(self.python) and not Path(self.python).is_file():
            out.append("the Python interpreter of the Breeze environment")
        if bool(self.ref_audio) != bool(self.ref_text):
            out.append("a reference transcript together with the reference audio (both or neither)")
        elif self.ref_audio and not Path(self.ref_audio).is_file():
            out.append("the reference audio file")
        if not shutil.which("nvidia-smi"):
            out.append("a CUDA-capable NVIDIA GPU (nvidia-smi was not found)")
        return out

    def available(self) -> bool:
        return not self.problems()

    def supports(self, language: str) -> bool:
        return language in SUPPORTED_LANGUAGES

    # ------------------------------------------------------------------ synthesis
    def _request(self, text: str, output: str) -> dict[str, object]:
        job: dict[str, object] = {"text": text, "output": output, "seed": self.seed, "cfg_scale": self.cfg_scale}
        if self.instruction:
            job["instruction"] = self.instruction
        if self.ref_audio:
            job["ref_audio"], job["ref_text"] = self.ref_audio, self.ref_text
        return job

    def cli_argv(self, text: str, output: str) -> list[str]:
        """The exact ``infer.py`` command line (documented flags only)."""
        argv = [self.python, str(Path(self.repo_dir) / "infer.py"), self.checkpoint_dir, "--text", text]
        argv += ["--output", output, "--seed", str(self.seed), "--cfg-scale", str(self.cfg_scale)]
        if self.instruction:
            argv += ["--instruction", self.instruction]
        if self.ref_audio:
            argv += ["--ref-audio", self.ref_audio, "--ref-text", self.ref_text]
        if self.fast_all:
            argv.append("--fast-all")
        return argv

    def synthesize(self, text: str, output: str) -> str:
        """Write ``text`` as a WAV to ``output`` and return its path. Raises VoiceUnavailable with a useful message."""
        text = text.strip()[:MAX_TEXT_CHARS]
        if not text:
            raise VoiceUnavailable("nothing to say")
        missing = self.problems()
        if missing:
            raise VoiceUnavailable("Breeze TTS is not ready. Missing: " + "; ".join(missing))
        if self.keep_loaded:
            self._synthesize_worker(text, output)
        else:
            self._synthesize_cli(text, output)
        if not Path(output).is_file() or Path(output).stat().st_size == 0:
            raise VoiceUnavailable("Breeze TTS finished but produced no audio file")
        return output

    def _synthesize_cli(self, text: str, output: str) -> None:
        try:
            done = subprocess.run(
                self.cli_argv(text, output),
                cwd=self.repo_dir,
                capture_output=True,
                text=True,
                timeout=LOAD_TIMEOUT + SYNTH_TIMEOUT,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise VoiceUnavailable("Breeze TTS timed out") from exc
        except OSError as exc:
            raise VoiceUnavailable(f"could not start the Breeze interpreter: {exc}") from exc
        if done.returncode != 0:
            raise VoiceUnavailable("infer.py failed: " + (done.stderr.strip().splitlines() or ["no message"])[-1][:300])

    # --- persistent worker -------------------------------------------------
    def _start_worker(self) -> None:
        from .. import paths

        helper = paths.config_dir() / "breeze_worker.py"
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.write_text(WORKER_SOURCE, encoding="utf-8")
        argv = [self.python, str(helper), self.checkpoint_dir] + (["--fast-all"] if self.fast_all else [])
        env = {**os.environ, "PYTHONPATH": self.repo_dir + os.pathsep + os.environ.get("PYTHONPATH", "")}
        try:
            self._proc = subprocess.Popen(  # noqa: S603 - the interpreter is the user's own Breeze environment
                argv,
                cwd=self.repo_dir,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            raise VoiceUnavailable(f"could not start the Breeze interpreter: {exc}") from exc
        self._lines = queue.Queue()
        proc = self._proc
        stdout = proc.stdout

        def pump() -> None:
            assert stdout is not None
            for line in stdout:
                self._lines.put(line)
            self._lines.put(None)  # EOF: the helper exited

        threading.Thread(target=pump, daemon=True, name="brok-breeze-reader").start()
        first = self._read_reply(LOAD_TIMEOUT)
        if not first.get("ready"):
            self.close()
            raise VoiceUnavailable("the Breeze helper did not start: " + str(first.get("error", "unknown error")))

    def _read_reply(self, timeout: float) -> dict[str, object]:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            self.close()
            raise VoiceUnavailable("Breeze TTS timed out") from None
        if line is None:
            self.close()
            raise VoiceUnavailable("the Breeze helper stopped (check the environment: torch, CUDA, checkpoint)")
        try:
            data = json.loads(line)
        except ValueError:
            self.close()
            raise VoiceUnavailable("the Breeze helper sent an unreadable reply") from None
        return data if isinstance(data, dict) else {}

    def _synthesize_worker(self, text: str, output: str) -> None:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._start_worker()
            proc = self._proc
            assert proc is not None and proc.stdin is not None
            try:
                proc.stdin.write(json.dumps(self._request(text, output)) + "\n")
                proc.stdin.flush()
            except OSError as exc:
                self.close()
                raise VoiceUnavailable(f"the Breeze helper is not reachable: {exc}") from exc
            reply = self._read_reply(SYNTH_TIMEOUT)
            if not reply.get("ok"):
                raise VoiceUnavailable("Breeze TTS failed: " + str(reply.get("error", "unknown error"))[:300])

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                logger.exception("could not stop the Breeze helper")

    # ------------------------------------------------------------------ TTSProvider
    def speak(self, text: str, language: str = "en") -> None:
        if not self.supports(language):
            raise VoiceUnavailable("Breeze TTS speaks English and Chinese only")
        fd, path = tempfile.mkstemp(prefix="brok-breeze-", suffix=".wav")
        os.close(fd)
        try:
            self.synthesize(text, path)
            self._player(path)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass


class FallbackTTS(TTSProvider):
    """Use Breeze TTS for the languages it supports, and the system voice for everything else (or when Breeze fails)."""

    name = "breeze+system"

    def __init__(self, primary: BreezeTTS, fallback: TTSProvider | None = None) -> None:
        self.primary, self.fallback = primary, fallback or SystemTTS()
        self.last_error = ""

    def available(self) -> bool:
        return self.primary.available() or self.fallback.available()

    def speak(self, text: str, language: str = "en") -> None:
        if self.primary.supports(language) and self.primary.available():
            try:
                self.primary.speak(text, language)
                self.last_error = ""
                return
            except VoiceUnavailable as exc:
                self.last_error = str(exc)
                logger.warning("Breeze TTS failed, using the system voice: %s", exc)
        self.fallback.speak(text, language)

    def close(self) -> None:
        self.primary.close()


def build_breeze(voice_cfg: VoiceConfig) -> BreezeTTS:
    v = voice_cfg
    return BreezeTTS(
        v.breeze_repo,
        v.breeze_checkpoint,
        v.breeze_python,
        v.breeze_ref_audio,
        v.breeze_ref_text,
        v.breeze_instruction,
        float(v.breeze_cfg_scale or 1.0),
        bool(v.breeze_keep_loaded),
        bool(v.breeze_fast_all),
    )


def build_tts(voice_cfg: VoiceConfig) -> TTSProvider:
    """``voice.tts`` = ``breeze`` -> Breeze (with system-voice fallback); anything else -> the system voice."""
    if voice_cfg.tts == "breeze":
        return FallbackTTS(build_breeze(voice_cfg))
    return SystemTTS()
