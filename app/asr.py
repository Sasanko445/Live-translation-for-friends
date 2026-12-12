# -*- coding: utf-8 -*-
"""Потоковое распознавание речи (faster-whisper).

Аудио копится в буфер. Пока идёт речь, буфер периодически распознаётся и
отдаётся как «черновик» (on_partial). Когда наступает пауза — буфер
распознаётся окончательно (on_final). Очень длинная речь режется по
max_seconds, чтобы субтитры не отставали.

Язык определяется по первой достаточно длинной фразе и фиксируется: на
коротких кусках Whisper склонен путать близкие языки (ru/uk/pl).
"""

from __future__ import annotations

import threading
import time

import numpy as np

RATE = 16000
DEFAULT_LANGUAGES = ("ru", "uk", "en", "fr")

# Whisper-модель одна на субтитры и на голосовой ответ. Не даём двум
# потокам распознавать одновременно: меньше пиков VRAM и предсказуемее
# время отклика.
MODEL_LOCK = threading.Lock()

# Короткая подсказка на языке собеседника. Whisper с ней заметно реже
# путает язык на коротких фразах и точнее ставит знаки. Держим её совсем
# короткой: длинную модель иногда «пересказывает» вместо распознавания.
LANGUAGE_PROMPTS = {
    "ru": "Разговор на русском языке.",
    "uk": "Розмова українською мовою.",
    "en": "Conversation in English.",
    "fr": "Conversation en français.",
}

JUNK = (
    "thank you",
    "thanks for watching",
    "subtitles by",
    "subtitles made",
    "subscribe to",
    "продолжение следует",
    "субтитры сделал",
    "субтитры создавал",
    "субтитры добавил",
    "спасибо за просмотр",
    "подпишись на канал",
    "редактор субтитров",
    "sous-titres",
    "abonnez-vous",
    "merci d'avoir regardé",
    "дякую за перегляд",
    "субтитри",
)


def collapse_repeats(text: str) -> str:
    """Убирает зацикливания Whisper: «раздуар, раздуар» → «раздуар».

    На нечётком звуке модель иногда повторяет одно слово или фразу подряд.
    Повторы подряд (без учёта регистра и знаков) схлопываем.
    """
    words = (text or "").split()
    if len(words) < 2:
        return (text or "").strip()

    def norm(word: str) -> str:
        return word.strip(" .,!?…;:—-").lower()

    result: list[str] = []
    for word in words:
        if result and norm(result[-1]) == norm(word) and norm(word):
            continue
        # Повтор целой короткой фразы из двух слов: «да да да да».
        if (
            len(result) >= 2
            and len(words) >= 2
            and norm(result[-1]) == norm(word)
        ):
            continue
        result.append(word)
    return " ".join(result).strip()


class StreamingASR:
    def __init__(self, cfg, on_partial, on_final, log=print):
        self.cfg = cfg
        self.on_partial = on_partial
        self.on_final = on_final
        self.log = log
        self._lock = threading.Lock()
        self._buf = np.zeros(0, dtype=np.float32)
        self._speech = False
        self._silence_since = 0.0
        self._last_partial = 0.0
        self._last_partial_text = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="asr", daemon=True)
        self.device = "?"
        self._lang = (cfg.get("language") or "").lower() or None
        allowed = cfg.get("allowed_languages") or DEFAULT_LANGUAGES
        self._allowed = {str(item).lower() for item in allowed}
        # Слова, которые модель почти не знает: ники, названия игр, термины.
        # Их подсказываем при финальном распознавании — сильно снижает ошибки
        # в именах собственных.
        self.hotwords = str(cfg.get("hotwords") or "").strip()
        self.final_beam = int(cfg.get("final_beam") or 5)
        # Язык можно зафиксировать вручную (например, для французского
        # собеседника). Иначе определяем сами — но не навсегда: раз в
        # несколько фраз перепроверяем, чтобы не застрять на ошибке.
        self.auto_language = not bool(self._lang)
        self._last_detected = self._lang
        self._finals = 0
        self._switch_hits = 0
        self._lock_probability = float(cfg.get("language_lock") or 0.75)
        self._recheck_every = int(cfg.get("language_recheck") or 5)
        self.model = self._load_model()

    # ------------------------------------------------------------------
    def _load_model(self):
        requested = str(self.cfg.get("device") or "auto").lower()
        compute = str(self.cfg.get("compute_type") or "int8_float16")
        attempts = []
        if requested in ("auto", "cuda"):
            attempts.append(("cuda", compute))
        if requested in ("auto", "cpu"):
            attempts.append(("cpu", "int8"))

        from .cuda import prepare_cuda_dlls

        prepare_cuda_dlls()
        from faster_whisper import WhisperModel

        last_error = None
        for device, ctype in attempts:
            try:
                started = time.time()
                self.log(f"Загружаю модель {self.cfg['model']} ({device}/{ctype})...")
                model = WhisperModel(
                    self.cfg["model"],
                    device=device,
                    compute_type=ctype,
                    download_root=str(self.cfg["model_dir"]),
                )
                model.transcribe(np.zeros(RATE // 2, dtype=np.float32), beam_size=1)
                self.device = device
                self.log(f"Модель готова за {time.time() - started:.1f} с ({device}).")
                return model
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                self.log(f"Не удалось запустить на {device}: {exc}")
        raise RuntimeError(f"Не удалось загрузить модель: {last_error}")

    # ------------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def reset_language(self) -> None:
        self._lang = None
        self.auto_language = True
        self._last_detected = None
        self._switch_hits = 0
        self.log("Язык сброшен — определю заново по следующей фразе.")

    def set_language(self, code) -> None:
        """Фиксирует язык распознавания или включает автоопределение.

        code — "ru", "uk", "en", "fr" или пусто/Nothing (авто).
        """
        code = str(code or "").strip().lower() or None
        if code and code not in self._allowed:
            code = None
        self._lang = code
        self.auto_language = not bool(code)
        self._last_detected = code
        self._switch_hits = 0
        if code:
            self.log(f"Распознавание: язык зафиксирован — {code}.")
        else:
            self.log("Распознавание: язык определяется автоматически.")

    @property
    def language(self) -> str | None:
        return self._lang

    def feed(self, samples: np.ndarray) -> None:
        if samples is None or not len(samples):
            return
        with self._lock:
            self._buf = np.concatenate((self._buf, samples.astype(np.float32)))
            limit = int(RATE * (float(self.cfg["max_seconds"]) + 2.0))
            if len(self._buf) > limit:
                self._buf = self._buf[-limit:]

    # ------------------------------------------------------------------
    def _prepare(self, audio: np.ndarray) -> np.ndarray:
        """Готовит звук к распознаванию.

        Убирает постоянную составляющую (гул, наводки) и выравнивает
        громкость — тихая речь с наушников иначе распознаётся заметно хуже.
        """
        x = np.asarray(audio, dtype=np.float32)
        if not len(x):
            return x
        x = x - float(np.mean(x))
        peak = float(np.max(np.abs(x))) or 1.0
        rms = float(np.sqrt(np.mean(x * x))) or 0.0
        if rms > 1e-4:
            gain = min(0.08 / rms, 0.99 / peak)
            if gain > 0.2:
                x = x * gain
        return np.clip(x, -1.0, 1.0)

    def _transcribe(self, audio: np.ndarray, detect: bool = False, final: bool = False):
        language = None if (detect or not self._lang) else self._lang
        beam = self.final_beam if final else 1
        hint = self.hotwords if (final and self.hotwords) else None
        prompt = LANGUAGE_PROMPTS.get(language or "")
        with MODEL_LOCK:
            segments, info = self.model.transcribe(
                self._prepare(audio),
                language=language,
                beam_size=beam,
                hotwords=hint,
                initial_prompt=prompt,
                language_detection_segments=3,
                vad_filter=True,
                vad_parameters={
                    "threshold": 0.35,
                    "min_speech_duration_ms": 200,
                    "min_silence_duration_ms": 300,
                    "speech_pad_ms": 120,
                },
                condition_on_previous_text=False,
                without_timestamps=True,
                no_repeat_ngram_size=3,
                repetition_penalty=1.1,
                compression_ratio_threshold=2.4,
            )
            parts = []
            for segment in segments:
                text = (segment.text or "").strip()
                if not text:
                    continue
                if float(getattr(segment, "no_speech_prob", 0.0) or 0.0) > 0.75:
                    continue
                low = text.lower().strip(" .,!?…")
                if any(junk in low for junk in JUNK) and len(low) <= 90:
                    continue
                parts.append(text)
        return collapse_repeats(" ".join(parts).strip()), info

    def _language(self, info) -> str:
        if self._lang:
            return self._lang
        detected = getattr(info, "language", None)
        probability = float(getattr(info, "language_probability", 0.0) or 0.0)
        if detected in self._allowed and probability >= 0.45:
            self._last_detected = str(detected)
            return str(detected)
        # Уверенности мало — держим последний надёжный язык, чтобы не
        # переводить французскую фразу как английскую.
        if self._last_detected:
            return self._last_detected
        if detected in self._allowed:
            return str(detected)
        return "en"

    def _maybe_lock(self, info, duration: float) -> None:
        """Фиксирует язык, только если модель уверена и фраза не короткая."""
        if self._lang or not self.auto_language:
            return
        detected = getattr(info, "language", None)
        probability = float(getattr(info, "language_probability", 0.0) or 0.0)
        if detected not in self._allowed or duration < 1.5:
            return
        if probability < self._lock_probability:
            return
        self._lang = str(detected)
        self._last_detected = self._lang
        self.log(f"Язык разговора: {self._lang} ({probability:.0%}).")

    def _recheck(self, buffer: np.ndarray) -> None:
        """Перепроверяет язык, чтобы ошибка определения не держалась вечно."""
        try:
            with MODEL_LOCK:
                lang, probability, _ = self.model.detect_language(
                    audio=self._prepare(buffer), language_detection_segments=1
                )
        except Exception as exc:  # noqa: BLE001
            self.log(f"ASR: {exc}")
            return
        if lang in self._allowed and str(lang) != self._lang and probability >= 0.8:
            self._switch_hits += 1
            if self._switch_hits >= 2:
                self.log(
                    f"Язык разговора изменён: {self._lang} → {lang} "
                    f"({probability:.0%})."
                )
                self._lang = str(lang)
                self._last_detected = str(lang)
                self._switch_hits = 0
        else:
            self._switch_hits = 0

    # ------------------------------------------------------------------
    def _loop(self) -> None:
        partial_every = float(self.cfg["partial_every"])
        max_seconds = float(self.cfg["max_seconds"])
        silence_ms = float(self.cfg["silence_ms"])
        min_energy = float(self.cfg["min_energy"])
        multiplier = float(self.cfg["energy_multiplier"])
        noise = min_energy

        while not self._stop.is_set():
            time.sleep(0.1)
            with self._lock:
                if not len(self._buf):
                    continue
                buffer = self._buf

            tail = buffer[-int(RATE * 0.25):]
            rms = float(np.sqrt(np.mean(tail * tail))) if len(tail) else 0.0
            now = time.monotonic()
            voiced = rms > max(min_energy, noise * multiplier)

            if voiced:
                noise = max(min_energy, noise * 0.995 + rms * 0.005)
                if not self._speech:
                    self._speech = True
                    self._silence_since = 0.0
            elif self._speech:
                if not self._silence_since:
                    self._silence_since = now
                elif (now - self._silence_since) * 1000.0 >= silence_ms:
                    self._finish(buffer)
                    continue
            else:
                noise = noise * 0.99 + rms * 0.01

            duration = len(buffer) / RATE
            if self._speech and duration >= max_seconds:
                self._finish(buffer, forced=True)
                continue

            if (
                self._speech
                and duration >= 0.6
                and (now - self._last_partial) >= partial_every
            ):
                self._last_partial = now
                try:
                    text, info = self._transcribe(buffer, detect=not self._lang)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"ASR: {exc}")
                    continue
                if text and text != self._last_partial_text:
                    self._last_partial_text = text
                    self.on_partial(text, self._language(info))

    def _finish(self, buffer: np.ndarray, forced: bool = False) -> None:
        duration = len(buffer) / RATE
        with self._lock:
            self._buf = np.zeros(0, dtype=np.float32)
        self._speech = False
        self._silence_since = 0.0
        self._last_partial = 0.0
        self._last_partial_text = ""

        if duration < float(self.cfg["min_seconds"]):
            return

        try:
            detect = self._lang is None and duration >= 1.2
            text, info = self._transcribe(buffer, detect=detect, final=True)
            self._finals += 1
            if detect:
                self._maybe_lock(info, duration)
            elif (
                self.auto_language
                and self._recheck_every > 0
                and self._finals % self._recheck_every == 0
            ):
                self._recheck(buffer)
        except Exception as exc:  # noqa: BLE001
            self.log(f"ASR: {exc}")
            return
        if not text:
            return
        self.on_final(text, self._language(info), duration, forced)
