"""
ui/widgets/aurora.py
------------
Фон окна с «северным сиянием»: три размытых цветных шара медленно летают
по прямой и отскакивают от краёв, как логотип DVD на старых телевизорах.

- Видимый шар ≈ радиус 150 px (вместе с ореолом — пятно 440×360); от края
  он отскакивает, зайдя за него на 25 px.
- Старт случайный при каждом включении: центры не ближе трети диагонали окна,
  и не все три летят в одну сторону.
- Шары проходят друг сквозь друга — сталкиваются только с краями.
- Таймер работает, только пока окно видно и сияние включено: в трее, в
  свёрнутом окне и в окне, которое давно не активно, процессор не тратится.

Цвета сияния — свои у каждой темы (Palette.aurora), у остальных общие
ui.theme.AURORA_DARK / AURORA_LIGHT. Сезонные эффекты обновляются чаще сияния.
"""

from datetime import date
import math
import random
import time

from PySide6.QtCore import QPoint, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap, QRadialGradient, QRegion, QTransform
from PySide6.QtWidgets import QFrame, QWidget

from ui.theme import AURORA_DARK, AURORA_LIGHT, theme
from ui.widgets.snow import Snowfall, snow_in_season

VISIBLE_R = 150      # радиус видимого шара
OVERSHOOT = 25       # насколько видимый шар заходит за край перед отскоком
BLOB_W, BLOB_H = 440, 360
AURORA_INTERVAL = 1000 // 15    # медленные пятна не требуют частой перерисовки
SEASONAL_INTERVAL = 25         # 40 кадр/с для снега и переходов огоньков
SEASONAL_AURORA_INTERVAL = 150  # медленное сияние под плавным снегом

# Профиль свечения: гаусс с σ ≈ 115 px, обрезанный к нулю на GLOW_R —
# полуяркость на ~135 px от центра, как у размытого пятна в макете.
GLOW_R = 340
GLOW_SIGMA = 115
GLOW_STOPS = 16
_tail = math.exp(-0.5 * (GLOW_R / GLOW_SIGMA) ** 2)
_GLOW_PROFILE = [
    max(0.0, (math.exp(-0.5 * (i / GLOW_STOPS * GLOW_R / GLOW_SIGMA) ** 2) - _tail) / (1 - _tail))
    for i in range(GLOW_STOPS + 1)
]

# Скорости, px/с (подобраны на макете для окна 1280×800):
# зелёное/акцентное, синее/фиолетовое, красное/розовое.
SPEEDS = [(27.4, 28.6), (32.3, 17.6), (24.9, 17.8)]


def _noise_tile(size: int = 128) -> QPixmap:
    """Мелкий шум для дизеринга: у плавного градиента на 8-битном экране
    видны ступеньки-кольца; почти невидимый шум поверх их разбивает."""
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    rnd = random.Random(1)
    for y in range(size):
        for x in range(size):
            v = 255 if rnd.random() < 0.5 else 0
            a = rnd.randint(1, 3)
            img.setPixelColor(x, y, QColor(v, v, v, a))
    return QPixmap.fromImage(img)


class AuroraBackground(QWidget):
    """Центральный виджет окна: рисует фон и шары, остальной интерфейс — поверх."""

    seasonal_frame = Signal(float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("aurora")
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self._enabled = False
        self._snow_allowed = False
        self._snow: Snowfall | None = None
        self._paused = False
        self._idle = False                    # окно давно не активно (MainWindow)
        self._blobs: list[list[float]] = []      # [x, y, vx, vy] — центр и скорость
        self._last = 0.0
        self._aurora_elapsed = 0.0
        self._noise: QPixmap | None = None
        self._sprites: list[QPixmap] = []     # готовые картинки шаров — градиент считается один раз
        self._sprites_key = None
        self._background = QPixmap()
        self._background_key = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(AURORA_INTERVAL)
        self._timer.timeout.connect(self._tick)

    # ── управление ─────────────────────────────────────────────────────

    def set_effects(self, enabled: bool, animations: bool) -> None:
        if enabled and not self._enabled:
            self._blobs = []          # новый случайный старт при каждом включении
            self._background_key = None
        self._enabled = enabled
        self._snow_allowed = animations
        self._sync_timer()
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_timer()

    def pause(self, paused: bool) -> None:
        """Окно свёрнуто / развёрнуто — MainWindow.changeEvent."""
        self._paused = paused
        self._sync_timer()

    def set_idle(self, idle: bool) -> None:
        """Окно давно не активно (за ним игра, другое окно): каждый кадр
        перерисовывает всё окно — незачем, пока на него не смотрят."""
        self._idle = idle
        self._sync_timer()

    def _sync_timer(self) -> None:
        visible = self.isVisible()
        if self._snow_allowed and snow_in_season(date.today()):
            if visible and self._snow is None:
                self._snow = Snowfall()
                self.update()
        elif self._snow is not None:
            self._snow = None
            self.update()
        run = (self._enabled or self._snow is not None) and visible and not self._paused and not self._idle
        interval = SEASONAL_INTERVAL if self._snow is not None else AURORA_INTERVAL
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)
        if run and not self._timer.isActive():
            self._last = time.monotonic()
            self._aurora_elapsed = 0.0
            self._timer.start()
        elif not run and self._timer.isActive():
            self._timer.stop()

    # ── движение ───────────────────────────────────────────────────────

    def _bounds(self) -> tuple[float, float, float, float]:
        lo = VISIBLE_R - OVERSHOOT
        return lo, lo, max(lo + 1, self.width() - lo), max(lo + 1, self.height() - lo)

    def _spawn(self) -> None:
        x0, y0, x1, y1 = self._bounds()
        min_dist = math.hypot(x1 - x0, y1 - y0) / 3
        for _ in range(200):
            pts = [(random.uniform(x0, x1), random.uniform(y0, y1)) for _ in SPEEDS]
            dirs = [(random.choice((-1, 1)), random.choice((-1, 1))) for _ in SPEEDS]
            far = all(math.dist(a, b) >= min_dist for i, a in enumerate(pts) for b in pts[i + 1:])
            if far and len(set(dirs)) > 1:
                break
        self._blobs = [[x, y, sx * dx, sy * dy] for (x, y), (sx, sy), (dx, dy) in zip(pts, SPEEDS, dirs)]

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.1, now - self._last)       # после паузы — без скачка
        refresh_season = int(now // 60) != int(self._last // 60)
        self._last = now
        if refresh_season:
            self._sync_timer()
        if self._enabled:
            self._aurora_elapsed += dt
        full_frame = self._enabled and (
            self._snow is None or self._aurora_elapsed >= (SEASONAL_AURORA_INTERVAL - SEASONAL_INTERVAL / 2) / 1000
        )
        if self._snow is not None:
            dirty = self._snow.advance(dt, self.width(), self.height(), full_frame=full_frame)
            self.seasonal_frame.emit(dt)
            if not full_frame:
                if not self._enabled:
                    dirty = self._visible_snow(dirty)
                if not dirty.isEmpty():
                    self.update(dirty)
        if full_frame:
            if self._blobs:
                self._move_blobs(self._aurora_elapsed)
            self._aurora_elapsed = 0.0
            self._background_key = None
            self.update()

    def _visible_snow(self, dirty: QRegion) -> QRegion:
        # Без сияния карточки непрозрачны. Учитываем прокрутку,
        # оставляем скругления и не мешаем анимации появления.
        inset = theme.metrics.corner_radius + 1
        for name in ("card", "tile"):
            for card in self.findChildren(QFrame, name):
                if not card.isVisible() or card.graphicsEffect() is not None:
                    continue
                inner = card.rect().adjusted(inset, 2, -inset, -2)
                covered = card.visibleRegion().intersected(inner)
                dirty -= covered.translated(card.mapTo(self, QPoint()))
        return dirty

    def _move_blobs(self, dt: float) -> None:
        x0, y0, x1, y1 = self._bounds()
        for b in self._blobs:
            b[0] += b[2] * dt
            b[1] += b[3] * dt
            if b[0] < x0 or b[0] > x1:
                b[2] = -b[2]
                b[0] = min(max(b[0], x0), x1)
            if b[1] < y0 or b[1] > y1:
                b[3] = -b[3]
                b[1] = min(max(b[1], y0), y1)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._blobs:                       # окно стало меньше — вернуть шары в поле
            x0, y0, x1, y1 = self._bounds()
            for b in self._blobs:
                b[0], b[1] = min(max(b[0], x0), x1), min(max(b[1], y0), y1)

    # ── отрисовка ──────────────────────────────────────────────────────

    def _colors(self) -> list[QColor]:
        pal = theme.palette
        names = pal.aurora or (AURORA_DARK if pal.is_dark else AURORA_LIGHT)
        alpha = pal.aurora_alpha or (0.34 if pal.is_dark else 0.5)
        colors = []
        for name in names:
            c = QColor(getattr(pal, name) if not name.startswith("#") else name)
            c.setAlphaF(alpha)
            colors.append(c)
        return colors

    def _get_sprites(self) -> list[QPixmap]:
        """Картинки шаров под текущую тему: гауссов спад вместо CSS blur(70px)
        из макета — яркий центр, мягкий хвост, без видимой границы."""
        key = (theme.current, self.devicePixelRatioF())
        if self._sprites_key == key:
            return self._sprites
        dpr = self.devicePixelRatioF()
        w, h = GLOW_R * 2, round(GLOW_R * 2 * BLOB_H / BLOB_W)
        self._sprites = []
        for color in self._colors():
            img = QImage(round(w * dpr), round(h * dpr), QImage.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
            img.fill(Qt.transparent)
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            grad = QRadialGradient(QPointF(0, 0), GLOW_R)
            for i in range(GLOW_STOPS + 1):
                c = QColor(color)
                c.setAlphaF(color.alphaF() * _GLOW_PROFILE[i])
                grad.setColorAt(i / GLOW_STOPS, c)
            p.setTransform(QTransform().translate(w / 2, h / 2).scale(1.0, BLOB_H / BLOB_W))
            p.setBrush(grad)
            p.drawEllipse(QPointF(0, 0), GLOW_R, GLOW_R)
            p.end()
            self._sprites.append(QPixmap.fromImage(img))
        self._sprites_key = key
        return self._sprites

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        if self._enabled and self._snow is not None:
            painter.drawPixmap(0, 0, self._aurora_background())
        else:
            painter.fillRect(self.rect(), QColor(theme.palette.bg_root))
        if self._enabled and self._snow is None:
            self._paint_aurora(painter)
        if self._snow is not None:
            self._snow.paint(painter, self.width(), self.height(), theme.palette.is_dark)

    def _aurora_background(self) -> QPixmap:
        """Между кадрами сияния снег рисуется поверх готового фона."""
        scale = self.devicePixelRatioF()
        key = (self.size(), theme.current, scale)
        if self._background_key != key:
            width, height = math.ceil(self.width() * scale), math.ceil(self.height() * scale)
            frame = self._background
            if frame.width() != width or frame.height() != height or frame.devicePixelRatio() != scale:
                frame = QPixmap(width, height)
                frame.setDevicePixelRatio(scale)
            frame.fill(QColor(theme.palette.bg_root))
            painter = QPainter(frame)
            self._paint_aurora(painter)
            painter.end()
            self._background = frame
            self._background_key = key
        return self._background

    def _paint_aurora(self, painter: QPainter) -> None:
        if not self._blobs:
            self._spawn()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        for (x, y, _vx, _vy), sprite in zip(self._blobs, self._get_sprites()):
            # Размер в логических пикселях: width() — в физических, и при
            # масштабе 150 % шар рисовался со сдвигом вверх-влево
            size = sprite.deviceIndependentSize()
            painter.drawPixmap(round(x - size.width() / 2), round(y - size.height() / 2), sprite)

        if self._noise is None:
            self._noise = _noise_tile()
        painter.drawTiledPixmap(self.rect(), self._noise)
