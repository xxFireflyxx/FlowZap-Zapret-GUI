"""Новогодняя гирлянда с плавным переливом лампочек."""

from datetime import date
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QWidget

from ui.theme import theme
from ui.widgets.snow import snow_in_season

def _height(dark: bool) -> int:
    return 23 if dark else 26


_BULBS_PER_SPAN = 8
_SPANS = 5
_CHASE_PERIOD = 2.8
_CHASE_CHANNELS = 3


def _channel_levels(phase: float) -> tuple[float, ...]:
    # Волны яркости смещены друг относительно друга, поэтому соседний
    # огонёк уже разгорается, когда текущий начинает гаснуть.
    return tuple(((1 + math.cos(phase - index * math.tau / _CHASE_CHANNELS)) / 2) ** 2.3
                 for index in range(_CHASE_CHANNELS))


class GarlandHeader(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._garland_key = None
        self._garland = QPixmap()
        self._lights = []
        self._phase = 0.0

    def advance_lights(self, seconds: float) -> None:
        self._phase = (self._phase + seconds * math.tau / _CHASE_PERIOD) % math.tau
        self.update(0, 0, self.width(), _height(theme.palette.is_dark))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not theme.animations or not snow_in_season(date.today()):
            return
        key = (self.width(), self.devicePixelRatioF(), theme.palette.is_dark)
        if key != self._garland_key:
            self._garland, self._lights = self._draw_garland(*key)
            self._garland_key = key
        painter = QPainter(self)
        painter.setClipRect(0, 0, self.width(), _height(theme.palette.is_dark))
        painter.drawPixmap(0, 0, self._garland)
        levels = _channel_levels(self._phase)
        for index, (position, glow) in enumerate(self._lights):
            level = levels[index % _CHASE_CHANNELS]
            if level >= 0.01:
                painter.setOpacity(level)
                painter.drawPixmap(position, glow)
        painter.end()

    @staticmethod
    def _draw_garland(width: int, scale: float, dark: bool) -> tuple[QPixmap, list[tuple[QPointF, QPixmap]]]:
        pixmap = QPixmap(math.ceil(width * scale), math.ceil(_height(dark) * scale))
        pixmap.setDevicePixelRatio(scale)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)

        inset = theme.metrics.padding_lg
        span = (width - 2 * inset) / _SPANS
        colors = ("#ef8b79", "#e7bb67", "#78cdb0", "#82baff") if dark else (
            "#bf594c", "#a67421", "#3b8872", "#4d7eb8",
        )
        glow_colors = ("#ff5347", "#ffae25", "#45eda4", "#589cff") if dark else (
            "#ff3024", "#ff9200", "#00bd74", "#167aff",
        )
        glows = [_glow_sprite(QColor(name), scale, dark) for name in glow_colors]
        lights = []
        cable = QColor("#6e7c91" if dark else "#818a98")
        for section in range(_SPANS):
            start = inset + section * span
            wire = QPainterPath(QPointF(start, 1.5))
            wire.quadTo(start + span / 2, 13, start + span, 1.5)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(cable, 1.0))
            painter.drawPath(wire)
            for index in range(_BULBS_PER_SPAN):
                position = (index + 0.5) / _BULBS_PER_SPAN
                x = start + span * position
                y = 1.5 + 23 * position * (1 - position)
                # Четыре цвета идут непрерывно через стыки, а загорается каждая третья лампочка.
                color_index = len(lights) % len(colors)
                bulb = QColor(colors[color_index])
                if not dark:
                    bulb = bulb.darker(115)
                offset = 11 if dark else 13
                lights.append((QPointF(x - offset, y + 6 - offset), glows[color_index]))
                painter.setPen(Qt.NoPen)
                painter.setBrush(cable)
                painter.drawRoundedRect(QRectF(x - 1.8, y - 0.5, 3.6, 3.2), 0.7, 0.7)
                _paint_glass(painter, x, y, bulb, dark)
        painter.end()
        return pixmap, lights


def _paint_glass(painter: QPainter, x: float, y: float, color: QColor, dark: bool) -> None:
    glass = QLinearGradient(x - 3.5, y + 3, x + 3.5, y + 7)
    glass.setColorAt(0, color.darker(155))
    glass.setColorAt(0.25, color.lighter(165))
    middle = QColor(color)
    middle.setAlpha(155 if dark else 105)
    glass.setColorAt(0.53, middle)
    glass.setColorAt(0.82, color.lighter(130))
    glass.setColorAt(1, color.darker(160))
    painter.setPen(QPen(color.darker(155), 0.55))
    painter.setBrush(glass)
    painter.drawEllipse(QRectF(x - 3.4, y + 1.2, 6.8, 7.2))

    filament = QColor("#382c35" if dark else "#795c45")
    painter.setPen(QPen(filament, 0.55, Qt.SolidLine, Qt.RoundCap))
    painter.drawLine(QPointF(x, y + 2.3), QPointF(x, y + 6.0))
    painter.drawLine(QPointF(x - 0.75, y + 5.6), QPointF(x + 0.75, y + 5.6))
    painter.setPen(QPen(QColor(255, 255, 255, 215), 0.85, Qt.SolidLine, Qt.RoundCap))
    painter.drawLine(QPointF(x - 1.65, y + 2.95), QPointF(x - 2.05, y + 4.35))
    painter.setPen(QPen(QColor(255, 255, 255, 120), 0.65, Qt.SolidLine, Qt.RoundCap))
    painter.drawLine(QPointF(x + 1.55, y + 6.45), QPointF(x + 0.9, y + 7.2))


def _glow_sprite(color: QColor, scale: float, dark: bool) -> QPixmap:
    size = 22 if dark else 26
    center = QPointF(size / 2, size / 2 - 0.8)
    pixmap = QPixmap(math.ceil(size * scale), math.ceil(size * scale))
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    halo = QRadialGradient(center, 10.5 if dark else 12.2)
    halo.setColorAt(0, QColor(color.red(), color.green(), color.blue(), 235))
    halo.setColorAt(0.35, QColor(color.red(), color.green(), color.blue(), 158 if dark else 180))
    halo.setColorAt(0.62, QColor(color.red(), color.green(), color.blue(), 67 if dark else 78))
    halo.setColorAt(1, Qt.transparent)
    painter.fillRect(QRectF(0, 0, size, size), halo)

    core = QRadialGradient(center, 3.8)
    core.setColorAt(0, QColor(255, 255, 239))
    core.setColorAt(0.36, color.lighter(160 if dark else 155))
    core.setColorAt(0.73, QColor(color.red(), color.green(), color.blue(), 207))
    core.setColorAt(1, Qt.transparent)
    painter.setPen(Qt.NoPen)
    painter.setBrush(core)
    painter.drawEllipse(center, 3.6, 3.8)
    filament = QColor(255, 255, 243, 240)
    painter.setPen(QPen(filament, 0.9, Qt.SolidLine, Qt.RoundCap))
    painter.drawLine(QPointF(center.x() - 0.7, center.y() + 0.3),
                     QPointF(center.x() + 0.7, center.y() + 0.3))
    painter.end()
    return pixmap
