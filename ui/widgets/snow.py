"""Новогодний снег для фонового виджета."""

from dataclasses import dataclass
from datetime import date
import math
import random

from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QRegion


def snow_in_season(day: date) -> bool:
    return (day.month == 12 and day.day >= 24) or (day.month == 1 and day.day <= 14)


# Каждый рисунок задан отрезками одного луча в долях радиуса.
_FLAKE_ARMS = (
    # Открытая звезда с длинными прямыми лучами.
    ((0, 0, 1, 0),),
    # Ветви расходятся широко, чтобы раздвоение читалось на ходу.
    ((0, 0, 0.82, 0), (0.45, 0, 0.83, 0.36), (0.45, 0, 0.83, -0.36)),
    # Ветвистая снежинка с двумя ярусами коротких иголок.
    ((0, 0, 1, 0), (0.32, 0, 0.49, 0.28), (0.32, 0, 0.49, -0.28),
     (0.62, 0, 0.78, 0.20), (0.62, 0, 0.78, -0.20)),
)


def _flake_shape(radius: float, segments: tuple) -> QPainterPath:
    path = QPainterPath()
    for arm in range(6):
        angle = arm * math.tau / 6
        x, y = math.cos(angle), math.sin(angle)
        for start_x, start_y, end_x, end_y in segments:
            path.moveTo(radius * (start_x * x - start_y * y), radius * (start_x * y + start_y * x))
            path.lineTo(radius * (end_x * x - end_y * y), radius * (end_x * y + end_y * x))
    return path


@dataclass
class _Particle:
    x: float
    y: float
    speed: float
    phase: float
    size: int
    pattern: int


class Snowfall:
    def __init__(self) -> None:
        self._paths = [
            [_flake_shape(radius, segments) for radius in (4.9, 5.95, 7.0)]
            for segments in _FLAKE_ARMS
        ]
        # Нормированные координаты сохраняют распределение при изменении окна.
        self._particles = [
            _Particle(random.random(), random.random(), random.uniform(12, 27),
                      random.uniform(0, math.tau),
                      random.randrange(3) + 4 if index < 18 else random.randrange(4),
                      index % len(_FLAKE_ARMS))
            for index in range(42)
        ]

    def advance(self, seconds: float, width: int, height: int, *, full_frame: bool = False) -> QRegion:
        dirty = QRegion()
        width, height = max(1, width), max(1, height)
        margin = 8 / height
        for particle in self._particles:
            old_x, old_y = particle.x, particle.y
            particle.phase += 0.75 * seconds
            particle.x = (particle.x + (5 + 9 * math.sin(particle.phase)) * seconds / width) % 1
            particle.y += particle.speed * seconds / height
            if particle.y > 1 + margin:
                particle.x = random.random()
                particle.y = -margin
            if full_frame:
                continue
            # Один прямоугольник на обе позиции с запасом на сглаживание.
            pad = particle.size + 3 if particle.size >= 4 else 3
            side = 2 * pad + 2
            x, y = math.floor(old_x * width) - pad, math.floor(old_y * height) - pad
            dx = math.floor(particle.x * width) - pad - x
            dy = math.floor(particle.y * height) - pad - y
            if abs(dx) < side and abs(dy) < side:
                dirty += QRect(x + min(dx, 0), y + min(dy, 0), side + abs(dx), side + abs(dy))
            else:
                # Переход через край окна.
                dirty += QRect(x, y, side, side)
                dirty += QRect(x + dx, y + dy, side, side)
        return dirty

    def paint(self, painter: QPainter, width: int, height: int, dark: bool) -> None:
        color = QColor("#e6f4ff" if dark else "#446887")
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.setOpacity(0.55 if dark else 0.60)
        for particle in self._particles:
            if particle.size < 4:
                radius = 0.9 + 0.23 * particle.size
                painter.drawEllipse(QPointF(particle.x * width, particle.y * height), radius, radius)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(color, 0.85, Qt.SolidLine, Qt.RoundCap))
        painter.setOpacity(0.66 if dark else 0.65)
        for particle in self._particles:
            if particle.size >= 4:
                painter.save()
                painter.translate(particle.x * width, particle.y * height)
                painter.rotate(16 * math.sin(particle.phase))
                painter.drawPath(self._paths[particle.pattern][particle.size - 4])
                painter.restore()
