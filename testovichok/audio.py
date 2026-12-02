"""Запись с микрофона, воспроизведение и кодирование в MP3."""
from __future__ import annotations

import threading
import time

import lameenc
import numpy as np
import sounddevice as sd

SAMPLE_RATE = 22050   # для речи хватает с запасом, файл в 2 раза меньше чем 44.1к
CHANNELS = 1


class AudioError(Exception):
    pass


def _input_devices() -> list[tuple[int | None, str, dict]]:
    devices = []
    try:
        for host in sd.query_hostapis():
            index = host["default_input_device"]
            if "WASAPI" in host["name"] and index >= 0:
                devices.append((index, host["name"], sd.query_devices(index, kind="input")))
    except sd.PortAudioError:
        pass
    try:
        devices.append((None, "устройство по умолчанию", sd.query_devices(kind="input")))
    except sd.PortAudioError:
        pass
    return devices


def microphone_choices() -> list[tuple[int, str]]:
    try:
        hosts = sd.query_hostapis()
        return [(index, f"{device['name']} ({hosts[device['hostapi']]['name']})")
                for index, device in enumerate(sd.query_devices())
                if device["max_input_channels"] > 0]
    except sd.PortAudioError:
        return []


def has_microphone() -> bool:
    return bool(_input_devices())


class Recorder:
    """Пишет моно int16 в память. level() — текущая громкость 0..1 для индикатора."""

    def __init__(self) -> None:
        self._chunks: list[np.ndarray] = []
        self._lock = threading.Lock()
        self._stream: sd.InputStream | None = None
        self._level = 0.0
        self._started = 0.0
        self._rate = SAMPLE_RATE
        self.device: int | None = None

    def start(self) -> None:
        self._chunks = []
        self._level = 0.0
        failures = []
        if self.device is None:
            devices = _input_devices()
        else:
            try:
                info = sd.query_devices(self.device, kind="input")
            except (sd.PortAudioError, ValueError) as exc:
                raise AudioError("Выбранный микрофон недоступен. Обновите список устройств.") from exc
            devices = [(self.device, info["name"], info)]
        for device, backend, info in devices:
            native_rate = int(info["default_samplerate"]) or SAMPLE_RATE
            rates = dict.fromkeys((native_rate, SAMPLE_RATE))
            channels = range(1, min(2, info["max_input_channels"]) + 1)
            for rate in rates:
                for count in channels:
                    stream = None
                    try:
                        stream = sd.InputStream(device=device, samplerate=rate, channels=count,
                                                dtype="int16", callback=self._cb)
                        stream.start()
                    except Exception as exc:
                        failures.append(f"{backend}, {rate} Гц, {count} кан.: {exc}")
                        if stream is not None:
                            try:
                                stream.close()
                            except Exception:
                                pass
                        with self._lock:
                            self._chunks.clear()
                        continue
                    self._stream = stream
                    self._rate = rate
                    self._started = time.monotonic()
                    return
        details = "\n".join(failures) or "Windows не вернула доступное устройство ввода."
        raise AudioError(
            "Не удалось начать запись. Проверьте микрофон в параметрах звука Windows "
            "и разрешение на запись для классических приложений.\n\n"
            f"Ошибка устройства:\n{details}")

    def _cb(self, indata, frames, t, status) -> None:  # поток PortAudio
        if status and status.input_overflow:
            pass  # редкие потери кадров на слабых ПК не критичны
        if indata.shape[1] == 1:
            block = indata[:, 0].copy()
        else:
            block = np.mean(indata, axis=1, dtype=np.float32).astype(np.int16)
        with self._lock:
            self._chunks.append(block)
        rms = float(np.sqrt(np.mean((block.astype(np.float32) / 32768.0) ** 2)))
        self._level = min(1.0, rms * 6)

    def stop(self) -> np.ndarray:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None
        with self._lock:
            if not self._chunks:
                return np.zeros(0, dtype=np.int16)
            pcm = np.concatenate(self._chunks)
        return _resample(pcm, self._rate, SAMPLE_RATE)

    @property
    def active(self) -> bool:
        return self._stream is not None

    def elapsed(self) -> float:
        return time.monotonic() - self._started if self.active else 0.0

    def level(self) -> float:
        return self._level


def _resample(pcm: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    if source_rate == target_rate or pcm.size == 0:
        return pcm
    count = max(1, round(pcm.size * target_rate / source_rate))
    source_positions = np.arange(count) * source_rate / target_rate
    return np.interp(source_positions, np.arange(pcm.size), pcm).astype(np.int16)


class Player:
    """Простое воспроизведение записанного буфера."""

    def __init__(self) -> None:
        self._started = 0.0
        self._duration = 0.0
        self._playing = False

    def play(self, pcm: np.ndarray) -> None:
        self.stop()
        if pcm.size == 0:
            return
        try:
            sd.play(pcm, SAMPLE_RATE)
        except Exception:
            try:
                rate = int(sd.query_devices(kind="output")["default_samplerate"])
                sd.play(_resample(pcm, SAMPLE_RATE, rate), rate)
            except Exception as fallback_error:
                raise AudioError("Не удалось воспроизвести запись. Проверьте устройство вывода звука.") from fallback_error
        self._started = time.monotonic()
        self._duration = pcm.size / SAMPLE_RATE
        self._playing = True

    def stop(self) -> None:
        if self._playing:
            try:
                sd.stop()
            except Exception:
                pass
        self._playing = False

    @property
    def playing(self) -> bool:
        if self._playing and self.position() >= self._duration:
            self._playing = False
        return self._playing

    def position(self) -> float:
        return min(self._duration, time.monotonic() - self._started) if self._playing else 0.0

    @property
    def duration(self) -> float:
        return self._duration


def duration_of(pcm: np.ndarray) -> float:
    return pcm.size / SAMPLE_RATE


def encode_mp3(pcm: np.ndarray, bitrate: int = 64) -> bytes:
    enc = lameenc.Encoder()
    enc.set_bit_rate(int(bitrate))
    enc.set_in_sample_rate(SAMPLE_RATE)
    enc.set_channels(CHANNELS)
    enc.set_quality(2)  # 2 = высокое качество, 7 = быстро
    data = enc.encode(pcm.astype(np.int16).tobytes())
    data += enc.flush()
    return bytes(data)


def fmt_time(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 60}:{sec % 60:02d}"
