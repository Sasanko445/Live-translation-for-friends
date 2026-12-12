# -*- coding: utf-8 -*-
"""Голосовой ответ: микрофон → распознавание → перевод → озвучка.

Работает по принципу «нажал и держу»: пока кнопка нажата, пишется
микрофон; после отпускания фраза распознаётся, переводится на язык
собеседника и озвучивается в выбранное устройство (виртуальный микрофон
Discord).
"""

from __future__ import annotations

import threading
import time

import numpy as np

from .asr import JUNK, MODEL_LOCK
from .mic import Microphone
from .tts import Speaker

# Если предыдущая фраза считается дольше этого времени — считаем, что она
# зависла (сеть, GPU, битый поток), и разрешаем запись заново. Без этого
# одно зависание выключало голосовой ответ до перезапуска приложения.
STUCK_SECONDS = 60.0
LOCK_WAIT_SECONDS = 25.0


class ReplyEngine:
    def __init__(
        self,
        cfg: dict,
        tts_cfg: dict,
        translator,
        model,
        log=print,
        on_state=None,
        on_result=None,
        get_friend_language=None,
    ):
        self.cfg = cfg
        self.log = log
        self.translator = translator
        self.model = model
        self.on_state = on_state or (lambda _state: None)
        self.on_result = on_result or (lambda *_args: None)
        self.get_friend_language = get_friend_language or (lambda: None)
        self.my_language = str(cfg.get("my_language") or "ru").lower()
        self.min_seconds = float(cfg.get("min_seconds", 0.4))
        self.monitor = bool(cfg.get("monitor", False))
        self.fallback_language = str(cfg.get("fallback_language") or "en")
        self.mic = Microphone(cfg.get("device"), log=log)
        self.speaker = Speaker(tts_cfg, log=log)
        self._lock = threading.Lock()
        self._busy = False
        self._busy_since = 0.0
        # Открыт ли микрофон прямо сейчас. Нужен, чтобы отпускание кнопки без
        # нажатия не пыталось остановить несуществующую запись.
        self._recording = False

    # ------------------------------------------------------------------
    def start_recording(self) -> bool:
        if self._busy:
            stuck_for = time.time() - self._busy_since
            if stuck_for < STUCK_SECONDS:
                self.log(
                    f"Ответ: ещё обрабатываю предыдущую фразу ({stuck_for:.0f} с)."
                )
                return False
            self.log(
                f"Ответ: предыдущая фраза висит {stuck_for:.0f} с — сбрасываю и пишу заново."
            )
            self._busy = False
            self._recording = False
        try:
            self.mic.start()
        except Exception as exc:  # noqa: BLE001
            self.log(f"Микрофон не открылся: {exc}")
            return False
        self._busy = True
        self._busy_since = time.time()
        self._recording = True
        self.on_state("recording")
        return True

    def stop_recording(self) -> None:
        # Кнопку отпустили, не начав запись (нажатие отклонено, потому что
        # предыдущая фраза ещё обрабатывалась). Ничего не делаем: иначе
        # получится «0.0 с» и сбитое состояние.
        if not self._recording:
            self.log("Ответ: запись не начиналась — отпускание кнопки пропускаю.")
            return
        self._recording = False
        audio = self.mic.stop()
        limit = int(16000 * float(self.cfg.get("max_seconds", 20)))
        if len(audio) > limit:
            audio = audio[-limit:]
        seconds = len(audio) / 16000.0
        if seconds < self.min_seconds:
            self.log(f"Ответ: слишком коротко ({seconds:.1f} с) — пропускаю.")
            self._busy = False
            self.on_state("idle")
            return
        self.on_state("thinking")
        threading.Thread(
            target=self._process_audio,
            args=(audio,),
            name="reply",
            daemon=True,
        ).start()

    # ------------------------------------------------------------------
    def process_audio(self, audio: np.ndarray, friend_language: str | None = None) -> None:
        """Обработать готовый кусок аудио (для самопроверки)."""
        self.on_state("thinking")
        self._process_audio(audio, friend_language)

    def _process_audio(self, audio: np.ndarray, friend_language: str | None = None) -> None:
        started = time.time()
        try:
            text, spoken_language = self._transcribe(audio)
            if not text:
                self.log("Ответ: речь не распознана.")
                return
            self.log(f"Мой голос [{spoken_language}]: {text}")
            friend = (friend_language or self.get_friend_language()
                      or self.fallback_language)
            friend = str(friend).lower()
            if friend == spoken_language:
                translated = text
            else:
                translated = self.translator.translate(text, spoken_language, friend)
            if not translated:
                self.log("Ответ: перевод пустой — озвучка отменена.")
                return
            self.log(f"Ответ → {friend.upper()}: {translated}")
            self.on_result(text, translated, spoken_language, friend)
            if friend == spoken_language:
                return
            self.on_state("speaking")
            self.speaker.speak(
                translated,
                friend,
                device_hint=self.cfg.get("output_device"),
                monitor=self.monitor,
                monitor_device=self.cfg.get("monitor_device"),
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"Ответ: ошибка — {exc}")
        finally:
            self._busy = False
            self._recording = False
            self.on_state("idle")
            self.log(f"Ответ обработан за {time.time() - started:.1f} с.")

    # ------------------------------------------------------------------
    def _transcribe(self, audio: np.ndarray) -> tuple[str, str]:
        language = self.my_language or None
        # Не ждём вечно: субтитры могут держать модель долго. Лучше честно
        # сказать «занято», чем повесить голосовой ответ на всю сессию.
        if not MODEL_LOCK.acquire(timeout=LOCK_WAIT_SECONDS):
            raise RuntimeError(
                f"распознавание занято субтитрами дольше {LOCK_WAIT_SECONDS:.0f} с"
            )
        try:
            segments, info = self.model.transcribe(
                audio,
                language=language,
                beam_size=1,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 350, "speech_pad_ms": 120},
                condition_on_previous_text=False,
                without_timestamps=True,
            )
            parts = []
            for segment in segments:
                piece = (segment.text or "").strip()
                if not piece:
                    continue
                if float(getattr(segment, "no_speech_prob", 0.0) or 0.0) > 0.8:
                    continue
                low = piece.lower().strip(" .,!?…")
                if any(junk in low for junk in JUNK) and len(low) <= 60:
                    continue
                parts.append(piece)
        finally:
            MODEL_LOCK.release()
        text = " ".join(parts).strip()
        spoken = str(getattr(info, "language", None) or language or "??").lower()
        return text, spoken
