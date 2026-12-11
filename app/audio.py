# -*- coding: utf-8 -*-
"""Захват системного звука через WASAPI loopback (pyaudiowpatch)."""

from __future__ import annotations

import audioop
import threading

import numpy as np
import pyaudiowpatch as pyaudio

TARGET_RATE = 16000


class LoopbackCapture:
    """Пишет то, что звучит в выбранном устройстве вывода.

    device_hint — часть имени устройства (например, "Headphones" или
    "fifine - Chat"). None — устройство вывода по умолчанию.
    """

    def __init__(self, on_audio, device_hint: str | None = None, log=print):
        self.on_audio = on_audio
        self.device_hint = device_hint
        self.log = log
        self.device_name = ""
        self._pa = None
        self._stream = None
        self._resample_state = None
        self._rate = 48000
        self._channels = 2

    def _find_device(self):
        pa = self._pa
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        hint = (self.device_hint or "").strip().lower()
        if hint:
            for i in range(pa.get_device_count()):
                info = pa.get_device_info_by_index(i)
                name = info["name"]
                if info["hostApi"] != wasapi["index"] or info["maxInputChannels"] < 1:
                    continue
                if "[loopback]" in name.lower() and hint in name.lower():
                    return info
            self.log(f"Устройство «{self.device_hint}» не найдено — беру вывод по умолчанию.")
        return pa.get_default_wasapi_loopback()

    def start(self) -> None:
        self._pa = pyaudio.PyAudio()
        device = self._find_device()
        self.device_name = device["name"]
        self._rate = int(device["defaultSampleRate"])
        self._channels = max(1, int(device["maxInputChannels"]))
        self._resample_state = None
        self.log(f"Захват звука: {self.device_name} ({self._rate} Гц, {self._channels} кан.)")
        block = max(256, int(self._rate * 0.1))
        self._stream = self._pa.open(
            format=pyaudio.paFloat32,
            channels=self._channels,
            rate=self._rate,
            input=True,
            input_device_index=device["index"],
            frames_per_buffer=block,
            stream_callback=self._callback,
        )
        self._stream.start_stream()

    def _callback(self, in_data, frame_count, time_info, status):
        if in_data:
            try:
                self.on_audio(self._convert(in_data))
            except Exception as exc:  # noqa: BLE001
                self.log(f"Ошибка обработки звука: {exc}")
        return (None, pyaudio.paContinue)

    def _convert(self, in_data: bytes) -> np.ndarray:
        samples = np.frombuffer(in_data, dtype=np.float32)
        if self._channels > 1:
            samples = samples.reshape(-1, self._channels).mean(axis=1)
        samples = np.clip(samples, -1.0, 1.0)
        if self._rate == TARGET_RATE:
            return samples.astype(np.float32)
        pcm16 = (samples * 32767.0).astype(np.int16).tobytes()
        converted, self._resample_state = audioop.ratecv(
            pcm16, 2, 1, self._rate, TARGET_RATE, self._resample_state
        )
        return np.frombuffer(converted, dtype=np.int16).astype(np.float32) / 32768.0

    def stop(self) -> None:
        try:
            if self._stream is not None:
                self._stream.stop_stream()
                self._stream.close()
        finally:
            self._stream = None
            if self._pa is not None:
                self._pa.terminate()
                self._pa = None


def list_loopback_devices() -> list[tuple[str, str]]:
    """Список устройств вывода, доступных для захвата (label, подсказка)."""
    pa = pyaudio.PyAudio()
    items: list[tuple[str, str]] = []
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        seen = set()
        for index in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(index)
            name = str(info["name"])
            if info["hostApi"] != wasapi["index"] or info["maxInputChannels"] < 1:
                continue
            if "[loopback]" not in name.lower():
                continue
            clean = name.lower().replace("[loopback]", "").replace("  ", " ").strip()
            hint = clean.title() if clean.islower() else clean
            key = hint.lower()
            if key in seen:
                continue
            seen.add(key)
            items.append((hint, hint))
    finally:
        pa.terminate()
    return items
