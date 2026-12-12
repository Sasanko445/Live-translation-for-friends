# -*- coding: utf-8 -*-
"""Окно-пульт приложения: субтитры, звук, ответ голосом."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .audio import list_loopback_devices
from .mic import list_input_devices
from .process_audio import list_app_processes
from .tts import VOICE_CHOICES, list_output_devices
from .version import current_version

class QuietComboBox(QComboBox):
    """Список, который не переключается колесом мыши сам по себе.

    Иначе случайное вращение колеса над панелью меняет язык, устройство
    или голос. Колесо работает только когда список в фокусе — то есть по
    нему щёлкнули мышью.
    """

    def wheelEvent(self, event):  # noqa: N802 — имя задано Qt
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


POSITIONS = [
    ("Слева сверху", "top-left"),
    ("Справа сверху", "top-right"),
    ("Слева снизу", "bottom-left"),
    ("Справа снизу", "bottom-right"),
    ("Как перетащили", "custom"),
]

LANGUAGES = [
    ("Русский", "ru"),
    ("Українська", "uk"),
    ("English", "en"),
    ("Français", "fr"),
]

STYLE = """
QWidget { background: #15181d; color: #e9ecf1; font-family: 'Segoe UI'; font-size: 12px; }
QLabel#title { font-size: 18px; font-weight: 600; background: transparent; }
QLabel#status { color: #b9c2cf; background: transparent; }
QLabel#last { color: #d7dde6; background: transparent; font-size: 11px; }
QLabel#hint { color: #8b94a3; background: transparent; font-size: 10px; }
QGroupBox { border: 1px solid #2b313b; border-radius: 8px; margin-top: 6px; padding: 8px 10px 5px 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #97a2b2; }
QComboBox, QSpinBox { background: #20242b; border: 1px solid #2f3641; border-radius: 6px; padding: 4px 8px; }
QComboBox QAbstractItemView { background: #20242b; selection-background-color: #2f6feb; }
QPushButton { background: #252b35; border: 1px solid #343c48; border-radius: 6px; padding: 5px 10px; }
QPushButton:hover { background: #2e3541; }
QPushButton:pressed { background: #20242b; }
QPushButton#hold { background: #2f6feb; border: 1px solid #4c8dff; padding: 8px; font-weight: 600; }
QPushButton#hold:pressed { background: #2457b8; }
QPushButton#listen:checked { background: #b8433c; border-color: #d4574f; }
QCheckBox { background: transparent; }
QSlider::groove:horizontal { height: 4px; background: #2b313b; border-radius: 2px; }
QSlider::handle:horizontal { background: #4c8dff; width: 14px; margin: -5px 0; border-radius: 7px; }
QScrollArea { background: transparent; border: 0; }
QScrollBar:vertical { background: #15181d; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #343c48; border-radius: 5px; min-height: 32px; }
QScrollBar::handle:vertical:hover { background: #3f4856; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""


class HoldButton(QPushButton):
    """Кнопка «нажми и держи»: запись идёт, пока держат мышью."""

    def __init__(self, text: str, on_start, on_stop, parent=None):
        super().__init__(text, parent)
        self._on_start = on_start
        self._on_stop = on_stop

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.setText("● Говорю… отпусти, чтобы перевести")
            self._on_start()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.setText("Удерживать и говорить")
            self._on_stop()
        super().mouseReleaseEvent(event)


class ControlWindow(QWidget):
    def __init__(self, cfg: dict, overlay, callbacks: dict, log=print):
        super().__init__()
        self.cfg = cfg
        self.overlay = overlay
        self.callbacks = callbacks
        self.log = log

        self.setWindowTitle("Live Translator — панель управления")
        self.setStyleSheet(STYLE)
        self.resize(480, 980)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)

        root = QVBoxLayout(body)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        title = QLabel("Live Translator")
        title.setObjectName("title")
        root.addWidget(title)

        self.status = QLabel("Модель загружается…")
        self.status.setObjectName("status")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        self.last = QLabel("Последняя фраза: —")
        self.last.setObjectName("last")
        self.last.setWordWrap(True)
        root.addWidget(self.last)

        # --- Субтитры ---------------------------------------------------
        subtitles = QGroupBox("Субтитры")
        sub_layout = QVBoxLayout(subtitles)
        sub_layout.setSpacing(6)

        self.show_check = QCheckBox("Показывать оверлей")
        self.show_check.setChecked(True)
        sub_layout.addWidget(self.show_check)

        row = QHBoxLayout()
        row.addWidget(QLabel("Положение:"))
        self.position_combo = QuietComboBox()
        for label, value in POSITIONS:
            self.position_combo.addItem(label, value)
        row.addWidget(self.position_combo, 1)
        sub_layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Ширина:"))
        self.width_spin = QSpinBox()
        self.width_spin.setRange(420, 1600)
        self.width_spin.setSingleStep(20)
        self.width_spin.setSuffix(" px")
        row.addWidget(self.width_spin, 1)
        reset_pos = QPushButton("Сбросить")
        reset_pos.setToolTip("Вернуть оверлей в левый верхний угол")
        row.addWidget(reset_pos)
        sub_layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Фон:"))
        self.opacity_slider = QSlider(Qt.Horizontal)
        self.opacity_slider.setRange(15, 100)
        self.opacity_label = QLabel("72%")
        self.opacity_label.setMinimumWidth(38)
        row.addWidget(self.opacity_slider, 1)
        row.addWidget(self.opacity_label)
        sub_layout.addLayout(row)

        root.addWidget(subtitles)

        # --- Звук -------------------------------------------------------
        sound = QGroupBox("Звук собеседника")
        sound_layout = QVBoxLayout(sound)
        sound_layout.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(QLabel("Слушать:"))
        self.source_combo = QuietComboBox()
        self.source_combo.addItem("Всё аудио с устройства", "all")
        self.source_combo.addItem("Только Discord", "discord")
        self.source_combo.addItem("Выбранное приложение", "process")
        row.addWidget(self.source_combo, 1)
        sound_layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Устройство:"))
        self.device_combo = QuietComboBox()
        row.addWidget(self.device_combo, 1)
        sound_layout.addLayout(row)

        self.process_box = QWidget()
        process_layout = QHBoxLayout(self.process_box)
        process_layout.setContentsMargins(0, 0, 0, 0)
        process_layout.addWidget(QLabel("Приложение:"))
        self.process_combo = QuietComboBox()
        process_layout.addWidget(self.process_combo, 1)
        self.process_refresh_btn = QPushButton("↻")
        self.process_refresh_btn.setToolTip("Обновить список приложений")
        self.process_refresh_btn.setFixedWidth(36)
        process_layout.addWidget(self.process_refresh_btn)
        sound_layout.addWidget(self.process_box)

        row = QHBoxLayout()
        row.addWidget(QLabel("Словарь:"))
        self.hotwords_edit = QLineEdit()
        self.hotwords_edit.setPlaceholderText(
            "ники, игры, термины — через запятую (необязательно)"
        )
        self.hotwords_edit.setToolTip(
            "Слова, которые распознавание часто путает: имена друзей, названия "
            "игр, сленг. Подсказка применяется к финальным субтитрам."
        )
        row.addWidget(self.hotwords_edit, 1)
        sound_layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Распознавание:"))
        self.asr_lang_combo = QuietComboBox()
        self.asr_lang_combo.addItem("Авто (определять)", "")
        for label, code in LANGUAGES:
            self.asr_lang_combo.addItem(label, code)
        self.asr_lang_combo.setToolTip(
            "Язык, на котором говорит собеседник. «Авто» — определять по речи; "
            "если французский распознаётся плохо, выбери «Français» — тогда "
            "модель не будет путать его с английским."
        )
        row.addWidget(self.asr_lang_combo, 1)
        sound_layout.addLayout(row)

        hint = QLabel(
            "«Только Discord» и «Выбранное приложение» берут звук самой "
            "программы, независимо от наушников. «Всё аудио» пишет выбранное "
            "устройство вывода — туда должны идти голоса из Discord."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        sound_layout.addWidget(hint)
        row = QHBoxLayout()
        self.listen_btn = QPushButton("Пауза субтитров")
        self.listen_btn.setObjectName("listen")
        self.listen_btn.setCheckable(True)
        row.addWidget(self.listen_btn)
        self.refresh_btn = QPushButton("Обновить список")
        row.addWidget(self.refresh_btn)
        row.addStretch(1)
        sound_layout.addLayout(row)
        root.addWidget(sound)

        # --- Ответ голосом ----------------------------------------------
        reply = QGroupBox("Ответ голосом")
        rep_layout = QVBoxLayout(reply)
        rep_layout.setSpacing(6)

        self.reply_check = QCheckBox("Кнопки мыши и озвучка включены")
        rep_layout.addWidget(self.reply_check)

        self.passthrough_check = QCheckBox("Мой голос в кабель")
        self.monitor_check = QCheckBox("Слышать перевод")
        checks = QHBoxLayout()
        checks.addWidget(self.passthrough_check)
        checks.addWidget(self.monitor_check)
        checks.addStretch(1)
        rep_layout.addLayout(checks)

        row = QHBoxLayout()
        row.addWidget(QLabel("Микрофон:"))
        self.mic_combo = QuietComboBox()
        row.addWidget(self.mic_combo, 1)
        rep_layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Мой язык:"))
        self.my_lang_combo = QuietComboBox()
        for label, value in LANGUAGES:
            self.my_lang_combo.addItem(label, value)
        row.addWidget(self.my_lang_combo, 1)
        rep_layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Собеседник:"))
        self.friend_lang_combo = QuietComboBox()
        self.friend_lang_combo.addItem("Определять сам", "auto")
        for label, value in LANGUAGES:
            self.friend_lang_combo.addItem(label, value)
        row.addWidget(self.friend_lang_combo, 1)
        rep_layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Голос:"))
        self.voice_combo = QuietComboBox()
        row.addWidget(self.voice_combo, 1)
        rep_layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Озвучивать в:"))
        self.out_combo = QuietComboBox()
        row.addWidget(self.out_combo, 1)
        rep_layout.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Слышать в:"))
        self.monitor_combo = QuietComboBox()
        row.addWidget(self.monitor_combo, 1)
        rep_layout.addLayout(row)

        self.hold_btn = HoldButton(
            "Удерживать и говорить",
            lambda: self.callbacks["on_reply_start"](),
            lambda: self.callbacks["on_reply_stop"](),
        )
        self.hold_btn.setObjectName("hold")
        rep_layout.addWidget(self.hold_btn)

        row = QHBoxLayout()
        self.test_btn = QPushButton("Проверить озвучку")
        row.addWidget(self.test_btn)
        self.reply_status = QLabel("Готов к ответу")
        self.reply_status.setObjectName("hint")
        row.addWidget(self.reply_status, 1)
        rep_layout.addLayout(row)

        hint = QLabel(
            "Задняя боковая кнопка мыши — говорить (держать), передняя — "
            "пауза субтитров. В Discord выбери микрофон CABLE Output."
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        rep_layout.addWidget(hint)
        root.addWidget(reply)

        # --- Перевод ----------------------------------------------------
        translation = QGroupBox("Перевод")
        tr_layout = QVBoxLayout(translation)
        tr_layout.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(QLabel("Режим:"))
        self.mode_combo = QuietComboBox()
        self.mode_combo.addItem("Онлайн — быстро", "online")
        self.mode_combo.addItem("Локально — без интернета", "local")
        row.addWidget(self.mode_combo, 1)
        tr_layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("На язык:"))
        self.target_combo = QuietComboBox()
        for label, value in LANGUAGES:
            self.target_combo.addItem(label, value)
        row.addWidget(self.target_combo, 1)
        tr_layout.addLayout(row)
        self.reset_lang_btn = QPushButton("Определить язык друга заново")
        tr_layout.addWidget(self.reset_lang_btn)
        root.addWidget(translation)

        # --- Обновления -------------------------------------------------
        updates = QGroupBox("Обновления")
        upd_layout = QVBoxLayout(updates)
        upd_layout.setSpacing(6)
        row = QHBoxLayout()
        self.version_label = QLabel(f"Версия {current_version()}")
        self.version_label.setObjectName("hint")
        row.addWidget(self.version_label, 1)
        self.update_btn = QPushButton("Проверить обновления")
        row.addWidget(self.update_btn)
        upd_layout.addLayout(row)
        self.update_status = QLabel("Проверка обновлений не настроена.")
        self.update_status.setObjectName("hint")
        self.update_status.setWordWrap(True)
        upd_layout.addWidget(self.update_status)
        root.addWidget(updates)
        self._update_info = None

        footer = QLabel(
            "F9 — вернуть оверлей, если он скрыт или пропускает клики. "
            "Оверлей можно перетаскивать мышью."
        )
        footer.setObjectName("hint")
        footer.setWordWrap(True)
        root.addWidget(footer)
        root.addStretch(1)

        # --- начальные значения ----------------------------------------
        overlay_cfg = cfg.get("overlay", {})
        self.position_combo.setCurrentIndex(
            max(0, self.position_combo.findData(overlay_cfg.get("position", "top-left")))
        )
        self.width_spin.setValue(int(overlay_cfg.get("width", 760)))
        opacity = int(round(float(overlay_cfg.get("opacity", 0.72)) * 100))
        self.opacity_slider.setValue(opacity)
        self.opacity_label.setText(f"{opacity}%")
        self.target_combo.setCurrentIndex(
            max(0, self.target_combo.findData(cfg.get("translate", {}).get("target", "ru")))
        )
        self.mode_combo.setCurrentIndex(
            max(0, self.mode_combo.findData(cfg.get("translate", {}).get("mode", "online")))
        )

        reply_cfg = cfg.get("reply", {})
        self.reply_check.blockSignals(True)
        self.reply_check.setChecked(bool(reply_cfg.get("enabled", True)))
        self.reply_check.blockSignals(False)
        self.passthrough_check.blockSignals(True)
        self.passthrough_check.setChecked(bool(reply_cfg.get("passthrough", False)))
        self.passthrough_check.blockSignals(False)
        self.monitor_check.blockSignals(True)
        self.monitor_check.setChecked(bool(reply_cfg.get("monitor", False)))
        self.monitor_check.blockSignals(False)
        self.my_lang_combo.setCurrentIndex(
            max(0, self.my_lang_combo.findData(reply_cfg.get("my_language", "ru")))
        )
        self.voices_cfg = dict(cfg.get("tts", {}).get("voices") or {})
        friend_lang = str(reply_cfg.get("friend_language") or "auto").lower()
        self.friend_lang_combo.setCurrentIndex(
            max(0, self.friend_lang_combo.findData(friend_lang))
        )
        self._fill_voices(friend_lang)

        self.refresh_devices(initial=cfg.get("capture", {}).get("device"))
        self.refresh_processes(initial=cfg.get("capture", {}).get("process"))
        capture_cfg = cfg.get("capture", {})
        self.source_combo.blockSignals(True)
        self.source_combo.setCurrentIndex(
            max(0, self.source_combo.findData(capture_cfg.get("mode", "all")))
        )
        self.source_combo.blockSignals(False)
        self.hotwords_edit.setText(str(cfg.get("asr", {}).get("hotwords") or ""))
        asr_lang = str(cfg.get("asr", {}).get("language") or "").lower()
        self.asr_lang_combo.blockSignals(True)
        self.asr_lang_combo.setCurrentIndex(
            max(0, self.asr_lang_combo.findData(asr_lang))
        )
        self.asr_lang_combo.blockSignals(False)
        self._source_changed()
        self.refresh_reply_devices(
            mic_hint=reply_cfg.get("device"),
            out_hint=reply_cfg.get("output_device"),
            monitor_hint=reply_cfg.get("monitor_device"),
        )

        # --- сигналы ----------------------------------------------------
        self.show_check.toggled.connect(
            lambda value: self.callbacks["on_overlay"]({"visible": value})
        )
        self.position_combo.currentIndexChanged.connect(
            lambda _: self.callbacks["on_overlay"](
                {"position": self.position_combo.currentData()}
            )
        )
        self.width_spin.valueChanged.connect(
            lambda value: self.callbacks["on_overlay"]({"width": value})
        )
        self.opacity_slider.valueChanged.connect(self._opacity_changed)
        self.device_combo.currentIndexChanged.connect(self._device_changed)
        self.source_combo.currentIndexChanged.connect(self._source_selected)
        self.process_combo.currentIndexChanged.connect(self._process_changed)
        self.process_refresh_btn.clicked.connect(lambda: self.refresh_processes())
        self.hotwords_edit.editingFinished.connect(
            lambda: self.callbacks["on_capture"](
                {"hotwords": self.hotwords_edit.text()}
            )
        )
        self.asr_lang_combo.currentIndexChanged.connect(
            lambda: self.callbacks["on_capture"](
                {"asr_language": self.asr_lang_combo.currentData()}
            )
        )
        self.target_combo.currentIndexChanged.connect(
            lambda _: self.callbacks["on_target"](self.target_combo.currentData())
        )
        self.mode_combo.currentIndexChanged.connect(
            lambda _: self.callbacks["on_translate_mode"](
                self.mode_combo.currentData()
            )
        )
        self.reset_lang_btn.clicked.connect(lambda: self.callbacks["on_reset"]())
        self.refresh_btn.clicked.connect(self._refresh_all)
        reset_pos.clicked.connect(self._reset_position)
        self.listen_btn.toggled.connect(
            lambda paused: self.callbacks["on_listen"](not paused)
        )
        self.reply_check.toggled.connect(
            lambda value: self.callbacks["on_reply"]({"enabled": value})
        )
        self.passthrough_check.toggled.connect(
            lambda value: self.callbacks["on_reply"]({"passthrough": value})
        )
        self.monitor_check.toggled.connect(
            lambda value: self.callbacks["on_reply"]({"monitor": value})
        )
        self.mic_combo.currentIndexChanged.connect(
            lambda _: self.callbacks["on_reply"]({"device": self.mic_combo.currentData()})
        )
        self.my_lang_combo.currentIndexChanged.connect(
            lambda _: self.callbacks["on_reply"](
                {"my_language": self.my_lang_combo.currentData()}
            )
        )
        self.friend_lang_combo.currentIndexChanged.connect(self._friend_lang_changed)
        self.voice_combo.currentIndexChanged.connect(self._voice_changed)
        self.out_combo.currentIndexChanged.connect(
            lambda _: self.callbacks["on_reply"](
                {"output_device": self.out_combo.currentData()}
            )
        )
        self.monitor_combo.currentIndexChanged.connect(
            lambda _: self.callbacks["on_reply"](
                {"monitor_device": self.monitor_combo.currentData()}
            )
        )
        self.test_btn.clicked.connect(lambda: self.callbacks["on_reply_test"]())
        self.update_btn.clicked.connect(self._update_clicked)

        for combo in self.findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(18)

        self.show_check.blockSignals(True)
        self.show_check.setChecked(overlay.isVisible())
        self.show_check.blockSignals(False)

    # ------------------------------------------------------------------
    def _fill_voices(self, lang) -> None:
        lang = lang if lang in VOICE_CHOICES else "en"
        self.voice_combo.blockSignals(True)
        self.voice_combo.clear()
        for label, voice in VOICE_CHOICES[lang]:
            self.voice_combo.addItem(label, voice)
        current = self.voices_cfg.get(lang)
        index = self.voice_combo.findData(current) if current else -1
        self.voice_combo.setCurrentIndex(index if index >= 0 else 0)
        self.voice_combo.blockSignals(False)

    def _friend_lang_changed(self, _index: int) -> None:
        lang = self.friend_lang_combo.currentData()
        self._fill_voices(lang)
        self.callbacks["on_reply"]({"friend_language": lang})

    def _voice_changed(self, _index: int) -> None:
        voice = self.voice_combo.currentData()
        if not voice:
            return
        lang = self.friend_lang_combo.currentData()
        if lang not in VOICE_CHOICES:
            lang = "en"
        self.voices_cfg[lang] = voice
        self.callbacks["on_reply"]({"voice": {"lang": lang, "voice": voice}})

    def _opacity_changed(self, value: int) -> None:
        self.opacity_label.setText(f"{value}%")
        self.callbacks["on_overlay"]({"opacity": value / 100.0})

    def _device_changed(self, _index: int) -> None:
        if self.device_combo.currentIndex() < 0:
            return
        self.callbacks["on_device"](self.device_combo.currentData())

    def _source_changed(self) -> None:
        mode = self.source_combo.currentData() or "all"
        self.device_combo.setEnabled(mode == "all")
        self.process_box.setVisible(mode == "process")

    def _source_selected(self, _index: int) -> None:
        self._source_changed()
        self.callbacks["on_capture"]({"mode": self.source_combo.currentData()})

    def _process_changed(self, _index: int) -> None:
        data = self.process_combo.currentData()
        if data:
            self.callbacks["on_capture"]({"mode": "process", "process": data})

    def _reset_position(self) -> None:
        self.position_combo.setCurrentIndex(0)
        self.callbacks["on_overlay"]({"position": "top-left"})

    def _refresh_all(self) -> None:
        self.refresh_devices()
        self.refresh_reply_devices()
        self.refresh_processes()

    # ------------------------------------------------------------------
    def refresh_processes(self, initial=None) -> None:
        target = initial if initial is not None else self.process_combo.currentData()
        self.process_combo.blockSignals(True)
        self.process_combo.clear()
        self.process_combo.addItem("— выбери приложение —", None)
        for label, exe in list_app_processes():
            self.process_combo.addItem(label, exe)
        if target:
            index = self.process_combo.findData(target)
            if index < 0:
                self.process_combo.addItem(str(target), target)
                index = self.process_combo.count() - 1
            self.process_combo.setCurrentIndex(index)
        self.process_combo.blockSignals(False)

    # ------------------------------------------------------------------
    def refresh_devices(self, initial=None) -> None:
        target = initial if initial is not None else self.device_combo.currentData()
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        self.device_combo.addItem("По умолчанию (система)", None)
        for label, hint in list_loopback_devices():
            self.device_combo.addItem(label, hint)
        index = self.device_combo.findData(target)
        self.device_combo.setCurrentIndex(index if index >= 0 else 0)
        self.device_combo.blockSignals(False)

    def refresh_reply_devices(self, mic_hint=None, out_hint=None, monitor_hint=None) -> None:
        mic = mic_hint if mic_hint is not None else self.mic_combo.currentData()
        out = out_hint if out_hint is not None else self.out_combo.currentData()
        monitor = (
            monitor_hint
            if monitor_hint is not None
            else self.monitor_combo.currentData()
        )

        def pick(combo: QComboBox, value) -> int:
            if value is None:
                return 0
            index = combo.findData(value)
            if index >= 0:
                return index
            # Настройки могли сохранить короткое имя (MME обрезает название).
            needle = str(value).lower()
            for i in range(combo.count()):
                data = combo.itemData(i)
                if data and needle in str(data).lower():
                    return i
            return 0

        self.mic_combo.blockSignals(True)
        self.mic_combo.clear()
        self.mic_combo.addItem("По умолчанию (система)", None)
        for label, hint in list_input_devices():
            self.mic_combo.addItem(label, hint)
        self.mic_combo.setCurrentIndex(pick(self.mic_combo, mic))
        self.mic_combo.blockSignals(False)

        self.out_combo.blockSignals(True)
        self.out_combo.clear()
        self.out_combo.addItem("По умолчанию (система)", None)
        for label, hint in list_output_devices():
            self.out_combo.addItem(label, hint)
        self.out_combo.setCurrentIndex(pick(self.out_combo, out))
        self.out_combo.blockSignals(False)

        self.monitor_combo.blockSignals(True)
        self.monitor_combo.clear()
        self.monitor_combo.addItem("По умолчанию (система)", None)
        for label, hint in list_output_devices():
            self.monitor_combo.addItem(label, hint)
        self.monitor_combo.setCurrentIndex(pick(self.monitor_combo, monitor))
        self.monitor_combo.blockSignals(False)

    # ------------------------------------------------------------------
    def set_model(self, name: str, device: str) -> None:
        self.status.setText(f"Модель: {name} ({device}). Захват звука работает.")

    def set_capture(self, name: str | None) -> None:
        self.status.setText(f"Слушаю: {name or '—'}")

    def set_status(self, text: str) -> None:
        self.status.setText(text)

    def set_reply_state(self, text: str) -> None:
        self.reply_status.setText(text)

    def _update_clicked(self) -> None:
        if self._update_info is not None:
            self.callbacks["on_update_install"](self._update_info)
        else:
            self.callbacks["on_update_check"]()

    def set_update_status(self, text: str) -> None:
        self.update_status.setText(text)

    def set_update_available(self, info) -> None:
        self._update_info = info
        notes = (info.notes or "").strip()
        if len(notes) > 280:
            notes = notes[:277] + "…"
        text = info.summary()
        if notes:
            text += "\n" + notes
        self.update_status.setText(text)
        self.version_label.setText(f"Версия {current_version()} → {info.version}")
        self.update_btn.setText("Скачать и установить" if info.setup_url else "Открыть релиз")

    def set_update_progress(self, percent: int) -> None:
        self.update_status.setText(f"Скачиваю обновление… {percent}%")

    def clear_update(self) -> None:
        self._update_info = None
        self.version_label.setText(f"Версия {current_version()}")
        self.update_btn.setText("Проверить обновления")

    def sync_listen(self, listening: bool) -> None:
        self.listen_btn.blockSignals(True)
        self.listen_btn.setChecked(not listening)
        self.listen_btn.setText("Пауза субтитров" if listening else "Продолжить субтитры")
        self.listen_btn.blockSignals(False)

    def set_last(self, original: str, translated: str) -> None:
        short = original if len(original) <= 160 else original[:157] + "…"
        self.last.setText(f"Последняя фраза: {short}\n→ {translated}")

    def sync_position(self) -> None:
        self.position_combo.blockSignals(True)
        self.position_combo.setCurrentIndex(self.position_combo.findData("custom"))
        self.position_combo.blockSignals(False)

    def sync_visible(self, visible: bool) -> None:
        self.show_check.blockSignals(True)
        self.show_check.setChecked(visible)
        self.show_check.blockSignals(False)

    def closeEvent(self, event) -> None:  # noqa: N802
        application = QApplication.instance()
        if application is not None:
            application.quit()
