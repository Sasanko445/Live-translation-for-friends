# -*- coding: utf-8 -*-
"""Непрерывный проход микрофона в выбранное устройство (например,
CABLE Input), чтобы Discord слышал и настоящий голос, и озвучку перевода.
"""

from __future__ import annotations

import audioop
import math
import threading
from collections import deque

import numpy as np
import sounddevice as sd

from .mic import HIGHPASS_HZ
from .tts import find_output_device


class MicPassthrough:
    def __init__(self, mic_hint: str | None, output_hint: str | None, log=print):
        self.mic_hint = mic_hint
        self.output_hint = output_hint
        self.log = log
        self.device_name = ""
        self._input = None
        self._output = None
        self._lock = threading.Lock()
        self._frames: deque[np.ndarray] = deque()
        self._count = 0
        self._in_rate = 48000
        self._out_rate = 48000
        self._channels = 2
        self._resample_state = None
        self._floor = 0.003
        self._gain = 1.0
        self._hp_prev_in = 0.0
        self._hp_prev_out = 0.0
        self.level = 0.0

    # ------------------------------------------------------------------
    def _input_info(self):
        text = (self.mic_hint or "").strip().lower()
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        if not text:
            return sd.query_devices(kind="input")
        candidates = []
        for index, info in enumerate(devices):
            if int(info["max_input_channels"]) < 1:
                continue
            name = str(info["name"]).lower()
            host = str(hostapis[int(info["hostapi"])]["name"]).lower()
            if text not in name:
                continue
            score = 10 if "wasapi" in host else 0
            candidates.append((score, index, info))
        if not candidates:
            return sd.query_devices(kind="input")
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][2]

    def start(self) -> None:
        index = find_output_device(self.output_hint)
        if index is None:
            info = sd.query_devices(kind="output")
        else:
            info = sd.query_devices(index)
        self._out_rate = int(info["default_samplerate"])
        self._channels = max(1, min(2, int(info["max_output_channels"])))
        self.device_name = str(info["name"])

        mic = self._input_info()
        self._in_rate = int(mic["default_samplerate"])
        in_channels = max(1, min(2, int(mic["max_input_channels"])))

        self._resample_state = None
        self._floor = 0.003
        self._gain = 1.0
        self._hp_prev_in = 0.0
        self._hp_prev_out = 0.0
        with self._lock:
            self._frames.clear()
            self._count = 0

        self._output = sd.OutputStream(
            device=int(info["index"]),
            channels=self._channels,
            samplerate=self._out_rate,
            dtype="float32",
            latency="low",
            callback=self._on_output,
        )
        self._output.start()
        self._input = sd.InputStream(
            device=int(mic["index"]),
            channels=in_channels,
            samplerate=self._in_rate,
            dtype="float32",
            latency="low",
            callback=self._on_input,
        )
        self._input.start()
        self.log(
            f"Микрофон в «{self.device_name}»: {mic['name']} "
            f"({self._in_rate} → {self._out_rate} Гц)"
        )

    # ------------------------------------------------------------------
    def _on_input(self, indata, frames, time_info, status) -> None:
        if indata is None or not len(indata):
            return
        try:
            samples = np.asarray(indata, dtype=np.float32)
            if samples.ndim > 1:
                samples = samples.mean(axis=1)
            samples = self._clean(samples)
            if self._in_rate != self._out_rate and len(samples):
                pcm16 = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
                converted, self._resample_state = audioop.ratecv(
                    pcm16, 2, 1, self._in_rate, self._out_rate, self._resample_state
                )
                samples = (
                    np.frombuffer(converted, dtype=np.int16).astype(np.float32) / 32768.0
                )
            if not len(samples):
                return
            limit = int(self._out_rate * 0.4)
            with self._lock:
                self._frames.append(samples)
                self._count += len(samples)
                while self._frames and self._count - len(self._frames[0]) >= limit:
                    self._count -= len(self._frames.popleft())
        except Exception as exc:  # noqa: BLE001
            self.log(f"Микрофон (проход): {exc}")

    def _on_output(self, outdata, frames, time_info, status) -> None:
        output = np.zeros(frames, dtype=np.float32)
        filled = 0
        with self._lock:
            while filled < frames and self._frames:
                block = self._frames[0]
                take = min(frames - filled, len(block))
                output[filled : filled + take] = block[:take]
                filled += take
                if take == len(block):
                    self._frames.popleft()
                else:
                    self._frames[0] = block[take:]
                self._count -= take
        if self._channels > 1:
            outdata[:] = np.repeat(output[:, None], self._channels, axis=1)
        else:
            outdata[:, 0] = output

    # ------------------------------------------------------------------
    def _clean(self, samples: np.ndarray) -> np.ndarray:
        samples = samples - float(samples.mean())
        a = math.exp(-2.0 * math.pi * HIGHPASS_HZ / self._in_rate)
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

    def stop(self) -> None:
        for stream in (self._input, self._output):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass
        self._input = None
        self._output = None
        with self._lock:
            self._frames.clear()
            self._count = 0
