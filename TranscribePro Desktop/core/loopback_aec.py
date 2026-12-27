"""Fast digital loopback echo canceller for full-duplex RECEIVE system audio capture."""

import threading
import time
from typing import Optional

import numpy as np
# NumPy lazily loads the FFT extension. Do that before the first live frame.
from numpy.fft import irfft, rfft


def _to_mono_resampled(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Convert arbitrary PCM buffer to 1-D mono float32 resampled to dst_rate."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size == 0:
        return np.empty(0, dtype=np.float32)
    mono = arr.mean(axis=1, dtype=np.float32) if arr.ndim > 1 else arr.reshape(-1).astype(np.float32, copy=False)
    if src_rate == dst_rate or src_rate <= 0 or mono.size < 2:
        return mono.copy()
    target_len = max(1, round(mono.size * float(dst_rate) / float(src_rate)))
    return np.interp(
        np.linspace(0.0, mono.size - 1, target_len),
        np.arange(mono.size, dtype=np.float64),
        mono.astype(np.float64),
    ).astype(np.float32)


def _find_best_lag(
    ref: np.ndarray, y: np.ndarray, half_tap: int, center_lag: Optional[int] = None, radius: Optional[int] = None,
) -> int:
    """Locate the delay offset in ref that maximizes normalized cross-correlation with y."""
    frame_len = y.size
    min_lag = half_tap
    max_lag = ref.size - frame_len - half_tap
    if center_lag is not None and radius is not None:
        min_lag = max(min_lag, center_lag - radius)
        max_lag = min(max_lag, center_lag + radius)
    if max_lag < min_lag:
        return max(half_tap, min(min_lag, ref.size - frame_len - half_tap))

    ref_slice = ref[min_lag : max_lag + frame_len]
    n_fft = 1 << int(np.ceil(np.log2(ref_slice.size + frame_len)))
    corr_full = irfft(rfft(ref_slice, n_fft) * np.conj(rfft(y, n_fft)), n_fft)
    span = max_lag - min_lag + 1
    valid_corr = corr_full[:span]

    cs = np.concatenate((np.zeros(1, dtype=np.float64), np.cumsum(ref_slice.astype(np.float64) ** 2)))
    starts = np.arange(span)
    seg_energy = np.maximum(cs[starts + frame_len] - cs[starts], 1e-10)
    norm_corr = np.abs(valid_corr) / np.sqrt(seg_energy * (float(np.dot(y, y)) + 1e-10))
    return min_lag + int(np.argmax(norm_corr))


def _apply_fir_at(ref: np.ndarray, lag: int, weights: np.ndarray, frame_len: int) -> Optional[np.ndarray]:
    """Evaluate aligned multi-tap FIR estimate from ref around lag if bounds allow."""
    tap_count = weights.size
    start = lag - (tap_count // 2)
    end = start + frame_len + tap_count - 1
    if start < 0 or end > ref.size:
        return None
    windows = np.lib.stride_tricks.sliding_window_view(ref[start:end], tap_count)
    return (windows @ weights).astype(np.float32, copy=False)


class ReceivePlaybackCanceller:
    """Adaptive digital FIR echo canceller driven by outgoing RECEIVE TTS PCM."""

    def __init__(
        self,
        sample_rate: int = 16000,
        buffer_seconds: float = 2.0,
        tap_count: int = 17,
        active_window_seconds: float = 1.1,
    ):
        self.sample_rate = int(sample_rate)
        self.tap_count = max(3, int(tap_count) | 1)
        self.active_window_seconds = float(active_window_seconds)
        self._max_samples = max(4096, round(self.sample_rate * float(buffer_seconds)))
        self._lock = threading.Lock()
        self._ref = np.empty(0, dtype=np.float32)
        self._total_pushed = 0
        self._last_playback_at = 0.0
        self._locked_weights: Optional[np.ndarray] = None
        self._next_abs_pos: Optional[int] = None

    def reset(self) -> None:
        """Clear cached reference audio, stream cursor, and converged mixer filter."""
        with self._lock:
            self._ref = np.empty(0, dtype=np.float32)
            self._total_pushed = 0
            self._last_playback_at = 0.0
            self._locked_weights = None
            self._next_abs_pos = None

    def push_playback(self, samples: np.ndarray, sample_rate: int) -> None:
        """Append outgoing RECEIVE playback PCM samples into the cancellation ring buffer."""
        mono = _to_mono_resampled(samples, int(sample_rate), self.sample_rate)
        if mono.size == 0:
            return
        now = time.monotonic()
        with self._lock:
            combined = mono if self._ref.size == 0 else np.concatenate((self._ref, mono))
            if combined.size > self._max_samples:
                combined = combined[-self._max_samples:]
            self._ref = combined
            self._total_pushed += mono.size
            self._last_playback_at = now

    def is_active(self) -> bool:
        """Return True while RECEIVE TTS audio is playing or within its mixer buffer tail."""
        with self._lock:
            return self._ref.size > self.tap_count * 4 and (time.monotonic() - self._last_playback_at) <= self.active_window_seconds

    def _apply_locked_cursor(
        self, ref: np.ndarray, ref_start_abs: int, y: np.ndarray, y_energy: float,
        locked_weights: Optional[np.ndarray], next_abs_pos: Optional[int],
    ) -> tuple[Optional[np.ndarray], Optional[int], float]:
        """Subtract locked FIR estimate while tracking up to +-2 samples of continuous clock drift."""
        if locked_weights is None or next_abs_pos is None:
            return None, None, y_energy
        expected_lag = next_abs_pos - ref_start_abs
        center_est = _apply_fir_at(ref, expected_lag, locked_weights, y.size)
        best_res: Optional[np.ndarray] = None
        best_lag: Optional[int] = None
        best_energy = y_energy
        if center_est is not None and float(np.dot(center_est, center_est)) <= 4.0 * y_energy + 1e-6:
            best_res = (y - center_est).astype(np.float32, copy=False)
            best_lag = expected_lag
            best_energy = float(np.dot(best_res, best_res))
        # Evaluate tiny +-1..2 sample shifts so long monologues track USB/WASAPI drift without jittering stationary locks.
        for offset in (-1, 1, -2, 2):
            cand_lag = expected_lag + offset
            est = _apply_fir_at(ref, cand_lag, locked_weights, y.size)
            if est is None or float(np.dot(est, est)) > 4.0 * y_energy + 1e-6:
                continue
            cand_res = (y - est).astype(np.float32, copy=False)
            cand_energy = float(np.dot(cand_res, cand_res))
            if best_res is None or cand_energy < best_energy * 0.99:
                best_res, best_lag, best_energy = cand_res, cand_lag, cand_energy
        return best_res, best_lag, best_energy

    def _solve_aligned_fir(
        self, ref: np.ndarray, y: np.ndarray, lag: int,
    ) -> tuple[Optional[np.ndarray], Optional[np.ndarray], float]:
        """Solve regularized least-squares FIR weights around lag and return (weights, residual, energy)."""
        half = self.tap_count // 2
        start = lag - half
        end = start + y.size + self.tap_count - 1
        if start < 0 or end > ref.size:
            return None, None, float("inf")
        design_x = np.lib.stride_tricks.sliding_window_view(ref[start:end], self.tap_count)
        gram = (design_x.T @ design_x).astype(np.float64)
        mean_diag = float(np.trace(gram)) / self.tap_count
        if mean_diag <= 1e-12:
            return None, None, float("inf")
        reg = max(1e-6, 0.015 * mean_diag)
        try:
            weights = np.linalg.solve(gram + np.eye(self.tap_count) * reg, (design_x.T @ y).astype(np.float64)).astype(np.float32)
        except np.linalg.LinAlgError:
            return None, None, float("inf")
        if float(np.linalg.norm(weights)) > 2.5:
            return None, None, float("inf")
        residual = (y - design_x @ weights).astype(np.float32)
        return weights, residual, float(np.dot(residual, residual))

    def _update_locked_state(self, ref_start_abs: int, aligned_lag: int, frame_len: int, weights: Optional[np.ndarray]) -> None:
        """Persist converged weights and advance playback reference cursor."""
        with self._lock:
            if weights is not None:
                self._locked_weights = weights if self._locked_weights is None else (0.75 * self._locked_weights + 0.25 * weights).astype(np.float32)
            self._next_abs_pos = ref_start_abs + aligned_lag + frame_len

    def cancel_frame(self, frame: np.ndarray) -> np.ndarray:
        """Subtract correlated outgoing RECEIVE TTS energy while preserving remote VoIP speech."""
        y = np.asarray(frame, dtype=np.float32).reshape(-1)
        if y.size < self.tap_count * 2:
            return frame
        y_energy = float(np.dot(y, y))
        if y_energy <= 1e-10:
            return frame
        now = time.monotonic()
        with self._lock:
            if (now - self._last_playback_at) > self.active_window_seconds or self._ref.size < y.size + self.tap_count:
                return frame
            ref, ref_start_abs = self._ref, self._total_pushed - self._ref.size
            locked_weights = None if self._locked_weights is None else self._locked_weights.copy()
            next_abs_pos = self._next_abs_pos

        locked_res, locked_lag, locked_energy = self._apply_locked_cursor(ref, ref_start_abs, y, y_energy, locked_weights, next_abs_pos)
        if locked_res is not None and locked_lag is not None:
            if (1.0 - locked_energy / y_energy) < 0.72:
                best_lag = _find_best_lag(ref, y, self.tap_count // 2, center_lag=locked_lag, radius=8)
                weights, residual, res_energy = self._solve_aligned_fir(ref, y, best_lag)
                if weights is not None and residual is not None and (1.0 - res_energy / y_energy) >= 0.85:
                    self._update_locked_state(ref_start_abs, best_lag, y.size, weights)
                    return residual
            self._update_locked_state(ref_start_abs, locked_lag, y.size, None)
            return locked_res

        best_lag = _find_best_lag(ref, y, self.tap_count // 2)
        weights, residual, res_energy = self._solve_aligned_fir(ref, y, best_lag)
        if weights is not None and residual is not None and (1.0 - res_energy / y_energy) >= 0.65:
            self._update_locked_state(ref_start_abs, best_lag, y.size, weights)
            return residual
        return frame


_RECEIVE_PLAYBACK_CANCELLER = ReceivePlaybackCanceller()


def get_receive_playback_canceller() -> ReceivePlaybackCanceller:
    """Return the shared digital echo canceller linking RECEIVE playback and system loopback."""
    return _RECEIVE_PLAYBACK_CANCELLER
