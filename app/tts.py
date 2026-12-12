# -*- coding: utf-8 -*-
"""Озвучка перевода: Edge TTS (онлайн) + воспроизведение на выбранное
устройство (например, виртуальный микрофон Discord)."""

from __future__ import annotations

import asyncio
import audioop
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

from .audiofile import decode_audio_file

ROOT = Path(__file__).resolve().parent.parent
TEMP = ROOT / "temp"

# PortAudio/sounddevice держит один глобальный поток вывода: параллельные
# sd.play() из разных потоков (например, проверка озвучки + ответ) роняют
# процесс с heap corruption. Все синтез и воспроизведение идут по очереди.
_SYNTH_LOCK = threading.Lock()
_PLAYBACK_LOCK = threading.Lock()
_SPEAK_LOCK = threading.Lock()

DEFAULT_VOICES = {
    "ru": "ru-RU-DmitryNeural",
    "uk": "uk-UA-OstapNeural",
    "en": "en-US-GuyNeural",
    "fr": "fr-FR-HenriNeural",
}

# Голоса, которые можно выбрать в панели (язык → список «подпись, голос»).
VOICE_CHOICES = {
    "ru": [
        ("Дмитрий (муж.)", "ru-RU-DmitryNeural"),
        ("Светлана (жен.)", "ru-RU-SvetlanaNeural"),
    ],
    "uk": [
        ("Остап (муж.)", "uk-UA-OstapNeural"),
        ("Полина (жен.)", "uk-UA-PolinaNeural"),
    ],
    "en": [
        ("Guy (муж.)", "en-US-GuyNeural"),
        ("Aria (жен.)", "en-US-AriaNeural"),
        ("Jenny (жен.)", "en-US-JennyNeural"),
    ],
    "fr": [
        ("Henri (муж.)", "fr-FR-HenriNeural"),
        ("Denise (жен.)", "fr-FR-DeniseNeural"),
    ],
}

HOST_PRIORITY = {"Windows WASAPI": 3, "Windows DirectSound": 1, "MME": 0}


def list_output_devices() -> list[tuple[str, str]]:
    """Устройства вывода (label, подсказка)."""
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:
        return []
    best: dict[str, tuple[int, str]] = {}
    for info in devices:
        if int(info["max_output_channels"]) < 1:
            continue
        name = str(info["name"]).strip()
        host = str(hostapis[int(info["hostapi"])]["name"])
        if "microsoft sound mapper" in name.lower():
            continue
        score = HOST_PRIORITY.get(host, 0)
        key = name.lower()
        if key not in best or score > best[key][0]:
            best[key] = (score, name)
    items = []
    for name in sorted(best, key=lambda value: best[value][1].lower()):
        items.append((best[name][1], best[name][1]))
    return items


def find_output_device(hint: str | None) -> int | None:
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    text = (hint or "").strip().lower()
    # Пустая подсказка = системное устройство по умолчанию. Раньше здесь
    # выбирался случайный WASAPI-выход (последний по индексу), из-за чего
    # озвучка могла уйти в отключённый HDMI и упасть с ошибкой WDM.
    if not text:
        default = sd.default.device[1]
        if isinstance(default, int) and default >= 0:
            return default
    candidates = []
    for index, info in enumerate(devices):
        if int(info["max_output_channels"]) < 1:
            continue
        name = str(info["name"]).lower()
        host = str(hostapis[int(info["hostapi"])]["name"])
        if text and text not in name:
            continue
        score = HOST_PRIORITY.get(host, 0)
        candidates.append((score, index))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


class Speaker:
    def __init__(self, cfg: dict, log=print):
        self.cfg = cfg
        self.log = log
        self.voices = dict(DEFAULT_VOICES)
        self.voices.update({str(k): str(v) for k, v in (cfg.get("voices") or {}).items()})
        self.volume = float(cfg.get("volume", 1.0))
        self.engine = str(cfg.get("engine") or "edge").lower()
        # Флаг «прервать озвучку»: пользователь снова нажал кнопку ответа.
        self._stop = threading.Event()
        TEMP.mkdir(exist_ok=True)

    def update_voices(self, mapping: dict) -> None:
        self.voices.update({str(k): str(v) for k, v in (mapping or {}).items()})

    def interrupt(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------
    def synthesize(self, text: str, lang: str, rate: int = 24000) -> np.ndarray:
        text = (text or "").strip()
        if not text:
            return np.zeros(0, dtype=np.float32)
        voice = self.voices.get(lang) or self.voices.get("en") or "en-US-GuyNeural"
        path = None
        with _SYNTH_LOCK:
            try:
                fd, path = tempfile.mkstemp(suffix=".mp3", dir=str(TEMP))
                import os

                os.close(fd)
                asyncio.run(self._save(text, voice, path))
                return decode_audio_file(path, rate=rate)
            finally:
                if path:
                    try:
                        Path(path).unlink(missing_ok=True)
                    except Exception:  # noqa: BLE001
                        pass

    async def _save(self, text: str, voice: str, path: str) -> None:
        import edge_tts

        communicate = edge_tts.Communicate(text, voice)
        await communicate.save(path)

    # ------------------------------------------------------------------
    def play(
        self,
        samples: np.ndarray,
        rate: int,
        device_hint: str | None = None,
        blocking: bool = True,
    ) -> None:
        if samples is None or not len(samples):
            return
        with _PLAYBACK_LOCK:
            index = find_output_device(device_hint)
            if index is None:
                info = sd.query_devices(kind="output")
            else:
                info = sd.query_devices(index)
            target_rate = int(info["default_samplerate"])
            channels = max(1, min(2, int(info["max_output_channels"])))
            audio = np.clip(samples * self.volume, -1.0, 1.0)
            if rate != target_rate:
                pcm16 = (audio * 32767.0).astype(np.int16).tobytes()
                converted, _ = audioop.ratecv(pcm16, 2, 1, int(rate), target_rate, None)
                audio = np.frombuffer(converted, dtype=np.int16).astype(np.float32) / 32768.0
            if channels > 1:
                audio = np.repeat(audio[:, None], channels, axis=1)
            # Пишем потоком небольшими блоками, чтобы озвучку можно было
            # прервать новым нажатием кнопки (sd.play/sd.wait не прерывается).
            stream = sd.OutputStream(
                samplerate=target_rate,
                channels=channels,
                device=index,
                dtype="float32",
            )
            stream.start()
            try:
                block = max(256, int(target_rate * 0.1))
                for start in range(0, len(audio), block):
                    if self._stop.is_set():
                        break
                    stream.write(np.ascontiguousarray(audio[start:start + block]))
            finally:
                try:
                    stream.stop()
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------------
    def speak(
        self,
        text: str,
        lang: str,
        device_hint: str | None = None,
        monitor: bool = False,
        monitor_device: str | None = None,
    ) -> bool:
        # Одна фраза за раз: иначе кнопка проверки и ответ начинают
        # синтез/воспроизведение одновременно.
        with _SPEAK_LOCK:
            self._stop.clear()
            started = time.time()
            try:
                samples = self.synthesize(text, lang)
            except Exception as exc:  # noqa: BLE001
                self.log(f"Озвучка не удалась: {exc}")
                return False
            if not len(samples):
                return False
            self.log(
                f"Озвучка [{lang}]: {text[:70]}… "
                f"({len(samples) / 24000:.1f} с синтеза {time.time() - started:.1f} с)"
            )
            try:
                # Сначала отправляем в кабель Discord (чтобы собеседник
                # услышал без лишней задержки), затем — дубль в наушники.
                # Оба вывода строго по очереди, одним потоком PortAudio.
                played = False
                try:
                    self.play(samples, 24000, device_hint=device_hint)
                    played = True
                except Exception as exc:  # noqa: BLE001
                    self.log(f"Воспроизведение не удалось: {exc}")
                if monitor and device_hint:
                    if self._stop.is_set():
                        return played
                    try:
                        self.play(samples, 24000, device_hint=monitor_device)
                    except Exception as exc:  # noqa: BLE001
                        self.log(f"Мониторинг не удался: {exc}")
            except Exception as exc:  # noqa: BLE001
                self.log(f"Озвучка не удалась: {exc}")
                return False
            return played
