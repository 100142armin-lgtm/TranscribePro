"""Receive-direction translated speech playback helpers and live toggle control."""

from typing import Optional

import numpy as np


def is_virtual_cable_output_name(name: str, mac_audio: bool) -> bool:
    """Return True if output device is a virtual cable reserved for SEND call audio."""
    normalized = str(name or "").casefold()
    if mac_audio:
        return normalized.startswith("blackhole ")
    if normalized.startswith(("cable input (", "cable in 16ch (")) and "vb-audio virtual" in normalized:
        return True
    # SteelSeries Sonar Aux is an isolated virtual playback endpoint (paired with "Sonar - Stream").
    return normalized.startswith("steelseries sonar - aux")


def list_receive_output_devices(sd_mod, mac_audio: bool, device_cls):
    """List physical output devices safe for listening playback (excluding virtual cables)."""
    devices = sd_mod.query_devices()
    return [
        device_cls(id=str(index), name=device["name"], is_input=False)
        for index, device in enumerate(devices)
        if device.get("max_output_channels", 0) > 0
        and not is_virtual_cable_output_name(device.get("name", ""), mac_audio)
    ]


def resolve_receive_output_device(sd_mod, device_id, mac_audio: bool):
    """Resolve physical headphone/speaker output device without forcing virtual cable."""
    from core.errors import AudioDeviceError

    device = None if device_id in (None, "", "default", "system") else int(device_id)
    info = sd_mod.query_devices(device, "output")
    if is_virtual_cable_output_name(info.get("name", ""), mac_audio):
        raise AudioDeviceError("Select headphones or speakers for listening playback.")
    return device, info


def play_output_stream_buffer(
    sd_mod,
    samples: np.ndarray,
    sample_rate: int,
    device: Optional[int],
    extra,
    aborted_event,
    notify_started=None,
    on_chunk_written=None,
) -> bool:
    """Play an in-memory buffer on an isolated OutputStream so SEND sd.play cannot collide."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.size == 0:
        return True
    frame_block = arr.reshape(-1, 1) if arr.ndim == 1 else arr
    channels = frame_block.shape[1]
    stream = sd_mod.OutputStream(
        samplerate=sample_rate,
        channels=channels,
        dtype="float32",
        device=device,
        extra_settings=extra,
    )
    chunk_frames = max(1, int(sample_rate) // 20)
    try:
        stream.start()
        for offset in range(0, len(frame_block), chunk_frames):
            if aborted_event.is_set():
                return False
            chunk = frame_block[offset:offset + chunk_frames]
            if on_chunk_written is not None:
                on_chunk_written(chunk, sample_rate)
            stream.write(chunk)
            if notify_started:
                notify_started()
                notify_started = None
        if aborted_event.is_set():
            return False
        stream.stop()
        return True
    finally:
        try:
            if stream.active:
                stream.abort()
        finally:
            stream.close()


async def apply_live_receive_playback(pipeline, enabled: bool, output_device, playback_cls, relay_cls) -> None:
    """Enable or mute receive translated speech on an already-running pipeline."""
    if pipeline is None or getattr(pipeline, "_stopping", False):
        return
    if not enabled:
        await pipeline.cancel_speech()
        return
    if getattr(pipeline, "playback", None) is None:
        selected = output_device or "system"
        playback = playback_cls(selected, role="receive")
        playback.check_device()
        pipeline.playback = playback
        if hasattr(pipeline, "_relay"):
            pipeline._relay = relay_cls(playback, direction="receive")
        elif hasattr(pipeline, "_start_speech_worker") and getattr(pipeline, "_speech_worker", None) is None:
            pipeline._speech_cancelled = False
            pipeline._start_speech_worker()
        return
    if hasattr(pipeline.playback, "reset_abort"):
        pipeline.playback.reset_abort()
    relay = getattr(pipeline, "_relay", None)
    if relay is not None:
        relay.speech_cancelled = False
    elif hasattr(pipeline, "_speech_cancelled"):
        pipeline._speech_cancelled = False
        if getattr(pipeline, "_speech_worker", None) is None and hasattr(pipeline, "_start_speech_worker"):
            pipeline._start_speech_worker()
