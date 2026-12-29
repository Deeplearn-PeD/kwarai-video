"""Speech to text on the film's audio track, on this machine.

ffmpeg extracts the audio as 16 kHz mono PCM (what Whisper expects); an engine turns it into a `Transcript`
with word timestamps. Two engines share that shape: `FasterWhisper` (the `stt` extra; CTranslate2, on the GPU
when CUDA libraries are installed) and `WhisperCpp` (a whisper.cpp binary). `pick_transcriber` follows
`STT_ENGINE`, so the status bar can say which one is available before anything runs.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .models import Segment, Transcript, Word

AUDIO_RATE = 16000
Progress = Callable[[float], None]


class TranscribeError(RuntimeError):
    pass


def extract_audio(film: Path, out: Path) -> Path:
    """The film's audio as 16 kHz mono PCM: small, and what the models were built for."""
    if shutil.which("ffmpeg") is None:
        raise TranscribeError("ffmpeg is not installed")
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(film), "-vn", "-ac", "1", "-ar", str(AUDIO_RATE),
           "-c:a", "pcm_s16le", str(out)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise TranscribeError(f"ffmpeg could not extract the audio: {result.stderr.strip()[-1500:]}")
    return out


class Transcriber(Protocol):
    engine: str

    def status(self) -> tuple[bool, str]:
        """(available, what would run or why not)."""
        ...

    async def transcribe(self, wav: Path, duration: float, language: str | None = None,
                         initial_prompt: str | None = None, on_progress: Progress | None = None,
                         cancel: asyncio.Event | None = None) -> Transcript:
        """Hear the audio file. `on_progress` gets 0..1 by the audio covered so far; `cancel` stops early.
        Raise TranscribeError when the model cannot run."""
        ...


class FasterWhisper:
    """faster-whisper (CTranslate2): word timestamps and a Silero voice detector that keeps the model from
    hallucinating text in silence or music."""

    engine = "faster-whisper"

    def __init__(self, model: str, model_dir: Path, device: str = "auto", compute: str = "auto"):
        self.model, self.model_dir, self.device, self.compute = model, model_dir, device, compute
        self._loaded = None  # (WhisperModel, device, compute) once the model is in memory

    @staticmethod
    def _missing() -> str | None:
        if importlib.util.find_spec("faster_whisper") is None:
            return "faster-whisper is not installed (uv sync --extra stt)"
        return None

    @staticmethod
    def _cuda() -> bool:
        try:
            import ctranslate2  # pyright: ignore[reportMissingImports]

            return ctranslate2.get_cuda_device_count() > 0
        except Exception:  # noqa: BLE001 - no NVIDIA driver or an old ctranslate2: run on the CPU
            return False

    def _resolve(self) -> tuple[str, str]:
        device = self.device if self.device != "auto" else ("cuda" if self._cuda() else "cpu")
        compute = self.compute if self.compute != "auto" else ("float16" if device == "cuda" else "int8")
        return device, compute

    def status(self) -> tuple[bool, str]:
        missing = self._missing()
        if missing:
            return False, missing
        device, compute = self._resolve()
        detail = f"faster-whisper {self.model} on {device} ({compute})"
        if not list(self.model_dir.glob("models--*")) and not Path(self.model).is_dir():
            detail += "; the model is downloaded on first use"
        return True, detail

    def _load(self):
        from faster_whisper import WhisperModel  # pyright: ignore[reportMissingImports]

        device, compute = self._resolve()
        self.model_dir.mkdir(parents=True, exist_ok=True)
        try:
            return WhisperModel(self.model, device=device, compute_type=compute,
                                download_root=str(self.model_dir)), device, compute
        except (RuntimeError, OSError, ValueError) as exc:
            if device != "cuda":
                raise TranscribeError(f"could not load the Whisper model {self.model!r}: {exc}") from exc
            # The NVIDIA libraries (cuBLAS, cuDNN) are often missing; the CPU always works.
            return WhisperModel(self.model, device="cpu", compute_type="int8",
                                download_root=str(self.model_dir)), "cpu", "int8"

    def _hear(self, wav: Path, duration: float, language: str | None, initial_prompt: str | None,
              on_progress: Progress | None, cancel: asyncio.Event | None) -> Transcript:
        started = time.monotonic()
        if self._loaded is None:
            self._loaded = self._load()
        model, device, _compute = self._loaded
        segments, info = model.transcribe(
            str(wav), language=language, word_timestamps=True, beam_size=5, condition_on_previous_text=True,
            vad_filter=True, vad_parameters={"min_silence_duration_ms": 500},
            initial_prompt=initial_prompt or None)
        out = Transcript(engine=self.engine, model=self.model, device=device, language=info.language,
                         language_probability=info.language_probability, duration=duration)
        for seg in segments:
            if cancel is not None and cancel.is_set():
                break
            out.segments.append(Segment(
                start=max(0.0, seg.start or 0), end=min(duration, seg.end or 0), text=seg.text.strip(),
                words=[Word(text=w.word.strip(), start=max(0.0, w.start or 0), end=min(duration, w.end or 0),
                            probability=w.probability) for w in (seg.words or []) if w.word.strip()]))
            if on_progress is not None and duration:
                on_progress(min(1.0, (seg.end or 0) / duration))
        out.elapsed = time.monotonic() - started
        return out

    async def transcribe(self, wav: Path, duration: float, language: str | None = None,
                         initial_prompt: str | None = None, on_progress: Progress | None = None,
                         cancel: asyncio.Event | None = None) -> Transcript:
        missing = self._missing()
        if missing:
            raise TranscribeError(missing)
        try:
            # The model blocks for minutes, so it runs in a thread; a cancelled job sets the flag and the
            # thread stops at the next segment.
            return await asyncio.to_thread(self._hear, wav, duration, language, initial_prompt, on_progress, cancel)
        except TranscribeError:
            raise
        except Exception as exc:
            raise TranscribeError(f"the transcription failed: {exc}") from exc


def parse_whisper_cpp(data: dict, duration: float, engine: str = "whisper.cpp", model: str = "") -> Transcript:
    """The JSON whisper.cpp writes with `-ojf`: offsets are in centiseconds, token texts carry their own
    timestamps. Special tokens (`[_BEG_]`, `[_TT_50]`...) are dropped."""
    special = re.compile(r"^\[_\w+\]$")
    out = Transcript(engine=engine, model=model, language=str(data.get("language", "")), duration=duration)
    for item in data.get("transcription", []):
        words = []
        for token in item.get("tokens", []):
            text = str(token.get("text", "")).strip()
            if not text or special.match(text):
                continue
            start = token.get("offsets", {}).get("from")
            end = token.get("offsets", {}).get("to") or start
            if start is None:
                continue
            words.append(Word(text=text, start=min(duration, start / 100), end=min(duration, end / 100)))
        start = item.get("offsets", {}).get("from", 0) / 100
        end = item.get("offsets", {}).get("to", 0) / 100
        out.segments.append(Segment(start=start, end=end, text=str(item.get("text", "")).strip(), words=words))
    return out


class WhisperCpp:
    """A whisper.cpp binary (`whisper-cli`), run as a subprocess like ffmpeg and Blender."""

    engine = "whisper.cpp"

    def __init__(self, binary: str, model: Path):
        self.binary, self.model = binary, Path(model)

    def status(self) -> tuple[bool, str]:
        if shutil.which(self.binary) is None:
            return False, f"{self.binary} not found (set WHISPER_BIN to the whisper.cpp binary)"
        if not self.model.is_file():
            return False, f"model {self.model.name} not found (set WHISPER_CPP_MODEL, or put it in {self.model.parent})"
        return True, f"whisper.cpp {self.model.name}"

    async def transcribe(self, wav: Path, duration: float, language: str | None = None,
                         initial_prompt: str | None = None, on_progress: Progress | None = None,
                         cancel: asyncio.Event | None = None) -> Transcript:
        if not self.status()[0]:
            raise TranscribeError(self.status()[1])
        base = wav.with_suffix("")
        cmd = [self.binary, "-m", str(self.model), "-f", str(wav), "-ojf", "-osrt", "-of", str(base), "-pp"]
        if language:
            cmd += ["-l", language]
        if initial_prompt:
            cmd += ["--prompt", initial_prompt[:400]]
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        progress_line = re.compile(rb"progress\s*=\s*(\d+)\s*%", re.I)
        cancelled = False
        assert proc.stderr is not None
        while True:
            if cancel is not None and cancel.is_set() and not cancelled:
                proc.kill()
                cancelled = True
            line = await proc.stderr.readline()
            if not line:
                break
            found = progress_line.search(line)
            if found and on_progress is not None:
                on_progress(int(found[1]) / 100)
        code = await proc.wait()
        if cancelled:
            raise TranscribeError("cancelled")
        json_file = base.with_suffix(".json")
        if code != 0 or not json_file.is_file():
            raise TranscribeError(f"whisper.cpp failed (exit {code}); see {wav.parent}")
        data = json.loads(json_file.read_text(encoding="utf-8"))
        return parse_whisper_cpp(data, duration, self.engine, self.model.name)


class FirstAvailable:
    """Follows STT_ENGINE=auto: the first engine that is available, or a status naming why none is."""

    engine = "auto"

    def __init__(self, *engines: Transcriber):
        self.engines = engines

    def _pick(self) -> Transcriber | None:
        return next((e for e in self.engines if e.status()[0]), None)

    def status(self) -> tuple[bool, str]:
        picked = self._pick()
        if picked is not None:
            return True, picked.status()[1]
        return False, "; ".join(f"{e.engine}: {e.status()[1]}" for e in self.engines)

    async def transcribe(self, wav: Path, duration: float, language: str | None = None,
                         initial_prompt: str | None = None, on_progress: Progress | None = None,
                         cancel: asyncio.Event | None = None) -> Transcript:
        picked = self._pick()
        if picked is None:
            raise TranscribeError(f"no speech-to-text engine is available: {self.status()[1]}")
        return await picked.transcribe(wav, duration, language, initial_prompt, on_progress, cancel)


def pick_transcriber(settings) -> Transcriber:
    """The engine STT_ENGINE names, or (auto) whichever is available."""
    faster = FasterWhisper(settings.whisper_model, settings.stt_model_dir, settings.stt_device, settings.stt_compute)
    cpp = WhisperCpp(settings.whisper_bin, settings.whisper_cpp_model_file)
    wanted = settings.stt_engine.strip().lower()
    if wanted == "faster-whisper":
        return faster
    if wanted in ("whisper.cpp", "whisper-cpp", "whispercpp"):
        return cpp
    if wanted == "auto":
        return FirstAvailable(faster, cpp)
    raise ValueError(f"unknown STT_ENGINE {settings.stt_engine!r}: auto, faster-whisper or whisper.cpp")
