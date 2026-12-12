# -*- coding: utf-8 -*-
"""Точка входа: пульт + оверлей, режимы самопроверки и превью."""

from __future__ import annotations

import argparse
import faulthandler
import queue
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import settings as settings_mod  # noqa: E402
from app import updates  # noqa: E402
from app.version import current_version, default_repo  # noqa: E402

_CRASH_HANDLE = None


def install_crash_handlers(log) -> None:
    """Пишем необработанные ошибки и нативные падения в logs/crash.log.

    Кириллица в журнале Windows ломается, а здесь останется полный traceback
    и стек всех потоков на момент падения.
    """
    global _CRASH_HANDLE
    from app.paths import logs_dir

    crash_path = logs_dir() / "crash.log"
    crash_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        _CRASH_HANDLE = open(crash_path, "a", encoding="utf-8", buffering=1)
        _CRASH_HANDLE.write(
            f"\n===== Запуск {datetime.now():%Y-%m-%d %H:%M:%S} =====\n"
        )
        faulthandler.enable(file=_CRASH_HANDLE, all_threads=True)
    except Exception:  # noqa: BLE001
        _CRASH_HANDLE = None

    def write_crash(title: str, text: str) -> None:
        try:
            if _CRASH_HANDLE is not None:
                _CRASH_HANDLE.write(
                    f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] {title}\n{text}\n"
                )
                _CRASH_HANDLE.flush()
        except Exception:  # noqa: BLE001
            pass
        log(f"{title}: {text.strip().splitlines()[-1] if text.strip() else ''}")

    def log_uncaught(exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        write_crash("Необработанная ошибка", text)
        sys.__excepthook__(exc_type, exc, tb)

    def log_thread(args) -> None:
        text = "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        )
        write_crash(f"Ошибка в потоке {args.thread.name if args.thread else '?'}", text)

    sys.excepthook = log_uncaught
    threading.excepthook = log_thread


def make_logger():
    from app.paths import logs_dir

    log_dir = logs_dir()
    path = log_dir / "translator.log"
    lock = threading.Lock()

    def log(message: str) -> None:
        line = f"[{datetime.now():%H:%M:%S}] {message}"
        with lock:
            try:
                print(line, flush=True)
            except Exception:
                pass
            try:
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except Exception:
                pass

    return log


# ----------------------------------------------------------------------------
# Обычный режим: пульт управления + оверлей
# ----------------------------------------------------------------------------
def run_gui(cfg: dict, source_hint: str | None, target: str, log) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from app.asr import StreamingASR
    from app.audio import LoopbackCapture
    from app.control import ControlWindow
    from app.health import health_line
    from app.overlay import Overlay
    from app.passthrough import MicPassthrough
    from app.process_audio import ProcessLoopbackCapture
    from app.reply import ReplyEngine
    from app.translate import Translator

    application = QApplication(sys.argv)
    application.setApplicationName("Live Translator")
    application.setQuitOnLastWindowClosed(False)

    events: queue.Queue = queue.Queue()
    jobs: queue.Queue = queue.Queue()
    translator = Translator(cfg["translate"], log=log)
    current_target = {"value": target}
    control = None
    listening = {"value": True}
    reply_enabled = {"value": bool(cfg["reply"].get("enabled", True))}
    pending = {"listen": None, "show": threading.Event(), "test": threading.Event()}
    voice_test = {"busy": False}

    overlay = Overlay(
        cfg["overlay"],
        log=log,
        on_reset=lambda: asr.reset_language(),
    )
    overlay.show()

    def translate_worker() -> None:
        while True:
            job = jobs.get()
            if job is None:
                return
            text, lang, duration, forced = job
            try:
                translated = translator.translate(text, lang, current_target["value"])
            except Exception as exc:  # noqa: BLE001
                log(f"Перевод: {exc}")
                translated = ""
            events.put(("final", text, lang, translated, current_target["value"]))

    threading.Thread(target=translate_worker, name="translate", daemon=True).start()

    asr = StreamingASR(
        cfg["asr"],
        on_partial=lambda text, lang: events.put(("partial", text, lang)),
        on_final=lambda text, lang, duration, forced: jobs.put(
            (text, lang, duration, forced)
        ),
        log=log,
    )

    def on_reply_state(state: str) -> None:
        self_audio["muted"] = state == "speaking"
        events.put(("reply_state", state))

    def on_reply_result(original: str, translated: str, lang, friend) -> None:
        events.put(("reply", original, translated, lang, friend))

    reply = ReplyEngine(
        cfg["reply"],
        cfg["tts"],
        translator,
        asr.model,
        log=log,
        on_state=on_reply_state,
        on_result=on_reply_result,
        get_friend_language=lambda: asr.language,
    )
    asr.start()

    passthrough = {"engine": None}

    def stop_passthrough() -> None:
        engine = passthrough["engine"]
        passthrough["engine"] = None
        if engine is not None:
            try:
                engine.stop()
            except Exception:  # noqa: BLE001
                pass

    def restart_passthrough() -> None:
        stop_passthrough()
        if not bool(cfg["reply"].get("passthrough")):
            return
        output = cfg["reply"].get("output_device")
        if not output:
            log("Проход микрофона: сначала выбери устройство озвучки (CABLE Input).")
            return
        engine = MicPassthrough(cfg["reply"].get("device"), output, log=log)
        try:
            engine.start()
        except Exception as exc:  # noqa: BLE001
            log(f"Проход микрофона не запустился: {exc}")
            return
        passthrough["engine"] = engine

    self_audio = {"muted": False}

    def feed_audio(audio) -> None:
        if self_audio["muted"]:
            return
        asr.feed(audio)

    state = {"capture": None}

    def restart_capture(hint: str | None) -> None:
        previous = state["capture"]
        if previous is not None:
            try:
                previous.stop()
            except Exception:  # noqa: BLE001
                pass
            state["capture"] = None
        if not listening["value"]:
            overlay.set_status("пауза — не слушаю")
            return

        mode = str(cfg["capture"].get("mode") or "all")
        capture = None
        if mode == "discord":
            capture = ProcessLoopbackCapture(feed_audio, "Discord.exe", log=log)
            try:
                capture.start()
            except Exception as exc:  # noqa: BLE001
                log(f"Не удалось слушать Discord ({exc}) — слушаю устройство.")
                capture = None
        elif mode == "process":
            process = cfg["capture"].get("process")
            if process:
                capture = ProcessLoopbackCapture(feed_audio, str(process), log=log)
                try:
                    capture.start()
                except Exception as exc:  # noqa: BLE001
                    log(f"Не удалось слушать «{process}» ({exc}) — слушаю устройство.")
                    capture = None
            else:
                log("Приложение не выбрано — слушаю устройство.")
        if capture is None:
            capture = LoopbackCapture(on_audio=feed_audio, device_hint=hint, log=log)
            capture.start()
        state["capture"] = capture
        overlay.set_status(f"захват: {capture.device_name}")
        if control is not None:
            control.set_capture(capture.device_name)

    save_timer = QTimer()
    save_timer.setSingleShot(True)
    save_timer.setInterval(600)

    def save_now() -> None:
        try:
            settings_mod.save(cfg)
        except Exception as exc:  # noqa: BLE001
            log(f"Настройки не сохранились: {exc}")

    save_timer.timeout.connect(save_now)

    def save_later() -> None:
        save_timer.start()

    def on_overlay(change: dict) -> None:
        if "visible" in change:
            overlay.set_visible(bool(change["visible"]))
        if "position" in change:
            overlay.set_position(str(change["position"]))
        if "width" in change:
            overlay.set_width(int(change["width"]))
        if "opacity" in change:
            overlay.set_opacity(float(change["opacity"]))
        save_later()

    def on_device(hint) -> None:
        cfg["capture"]["device"] = hint
        restart_capture(hint)
        save_later()

    def on_capture(change: dict) -> None:
        if "hotwords" in change:
            cfg["asr"]["hotwords"] = str(change["hotwords"] or "").strip()
            asr.hotwords = cfg["asr"]["hotwords"]
            save_later()
            return
        if "asr_language" in change:
            code = str(change["asr_language"] or "").strip().lower() or None
            cfg["asr"]["language"] = code
            asr.set_language(code)
            save_later()
            return
        for key in ("mode", "process"):
            if key in change:
                cfg["capture"][key] = change[key]
        restart_capture(cfg["capture"].get("device"))
        save_later()

    def on_target(lang) -> None:
        cfg["translate"]["target"] = lang
        current_target["value"] = lang
        save_later()

    def on_translate_mode(mode) -> None:
        mode = str(mode)
        cfg["translate"]["mode"] = mode
        translator.set_mode(mode)
        save_later()
        if mode == "local":
            log("Перевод: локальный (без интернета).")
            if control is not None:
                control.set_status("Локальный перевод: модель загружается...")
            threading.Thread(
                target=translator.warmup, name="translator-warmup", daemon=True
            ).start()
        else:
            log("Перевод: онлайн.")
            # Если локальная NLLB уже была загружена, освобождаем VRAM/RAM:
            # в онлайн-режиме она не нужна и мешает игре.
            threading.Thread(
                target=translator.unload, name="translator-unload", daemon=True
            ).start()

    def on_reset() -> None:
        asr.reset_language()
        if control is not None:
            control.set_status("Язык сброшен — определю заново по следующей фразе.")

    def on_listen(flag: bool) -> None:
        pending["listen"] = bool(flag)

    def on_reply(change: dict) -> None:
        for key in (
            "enabled",
            "device",
            "my_language",
            "friend_language",
            "output_device",
            "passthrough",
            "monitor",
            "monitor_device",
        ):
            if key in change:
                cfg["reply"][key] = change[key]
        if "enabled" in change:
            reply_enabled["value"] = bool(change["enabled"])
        if "my_language" in change:
            reply.my_language = str(change["my_language"])
        if "friend_language" in change:
            reply.friend_language = str(change["friend_language"]).lower()
        if "voice" in change:
            voice = change["voice"] or {}
            lang = str(voice.get("lang") or "").lower()
            name = str(voice.get("voice") or "")
            if lang and name:
                reply.speaker.update_voices({lang: name})
                cfg["tts"].setdefault("voices", {})[lang] = name
        if "device" in change:
            reply.mic.device_hint = change["device"]
        if "output_device" in change:
            reply.cfg["output_device"] = change["output_device"]
        if "monitor" in change:
            reply.monitor = bool(change["monitor"])
        if any(key in change for key in ("device", "output_device", "passthrough")):
            restart_passthrough()
        save_later()

    def on_reply_start() -> None:
        if not reply_enabled["value"]:
            return
        reply.start_recording()

    def on_reply_stop() -> None:
        if not reply_enabled["value"]:
            return
        reply.stop_recording()

    def on_reply_test() -> None:
        pending["test"].set()

    def run_voice_test() -> None:
        if voice_test["busy"]:
            log("Проверка озвучки уже идёт — подожди.")
            return
        forced = str(cfg["reply"].get("friend_language") or "auto").lower()
        samples = {
            "ru": "Проверка связи. Так звучит мой перевод.",
            "uk": "Перевірка зв'язку. Так звучить мій переклад.",
            "en": "Radio check. This is how my translated voice sounds.",
            "fr": "Essai radio. Voici ma voix traduite.",
        }
        lang = (forced if forced in samples else (asr.language or "en")).lower()
        text = samples.get(lang, samples["en"])
        device = cfg["reply"].get("output_device")
        log(f"Проверка озвучки [{lang}] → {device or 'устройство по умолчанию'}")
        voice_test["busy"] = True

        def worker() -> None:
            try:
                reply.speaker.speak(
                    text,
                    lang,
                    device_hint=device,
                    monitor=True,
                    monitor_device=cfg["reply"].get("monitor_device"),
                )
            finally:
                voice_test["busy"] = False
                events.put(("reply_state", "idle"))

        threading.Thread(target=worker, name="tts-test", daemon=True).start()

    update_state = {"busy": False}

    def update_repo() -> str:
        return str(cfg.get("updates", {}).get("repo") or "").strip() or default_repo()

    def check_updates() -> None:
        repo = update_repo()
        if not repo:
            if control is not None:
                control.set_update_status(
                    "Проверка обновлений не настроена: укажи GitHub-репозиторий "
                    "(owner/repo) в settings.json → updates.repo."
                )
            return
        if update_state["busy"]:
            return
        update_state["busy"] = True
        if control is not None:
            control.set_update_status("Проверяю обновления…")

        def worker() -> None:
            try:
                info = updates.latest_release(repo, current_version())
                events.put(("update", info))
            except Exception as exc:  # noqa: BLE001
                events.put(("update_error", str(exc)))
            finally:
                update_state["busy"] = False

        threading.Thread(target=worker, name="update-check", daemon=True).start()

    def install_update(info) -> None:
        if info is None:
            return
        if not info.setup_url:
            if info.page_url:
                webbrowser.open(info.page_url)
            return
        if control is not None:
            control.set_update_status("Скачиваю обновление… 0%")

        def worker() -> None:
            try:
                path = updates.download_setup(
                    info.setup_url,
                    info.version,
                    progress=lambda pct, done, total: events.put(
                        ("update_progress", pct)
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                events.put(("update_error", f"не удалось скачать: {exc}"))
                return
            log(f"Обновление {info.version} скачано: {path}")
            try:
                updates.start_installer(path)
            except Exception as exc:  # noqa: BLE001
                events.put(("update_error", f"не удалось запустить установщик: {exc}"))
                return
            QTimer.singleShot(400, application.quit)

        threading.Thread(target=worker, name="update-download", daemon=True).start()

    callbacks = {
        "on_overlay": on_overlay,
        "on_device": on_device,
        "on_capture": on_capture,
        "on_target": on_target,
        "on_translate_mode": on_translate_mode,
        "on_reset": on_reset,
        "on_listen": on_listen,
        "on_reply": on_reply,
        "on_reply_start": on_reply_start,
        "on_reply_stop": on_reply_stop,
        "on_reply_test": on_reply_test,
        "on_update_check": check_updates,
        "on_update_install": install_update,
    }

    restart_capture(source_hint or cfg["capture"].get("device"))
    restart_passthrough()

    control = ControlWindow(cfg, overlay, callbacks, log=log)
    control.set_model(cfg["asr"]["model"], asr.device)
    if state["capture"] is not None:
        control.set_capture(state["capture"].device_name)
    control.show()
    application.processEvents()
    screen = application.primaryScreen().availableGeometry()
    width = control.frameGeometry().width()
    x = max(screen.x() + 10, screen.x() + screen.width() - width - 40)
    control.move(x, screen.y() + 60)
    control.raise_()
    control.activateWindow()
    log(f"Пульт: {control.frameGeometry().getRect()}, оверлей: {overlay.geometry().getRect()}")

    if cfg.get("updates", {}).get("check_on_start", True) and update_repo():
        log(f"Версия {current_version()}, проверяю обновления…")
        check_updates()
    else:
        control.set_update_status(
            f"Версия {current_version()}. Проверка обновлений не настроена."
        )

    overlay.on_moved = lambda x, y: (control.sync_position(), save_later())

    def apply_listen(flag: bool) -> None:
        listening["value"] = flag
        if control is not None:
            control.sync_listen(flag)
        if flag:
            restart_capture(cfg["capture"].get("device"))
        else:
            capture = state["capture"]
            state["capture"] = None
            if capture is not None:
                try:
                    capture.stop()
                except Exception:  # noqa: BLE001
                    pass
            overlay.set_status("пауза — не слушаю")
        log("Субтитры включены." if flag else "Субтитры на паузе.")

    mouse_listener = None
    key_listener = None
    try:
        from pynput import keyboard, mouse

        def on_click(x, y, button, pressed) -> None:
            if not reply_enabled["value"]:
                return
            if button == mouse.Button.x1:
                if pressed:
                    reply.start_recording()
                else:
                    reply.stop_recording()
            elif button == mouse.Button.x2 and pressed:
                pending["listen"] = not listening["value"]

        mouse_listener = mouse.Listener(on_click=on_click)
        mouse_listener.start()

        def on_press(key) -> None:
            if key == keyboard.Key.f9:
                pending["show"].set()
            elif key == keyboard.Key.f8 and reply_enabled["value"]:
                reply.start_recording()

        def on_release(key) -> None:
            if key == keyboard.Key.f8 and reply_enabled["value"]:
                reply.stop_recording()

        key_listener = keyboard.Listener(on_press=on_press, on_release=on_release)
        key_listener.start()
        log("Кнопки мыши: задняя — говорить, передняя — пауза субтитров.")
    except Exception as exc:  # noqa: BLE001
        log(f"Глобальные кнопки недоступны: {exc}")

    def pump() -> None:
        while True:
            try:
                event = events.get_nowait()
            except queue.Empty:
                break
            if event[0] == "partial":
                overlay.show_partial(event[1], event[2])
            elif event[0] == "final":
                overlay.show_final(event[1], event[2], event[3], event[4])
                if control is not None:
                    control.set_last(event[1], event[3])
            elif event[0] == "reply":
                overlay.show_reply(event[1], event[2], event[3], event[4])
                if control is not None:
                    control.set_last(event[1], event[2])
            elif event[0] == "reply_state":
                if control is not None:
                    control.set_reply_state(
                        {
                            "recording": "● Слушаю — отпусти кнопку",
                            "thinking": "Перевожу и озвучиваю…",
                            "speaking": "● Говорю в Discord…",
                            "idle": "Готов к ответу",
                        }.get(event[1], event[1])
                    )
            elif event[0] == "update":
                info = event[1]
                if control is not None:
                    if info is None:
                        control.clear_update()
                        control.set_update_status(
                            "Обновлений нет — установлена последняя версия."
                        )
                    else:
                        control.set_update_available(info)
                if info is not None:
                    log(f"Доступно обновление {info.version}.")
            elif event[0] == "update_error":
                if control is not None:
                    control.set_update_status(f"Обновления: {event[1]}")
            elif event[0] == "update_progress":
                if control is not None:
                    control.set_update_progress(int(event[1]))

    def poll() -> None:
        if pending["listen"] is not None:
            apply_listen(bool(pending["listen"]))
            pending["listen"] = None
        if pending["show"].is_set():
            pending["show"].clear()
            overlay.set_clickthrough(False)
            overlay.show()
            overlay.raise_()
            if control is not None:
                control.sync_visible(True)
        if pending["test"].is_set():
            pending["test"].clear()
            run_voice_test()
        pump()

    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(80)

    def log_health() -> None:
        # nvidia-smi может думать пару секунд — не подвешиваем интерфейс.
        threading.Thread(
            target=lambda: log(health_line()), name="health", daemon=True
        ).start()

    health_timer = QTimer()
    health_timer.setInterval(60000)
    health_timer.timeout.connect(log_health)
    health_timer.start()
    log_health()

    def shutdown() -> None:
        save_now()
        stop_passthrough()
        try:
            capture = state["capture"]
            if capture is not None:
                capture.stop()
        finally:
            asr.stop()
            jobs.put(None)
            for listener in (mouse_listener, key_listener):
                if listener is not None:
                    listener.stop()
            log("Завершение работы.")

    application.aboutToQuit.connect(shutdown)
    log("Оверлей и пульт запущены.")
    return application.exec()


# ----------------------------------------------------------------------------
# Проверка на файле (без окна)
# ----------------------------------------------------------------------------
def run_selftest(cfg: dict, wav: Path, target: str, log) -> int:
    import numpy as np

    from app.asr import StreamingASR
    from app.audiofile import decode_audio_file
    from app.translate import Translator

    events: queue.Queue = queue.Queue()
    translator = Translator(cfg["translate"], log=log)
    asr = StreamingASR(
        cfg["asr"],
        on_partial=lambda text, lang: events.put(("p", text, lang)),
        on_final=lambda text, lang, duration, forced: events.put(
            ("f", text, lang, duration, forced)
        ),
        log=log,
    )
    asr.start()

    audio = decode_audio_file(str(wav))
    log(f"Файл: {wav} — {len(audio) / 16000:.1f} с")
    block = 1600
    for start in range(0, len(audio), block):
        asr.feed(audio[start:start + block])
        time.sleep(0.1)
        _drain(events, translator, target, log)
    asr.feed(np.zeros(16000, dtype=np.float32))
    deadline = time.time() + 4.0
    while time.time() < deadline:
        time.sleep(0.15)
        _drain(events, translator, target, log)
    asr.stop()
    return 0


def _drain(events: queue.Queue, translator, target: str, log) -> None:
    while True:
        try:
            event = events.get_nowait()
        except queue.Empty:
            return
        if event[0] == "p":
            log(f"… [{event[2]}] {event[1]}")
            continue
        text, lang, duration, forced = event[1], event[2], event[3], event[4]
        mark = " (обрезано)" if forced else ""
        translated = translator.translate(text, lang, target)
        log(f"ГОТОВО [{lang}, {duration:.1f} с{mark}]: {text}")
        log(f"   → {target.upper()}: {translated}")


# ----------------------------------------------------------------------------
# Проверка живого захвата: проиграть файл и поймать его loopback-ом
# ----------------------------------------------------------------------------
def run_live_selftest(cfg: dict, media: Path, target: str, log) -> int:
    import sounddevice as sd

    from app.asr import StreamingASR
    from app.audio import LoopbackCapture
    from app.audiofile import decode_audio_file
    from app.translate import Translator

    events: queue.Queue = queue.Queue()
    translator = Translator(cfg["translate"], log=log)
    asr = StreamingASR(
        cfg["asr"],
        on_partial=lambda text, lang: events.put(("p", text, lang)),
        on_final=lambda text, lang, duration, forced: events.put(
            ("f", text, lang, duration, forced)
        ),
        log=log,
    )
    asr.start()
    capture = LoopbackCapture(
        on_audio=asr.feed,
        device_hint=cfg["capture"].get("device"),
        log=log,
    )
    capture.start()
    audio = decode_audio_file(str(media))
    log(f"Проигрываю {media.name} ({len(audio) / 16000:.1f} с) в устройство по умолчанию.")
    sd.play(audio * 0.5, samplerate=16000)
    sd.wait()
    deadline = time.time() + 6.0
    while time.time() < deadline:
        time.sleep(0.2)
        _drain(events, translator, target, log)
    capture.stop()
    asr.stop()
    return 0


# ----------------------------------------------------------------------------
# Проверка голосового ответа: текст → синтез → распознавание → перевод → озвучка
# ----------------------------------------------------------------------------
def run_reply_selftest(
    cfg: dict, text: str, my_lang: str, friend_lang: str, log
) -> int:
    import audioop

    import numpy as np

    from app.asr import StreamingASR
    from app.reply import ReplyEngine
    from app.translate import Translator

    translator = Translator(cfg["translate"], log=log)
    asr = StreamingASR(
        cfg["asr"],
        on_partial=lambda *_args: None,
        on_final=lambda *_args: None,
        log=log,
    )
    engine = ReplyEngine(
        cfg["reply"],
        cfg["tts"],
        translator,
        asr.model,
        log=log,
        on_state=lambda state: log(f"Ответ: {state}"),
        on_result=lambda orig, trans, lang, friend: log(
            f"РЕЗУЛЬТАТ [{lang} → {friend}]: {orig} → {trans}"
        ),
    )
    engine.my_language = my_lang
    log(f"Синтезирую фразу [{my_lang}]: {text}")
    samples = engine.speaker.synthesize(text, my_lang, rate=24000)
    if not len(samples):
        log("Синтез не удался.")
        return 1
    pcm16 = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
    converted, _ = audioop.ratecv(pcm16, 2, 1, 24000, 16000, None)
    audio = np.frombuffer(converted, dtype=np.int16).astype(np.float32) / 32768.0
    log(f"Смоделировал микрофон: {len(audio) / 16000:.1f} с")
    engine.process_audio(audio, friend_language=friend_lang)
    asr.stop()
    return 0


# ----------------------------------------------------------------------------
# Превью интерфейса (пульт + оверлей) в PNG
# ----------------------------------------------------------------------------
def run_ui_preview(cfg: dict, out_dir: Path, log) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from app.control import ControlWindow
    from app.overlay import Overlay

    application = QApplication(sys.argv)
    overlay = Overlay(cfg["overlay"], log=log, offscreen=True)
    overlay.show()
    sample_en = "Hey man, are you ready for the raid tonight? I think we need one more healer."
    sample_ru = "Эй, чувак, ты готов к сегодняшнему рейду? Я думаю, нам нужен ещё один целитель."
    overlay.show_final(sample_en, "en", sample_ru, "ru")

    def noop(*_args, **_kwargs):
        return None

    callbacks = {
        "on_overlay": noop,
        "on_device": noop,
        "on_capture": noop,
        "on_target": noop,
        "on_translate_mode": noop,
        "on_reset": noop,
        "on_listen": noop,
        "on_reply": noop,
        "on_reply_start": noop,
        "on_reply_stop": noop,
        "on_reply_test": noop,
        "on_update_check": noop,
        "on_update_install": noop,
    }
    control = ControlWindow(cfg, overlay, callbacks, log=log)
    control.setAttribute(Qt.WA_DontShowOnScreen, True)
    control.set_model("large-v3-turbo", "cuda")
    control.set_capture("fifine - Chat")
    control.set_last(sample_en, sample_ru)
    control.show()
    application.processEvents()

    ok_control = control.grab().save(str(out_dir / "control.png"))
    ok_overlay = overlay.grab().save(str(out_dir / "overlay.png"))
    log(
        "UI превью: пульт — "
        + ("ок" if ok_control else "ошибка")
        + ", оверлей — "
        + ("ок" if ok_overlay else "ошибка")
    )
    return 0 if ok_control and ok_overlay else 1


# ----------------------------------------------------------------------------
# Превью оверлея в PNG (без показа на экране)
# ----------------------------------------------------------------------------
def run_preview(cfg: dict, out: Path, log) -> int:
    from PySide6.QtWidgets import QApplication

    from app.overlay import Overlay

    application = QApplication(sys.argv)
    overlay = Overlay(cfg["overlay"], log=log, offscreen=True)
    overlay.show()
    overlay.show_final(
        "So, what do you think about the new update? I tried it yesterday and it feels much smoother.",
        "en",
        "Ну, что думаешь про новое обновление? Я вчера попробовал — работает заметно плавнее.",
        "ru",
    )
    application.processEvents()
    ok = overlay.grab().save(str(out))
    log(f"Превью сохранено: {out} ({'ок' if ok else 'ошибка'})")
    return 0 if ok else 1


# ----------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(description="Live Translator для Discord")
    parser.add_argument("--source", help="часть имени loopback-устройства")
    parser.add_argument("--target", help="язык перевода: ru, uk, en, fr")
    parser.add_argument("--selftest", metavar="WAV", help="прогнать аудиофайл без окна")
    parser.add_argument("--live", metavar="FILE", help="проиграть файл и поймать его захватом")
    parser.add_argument("--preview", metavar="PNG", help="сохранить превью оверлея")
    parser.add_argument("--ui-preview", metavar="DIR", help="сохранить превью пульта и оверлея")
    parser.add_argument("--reply-test", metavar="TEXT", help="проверить цепочку ответа на тексте")
    parser.add_argument("--my-lang", default="ru", help="мой язык для --reply-test")
    parser.add_argument("--reply-to", default="en", help="язык собеседника для --reply-test")
    args = parser.parse_args()

    log = make_logger()
    install_crash_handlers(log)
    cfg = settings_mod.load()
    target = args.target or cfg["translate"]["target"]

    if args.reply_test:
        return run_reply_selftest(
            cfg,
            args.reply_test,
            (args.my_lang or "ru").lower(),
            (args.reply_to or "en").lower(),
            log,
        )
    if args.ui_preview:
        return run_ui_preview(cfg, Path(args.ui_preview), log)
    if args.preview:
        return run_preview(cfg, Path(args.preview), log)
    if args.selftest:
        return run_selftest(cfg, Path(args.selftest), target, log)
    if args.live:
        return run_live_selftest(cfg, Path(args.live), target, log)
    return run_gui(cfg, args.source, target, log)


if __name__ == "__main__":
    raise SystemExit(main())
