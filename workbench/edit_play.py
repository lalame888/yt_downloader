"""剪輯預覽：用正常速度播放畫面和聲音。"""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from pathlib import Path

_RATE = 44100
_CHANNELS = 2
_SAMPLE_WIDTH = 2
_BLOCK_ALIGN = _CHANNELS * _SAMPLE_WIDTH
_CHUNK_FRAMES = 2205  # 50 ms
_WAVE_MAPPER = 0xFFFFFFFF
_TIME_SAMPLES = 0x0002
_WHDR_DONE = 0x00000001


class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


class _MMTIME(ctypes.Structure):
    _fields_ = [
        ("wType", wintypes.UINT),
        ("sample", wintypes.DWORD),
        ("cb", wintypes.DWORD),
        ("midi", wintypes.DWORD),
    ]


def _pcm_bytes(frame) -> bytes:
    import numpy as np

    arr = frame.to_ndarray()
    if arr.ndim == 2 and arr.shape[0] == _CHANNELS:
        packed = np.ascontiguousarray(arr.T.reshape(-1))
    else:
        packed = np.ascontiguousarray(arr.reshape(-1))
    if packed.dtype != np.int16:
        packed = packed.astype(np.int16)
    return packed.tobytes()


class PreviewPlayer:
    """背景解碼影片和聲音，播放時維持正常速度。"""

    def __init__(self, media: Path, has_video: bool, has_audio: bool):
        self.media = Path(media)
        self.has_video = bool(has_video)
        self.has_audio = bool(has_audio)
        self._lock = threading.Lock()
        self._closed = False
        self._playing = False
        self._position = 0.0
        self._play_origin = 0.0
        self._play_started = 0.0
        self._frame = None
        self._frame_serial = 0
        self._video_thread: threading.Thread | None = None
        self._audio_thread: threading.Thread | None = None
        self._stop_play = threading.Event()
        self._video = None
        self._audio = None
        self._video_stream = None
        self._audio_stream = None
        self._resampler = None
        self._wave = None
        self._wave_headers: list[tuple[_WAVEHDR, ctypes.Array]] = []
        self._audio_bytes_written = 0
        self._winmm = ctypes.windll.winmm
        self.available = False
        self.error = ""

    def open(self) -> bool:
        try:
            import av
        except ImportError:
            self.error = "尚未安裝 av，無法用正常速度播放。"
            return False
        try:
            if self.has_video:
                self._video = av.open(str(self.media))
                self._video_stream = self._video.streams.video[0]
                self._video_stream.thread_type = "AUTO"
            if self.has_audio:
                self._audio = av.open(str(self.media))
                self._audio_stream = self._audio.streams.audio[0]
                self._audio_stream.thread_type = "AUTO"
                self._resampler = av.audio.resampler.AudioResampler(
                    format="s16", layout="stereo", rate=_RATE,
                )
                self._open_wave()
            self.available = True
            self.seek(0.0)
            return True
        except Exception as exc:
            self.error = str(exc).strip() or "無法開啟預覽播放。"
            self.close()
            return False

    def close(self) -> None:
        self._closed = True
        self.pause()
        self._close_wave()
        for container in (self._video, self._audio):
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass
        self._video = None
        self._audio = None
        self.available = False

    def seek(self, stamp: float) -> None:
        was_playing = self._playing
        self.pause()
        stamp = max(0.0, float(stamp))
        with self._lock:
            self._position = stamp
        self._seek_media(stamp)
        if was_playing:
            self.play()

    def play(self) -> None:
        if self._closed or self._playing or not self.available:
            return
        stamp = self.position()
        self._seek_media(stamp)
        self._play_origin = stamp
        self._play_started = time.monotonic()
        self._playing = True
        self._stop_play.clear()
        if self.has_audio and self._wave is not None:
            self._winmm.waveOutRestart(self._wave)
            self._audio_thread = threading.Thread(target=self._audio_loop, daemon=True)
            self._audio_thread.start()
        if self.has_video:
            self._video_thread = threading.Thread(target=self._video_loop, daemon=True)
            self._video_thread.start()

    def pause(self) -> None:
        stamp = self.position()
        self._playing = False
        self._stop_play.set()
        if self._wave is not None:
            try:
                self._winmm.waveOutPause(self._wave)
            except Exception:
                pass
        for thread in (self._video_thread, self._audio_thread):
            if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=0.6)
        self._video_thread = None
        self._audio_thread = None
        with self._lock:
            self._position = stamp

    def position(self) -> float:
        if self._playing and self.has_audio and self._wave is not None:
            stamp = self._play_origin + self._wave_seconds()
            with self._lock:
                self._position = stamp
            return stamp
        if self._playing:
            stamp = self._wall_position()
            with self._lock:
                self._position = stamp
            return stamp
        with self._lock:
            return self._position

    def frame(self):
        with self._lock:
            return self._frame, self._frame_serial

    def _wall_position(self) -> float:
        if not self._playing:
            with self._lock:
                return self._position
        return self._play_origin + (time.monotonic() - self._play_started)

    def _seek_media(self, stamp: float) -> None:
        if self._video is not None and self._video_stream is not None:
            self._seek_stream(self._video, self._video_stream, stamp)
            self._decode_still(stamp)
        if self._audio is not None and self._audio_stream is not None:
            self._seek_stream(self._audio, self._audio_stream, stamp)
            self._reset_wave()

    def _seek_stream(self, container, stream, stamp: float) -> None:
        target = int(stamp / float(stream.time_base))
        container.seek(target, stream=stream, backward=True, any_frame=False)

    def _decode_still(self, stamp: float) -> None:
        if self._video is None or self._video_stream is None:
            return
        chosen = None
        try:
            for frame in self._video.decode(self._video_stream):
                current = float(frame.time or 0.0)
                chosen = frame
                if current + 0.001 >= stamp:
                    break
        except Exception:
            chosen = None
        if chosen is not None:
            self._store_frame(chosen)

    def _store_frame(self, frame) -> None:
        image = frame.to_ndarray(format="rgb24")
        with self._lock:
            self._frame = image
            self._frame_serial += 1
            if frame.time is not None and not self._playing:
                self._position = float(frame.time)

    def _video_loop(self) -> None:
        if self._video is None or self._video_stream is None:
            return
        try:
            for frame in self._video.decode(self._video_stream):
                if self._stop_play.is_set() or self._closed:
                    return
                stamp = float(frame.time or 0.0)
                while not self._stop_play.is_set():
                    clock = self.position()
                    if stamp <= clock + 0.02:
                        break
                    time.sleep(0.005)
                if self._stop_play.is_set():
                    return
                if stamp + 0.08 < self.position():
                    continue
                self._store_frame(frame)
        except Exception:
            return

    def _audio_loop(self) -> None:
        if self._audio is None or self._audio_stream is None or self._resampler is None:
            return
        pending = bytearray()
        try:
            for frame in self._audio.decode(self._audio_stream):
                if self._stop_play.is_set() or self._closed:
                    return
                for converted in self._resampler.resample(frame):
                    pending.extend(_pcm_bytes(converted))
                    chunk = _CHUNK_FRAMES * _BLOCK_ALIGN
                    while len(pending) >= chunk:
                        if self._stop_play.is_set():
                            return
                        self._wait_wave_slot()
                        self._write_wave(bytes(pending[:chunk]))
                        del pending[:chunk]
            if pending and not self._stop_play.is_set():
                self._wait_wave_slot()
                self._write_wave(bytes(pending))
        except Exception:
            return

    def _open_wave(self) -> None:
        fmt = _WAVEFORMATEX(1, _CHANNELS, _RATE, _RATE * _BLOCK_ALIGN, _BLOCK_ALIGN, 16, 0)
        handle = wintypes.HANDLE()
        err = self._winmm.waveOutOpen(ctypes.byref(handle), _WAVE_MAPPER, ctypes.byref(fmt), 0, 0, 0)
        if err != 0:
            raise RuntimeError("無法開啟播放聲音的裝置。")
        self._wave = handle

    def _close_wave(self) -> None:
        if self._wave is None:
            return
        try:
            self._winmm.waveOutReset(self._wave)
        except Exception:
            pass
        self._release_wave_headers(force=True)
        try:
            self._winmm.waveOutClose(self._wave)
        except Exception:
            pass
        self._wave = None

    def _reset_wave(self) -> None:
        if self._wave is None:
            return
        self._winmm.waveOutReset(self._wave)
        self._release_wave_headers(force=True)
        self._audio_bytes_written = 0

    def _write_wave(self, pcm: bytes) -> None:
        if self._wave is None or not pcm:
            return
        buf = ctypes.create_string_buffer(pcm)
        header = _WAVEHDR()
        header.lpData = ctypes.cast(buf, ctypes.c_void_p)
        header.dwBufferLength = len(pcm)
        self._winmm.waveOutPrepareHeader(self._wave, ctypes.byref(header), ctypes.sizeof(header))
        self._winmm.waveOutWrite(self._wave, ctypes.byref(header), ctypes.sizeof(header))
        self._wave_headers.append((header, buf))
        self._audio_bytes_written += len(pcm)

    def _wait_wave_slot(self) -> None:
        while not self._stop_play.is_set():
            self._release_wave_headers()
            queued = sum(1 for header, _buf in self._wave_headers if not (header.dwFlags & _WHDR_DONE))
            if queued < 6:
                return
            time.sleep(0.01)

    def _release_wave_headers(self, force: bool = False) -> None:
        kept: list[tuple[_WAVEHDR, ctypes.Array]] = []
        for header, buf in self._wave_headers:
            if force or (header.dwFlags & _WHDR_DONE):
                try:
                    self._winmm.waveOutUnprepareHeader(self._wave, ctypes.byref(header), ctypes.sizeof(header))
                except Exception:
                    pass
            else:
                kept.append((header, buf))
        self._wave_headers = kept

    def _wave_seconds(self) -> float:
        if self._wave is None:
            return 0.0
        stamp = _MMTIME()
        stamp.wType = _TIME_SAMPLES
        err = self._winmm.waveOutGetPosition(self._wave, ctypes.byref(stamp), ctypes.sizeof(stamp))
        if err != 0:
            return max(0.0, self._audio_bytes_written / (_RATE * _BLOCK_ALIGN))
        return max(0.0, float(stamp.sample) / _RATE)
