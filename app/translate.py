# -*- coding: utf-8 -*-
"""Перевод текста: онлайн (бесплатный endpoint) или локально (NLLB-200
через CTranslate2). Режим переключается в пульте."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOCAL_MODEL = ROOT / "models" / "nllb-1.3b-int8"

LANG_NAMES = {
    "ru": "Русский",
    "uk": "Українська",
    "en": "English",
    "fr": "Français",
}

NLLB_CODES = {
    "ru": "rus_Cyrl",
    "uk": "ukr_Cyrl",
    "en": "eng_Latn",
    "fr": "fra_Latn",
}

_FRENCH_WORDS = {
    "je", "tu", "il", "elle", "nous", "vous", "ils", "elles", "est", "pas",
    "les", "des", "une", "un", "et", "pour", "avec", "oui", "non", "très",
    "bien", "merci", "salut", "soir", "aujourd'hui", "c'est", "d'accord",
    "suis", "peux", "faut", "dans", "sur", "mais", "quoi", "qui", "ça",
}

_SENTENCE = re.compile(r"[^.!?…]+[.!?…]*")
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?", re.UNICODE)


def guess_language(text: str) -> str:
    """Грубое определение языка, когда источник неизвестен."""
    low = (text or "").lower()
    if re.search(r"[іїєґ]", low):
        return "uk"
    if re.search(r"[а-яё]", low):
        return "ru"
    words = set(_WORD.findall(low))
    if len(words & _FRENCH_WORDS) >= 2:
        return "fr"
    if re.search(r"[àâçéèêëîïôûùüÿœæ]", low):
        return "fr"
    return "en"


def split_sentences(text: str, limit: int = 280) -> list[str]:
    """Делит текст на отдельные фразы: NLLB склонна обрывать длинный ввод."""
    parts = [p.strip() for p in _SENTENCE.findall(text or "") if p.strip()]
    if not parts:
        return [text] if text else []
    chunks: list[str] = []
    for part in parts:
        if len(part) > limit:
            chunks.extend(_split_long(part, limit))
        else:
            chunks.append(part)
    return chunks


def _split_long(text: str, limit: int) -> list[str]:
    words = text.split()
    out: list[str] = []
    buffer: list[str] = []
    size = 0
    for word in words:
        if buffer and size + len(word) + 1 > limit:
            out.append(" ".join(buffer))
            buffer = []
            size = 0
        buffer.append(word)
        size += len(word) + 1
    if buffer:
        out.append(" ".join(buffer))
    return out


class Translator:
    def __init__(self, cfg: dict, log=print):
        self.cfg = cfg
        self.log = log
        self.mode = self._normalize(str(cfg.get("mode") or "online"))
        self.local_model = Path(cfg.get("local_model") or DEFAULT_LOCAL_MODEL)
        self.device = str(cfg.get("device") or "auto").lower()
        self._cache: dict[tuple[str, str, str, str], str] = {}
        self._engine = None
        self._engine_failed = False
        self._engine_lock = threading.RLock()
        self._lock = threading.Lock()

    @staticmethod
    def _normalize(mode: str) -> str:
        return "local" if str(mode).lower().startswith("loc") else "online"

    def set_mode(self, mode: str) -> None:
        self.mode = self._normalize(mode)

    def unload(self) -> bool:
        """Освободить локальную NLLB (RAM/VRAM), когда она не нужна."""
        # Если прямо сейчас идёт перевод, выгружать нельзя: получится
        # «загрузили 16 секунд и сразу выкинули», а фраза повиснет.
        if not self._lock.acquire(timeout=2.0):
            self.log("Локальная модель занята переводом — выгрузку отложил.")
            return False
        try:
            with self._engine_lock:
                if self._engine is None:
                    return False
                self._engine = None
                self._engine_failed = False
                self._cache.clear()
        finally:
            self._lock.release()
        import gc

        gc.collect()
        self.log("Локальная модель перевода выгружена — RAM/VRAM освобождены.")
        return True

    def warmup(self) -> bool:
        """Заранее загрузить локальную модель, чтобы первая фраза не ждала."""
        return self._load_engine() is not None

    # ------------------------------------------------------------------
    def translate(self, text: str, source: str | None, target: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        source = (source or "auto").lower()
        target = (target or "ru").lower()

        if self.mode == "local" and source == "auto":
            source = guess_language(text)
        if source == target:
            return text

        key = (self.mode, source, target, text)
        if key in self._cache:
            return self._cache[key]

        if self.mode == "local":
            result = self._local(text, source, target)
        else:
            result = self._online(text, source, target)

        if result:
            self._cache[key] = result
            if len(self._cache) > 500:
                self._cache.clear()
        return result

    # ------------------------------------------------------------------
    def _online(self, text: str, source: str, target: str) -> str:
        params = urllib.parse.urlencode(
            {
                "client": "gtx",
                "sl": source or "auto",
                "tl": target,
                "dt": "t",
                "q": text,
            }
        )
        url = "https://translate.googleapis.com/translate_a/single?" + params
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(request, timeout=6) as response:
                data = json.loads(response.read().decode("utf-8"))
            return "".join(part[0] for part in data[0] if part and part[0]).strip()
        except Exception as exc:  # noqa: BLE001
            self.log(f"Онлайн-перевод не удался: {exc}")
            return ""

    # ------------------------------------------------------------------
    def _local(self, text: str, source: str, target: str) -> str:
        source = source if source in NLLB_CODES else guess_language(text)
        target = target if target in NLLB_CODES else "ru"
        if source == target:
            return text

        engine = self._load_engine()
        if engine is None:
            return ""
        translator, processor = engine
        src_code = NLLB_CODES[source]
        tgt_code = NLLB_CODES[target]

        pieces: list[str] = []
        for chunk in split_sentences(text):
            tokens = [src_code] + processor.encode(chunk, out_type=str) + ["</s>"]
            max_length = min(1024, max(32, len(tokens) * 2 + 24))
            try:
                with self._lock:
                    result = translator.translate_batch(
                        [tokens],
                        target_prefix=[[tgt_code]],
                        beam_size=1,
                        max_decoding_length=max_length,
                        no_repeat_ngram_size=3,
                        disable_unk=True,
                    )
            except Exception as exc:  # noqa: BLE001
                self.log(f"Локальный перевод: {exc}")
                return ""
            hypothesis = result[0].hypotheses[0]
            if hypothesis and hypothesis[0] == tgt_code:
                hypothesis = hypothesis[1:]
            piece = processor.decode(hypothesis).strip()
            if piece:
                pieces.append(piece)
        return " ".join(pieces).strip()

    # ------------------------------------------------------------------
    def _load_engine(self):
        with self._engine_lock:
            return self._load_engine_unlocked()

    def _load_engine_unlocked(self):
        if self._engine is not None:
            return self._engine
        if self._engine_failed:
            return None

        model = self.local_model
        if not (model / "model.bin").is_file():
            self.log(f"Локальная модель перевода не найдена: {model}")
            self._engine_failed = True
            return None

        try:
            from .cuda import prepare_cuda_dlls

            prepare_cuda_dlls()
        except Exception:  # noqa: BLE001
            pass

        try:
            import ctranslate2
            import sentencepiece as spm
        except Exception as exc:  # noqa: BLE001
            self.log(f"Локальный перевод недоступен: {exc}")
            self._engine_failed = True
            return None

        if self.device == "cpu":
            attempts = [("cpu", "int8")]
        else:
            attempts = [("cuda", "auto"), ("cpu", "int8")]

        for device, compute_type in attempts:
            try:
                started = time.time()
                self.log(f"Загружаю локальную модель перевода ({device})...")
                engine = ctranslate2.Translator(
                    str(model), device=device, compute_type=compute_type
                )
                processor = spm.SentencePieceProcessor(
                    model_file=str(model / "sentencepiece.bpe.model")
                )
                self.log(
                    f"Модель перевода готова за {time.time() - started:.1f} с ({device})."
                )
                self._engine = (engine, processor)
                return self._engine
            except Exception as exc:  # noqa: BLE001
                self.log(f"Локальная модель на {device} не загрузилась: {exc}")

        self._engine_failed = True
        self.log("Локальный перевод недоступен — включи «Онлайн» в пульте.")
        return None
