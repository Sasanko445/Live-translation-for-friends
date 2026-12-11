# -*- coding: utf-8 -*-
"""Прозрачный оверлей субтитров поверх всех окон."""

from __future__ import annotations

import ctypes
from collections import deque

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QVBoxLayout, QWidget

from .translate import LANG_NAMES

POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right", "custom")


class Overlay(QWidget):
    def __init__(self, cfg: dict, log=print, offscreen: bool = False, on_reset=None, on_moved=None):
        super().__init__(None)
        self.cfg = cfg
        self.log = log
        self.on_moved = on_moved
        self._opacity = float(cfg.get("opacity", 0.72))
        self._width = int(cfg.get("width", 760))
        self._position = str(cfg.get("position") or "top-left")
        self._history = deque(maxlen=max(1, int(cfg.get("history", 2))))
        self._current = None
        self._partial = None
        self._drag_offset = None
        self._clickthrough = False

        self.setWindowTitle("Live Translator")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        if offscreen:
            self.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.setFixedWidth(self._width)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 11, 16, 12)
        layout.setSpacing(3)

        self.badge = QLabel("Live Translator · ожидание звука", self)
        self.badge.setObjectName("badge")
        self.orig = QLabel("", self)
        self.orig.setObjectName("orig")
        self.orig.setWordWrap(True)
        self.trans = QLabel("", self)
        self.trans.setObjectName("trans")
        self.trans.setWordWrap(True)
        self.prev = QLabel("", self)
        self.prev.setObjectName("prev")
        self.prev.setWordWrap(False)
        for widget in (self.badge, self.orig, self.trans, self.prev):
            layout.addWidget(widget)

        self.setStyleSheet(
            """
            QLabel { font-family: 'Segoe UI'; background: transparent; }
            QLabel#badge { color: rgba(255,255,255,115); font-size: 10px; letter-spacing: 1px; }
            QLabel#orig  { color: rgba(255,255,255,170); font-size: 15px; }
            QLabel#trans { color: rgba(255,255,255,255); font-size: 20px; font-weight: 600; }
            QLabel#prev  { color: rgba(255,255,255,90);  font-size: 12px; }
            """
        )

        self._context = QMenu(self)
        self._context.addAction("Скрыть (вернуть — F9)").triggered.connect(self.hide)
        self._lock_action = self._context.addAction("Не мешать мыши (клики сквозь)")
        self._lock_action.triggered.connect(lambda: self.set_clickthrough(True))
        if on_reset is not None:
            self._context.addAction("Определить язык заново").triggered.connect(on_reset)
        self._context.addSeparator()
        self._context.addAction("Выход").triggered.connect(
            lambda: QApplication.instance().quit()
        )

        self.prev.hide()
        self._reposition()

    # ------------------------------------------------------------------
    def show_partial(self, text: str, lang: str | None) -> None:
        self._partial = (text, lang)
        self.orig.setText(text)
        self.trans.setText("…")
        self._badge(lang, None, "распознаю")
        self._fit()

    def show_final(
        self,
        original: str,
        lang: str | None,
        translated: str,
        target: str | None,
    ) -> None:
        if self._current:
            self._history.append(self._current)
        translated = translated or original
        self._current = (original, translated, lang, target)
        self._partial = None
        self.orig.setText(original)
        self.trans.setText(translated)
        self._badge(lang, target)
        if self._history:
            prev = self._history[-1]
            line = f"{prev[0]}  →  {prev[1]}"
            self.prev.setText(line if len(line) < 150 else line[:147] + "…")
            self.prev.show()
        else:
            self.prev.hide()
        self._fit()

    def set_status(self, text: str) -> None:
        self.badge.setText("Live Translator · " + text)
        self._fit()

    def show_reply(
        self,
        original: str,
        translated: str,
        lang: str | None,
        target: str | None,
    ) -> None:
        self.orig.setText(original)
        self.trans.setText(translated)
        name = LANG_NAMES.get(lang, (lang or "").upper())
        other = LANG_NAMES.get(target, (target or "").upper())
        self.badge.setText(f"Live Translator · мой ответ · {name} → {other}")
        self._fit()

    # ------------------------------------------------------------------
    def _badge(self, lang: str | None, target: str | None, note: str = "") -> None:
        name = LANG_NAMES.get(lang, (lang or "").upper())
        if target:
            if lang and lang == target:
                text = f"{name} · оригинал"
            else:
                text = f"{name} → {LANG_NAMES.get(target, target.upper())}"
        else:
            text = f"{name} · {note}" if note else str(name)
        self.badge.setText("Live Translator · " + text)

    def _fit(self) -> None:
        self.adjustSize()
        self.setFixedWidth(self._width)
        if self._position != "custom":
            self._reposition()

    def _reposition(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        margin_x = int(self.cfg.get("margin_x", 24))
        margin_y = int(self.cfg.get("margin_y", 24))
        left = area.x() + margin_x
        right = area.x() + area.width() - self.width() - margin_x
        top = area.y() + margin_y
        bottom = area.y() + area.height() - self.height() - margin_y
        position = self._position

        if position == "top-right":
            x, y = right, top
        elif position == "bottom-left":
            x, y = left, bottom
        elif position == "bottom-right":
            x, y = right, bottom
        elif position == "custom":
            x = int(self.cfg.get("x") if self.cfg.get("x") is not None else left)
            y = int(self.cfg.get("y") if self.cfg.get("y") is not None else top)
        else:
            x, y = left, top

        self.move(max(area.x(), x), max(area.y(), y))

    # ------------------------------------------------------------------
    def set_position(self, position: str) -> None:
        self._position = position if position in POSITIONS else "top-left"
        self.cfg["position"] = self._position
        if self._position != "custom":
            self._reposition()

    def set_width(self, width: int) -> None:
        self._width = int(width)
        self.cfg["width"] = self._width
        self.setFixedWidth(self._width)
        self._fit()

    def set_opacity(self, value: float) -> None:
        self._opacity = max(0.05, min(1.0, float(value)))
        self.cfg["opacity"] = self._opacity
        self.update()

    def set_visible(self, visible: bool) -> None:
        if visible:
            self.show()
            self.raise_()
        else:
            self.hide()

    def set_clickthrough(self, enabled: bool) -> None:
        hwnd = int(self.winId())
        gwl_exstyle = -20
        ws_ex_layered = 0x00080000
        ws_ex_transparent = 0x00000020
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, gwl_exstyle)
        if enabled:
            style |= ws_ex_layered | ws_ex_transparent
        else:
            style &= ~ws_ex_transparent
        user32.SetWindowLongW(hwnd, gwl_exstyle, style)
        self._clickthrough = enabled
        self._lock_action.setText(
            "Вернуть клики (F9)" if enabled else "Не мешать мыши (клики сквозь)"
        )

    def toggle_clickthrough(self) -> None:
        self.set_clickthrough(not self._clickthrough)

    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)
        painter.fillPath(path, QColor(12, 14, 18, int(255 * self._opacity)))
        painter.setPen(QPen(QColor(255, 255, 255, 34), 1))
        painter.drawPath(path)

    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is None:
            return
        self._drag_offset = None
        self._position = "custom"
        self.cfg["position"] = "custom"
        self.cfg["x"] = self.x()
        self.cfg["y"] = self.y()
        if self.on_moved is not None:
            self.on_moved(self.x(), self.y())

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self._context.exec(event.globalPos())
