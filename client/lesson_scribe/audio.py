"""Windows microphone / WASAPI playback capture, without a recognition dependency.

Create a Recorder on the application's recording thread and call run().  Request
shutdown with the supplied threading.Event.  Callbacks run on that same worker;
on_chunk should enqueue the chunk and return immediately, never transcribe it.
No recording starts on import or during device discovery.
"""
from __future__ import annotations

import audioop
from array import array
import logging
import queue
import sys
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)
LOCAL_CHUNK_OVERLAP_SECONDS = 2.0


@dataclass(frozen=True)
class AudioDevice:
    index: int
    name: str
    rate: int
    channels: int
    is_default: bool = False


@dataclass(frozen=True)
class AudioChunk:
    path: Path
    start: float
    end: float
    commit_start: float
    final: bool = False


def _device(info: dict, default_index: int) -> AudioDevice:
    return AudioDevice(
        index=int(info["index"]),
        name=str(info["name"]),
        rate=int(round(info["defaultSampleRate"])),
        channels=int(info["maxInputChannels"]),
        is_default=int(info["index"]) == default_index,
    )


def discover_devices(source: str) -> List[AudioDevice]:
    """Return available input devices, with the current default sorted first.

    ``microphone`` lists WASAPI microphones when available, otherwise other
    non-loopback inputs. ``loopback`` lists playback-monitor input devices.
    """
    if source not in ("microphone", "loopback"):
        raise ValueError("source must be microphone or loopback")
    import pyaudiowpatch as pyaudio

    with pyaudio.PyAudio() as manager:
        default_index = -1
        if source == "loopback":
            try:
                default_index = int(manager.get_default_wasapi_loopback()["index"])
            except (OSError, ValueError, KeyError):
                logger.info("No default WASAPI playback monitor", exc_info=True)
            infos = list(manager.get_loopback_device_info_generator())
        else:
            infos = [
                info for info in manager.get_device_info_generator()
                if int(info["maxInputChannels"]) > 0 and not info.get("isLoopbackDevice", False)
            ]
            try:
                wasapi = manager.get_host_api_info_by_type(pyaudio.paWASAPI)
                preferred = [i for i in infos if int(i["hostApi"]) == int(wasapi["index"])]
                if preferred:
                    infos = preferred
                    default_index = int(wasapi["defaultInputDevice"])
            except (OSError, ValueError, KeyError):
                logger.info("WASAPI microphones unavailable; using other input APIs")
            if default_index < 0:
                try:
                    default_index = int(manager.get_default_input_device_info()["index"])
                except (OSError, ValueError, KeyError):
                    logger.info("No default microphone", exc_info=True)
        devices = [_device(info, default_index) for info in infos if int(info["maxInputChannels"]) > 0]
        return sorted(devices, key=lambda d: (not d.is_default, d.name.casefold(), d.index))


class CaptureError(RuntimeError):
    """Capture stopped because audio could no longer be preserved reliably."""


class AudioHealthMonitor:
    """Sustained PCM-health indicators, independent of transcript decisions.

    Real silence is possible in a classroom. Warnings are suggestions to
    check the source, never a decision to stop recording or discard audio.
    """
    _MESSAGES = {
        "zero": "连续约 3 秒没有有效收音（全零采样），请检查麦克风/静音开关。",
        "weak": "连续约 8 秒收音很弱（低于 -45 dBFS）；若老师正在讲话，请检查距离、音量或设备。",
        "clipping": "持续收音峰值削波，声音可能失真；请适当降低麦克风增益。",
        "healthy": "收音电平已恢复正常范围。",
    }

    def __init__(self, rate, channels):
        self.rate = rate
        self.channels = channels
        self.state = "healthy"
        self.streak = {"zero": 0.0, "weak": 0.0, "clipping": 0.0, "healthy": 0.0}

    def observe(self, data):
        if not data or len(data) % (self.channels * 2):
            return None
        duration = len(data) / (self.rate * self.channels * 2)
        # Count clipping only when the block is near full scale; ordinary
        # quiet/normal blocks avoid the per-sample loop and allocation.
        peak = audioop.max(data, 2)
        clipped = 0.0
        if peak >= 32760:
            samples = array("h")
            samples.frombytes(data)
            if sys.byteorder != "little":
                samples.byteswap()
            clipped = sum(abs(sample) >= 32760 for sample in samples) / len(samples)
        rms = audioop.rms(data, 2)
        flags = {"zero": peak == 0,
                 "weak": rms < 184,  # -45 dBFS for 16-bit PCM
                 "clipping": clipped >= 0.01,
                 "healthy": rms >= 184 and clipped < 0.01}
        for key, present in flags.items():
            self.streak[key] = self.streak[key] + duration if present else 0.0
        thresholds = (("zero", 3.0), ("clipping", 1.0),
                      ("weak", 8.0), ("healthy", 2.0))
        for key, threshold in thresholds:
            if self.streak[key] + 1e-6 >= threshold:
                if key == self.state:
                    return None
                self.state = key
                return self._MESSAGES[key]
        return None


class Recorder:
    def __init__(
        self,
        device: AudioDevice,
        session_dir: Path,
        stop_event: threading.Event,
        on_chunk: Callable[[AudioChunk], None],
        on_level: Optional[Callable[[float], None]] = None,
        chunk_seconds: float = 120.0,
        overlap_seconds: float = 1.0,
        on_health: Optional[Callable[[str], None]] = None,
    ) -> None:
        if device.rate <= 0 or device.channels <= 0:
            raise ValueError("Invalid audio sample rate or channel count")
        if chunk_seconds <= 0 or not 0 <= overlap_seconds < chunk_seconds:
            raise ValueError("Chunk duration must be positive and overlap smaller than chunk")
        self.device = device
        self.session_dir = Path(session_dir)
        self.stop_event = stop_event
        self.on_chunk = on_chunk
        self.on_level = on_level
        self.on_health = on_health
        self.health_monitor = AudioHealthMonitor(device.rate, device.channels) if on_health else None
        self.chunk_seconds = chunk_seconds
        self.overlap_seconds = overlap_seconds
        self.total_frames = 0
        self.owned_audio_paths = []
        self._new_buffer = bytearray()
        self._previous_tail = b""
        self._committed_frames = 0
        self._chunk_number = 0

    def _emit_chunk(self, new_audio: bytes, *, final: bool = False) -> None:
        if not new_audio:
            return
        bytes_per_frame = self.device.channels * 2
        new_frames = len(new_audio) // bytes_per_frame
        overlap_frames = len(self._previous_tail) // bytes_per_frame
        self._chunk_number += 1
        path = self.session_dir / "audio" / ("chunk_%04d.wav" % self._chunk_number)
        with path.open("xb") as raw, wave.open(raw, "wb") as out:
            self.owned_audio_paths.append(path.relative_to(self.session_dir))
            out.setnchannels(self.device.channels)
            out.setsampwidth(2)
            out.setframerate(self.device.rate)
            out.writeframes(self._previous_tail)
            out.writeframes(new_audio)
        start = (self._committed_frames - overlap_frames) / self.device.rate
        commit_start = self._committed_frames / self.device.rate
        self._committed_frames += new_frames
        end = self._committed_frames / self.device.rate
        keep = int(self.overlap_seconds * self.device.rate) * bytes_per_frame
        self._previous_tail = new_audio[-keep:] if keep else b""
        logger.info("Saved audio chunk %s (%.3f–%.3f, new audio from %.3f)", path.name, start, end, commit_start)
        self.on_chunk(AudioChunk(path, start, end, commit_start, final=final))

    def run(self) -> None:
        """Capture until stop_event; flush all accepted audio even on an error.

        Raises capture/open errors to the caller after finalizing WAV headers.
        PortAudio status flags and a saturated capture queue are treated as
        errors so a gap can never silently masquerade as a complete recording.
        """
        import pyaudiowpatch as pyaudio

        (self.session_dir / "audio").mkdir(parents=True, exist_ok=True)
        full_path = self.session_dir / "recording.wav"
        if full_path.exists():
            raise FileExistsError("Recording already exists: %s" % full_path)
        data_queue = queue.Queue(maxsize=100)
        errors = queue.Queue(maxsize=1)
        frame_bytes = self.device.channels * 2
        chunk_bytes = max(1, int(round(self.chunk_seconds * self.device.rate))) * frame_bytes
        input_frames = max(1, self.device.rate // 10)
        stream = None
        manager = pyaudio.PyAudio()
        failure = None

        def report_failure(message: str) -> None:
            try:
                errors.put_nowait(CaptureError(message))
            except queue.Full:
                pass

        def callback(data, frame_count, time_info, status_flags):
            if status_flags:
                report_failure("Audio device reported dropped/late samples (PortAudio flags: %s)" % status_flags)
                return (None, pyaudio.paAbort)
            if data:
                try:
                    data_queue.put_nowait(data)
                except queue.Full:
                    report_failure("Audio capture queue filled; disk or recorder worker is too slow")
                    return (None, pyaudio.paAbort)
            return (None, pyaudio.paContinue)

        def notify_health(message):
            if self.on_health and message:
                try:
                    self.on_health(message)
                except Exception:
                    logger.warning("Could not report audio health; recording continues",
                                   exc_info=True)

        def preserve(data: bytes, out, *, stopping=False) -> None:
            if len(data) % frame_bytes:
                raise CaptureError("Audio device returned an incomplete sample frame")
            # Keep the continuous WAV playable between callbacks as well as on
            # normal close. A killed process cannot run wave's close handler.
            out.writeframes(data)
            raw.flush()
            self.total_frames += len(data) // frame_bytes
            self._new_buffer.extend(data)
            # While draining a stopped stream, keep the last full chunk until
            # we know there is no more audio. It can then be marked final even
            # if the recording happened to end exactly on an interval boundary.
            while len(self._new_buffer) > chunk_bytes or (
                    not stopping and len(self._new_buffer) == chunk_bytes):
                part = bytes(self._new_buffer[:chunk_bytes])
                del self._new_buffer[:chunk_bytes]
                self._emit_chunk(part)
            if self.on_level:
                level = min(1.0, audioop.rms(data, 2) / 32768.0) if data else 0.0
                self.on_level(level)
            if self.health_monitor:
                notify_health(self.health_monitor.observe(data))

        try:
            with full_path.open("xb") as raw, wave.open(raw, "wb") as out:
                self.owned_audio_paths.append(full_path.relative_to(self.session_dir))
                out.setnchannels(self.device.channels)
                out.setsampwidth(2)
                out.setframerate(self.device.rate)
                try:
                    if self.stop_event.is_set():
                        return
                    stream = manager.open(
                        format=pyaudio.paInt16,
                        channels=self.device.channels,
                        rate=self.device.rate,
                        input=True,
                        input_device_index=self.device.index,
                        frames_per_buffer=input_frames,
                        stream_callback=callback,
                        start=False,
                    )
                    logger.info("Capture opening device=%s rate=%s channels=%s", self.device.name, self.device.rate, self.device.channels)
                    stream.start_stream()
                    last_activity_check = last_data_time = time.monotonic()
                    stalled = False
                    while not self.stop_event.is_set():
                        if not errors.empty():
                            raise errors.get_nowait()
                        try:
                            data = data_queue.get(timeout=0.1)
                            last_data_time = time.monotonic()
                            if stalled:
                                notify_health("录音设备已恢复传回音频，正在继续录音。")
                                stalled = False
                            preserve(data, out)
                        except queue.Empty:
                            if not stalled and time.monotonic() - last_data_time >= 3.0:
                                notify_health("录音设备 3 秒没有传回音频，请检查麦克风连接。")
                                stalled = True
                        if time.monotonic() - last_activity_check >= 1.0:
                            if not stream.is_active():
                                if not errors.empty():
                                    raise errors.get_nowait()
                                raise CaptureError("Audio device stopped unexpectedly")
                            last_activity_check = time.monotonic()
                except BaseException as exc:
                    failure = exc
                    logger.exception("Audio capture interrupted; preserving accepted samples")
                finally:
                    # Stop callbacks first, then drain their already accepted data.
                    if stream is not None:
                        try:
                            if stream.is_active():
                                stream.stop_stream()
                        except Exception as exc:
                            logger.exception("Could not stop audio stream cleanly")
                            if failure is None:
                                failure = exc
                        finally:
                            try:
                                stream.close()
                            except Exception as exc:
                                logger.exception("Could not close audio stream cleanly")
                                if failure is None:
                                    failure = exc
                    try:
                        while True:
                            try:
                                preserve(data_queue.get_nowait(), out, stopping=True)
                            except queue.Empty:
                                break
                        if self._new_buffer:
                            self._emit_chunk(bytes(self._new_buffer), final=True)
                            self._new_buffer.clear()
                    except BaseException as exc:
                        logger.exception("Could not finish pending audio chunk")
                        if failure is None:
                            failure = exc
                    if failure is None and not errors.empty():
                        failure = errors.get_nowait()
        finally:
            manager.terminate()
            if self.on_level:
                self.on_level(0.0)
            notify_health("录音已停止。")
            logger.info("Recording closed: %s, duration=%.3fs", full_path, self.total_frames / self.device.rate)
        if failure is not None:
            raise failure
