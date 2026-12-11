# -*- coding: utf-8 -*-
"""Микрофон с лёгким шумодавом для голосового ответа.

Пишем 16 кГц mono float32. Обработка: убираем постоянную составляющую,
срезаем низкие частоты (гул, ветер) и мягко приглушаем тишину, чтобы
Whisper не цеплял фоновый шум.
"""

from __future__ import annotations

import audioop
import math
import threading

import numpy as np
import sounddevice as sd

TARGET_RATE = 16000
HIGHPASS_HZ = 80.0


def list_input_devices() -> list[tuple[str, str]]:
    """Список микрофонов (label, подсказка) — по одному на устройство."""
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:
        return []
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    for index, info in enumerate(devices):
        if int(info["max_input_channels"]) < 1:
            continue
        name = str(info["name"]).strip()
        host = str(hostapis[int(info["hostapi"])]["name"])
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        label = f"{name} ({host.replace('Windows ', '')})"
        items.append((label, name))
    return items


class Microphone:
    def __init__(self, device_hint: str | None = None, log=print):
        self.device_hint = device_hint
        self.log = log
        self.device_name = ""
        self.level = 0.0
        self._stream = None
        self._rate = 48000
        self._channels = 1
        self._resample_state = None
        self._chunks: list[np.ndarray] = []
        self._lock = threading.Lock()
        self._recording = False
        self._floor = 0.003
        self._gain = 1.0
        self._hp_prev_in = 0.0
        self._hp_prev_out = 0.0

    # ------------------------------------------------------------------
    def _find_device(self):
        hint = (self.device_hint or "").strip().lower()
        if not hint:
            return sd.query_devices(kind="input")
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        candidates = []
        for index, info in enumerate(devices):
            if int(info["max_input_channels"]) < 1:
                continue
            name = str(info["name"]).lower()
            host = str(hostapis[int(info["hostapi"])]["name"]).lower()
            if hint not in name:
                continue
            score = 10 if "wasapi" in host else 0
            candidates.append((score, index, info))
        if not candidates:
            self.log(f"Микрофон «{self.device_hint}» не найден — беру по умолчанию.")
            return sd.query_devices(kind="input")
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][2]

    def start(self) -> None:
        info = self._find_device()
        self.device_name = str(info["name"])
        self._rate = int(info["default_samplerate"])
        self._channels = max(1, int(info["max_input_channels"]))
        self._resample_state = None
        self._floor = 0.003
        self._gain = 1.0
        self._hp_prev_in = 0.0
        self._hp_prev_out = 0.0
        with self._lock:
            self._chunks = []
        self._recording = True
        block = max(160, int(self._rate * 0.05))
        self._stream = sd.InputStream(
            device=int(info["index"]),
            channels=self._channels,
            samplerate=self._rate,
            dtype="float32",
            blocksize=block,
            callback=self._callback,
        )
        self._stream.start()
        self.log(f"Микрофон: {self.device_name} ({self._rate} Гц)")

    def stop(self) -> np.ndarray:
        self._recording = False
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        finally:
            self._stream = None
        with self._lock:
            chunks = self._chunks
            self._chunks = []
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        audio = np.concatenate(chunks).astype(np.float32, copy=False)
        if self._rate != TARGET_RATE and len(audio):
            pcm16 = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
            converted, _ = audioop.ratecv(
                pcm16, 2, 1, self._rate, TARGET_RATE, None
            )
            audio = np.frombuffer(converted, dtype=np.int16).astype(np.float32) / 32768.0
        return audio.astype(np.float32, copy=False)

    # ------------------------------------------------------------------
    def _callback(self, indata, frames, time_info, status) -> None:
        if not self._recording or indata is None or not len(indata):
            return
        try:
            samples = np.asarray(indata, dtype=np.float32)
            if samples.ndim > 1:
                samples = samples.mean(axis=1)
            samples = self._clean(samples)
            if self._recording:
                with self._lock:
                    self._chunks.append(samples.copy())
        except Exception as exc:  # noqa: BLE001
            self.log(f"Микрофон: {exc}")

    def _clean(self, samples: np.ndarray) -> np.ndarray:
        samples = samples - float(samples.mean())
        # однополюсный ФВЧ: y[n] = a*(y[n-1] + x[n] - x[n-1])
        a = math.exp(-2.0 * math.pi * HIGHPASS_HZ / self._rate)
        out = np.empty_like(samples)
        prev_in = self._hp_prev_in
        prev_out = self._hp_prev_out
        for i in range(len(samples)):
            value = samples[i]
            prev_out = a * (prev_out + value - prev_in)
            prev_in = value
            out[i] = prev_out
        self._hp_prev_in = prev_in
        self._hp_prev_out = prev_out

        rms = float(np.sqrt(np.mean(out * out))) if len(out) else 0.0
        self.level = rms
        if rms < self._floor * 1.6:
            self._floor = max(0.0012, self._floor * 0.99 + rms * 0.01)
        if rms > self._floor * 2.5:
            target = 1.0
        elif rms > self._floor * 1.6:
            target = 0.55
        else:
            target = 0.18
        self._gain = self._gain * 0.75 + target * 0.25
        return np.clip(out * self._gain, -1.0, 1.0)
