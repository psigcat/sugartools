from __future__ import annotations

import time

from qgis.core import QgsTask
from qgis.PyQt.QtCore import (
    QCoreApplication,
    QEvent,
    QEventLoop,
    QObject,
    QRectF,
    Qt,
    QTimer,
    pyqtSlot,
)
from qgis.PyQt.QtGui import QColor, QPainter, QPalette, QPen
from qgis.PyQt.QtWidgets import QHBoxLayout, QTabWidget, QWidget

# Cross-compatible Qt5 / Qt6 enum resolution
_ANTIALIASING = getattr(QPainter, "RenderHint", QPainter).Antialiasing
_ROUND_CAP = getattr(Qt, "PenCapStyle", Qt).RoundCap
_RESIZE_EVENT = getattr(QEvent, "Type", QEvent).Resize
_SHOW_EVENT = getattr(QEvent, "Type", QEvent).Show
_ACTIVE_GROUP = getattr(QPalette, "ColorGroup", QPalette).Active
_HIGHLIGHT_ROLE = getattr(QPalette, "ColorRole", QPalette).Highlight
_WA_TRANSLUCENT = getattr(Qt, "WidgetAttribute", Qt).WA_TranslucentBackground
_WA_TRANSPARENT_MOUSE = getattr(Qt, "WidgetAttribute", Qt).WA_TransparentForMouseEvents
_EXCLUDE_USER_INPUT = getattr(
    QEventLoop, "ProcessEventsFlag", QEventLoop
).ExcludeUserInputEvents

_ALIGN = getattr(Qt, "AlignmentFlag", Qt)
ALIGN_TOP_RIGHT = _ALIGN.AlignTop | _ALIGN.AlignRight
ALIGN_CENTER = _ALIGN.AlignCenter


class WaitingSpinner(QWidget):
    """
    Reusable HiDPI circular loading indicator for PyQGIS plugins.
    Uses wall-clock elapsed time for consistent speed even under main-thread load,
    and defaults to floating in the upper-right corner of `parent` when `overlay=True`.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        size: int = 22,
        line_width: int = 3,
        arc_span_deg: int = 110,
        revolutions_per_sec: float = 1.6,
        step_deg: int | None = None,  # Kept for backward compatibility if passed by existing code
        fps: int = 60,
        color: QColor | None = None,
        overlay: bool = True,
        alignment: Qt.Alignment | None = None,
        center_on_parent: bool = False,
        margin: int | tuple[int, int] = (8, 4),
        disable_parent_when_spinning: bool = False,
    ) -> None:
        """
        :param parent: Parent widget (e.g. self.tabWidgetMain).
        :param size: Width and height of the spinner widget in pixels.
        :param line_width: Stroke thickness in pixels.
        :param arc_span_deg: Length of the active rotating arc in degrees.
        :param revolutions_per_sec: Rotation speed in full turns per second (1.6 = snappy).
        :param fps: Target refresh rate in frames per second.
        :param color: Custom QColor, or None to follow the active Qt theme highlight color.
        :param overlay: If True (default), floats above `parent` using `alignment` & `margin`.
                        Set to False when placing inside a QLayout.
        :param alignment: Corner/edge alignment when `overlay=True`. Defaults to Top-Right.
        :param center_on_parent: Shortcut that forces `overlay=True` and centers on `parent`.
        :param margin: (margin_x, margin_y) or uniform int offset from parent edges in pixels.
        :param disable_parent_when_spinning: Disables `parent` while active if True.
        """
        super().__init__(parent)

        self._line_width = float(line_width)
        self._arc_span_16th = int(arc_span_deg * 16)

        if step_deg is not None:
            self._deg_per_sec = float(step_deg * fps)
        else:
            self._deg_per_sec = float(revolutions_per_sec) * 360.0

        self._color = QColor(color) if color is not None else None
        self._disable_parent = disable_parent_when_spinning

        if isinstance(margin, int):
            self._margin_x = self._margin_y = margin
        else:
            self._margin_x, self._margin_y = margin

        if center_on_parent:
            self._overlay = True
            self._alignment = ALIGN_CENTER
        else:
            self._overlay = overlay
            self._alignment = alignment if alignment is not None else ALIGN_TOP_RIGHT

        self._angle = 0.0
        self._start_time = 0.0
        self._last_pump = 0.0
        self._active_count = 0
        self._min_pump_interval = 1.0 / max(15, fps)

        self.setFixedSize(size, size)
        self.setAttribute(_WA_TRANSLUCENT, True)
        if self._overlay:
            # Let mouse clicks pass through to underlying tabs/buttons when floating
            self.setAttribute(_WA_TRANSPARENT_MOUSE, True)

        self._timer = QTimer(self)
        self._timer.setInterval(max(10, int(1000 / fps)))
        self._timer.timeout.connect(self._on_tick)

        if self._overlay and parent is not None:
            parent.installEventFilter(self)

        self.hide()

    # ------------------------------------------------------------------
    # Convenience factories
    # ------------------------------------------------------------------
    @classmethod
    def attach_to_tab_corner(
        cls,
        tab_widget: QTabWidget,
        *,
        size: int = 18,
        line_width: int = 2,
        revolutions_per_sec: float = 1.6,
        color: QColor | None = None,
    ) -> WaitingSpinner:
        """
        Embeds the spinner inside QTabWidget's native TopRightCorner slot via a fixed-size
        container so showing/hiding never shifts the tab bar height.
        """
        container = QWidget(tab_widget)
        container.setFixedSize(size + 8, size + 4)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(4, 2, 4, 2)

        spinner = cls(
            container,
            size=size,
            line_width=line_width,
            revolutions_per_sec=revolutions_per_sec,
            color=color,
            overlay=False,
        )
        layout.addWidget(spinner)
        corner_enum = getattr(Qt, "Corner", Qt).TopRightCorner
        tab_widget.setCornerWidget(container, corner_enum)
        return spinner

    @classmethod
    def replace_widget(
        cls,
        target: QWidget,
        *,
        size: int = 22,
        line_width: int = 3,
        revolutions_per_sec: float = 1.6,
        color: QColor | None = None,
    ) -> WaitingSpinner:
        """Replaces an existing layout widget (e.g. a QProgressBar) inline."""
        parent = target.parentWidget()
        spinner = cls(
            parent,
            size=size,
            line_width=line_width,
            revolutions_per_sec=revolutions_per_sec,
            color=color,
            overlay=False,
        )
        if parent is not None and parent.layout() is not None:
            parent.layout().replaceWidget(target, spinner)

        target.hide()
        target.deleteLater()
        return spinner

    # ------------------------------------------------------------------
    # Public control API
    # ------------------------------------------------------------------
    @property
    def is_spinning(self) -> bool:
        return self._timer.isActive()

    def set_color(self, color: QColor | None) -> None:
        self._color = QColor(color) if color is not None else None
        self.update()

    def set_speed(self, revolutions_per_sec: float) -> None:
        """Adjust rotation speed dynamically (in full revolutions per second)."""
        self._deg_per_sec = float(revolutions_per_sec) * 360.0

    @pyqtSlot()
    def start(self) -> None:
        """Starts the spinner (or increments the active reference count if already running)."""
        self._active_count += 1
        if self._timer.isActive():
            if self._overlay:
                self._reposition_in_parent()
                self.raise_()
            return

        now = time.perf_counter()
        self._start_time = now
        self._last_pump = now
        self._angle = 0.0

        if self._overlay:
            self._reposition_in_parent()
            self.raise_()

        if self._disable_parent and self.parentWidget() is not None:
            self.parentWidget().setEnabled(False)

        self.show()
        self.repaint()
        self._timer.start()

    @pyqtSlot()
    def stop(self) -> None:
        """Decrements the active reference count and hides the spinner when it hits zero."""
        if self._active_count > 0:
            self._active_count -= 1

        if self._active_count == 0:
            self._shutdown()

    @pyqtSlot()
    def force_stop(self) -> None:
        """Immediately stops and hides the spinner regardless of nested start() calls."""
        self._active_count = 0
        self._shutdown()

    def pump(self) -> None:
        """
        Call from synchronous main-thread loops or QgsProcessingFeedback hooks
        to repaint smoothly at up to 60 FPS while blocking user click re-entrancy.
        """
        if not self._timer.isActive():
            return

        now = time.perf_counter()
        if now - self._last_pump >= self._min_pump_interval:
            self._last_pump = now
            self._update_angle(now)
            if self._overlay:
                self.raise_()
            self.repaint()
            QCoreApplication.processEvents(_EXCLUDE_USER_INPUT)

    def bind_task(self, task: QgsTask) -> QgsTask:
        """Starts the spinner and stops it automatically when `task` completes or terminates."""
        self.start()
        task.taskCompleted.connect(self.stop)
        task.taskTerminated.connect(self.stop)
        return task

    # ------------------------------------------------------------------
    # Internal positioning & painting
    # ------------------------------------------------------------------
    def _shutdown(self) -> None:
        self._timer.stop()
        if self._disable_parent and self.parentWidget() is not None:
            self.parentWidget().setEnabled(True)
        self.hide()

    def _reposition_in_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return

        pw, ph = parent.width(), parent.height()
        sw, sh = self.width(), self.height()

        if self._alignment & _ALIGN.AlignLeft:
            x = self._margin_x
        elif self._alignment & _ALIGN.AlignRight:
            x = pw - sw - self._margin_x
        else:
            x = (pw - sw) // 2

        if self._alignment & _ALIGN.AlignTop:
            y = self._margin_y
        elif self._alignment & _ALIGN.AlignBottom:
            y = ph - sh - self._margin_y
        else:
            y = (ph - sh) // 2

        self.move(max(0, x), max(0, y))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            self._overlay
            and watched is self.parentWidget()
            and event.type() in (_RESIZE_EVENT, _SHOW_EVENT)
        ):
            self._reposition_in_parent()
        return super().eventFilter(watched, event)

    def _update_angle(self, now: float | None = None) -> None:
        t = time.perf_counter() if now is None else now
        elapsed = t - self._start_time
        self._angle = -(elapsed * self._deg_per_sec) % 360.0

    def _on_tick(self) -> None:
        self._update_angle()
        self.update()

    def paintEvent(self, event) -> None:
        if not self._timer.isActive():
            return

        painter = QPainter(self)
        painter.setRenderHint(_ANTIALIASING, True)

        pad = self._line_width / 2.0 + 1.0
        rect = QRectF(pad, pad, self.width() - 2.0 * pad, self.height() - 2.0 * pad)

        base_color = self._color or self.palette().color(_ACTIVE_GROUP, _HIGHLIGHT_ROLE)

        track_color = QColor(base_color)
        track_color.setAlpha(45)

        painter.setPen(QPen(track_color, self._line_width))
        painter.drawEllipse(rect)

        arc_pen = QPen(base_color, self._line_width)
        arc_pen.setCapStyle(_ROUND_CAP)
        painter.setPen(arc_pen)
        painter.drawArc(rect, int(self._angle * 16), self._arc_span_16th)