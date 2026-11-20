"""A tiny stand-in for the cloned breeze-tts repository (NO model, NO GPU).

It has the same command-line interface as the real ``infer.py`` (flags copied from the official file) and the same
module names the embedded worker imports (``breeze_infer.runtime`` ...), so the tests exercise Brok's process handling,
protocol and argument building for real - but they cannot say anything about the quality or speed of the real model.
"""

from pathlib import Path

INFER = r"""
import argparse, json, os, sys, wave
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("model", type=Path)
p.add_argument("--text", required=True)
p.add_argument("--instruction")
p.add_argument("--ref-audio", type=Path)
p.add_argument("--ref-text")
p.add_argument("--output", type=Path, default=Path("output.wav"))
p.add_argument("--seed", type=int, default=42)
p.add_argument("--cfg-scale", type=float, default=1.0)
p.add_argument("--fast-all", action="store_true", default=None)  # real file: BooleanOptionalAction (needs Py 3.9+)
p.add_argument("--no-fast-all", dest="fast_all", action="store_false")
a = p.parse_args()
with open(os.path.join(os.environ["FAKE_STATE"], "calls.jsonl"), "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")
if "FAIL" in a.text:
    sys.stderr.write("RuntimeError: fake failure\n")
    sys.exit(1)
with wave.open(str(a.output), "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(b"\0\0" * 2400)
print("saved", a.output)
"""

SOUNDFILE = r"""
import wave

class SoundFile:
    def __init__(self, path, mode, samplerate, channels, subtype):
        self.path, self.rate, self.data = path, samplerate, b""
    def write(self, chunk):
        self.data += bytes(chunk)
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        with wave.open(str(self.path), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(self.rate); w.writeframes(self.data)
"""

RUNTIME = r"""
import os
def load_runtime(model_dir, device, attn_implementation):
    with open(os.path.join(os.environ["FAKE_STATE"], "loads"), "a") as f:
        f.write("x")
    return "tokenizer", "model", "audio_tokenizer"
def resolve_device():
    return "cuda"
def set_all_seeds(seed):
    pass
def update_generation_config_for_breeze(model):
    pass
"""

TEMPLATES = r"""
def select_template_name(request):
    return "t"
def get_template(name):
    return name
def prepare_inputs(tok, atok, model, requests, template, guidance_scale, guidance_scale_ref, guidance_scale_ins):
    if "FAIL" in requests[0]["text"]:
        raise RuntimeError("boom")
    return requests[0]
"""

STREAMING = r"""
class FastStreamingConfig:
    def __init__(self, **kw):
        self.kw = kw
class _Chunk:
    def __init__(self, audio):
        self.audio = audio
class FastBreezeStreamingRuntime:
    sample_rate = 24000
    fast_enabled = False
    codec_chunk_frames = 1
    def __init__(self, model, audio_tokenizer, config, tokenizer=None):
        pass
    def iter_audio_chunks(self, inputs, request_id, seed):
        for _ in inputs["text"].split():
            yield _Chunk(b"\0\0" * 240)
"""

WARMUP = "def load_warmup_profile(path):\n    raise RuntimeError('not used')\n"


def make_repo(root: Path) -> Path:
    repo = root / "breeze-tts"
    for rel, body in {
        "infer.py": INFER,
        "soundfile.py": SOUNDFILE,
        "breeze_infer/__init__.py": "",
        "breeze_infer/runtime.py": RUNTIME,
        "breeze_infer/templates.py": TEMPLATES,
        "models/__init__.py": "",
        "models/fast_streaming.py": STREAMING,
        "models/warmup_profile.py": WARMUP,
    }.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    (root / "checkpoint").mkdir(exist_ok=True)
    return repo
