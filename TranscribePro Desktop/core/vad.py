"""Voice-activity detection with pluggable backends.

Layered design:
- VADProcessor is the ONLY public facade (same API pipeline.py always used:
  process_audio / reset / segment_to_wav + on_speech_segment callback).
- Backends live behind it:
    * SileroBackend   – neural VAD via sherpa-onnx (silero_vad.onnx);
                        sherpa does its own hysteresis + segmentation.
    * EnergyBackend   – legacy adaptive RMS-energy state machine; kept as
                        the universal fallback (no deps, no model).
Selection happens once at construction time; failures degrade silently
to energy with a single warning, never break the audio pipeline.
"""
from dataclasses import dataclass

import numpy as np

from config import settings
from loguru import logger

SILERO_VAD_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
)


@dataclass
class SpeechSegment:
    audio_data: np.ndarray = None
    start_time: float = 0
    end_time: float = 0
    sample_rate: int = 16000
    boundary_wait: float = 0.0
    ready_at: float = 0.0


def _norm_engine(value) -> str:
    v = str(getattr(value, "vad_engine", "") or "auto").strip().lower()
    return v if v in ("auto", "silero", "energy") else "auto"


def _try_init_silero(
    sample_rate: int,
    min_silence_duration: float,
    max_speech_duration: float = 20.0,
):
    """Build a sherpa-onnx Silero VAD instance, or return None.

    Kept as a module-level function so tests can monkeypatch it.
    """
    if sample_rate != 16000:  # silero models are 16 kHz only
        return None
    try:
        import sherpa_onnx  # noqa: WPS433 (runtime optional dep)
    except Exception:
        return None
    try:
        from core.model_fetch import ensure_onnx_model

        model_path = ensure_onnx_model(
            "silero_vad.onnx",
            SILERO_VAD_MODEL_URL,
            subdir="vad",
            min_bytes=500_000,
            label="Silero VAD model (~1.8 MB)",
        )
        config = sherpa_onnx.VadModelConfig()
        config.sample_rate = sample_rate
        sv = getattr(config, "silero_vad", None)
        if sv is None:
            return None
        sv.model = str(model_path)
        for attr, val in (("threshold", 0.5),
                          ("min_silence_duration", float(min_silence_duration)),
                          ("min_speech_duration", 0.25),
                          ("max_speech_duration", float(max_speech_duration))):
            try:
                setattr(sv, attr, val)
            except Exception:
                pass
        try:
            config.num_threads = 1
            config.debug = False
        except Exception:
            pass
        # Circular buffer caps memory for continuous non-speech noise; the
        # facade additionally force-flushes at MAX_SEGMENT_SECONDS.
        return sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=60.0)
    except Exception as exc:
        logger.warning(f"[vad] Silero init failed, will use energy VAD: {exc}")
        return None


class EnergyBackend:
    """Segment microphone audio by RMS energy."""

    MIN_ACTIVE_SECONDS = 0.25

    def __init__(self, owner: "VADProcessor"):
        self.o = owner
        owner.energy_threshold = 0.005
        owner.silence_threshold_frames = int(
            (owner.min_silence_duration * owner.sample_rate) / owner.chunk_size
        )
        self.reset()

    def process_audio(self, data):
        o = self.o
        if data is None or len(data) == 0:
            return
        try:
            energy = float(np.sqrt(np.mean(data ** 2)))
        except Exception as exc:
            logger.warning(f"[vad] energy calc failed: {exc}")
            return
        try:
            if energy > o.energy_threshold:
                self._is_speaking = True
                self._silence_counter = 0
                self._buffer.append(data)
                self._buffered_samples += len(data)
                self._active_samples += len(data)
                max_seg = getattr(o, "max_segment_seconds", o.MAX_SEGMENT_SECONDS)
                if self._buffered_samples >= int(max_seg * o.sample_rate):
                    self._emit(final=False)
            elif self._is_speaking:
                self._buffer.append(data)
                self._buffered_samples += len(data)
                self._silence_counter += len(data) / o.chunk_size
                if self._silence_counter >= o.silence_threshold_frames:
                    self._emit()
            # else: idle silence — nothing to do
        except Exception as exc:
            # process_audio is called from the audio-callback thread; an
            # unhandled exception would silently kill the capture stream
            # for the rest of the session. Drop the bad chunk and let the
            # stream continue on the next callback.
            logger.warning(f"[vad] energy backend caught exception, dropping chunk: {exc}")
            self.reset()

    def _emit(self, final: bool = True):
        o = self.o
        # A click followed by trailing silence can exceed the segment duration floor.
        if (o.on_speech_segment and self._active_samples >= o.sample_rate * self.MIN_ACTIVE_SECONDS
                and sum(map(len, self._buffer)) > o.sample_rate * 0.3):
            full_audio = np.concatenate(self._buffer)
            o.on_speech_segment(SpeechSegment(
                audio_data=full_audio,
                start_time=0.0,
                end_time=len(full_audio) / o.sample_rate,
                sample_rate=o.sample_rate,
                boundary_wait=self._silence_counter * o.chunk_size / o.sample_rate,
            ))
        self.reset()

    def flush(self):
        self._emit()

    def reset(self):
        self._buffer = []
        self._buffered_samples = 0
        self._active_samples = 0
        self._silence_counter = 0
        self._is_speaking = False


class SileroBackend:
    """Neural VAD: delegates both detection and segmentation to sherpa-onnx."""

    # Silero can occasionally flush a near-zero buffer after a device
    # discontinuity. Sending that buffer to Whisper produces classic silence
    # hallucinations ("...", subtitle credits, etc.). Keep a small absolute
    # RMS floor as a final guard before a segment reaches ASR, low enough
    # that softer laptop microphones (RMS ~0.002-0.005) are never dropped.
    MIN_SEGMENT_RMS = 0.001

    def __init__(self, owner: "VADProcessor", sherpa_vad):
        self.o = owner
        self.vad = sherpa_vad
        self._since_flush = 0  # samples accepted since last emitted segment
        self._samples_seen = 0

    def process_audio(self, data):
        o = self.o
        if data is None or len(data) == 0:
            return
        try:
            chunk = np.asarray(data, dtype=np.float32).reshape(-1)
            self.vad.accept_waveform(chunk)
            self._samples_seen += chunk.size
            self._drain()
            # Hard cap mirrors EnergyBackend.MAX_SEGMENT_SECONDS: continuous
            # speech must not accumulate forever. Only count samples while
            # speech is actually active; counting idle silence caused a
            # permanent flush-every-chunk deadlock after a 30s pause.
            try:
                speaking = bool(self.vad.is_speech_detected())
            except Exception:
                speaking = False
            if speaking:
                self._since_flush += chunk.size
                max_seg = getattr(o, "max_segment_seconds", o.MAX_SEGMENT_SECONDS)
                if self._since_flush >= int(max_seg * o.sample_rate):
                    self._since_flush = 0
                    try:
                        self.vad.flush()
                    except Exception:
                        pass
                    self._drain()
            else:
                self._since_flush = 0
        except Exception as exc:
            logger.warning(f"[vad] Silero processing error: {exc}")

    def _drain(self):
        o = self.o
        while True:
            try:
                if self.vad.empty():
                    break
                seg = self.vad.front
                samples = np.asarray(getattr(seg, "samples", []), dtype=np.float32).copy()
                start_sample = float(getattr(seg, "start", 0) or 0)
                self.vad.pop()
            except Exception as exc:
                logger.warning(f"[vad] Silero drain error: {exc}")
                break
            if samples.size == 0:
                continue
            self._since_flush = 0
            rms = float(np.sqrt(np.mean(np.square(samples))))
            if not np.isfinite(rms) or rms < self.MIN_SEGMENT_RMS:
                logger.debug(f"[vad] dropped near-silent segment (rms={rms:.6f})")
                continue
            if o.on_speech_segment and samples.size > (o.sample_rate * 0.3):
                o._audible_samples = 0
                o._warned = False
                start = start_sample / o.sample_rate
                o.on_speech_segment(SpeechSegment(
                    audio_data=samples,
                    start_time=start,
                    end_time=start + samples.size / o.sample_rate,
                    sample_rate=o.sample_rate,
                    boundary_wait=max(0.0, (self._samples_seen - start_sample - samples.size) / o.sample_rate),
                ))

    def flush(self):
        self.vad.flush()
        self._drain()

    def reset(self):
        self._since_flush = 0
        self._samples_seen = 0
        try:
            self.vad.reset()
        except Exception:
            pass


class VADProcessor:
    """Public facade — drop-in compatible with the historical energy VAD."""

    # Hard cap on one speech segment (both backends honor this).
    MAX_SEGMENT_SECONDS = 30.0

    def __init__(self, sample_rate=16000, chunk_size=512, on_speech_segment=None,
                 min_silence_duration=0.8, engine=None, on_warning=None,
                 max_segment_seconds=None):
        self.sample_rate = sample_rate
        self.chunk_size = chunk_size
        self.on_speech_segment = on_speech_segment
        self.min_silence_duration = min_silence_duration
        self.max_segment_seconds = (
            float(max_segment_seconds) if max_segment_seconds is not None else self.MAX_SEGMENT_SECONDS
        )
        self.on_warning = on_warning
        self._audible_samples = 0
        self._warned = False

        requested = _norm_engine(settings) if engine is None else str(engine).strip().lower()
        self.backend = None
        if requested in ("auto", "silero"):
            sherpa_vad = (
                _try_init_silero(sample_rate, min_silence_duration, self.max_segment_seconds)
                if max_segment_seconds is not None
                else _try_init_silero(sample_rate, min_silence_duration)
            )
            if sherpa_vad is not None:
                self.backend = SileroBackend(self, sherpa_vad)
            elif requested == "silero":
                logger.warning("[vad] engine=silero requested but unavailable; falling back to energy")
        if self.backend is None:
            self.backend = EnergyBackend(self)
        self.engine_name = "silero" if isinstance(self.backend, SileroBackend) else "energy"

    # ---- public API (unchanged contract) ---------------------------------
    def process_audio(self, data):
        self.backend.process_audio(data)
        if self.engine_name == "silero" and data is not None and len(data):
            if self.backend.vad.is_speech_detected():
                self._audible_samples = 0
                return
            if float(np.sqrt(np.mean(np.square(data)))) > 0.015:
                self._audible_samples += len(data)
            if self._audible_samples >= 15 * self.sample_rate and not self._warned:
                self._warned = True
                if self.on_warning:
                    self.on_warning("Audio is arriving but Silero detected no speech. Switch to energy detection and restart listening.")

    def flush(self):
        self.backend.flush()

    def reset(self):
        self.backend.reset()
        self._audible_samples = 0
        self._warned = False

    def segment_to_wav(self, seg):
        import io
        import soundfile as sf
        buf = io.BytesIO()
        sf.write(buf, seg.audio_data, seg.sample_rate, format="WAV")
        buf.seek(0)
        return buf.read()
