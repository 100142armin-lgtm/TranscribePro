import numpy as np
import threading
import sounddevice as sd
import soundcard as sc
import os
import shutil
import sys
import subprocess
import tempfile
import time
from contextlib import closing, suppress
from dataclasses import dataclass
from typing import List, Optional
from loguru import logger

from core.loopback_aec import get_receive_playback_canceller

MAC_AUDIO = sys.platform == "darwin"
MAC_RECEIVE_DEVICE = "BlackHole 16ch"
MAC_SEND_DEVICE = "BlackHole 2ch"

def _fix_soundcard_propvariant():
    if os.name != "nt":
        return
    from soundcard import mediafoundation as mf
    # SoundCard 0.4.6 omits the count+pointer union member on Windows x64.
    # ponytail: compatibility patch; remove when upstream fixes the CFFI layout.
    size = 8 + 2 * mf._ffi.sizeof("void *")
    if mf._ffi.sizeof("PROPVARIANT") >= size:
        return

    def init(self):
        self.ptr = mf._ffi.NULL
        ptr = mf._ole32.CoTaskMemAlloc(size)
        if ptr == mf._ffi.NULL:
            raise MemoryError("Cannot allocate PROPVARIANT")
        mf._ffi.buffer(ptr, size)[:] = b"\0" * size
        self.ptr = mf._ffi.cast("PROPVARIANT *", ptr)

    def dispose(self):
        ptr = getattr(self, "ptr", mf._ffi.NULL)
        if ptr != mf._ffi.NULL:
            self.ptr = mf._ffi.NULL
            try:
                mf._ole32.PropVariantClear(ptr)
            finally:
                mf._ole32.CoTaskMemFree(ptr)

    mf._PropVariant.__init__ = init
    mf._PropVariant.__del__ = dispose

_fix_soundcard_propvariant()

@dataclass
class AudioDevice:
    id: str = ""
    name: str = ""
    is_input: bool = True
    is_loopback: bool = False
    sample_rate: int = 16000


class SystemAudioCapture:
    _DEFAULT_POLL_SECONDS = 0.5

    def __init__(self, device_name=None, sample_rate=16000, channels=1):
        self.device_name = device_name
        self.sample_rate = sample_rate
        self.channels = channels
        self._callbacks = []
        self._running = False
        self._thread = None
        self._ready = threading.Event()
        self._stop_event = threading.Event()
        self._error = None
        self.playback_canceller = None

    def add_callback(self, cb):
        self._callbacks.append(cb)

    def remove_callback(self, cb):
        try:
            self._callbacks.remove(cb)
        except ValueError:
            pass

    def start(self):
        if self._running:
            return
        if self._thread and self._thread.is_alive():
            raise RuntimeError("Previous system audio stream is still stopping.")
        self._stop_event.clear()
        self._ready.clear()
        self._error = None
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=3.0):
            self.stop()
            raise RuntimeError("System audio device did not start within 3 seconds.")
        if self._error:
            error = self._error
            self.stop()
            raise RuntimeError(f"System audio device failed to start: {str(error) or type(error).__name__}")
        logger.info("SystemAudioCapture started")

    def stop(self):
        self._running = False
        self._stop_event.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
            if not self._thread.is_alive():
                self._thread = None
        logger.info("SystemAudioCapture stopped")

    def _run(self):
        com_initialized = False
        try:
            import ctypes
            ole32 = ctypes.OleDLL("ole32")
            com_initialized = ole32.CoInitializeEx(None, 0) in (0, 1)
            # Keep downstream callback errors out of the device retry loop.
            with closing(self._loopback_frames()) as frames:
                for chunk in frames:
                    if chunk is not None and len(chunk) > 0:
                        data = np.mean(chunk, axis=1, dtype=np.float32) if chunk.ndim > 1 else chunk.astype(np.float32)
                        if self.playback_canceller is not None:
                            data = self.playback_canceller.cancel_frame(data)
                        for cb in self._callbacks:
                            cb(data)
        except Exception as e:
            logger.exception("SystemAudioCapture thread error")
            self._error = e
            self._running = False
            self._ready.set()
        finally:
            if com_initialized:
                ole32.CoUninitialize()

    def _loopback_frames(self):
        follow = not self.device_name or self.device_name == "system:default"
        speaker = None
        if not follow:
            name = self.device_name.removeprefix("system:")
            speaker = next((s for s in sc.all_speakers() if s.name == name), None)

        # All WASAPI operations stay on the capture thread. Only reopen the
        # recorder, leaving the transcription session and callbacks intact.
        recovering = False
        while not self._stop_event.is_set():
            try:
                if speaker is None:
                    speaker = sc.default_speaker()
                # Headset inputs and outputs can share a display name.
                loopback = sc.get_microphone(speaker.id, include_loopback=True)
                if loopback.id != speaker.id or not loopback.isloopback:
                    raise RuntimeError("The selected output endpoint is no longer available.")
                with loopback.recorder(samplerate=self.sample_rate, channels=self.channels) as recorder:
                    if self.playback_canceller is not None:
                        self.playback_canceller.reset()
                    self._ready.set()
                    next_check = time.monotonic() + self._DEFAULT_POLL_SECONDS
                    while self._running:
                        if follow and time.monotonic() >= next_check:
                            current = sc.default_speaker()
                            if current.id != speaker.id:
                                speaker = current
                                logger.info("Switching system audio to the new default output")
                                break
                            next_check = time.monotonic() + self._DEFAULT_POLL_SECONDS
                        chunk = recorder.record(numframes=480)
                        if not self._running:
                            return
                        recovering = False
                        yield chunk
                    else:
                        return
            except Exception:
                if self._stop_event.is_set():
                    return
                if not follow or not self._ready.is_set():
                    raise
                # Unplugging can invalidate the recorder before Windows
                # publishes a replacement endpoint. Wait without busy polling.
                if not recovering:
                    logger.warning("Default audio output unavailable, retrying capture")
                recovering = True
                speaker = None
                self._stop_event.wait(self._DEFAULT_POLL_SECONDS)

    @staticmethod
    def list_devices() -> List[AudioDevice]:
        if MAC_AUDIO:
            if any(device.name == MAC_RECEIVE_DEVICE for device in MicrophoneCapture.list_devices()):
                return [AudioDevice(id="system:default", name=MAC_RECEIVE_DEVICE, is_loopback=True)]
            return []
        import soundcard as sc
        devices = []
        com_initialized = False
        ole32 = None
        try:
            # FastAPI worker threads do not initialize COM by default; initialize MTA before calling soundcard.
            if os.name == "nt":
                import ctypes
                ole32 = ctypes.OleDLL("ole32")
                com_initialized = ole32.CoInitializeEx(None, 0) in (0, 1)
            for spk in sc.all_speakers():
                devices.append(AudioDevice(
                    id=f"system:{spk.name}",
                    name=spk.name,
                    is_input=True,
                    is_loopback=True
                ))
        except Exception as exc:
            logger.warning(f"SystemAudioCapture.list_devices failed: {exc}")
        finally:
            if com_initialized and ole32 is not None:
                with suppress(Exception):
                    ole32.CoUninitialize()
        return devices

    # Soft cache: Windows only reports sessions while an app has audio open;
    # when playback pauses, the PID can vanish for a few seconds. Keep recent
    # PIDs briefly so the UI list does not flicker empty.
    _process_seen: dict = {}
    _PROCESS_TTL_SEC = 90.0
    _helper_ok: bool = True
    _helper_message: str = ""
    _list_source: str = "none"
    _NOISE_PROCESS_NAMES = {
        "system", "idle", "registry", "smss.exe", "csrss.exe", "wininit.exe",
        "services.exe", "lsass.exe", "svchost.exe", "fontdrvhost.exe",
        "dwm.exe", "sihost.exe", "taskhostw.exe", "shellexperiencehost.exe",
        "startmenuexperiencehost.exe", "searchhost.exe", "runtimebroker.exe",
        "audiodg.exe", "conhost.exe", "explorer.exe", "applicationloopback.exe",
    }
    # Used only when the WASAPI helper is missing/crashes — better than an empty UI.
    _FALLBACK_APP_NAMES = {
        "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe",
        "zoom.exe", "teams.exe", "ms-teams.exe", "discord.exe", "slack.exe",
        "spotify.exe", "vlc.exe", "obs64.exe", "obs32.exe", "steam.exe",
        "wechat.exe", "weixin.exe", "qq.exe", "dingtalk.exe", "feishu.exe",
        "telegram.exe", "whatsapp.exe", "cloudmusic.exe", "potplayer.exe",
        "powerpnt.exe", "excel.exe", "winword.exe", "outlook.exe",
    }

    @staticmethod
    def _resolve_audio_sessions_helper() -> str:
        import sys
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidates = [
            os.path.join(root, "native", "bin", "AudioSessions.exe"),
            os.path.join(root, "build", "AudioSessions.exe"),
            os.path.join(root, "native", "AudioSessions.exe"),
        ]
        if getattr(sys, "frozen", False):
            exe_dir = os.path.dirname(sys.executable)
            candidates[0:0] = [
                os.path.join(exe_dir, "native", "bin", "AudioSessions.exe"),
                os.path.join(exe_dir, "AudioSessions.exe"),
                os.path.join(exe_dir, "resources", "native", "bin", "AudioSessions.exe"),
            ]
        for path in candidates:
            if os.path.isfile(path):
                return path
        return candidates[0]

    @staticmethod
    def list_audio_processes_info() -> dict:
        """Return process list plus helper health for UI degradation messaging."""
        import time
        import psutil

        helper = SystemAudioCapture._resolve_audio_sessions_helper()
        now = time.time()
        live: dict[int, str] = {}
        helper_ok = False
        helper_message = ""
        source = "none"

        name_by_pid = {}
        try:
            for proc in psutil.process_iter(["pid", "name"]):
                info = proc.info
                pid = info.get("pid")
                name = (info.get("name") or "").strip()
                if pid and name:
                    name_by_pid[int(pid)] = name
        except Exception as exc:
            logger.warning(f"process_iter failed: {exc}")

        if not os.path.isfile(helper):
            helper_message = f"AudioSessions helper missing: {helper}"
            logger.warning(helper_message)
        else:
            try:
                completed = subprocess.run(
                    [helper],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=5,
                    check=False,
                )
                if completed.returncode != 0:
                    helper_message = (
                        f"AudioSessions helper exited with code {completed.returncode}"
                    )
                    logger.warning(helper_message)
                else:
                    helper_ok = True
                    source = "helper"
                    active_pids = set()
                    for token in (completed.stdout or "").split():
                        try:
                            active_pids.add(int(token))
                        except ValueError:
                            continue
                    for pid in active_pids:
                        name = name_by_pid.get(pid)
                        if not name:
                            continue
                        if name.lower() in SystemAudioCapture._NOISE_PROCESS_NAMES:
                            continue
                        live[pid] = name
                        SystemAudioCapture._process_seen[pid] = (name, now)
            except Exception as exc:
                helper_message = f"list_audio_processes helper failed: {exc}"
                logger.warning(helper_message)

        # Soft cache: keep apps that were playing recently so the dropdown
        # does not empty the moment Zoom/Chrome pauses audio.
        stale = []
        for pid, (name, seen_at) in list(SystemAudioCapture._process_seen.items()):
            if now - seen_at > SystemAudioCapture._PROCESS_TTL_SEC:
                stale.append(pid)
                continue
            if pid not in live:
                if not psutil.pid_exists(pid):
                    stale.append(pid)
                    continue
                live[pid] = name
                if source == "none":
                    source = "cache"
        for pid in stale:
            SystemAudioCapture._process_seen.pop(pid, None)

        if not live and not helper_ok:
            # Degraded mode: show known media/meeting apps that are running.
            for pid, name in name_by_pid.items():
                if name.lower() in SystemAudioCapture._FALLBACK_APP_NAMES:
                    live[pid] = name
            if live:
                source = "fallback"
                if not helper_message:
                    helper_message = "Using running-app fallback (WASAPI session helper unavailable)."

        r = [(name, pid) for pid, name in live.items()]
        r.sort(key=lambda item: item[0].lower())
        SystemAudioCapture._helper_ok = helper_ok
        SystemAudioCapture._helper_message = helper_message
        SystemAudioCapture._list_source = source
        return {
            "processes": [{"name": name, "pid": pid} for name, pid in r],
            "helper_ok": helper_ok,
            "source": source,
            "message": helper_message,
        }

    @staticmethod
    def list_audio_processes() -> List[tuple]:
        info = SystemAudioCapture.list_audio_processes_info()
        return [(item["name"], item["pid"]) for item in info["processes"]]

def decode_aligned_stereo_pcm16(raw: bytes):
    """Decode 4-byte aligned stereo PCM16LE bytes to mono float32 and return consumed byte count."""
    usable = len(raw) - (len(raw) % 4)
    if usable <= 0:
        return np.zeros(0, dtype=np.float32), 0
    samples = np.frombuffer(raw[:usable], dtype="<i2").reshape(-1, 2).mean(axis=1) / 32768.0
    return samples.astype(np.float32), usable


class ProcessAudioCapture:
    def __init__(self, process_id, sample_rate=16000, mode="includetree"):
        if mode not in ("includetree", "excludetree"):
            raise ValueError(f"Unsupported process capture mode: {mode!r}")
        if isinstance(process_id, bool):
            raise ValueError("Invalid process_id for ProcessAudioCapture")
        if isinstance(process_id, str):
            if not process_id.isdecimal() or len(process_id) > 10:
                raise ValueError("Invalid process_id for ProcessAudioCapture")
            normalized_pid = int(process_id)
        elif isinstance(process_id, int):
            normalized_pid = process_id
        else:
            raise ValueError("Invalid process_id for ProcessAudioCapture")
        if not (0 < normalized_pid < 2**32):
            raise ValueError("Invalid process_id for ProcessAudioCapture")
        self.process_id = normalized_pid
        self.sample_rate = sample_rate
        self.mode = mode
        self._callbacks = []
        self._running = False
        self._thread = None
        self._ready = threading.Event()
        self._error = None
        self.playback_canceller = None
        self._process = None

    @staticmethod
    def helper_available() -> bool:
        """Return True on Windows when the bundled WASAPI process-loopback helper exists."""
        helper = os.path.join(os.path.dirname(os.path.dirname(__file__)), "native", "bin", "ApplicationLoopback.exe")
        return os.name == "nt" and os.path.exists(helper)

    def add_callback(self, cb):
        self._callbacks.append(cb)

    def remove_callback(self, cb):
        try:
            self._callbacks.remove(cb)
        except ValueError:
            pass

    def start(self):
        # Guard against double-start: if a previous thread is still alive,
        # tear it down before spawning a new subprocess. Without this the
        # second start() would race the first, both spawning their own
        # ApplicationLoopback.exe and writing to the same wav_path.
        if self._thread is not None and self._thread.is_alive():
            self.stop()
        self._ready.clear()
        self._error = None
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=3.0) or self._error:
            self.stop()
            raise RuntimeError(f"Application audio failed to start: {self._error or 'timed out'}")

    def stop(self):
        self._running = False
        proc = self._process
        if proc and proc.poll() is None:
            try:
                # ``terminate`` on Windows maps to TerminateProcess which is
                # instantaneous but does not give the WASAPI loopback helper
                # a chance to release its audio client. Use taskkill /T (no
                # /F) first so any grandchildren shut down cleanly; fall
                # back to a hard kill if the helper is still alive after 1s.
                if os.name == "nt":
                    self._taskkill_tree(proc.pid, force=False)
                    try:
                        proc.wait(timeout=1.0)
                    except Exception:
                        self._taskkill_tree(proc.pid, force=True)
                        try:
                            proc.wait(timeout=1.0)
                        except Exception:
                            pass
                else:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        proc.kill()
            except Exception as e:
                logger.warning(f"ProcessAudioCapture graceful stop failed: {e}")
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

    @staticmethod
    def _taskkill_tree(pid: int, force: bool) -> None:
        """Best-effort tree termination via ``taskkill`` on Windows.

        We avoid pulling in ``psutil`` for this single call to keep the
        runtime light. ``/T`` walks the process tree, ``/F`` skips the
        graceful close path. Errors are intentionally swallowed — the
        caller will fall back to ``proc.kill()`` if anything is still alive.
        """
        if os.name != "nt":
            return
        try:
            args = ["taskkill", "/pid", str(pid), "/T"]
            if force:
                args.append("/F")
            subprocess.run(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=2.0,
            )
        except Exception:
            pass

    def _run(self):
        from core.win_job import attach_process_to_kill_on_close_job, close_job_handle

        temp_dir = None
        wav_path = None
        wav_stream = None
        job_handle = None
        try:
            helper = os.path.join(os.path.dirname(os.path.dirname(__file__)), "native", "bin", "ApplicationLoopback.exe")
            if not os.path.exists(helper):
                raise RuntimeError("Application loopback helper is unavailable")
            # Allocate a private temp directory so the WAV filename is not subject to TOCTOU races.
            temp_dir = tempfile.mkdtemp(prefix="transcribepro_loopback_")
            wav_path = os.path.join(temp_dir, "loopback.wav")
            self._process = subprocess.Popen([helper, str(self.process_id), self.mode, wav_path], creationflags=subprocess.CREATE_NO_WINDOW)
            job_handle = attach_process_to_kill_on_close_job(getattr(self._process, "pid", 0) or 0)
            offset = 44
            # Source rate is read once from the WAV header (bytes 24-27, little-endian uint32).
            source_rate = 0
            self._ready.set()
            while self._running and self._process.poll() is None:
                if wav_stream is None and os.path.exists(wav_path) and os.path.getsize(wav_path) > offset:
                    wav_stream = open(wav_path, "rb")
                if wav_stream is not None:
                    if not source_rate:
                        try:
                            wav_stream.seek(24)
                            _rate_bytes = wav_stream.read(4)
                            if len(_rate_bytes) == 4:
                                source_rate = int.from_bytes(_rate_bytes, byteorder="little", signed=False)
                        except Exception:
                            source_rate = 0
                        if not source_rate:
                            source_rate = 44100  # safe fallback for the common case
                    wav_stream.seek(offset)
                    raw = wav_stream.read()
                    if raw:
                        samples, consumed = decode_aligned_stereo_pcm16(raw)
                        offset += consumed
                        if len(samples):
                            target = max(1, round(len(samples) * self.sample_rate / source_rate))
                            data = np.interp(np.linspace(0, len(samples) - 1, target), np.arange(len(samples)), samples).astype(np.float32)
                            for cb in self._callbacks:
                                cb(data)
                time.sleep(0.03)
            if self._running and self._process and self._process.returncode:
                raise RuntimeError(f"Application loopback helper exited with code {self._process.returncode}")
        except Exception as error:
            self._error = error
            logger.error(f"ProcessAudioCapture error: {error}")
            self._ready.set()
        finally:
            if wav_stream is not None:
                try:
                    wav_stream.close()
                except Exception:
                    pass
            # stop() terminates the helper on another thread. Wait until it
            # releases the WAV handle before attempting to remove the file.
            if self._process and self._process.poll() is None:
                try:
                    self._process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    logger.warning("Application loopback helper still holds its temporary WAV")
            close_job_handle(job_handle)
            if temp_dir and os.path.exists(temp_dir):
                shutil.rmtree(temp_dir, ignore_errors=True)

class MicrophoneCapture:
    def __init__(self, device_id=None, sample_rate=16000, channels=1):
        self.device_id = device_id
        self.sample_rate = sample_rate
        self.channels = channels
        self.uses_virtual_cable = False
        self.filter_system_playback = False
        self._callbacks = []
        self._stream = None

    def add_callback(self, cb):
        self._callbacks.append(cb)

    def remove_callback(self, cb):
        try:
            self._callbacks.remove(cb)
        except ValueError:
            pass

    def input_device(self):
        if self.device_id in (None, "", "default", "mic:default"):
            return None
        try:
            return int(self.device_id)
        except ValueError:
            index = next((i for i, dev in enumerate(sd.query_devices())
                          if dev["name"] == self.device_id and dev["max_input_channels"] > 0), None)
            if MAC_AUDIO and index is None:
                from core.errors import AudioDeviceError
                raise AudioDeviceError(f"Audio input is unavailable: {self.device_id}")
            return index

    @staticmethod
    def is_playback_input(name: str) -> bool:
        return name.casefold().startswith((
            "blackhole ", "cable output", "cable out 16ch", "stereo mix",
            "立体声混音", "mixage stéréo", "what u hear",
        ))

    def start(self):
        if self._stream:
            return
        
        try:
            dev_idx = self.input_device()
            name = ""
            with suppress(sd.PortAudioError):
                name = sd.query_devices(dev_idx, "input")["name"].casefold()
            if MAC_AUDIO:
                self.uses_virtual_cable = name.startswith("blackhole ")
            else:
                self.uses_virtual_cable = (
                    name.startswith(("cable output (", "cable out 16ch ("))
                    and "vb-audio virtual" in name
                )
            if self.filter_system_playback and self.is_playback_input(name):
                raise RuntimeError("Select a physical microphone or choose the playback app as your input.")

            def dispatch(data: np.ndarray):
                for cb in self._callbacks:
                    cb(data)

            if MAC_AUDIO:
                from core.mac_audio_fallback import open_mac_input_stream

                self._stream = open_mac_input_stream(sd, dev_idx, self.sample_rate, self.channels, dispatch)
            else:
                def callback(indata, frames, timing, status):
                    data = indata.mean(axis=1) if self.channels > 1 else indata[:, 0].copy()
                    dispatch(data)

                self._stream = sd.InputStream(
                    device=dev_idx,
                    channels=self.channels,
                    samplerate=self.sample_rate,
                    blocksize=480, # 30ms @ 16kHz
                    dtype=np.float32,
                    callback=callback,
                )
            self._stream.start()
            logger.info("MicrophoneCapture started")
        except Exception as e:
            logger.error(f"MicrophoneCapture error: {e}")
            if self._stream:
                try:
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
            raise RuntimeError(f"Microphone failed to start: {e}") from e

    def stop(self):
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except:
                pass
            self._stream = None
            logger.info("MicrophoneCapture stopped")

    @staticmethod
    def list_devices() -> List[AudioDevice]:
        import sounddevice as sd
        devices = []
        seen = set()
        try:
            for i, dev in enumerate(sd.query_devices()):
                if dev.get('max_input_channels', 0) > 0:
                    name = dev['name']
                    if name not in seen:
                        seen.add(name)
                        devices.append(AudioDevice(
                            id=str(i),
                            name=name,
                            is_input=True,
                            is_loopback=MicrophoneCapture.is_playback_input(name)
                        ))
        except Exception:
            pass
        return devices

class AudioPlayback:
    ECHO_TAIL_SECONDS = 0.6

    def __init__(self, device_id=None, *, role="send", isolated_stream=False):
        self.device_id = device_id
        self.role = role
        self.isolated_stream = bool(isolated_stream)
        self._output_lock = threading.Lock()
        self._aborted = threading.Event()
        self._echo_until = 0.0
        self.uses_virtual_cable = False
        self.on_started = None

    def reset_abort(self):
        self._aborted.clear()

    def volume_percent(self) -> int:
        from config import settings

        if self.role == "preview":
            raw = settings.receive_tts_volume if settings.receive_tts_volume > 0 else (settings.tts_volume or 100)
        else:
            raw = settings.receive_tts_volume if self.role == "receive" else settings.tts_volume
        return max(0, min(100, int(raw)))

    def is_muted(self) -> bool:
        from config import settings

        # Explicit local previews ignore receive_tts_enabled / tts_mute toggles.
        if self.role == "preview":
            return False
        enabled = getattr(settings, "receive_tts_enabled", False) if self.role == "receive" else not settings.tts_mute
        return (not enabled) or self.volume_percent() <= 0

    def blocks_microphone(self):
        return not self.uses_virtual_cable and time.monotonic() < self._echo_until

    def blocks_receive_capture(self) -> bool:
        from config import settings

        if self.blocks_microphone():
            return True
        return (
            self.role == "send"
            and settings.send_monitor_mode == "monitor"
            and time.monotonic() < self._echo_until
        )

    @staticmethod
    def _is_cable_playback(name):
        # Recognize VB-CABLE and SteelSeries GG Sonar virtual audio endpoints.
        from core.receive_playback import is_virtual_cable_output_name

        return is_virtual_cable_output_name(name, False)

    @staticmethod
    def _preferred_cable(devices):
        if MAC_AUDIO:
            return next(((i, device) for i, device in enumerate(devices)
                         if device["name"] == MAC_SEND_DEVICE and device["max_output_channels"] == 2), None)
        hostapis = sd.query_hostapis()
        candidates = [
            (i, d) for i, d in enumerate(devices)
            if d["max_output_channels"] > 0 and AudioPlayback._is_cable_playback(d["name"])
        ]
        return min(candidates, key=lambda pair: (
            hostapis[pair[1]["hostapi"]]["name"] != "Windows WASAPI",
            not pair[1]["name"].casefold().startswith("cable input ("),
        ), default=None)

    @staticmethod
    def list_devices() -> List[AudioDevice]:
        import sounddevice as sd
        devices = sd.query_devices()
        if MAC_AUDIO:
            cable = AudioPlayback._preferred_cable(devices)
            return [AudioDevice(id="vb-cable", name=MAC_SEND_DEVICE, is_input=False)] if cable else []
        outputs = [
            AudioDevice(id=str(index), name=device["name"], is_input=False)
            for index, device in enumerate(devices)
            if device["max_output_channels"] > 0
        ]
        cable = AudioPlayback._preferred_cable(devices)
        if cable is not None:
            outputs.insert(0, AudioDevice(id="vb-cable", name=cable[1]["name"], is_input=False))
        return outputs

    @staticmethod
    def list_receive_devices() -> List[AudioDevice]:
        from core.receive_playback import list_receive_output_devices

        return list_receive_output_devices(sd, MAC_AUDIO, AudioDevice)

    def _thread_start_callback(self, loop):
        on_started = self.on_started
        return (lambda: loop.call_soon_threadsafe(on_started)) if on_started else None

    async def play_async(self, data):
        import asyncio
        from core.errors import VirtualCableUnavailable
        notify = self._thread_start_callback(asyncio.get_running_loop())
        worker = asyncio.create_task(asyncio.to_thread(self._play, data, notify))
        try:
            return await asyncio.shield(worker)
        except sd.PortAudioError as exc:
            if self.device_id == "vb-cable":
                raise VirtualCableUnavailable() from exc
            raise
        except asyncio.CancelledError:
            self.abort()
            await asyncio.gather(worker, return_exceptions=True)
            raise

    async def play_pcm_async(self, frames, sample_rate):
        import asyncio
        from contextlib import aclosing, suppress
        from core.errors import VirtualCableUnavailable

        loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=8)

        async def receive_frames():
            try:
                async with aclosing(frames):
                    async for samples in frames:
                        await queue.put(samples)
            except Exception as exc:
                await queue.put(exc)
            else:
                await queue.put(None)

        producer = asyncio.create_task(receive_frames())
        worker = asyncio.create_task(asyncio.to_thread(
            self._play_pcm, loop, queue, sample_rate, self._thread_start_callback(loop),
        ))
        try:
            return await asyncio.shield(worker)
        except sd.PortAudioError as exc:
            if self.device_id == "vb-cable":
                raise VirtualCableUnavailable() from exc
            raise
        except asyncio.CancelledError:
            self.abort()
            producer.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            raise
        finally:
            producer.cancel()
            with suppress(asyncio.CancelledError):
                await producer

    def _play_pcm(self, loop, queue, sample_rate, notify_started=None):
        import asyncio
        from concurrent.futures import TimeoutError as FutureTimeout
        from config import settings

        def enabled():
            return not self._aborted.is_set() and not self.is_muted()

        def next_block():
            future = asyncio.run_coroutine_threadsafe(queue.get(), loop)
            try:
                while enabled():
                    try:
                        block = future.result(timeout=0.05)
                    except FutureTimeout:
                        continue
                    if isinstance(block, Exception):
                        raise block
                    return block
            finally:
                future.cancel()

        samples = next_block()
        if samples is None:
            return False
        if os.name == "nt":
            import pythoncom
            pythoncom.CoInitialize()
        try:
            device, extra = self._device_options()
            with self._output_lock:
                if not enabled():
                    return False
                if MAC_AUDIO:
                    from core.mac_audio_fallback import open_mac_output_stream, resample_mono_float32

                    stream, out_rate, out_ch = open_mac_output_stream(sd, device, None, sample_rate, extra)
                else:
                    out_rate, out_ch = sample_rate, 1
                    stream = sd.OutputStream(
                        samplerate=sample_rate, channels=1, dtype="float32",
                        device=device, extra_settings=extra,
                    )
                self._echo_until = float("inf")
                monitor_sink = None
                completed_cleanly = False
                if self.role == "send" and self.uses_virtual_cable:
                    from core.send_monitor import maybe_open_send_monitor, maybe_play_send_chime

                    monitor_sink = maybe_open_send_monitor(sd, out_rate, out_ch, MAC_AUDIO)
                try:
                    stream.start()
                    receive_canceller = None
                    if self.role == "receive":
                        receive_canceller = get_receive_playback_canceller()
                    while samples is not None and enabled():
                        gain = self.volume_percent() / 100
                        out_samples = samples * gain
                        if MAC_AUDIO and out_rate != sample_rate:
                            out_samples = resample_mono_float32(out_samples, sample_rate, out_rate)
                        if receive_canceller is not None:
                            receive_canceller.push_playback(out_samples, out_rate)
                        if out_ch > 1:
                            frame_block = np.repeat(out_samples.reshape(-1, 1), out_ch, axis=1)
                        else:
                            frame_block = out_samples.reshape(-1, 1)
                        stream.write(frame_block)
                        if monitor_sink is not None:
                            monitor_sink.push(frame_block)
                        if notify_started:
                            notify_started()
                            notify_started = None
                        try:
                            samples = next_block()
                        except Exception as exc:
                            # Replaying the whole sentence here would repeat the part already heard.
                            raise RuntimeError(f"Speech streaming interrupted: {exc}") from exc
                    if not enabled():
                        return False
                    stream.stop()
                    completed_cleanly = True
                    return True
                finally:
                    if monitor_sink is not None:
                        monitor_sink.close(abort=not completed_cleanly)
                    if completed_cleanly and self.role == "send" and self.uses_virtual_cable:
                        from core.send_monitor import maybe_play_send_chime

                        maybe_play_send_chime(sd, MAC_AUDIO)
                    try:
                        if stream.active:
                            stream.abort()
                    finally:
                        try:
                            stream.close()
                        finally:
                            self._echo_until = time.monotonic() + self.ECHO_TAIL_SECONDS
        finally:
            if os.name == "nt":
                pythoncom.CoUninitialize()

    def check_device(self):
        from core.errors import AudioDeviceError, VirtualCableUnavailable

        try:
            device = self.device_id
            if self.role in ("receive", "preview"):
                from core.receive_playback import resolve_receive_output_device

                device, info = resolve_receive_output_device(sd, device, MAC_AUDIO)
                self.uses_virtual_cable = False
                return device, info
            if MAC_AUDIO:
                self.device_id = "vb-cable"
                cable = self._preferred_cable(sd.query_devices())
                if cable is None:
                    raise VirtualCableUnavailable()
                self.uses_virtual_cable = True
                return cable
            if device in (None, "", "default", "vb-cable"):
                cable = self._preferred_cable(sd.query_devices())
                if cable is not None:
                    self.device_id = "vb-cable"
                    self.uses_virtual_cable = True
                    return cable
                if device == "vb-cable":
                    raise VirtualCableUnavailable()
                device = None
            elif device == "system":
                device = None
            else:
                device = int(device)
            info = sd.query_devices(device, "output")
            self.uses_virtual_cable = self._is_cable_playback(info.get("name", ""))
            return device, info
        except (TypeError, ValueError, sd.PortAudioError) as exc:
            if self.device_id == "vb-cable":
                raise VirtualCableUnavailable() from exc
            raise AudioDeviceError("Playback device unavailable. Select an available output on the voice output page.") from exc

    def check_microphone_route(self, microphone):
        if self.uses_virtual_cable:
            name = sd.query_devices(microphone.input_device(), "input")["name"].casefold()
            if MAC_AUDIO and name.startswith("blackhole "):
                from core.errors import AudioDeviceError
                raise AudioDeviceError("Select your physical microphone in TranscribePro. BlackHole 2ch is the microphone input for the call app.")
            if name.startswith("cable output"):
                from core.errors import AudioDeviceError

                raise AudioDeviceError("Select your physical microphone in TranscribePro. CABLE Output is the microphone input for the call app.")

    def abort(self):
        self._aborted.set()

    def _device_options(self):
        device, info = self.check_device()
        host = sd.query_hostapis(info["hostapi"])["name"]
        if MAC_AUDIO:
            extra = sd.CoreAudioSettings()
        else:
            extra = sd.WasapiSettings(auto_convert=True) if host == "Windows WASAPI" else None
        return device, extra

    def _play(self, data, notify_started=None):
        import io
        import sounddevice as sd
        import soundfile as sf
        from config import settings
        if self.is_muted():
            return False
        if os.name == "nt":
            import pythoncom
            pythoncom.CoInitialize()
        try:
            samples, sample_rate = sf.read(io.BytesIO(data), dtype="float32")
            device, extra = self._device_options()
            samples = samples * (self.volume_percent() / 100)
            with self._output_lock:
                if self._aborted.is_set() or self.is_muted():
                    return False
                self._echo_until = float("inf")
                if self.role == "send" and self.uses_virtual_cable:
                    from core.send_monitor import maybe_play_send_chime, play_send_monitor_buffer_async

                    play_send_monitor_buffer_async(sd, samples, sample_rate, MAC_AUDIO, self._aborted)
                try:
                    if MAC_AUDIO:
                        from core.mac_audio_fallback import play_mac_audio_buffer

                        completed = play_mac_audio_buffer(
                            sd, samples, sample_rate, device, extra, self._aborted, notify_started
                        )
                    elif self.role in ("receive", "preview") or self.isolated_stream:
                        from core.receive_playback import play_output_stream_buffer

                        on_chunk = None
                        if self.role == "receive":
                            on_chunk = get_receive_playback_canceller().push_playback
                        completed = play_output_stream_buffer(
                            sd, samples, sample_rate, device, extra, self._aborted, notify_started,
                            on_chunk_written=on_chunk,
                        )
                    else:
                        sd.play(samples, sample_rate, device=device, extra_settings=extra)
                        if notify_started:
                            notify_started()
                        stream = sd.get_stream()
                        completed = True
                        while stream.active:
                            if self._aborted.wait(0.03):
                                stream.abort()
                                stream.close()
                                completed = False
                                break
                        if completed:
                            sd.wait()
                            completed = not self._aborted.is_set()
                    if completed and self.role == "send" and self.uses_virtual_cable:
                        from core.send_monitor import maybe_play_send_chime

                        maybe_play_send_chime(sd, MAC_AUDIO)
                    return completed
                finally:
                    self._echo_until = time.monotonic() + self.ECHO_TAIL_SECONDS
        finally:
            if os.name == "nt":
                pythoncom.CoUninitialize()


class VirtualMicrophoneOutput:
    def __init__(self, **kw):
        pass
    def is_available(self):
        return False
    async def play_async(self, data, **kw):
        pass
