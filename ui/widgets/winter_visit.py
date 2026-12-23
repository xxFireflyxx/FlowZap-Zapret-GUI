"""Редкий зимний проезд под пресетами главной вкладки."""

from datetime import date
from math import sin, tau
from random import randint

from PySide6.QtCore import QElapsedTimer, QEvent, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from ui.theme import theme
from ui.widgets.snow import snow_in_season


class WinterVisit(QWidget):
    def __init__(self, dashboard, path):
        super().__init__(dashboard)
        self._page = dashboard
        self._path = path
        self._image = QPixmap()
        self._sprite = QPixmap()
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hide()
        self._wait = QTimer(self)
        self._wait.setSingleShot(True)
        self._wait.setTimerType(Qt.PreciseTimer)
        self._wait.timeout.connect(self._start)
        self._clock = QElapsedTimer()
        self._frames = QTimer(self)
        self._frames.setTimerType(Qt.PreciseTimer)
        self._frames.setInterval(16)
        self._frames.timeout.connect(self._step)
        dashboard.installEventFilter(self)
        dashboard.window().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Hide:
            self._stop()
        elif event.type() in (QEvent.Show, QEvent.WindowStateChange):
            self.reset()
        return False

    def _allowed(self):
        return (theme.animations and self._page.isVisible()
                and not self._page.window().isMinimized()
                and snow_in_season(date.today()))

    def _stop(self):
        self._wait.stop()
        self._frames.stop()
        self.hide()

    def reset(self):
        self._stop()
        if self._allowed():
            self._wait.start(randint(300_000, 600_000))

    def _start(self):
        if not self._allowed():
            return
        if self._image.isNull():
            self._image.load(str(self._path))
            if self._image.isNull():
                return
        self._duration = randint(12_000, 15_000)
        self._clock.start()
        self._frames.start()
        self._step()

    def _step(self):
        self._progress = self._clock.elapsed() / self._duration
        if self._progress >= 1 or not self._allowed():
            self.reset()
            return
        h = 64
        self.setGeometry(0, self._page.height() - h - 4, self._page.width(), h)
        if not self.isVisible():
            self.lower()
            self.show()
        self.update()

    def paintEvent(self, event):
        t = self._progress
        h = self.height() - 8
        # Один раз уменьшаем сани под масштаб экрана, чтобы детали не мерцали.
        scale = self.devicePixelRatioF()
        pixels = round(h * scale)
        if self._sprite.height() != pixels or self._sprite.devicePixelRatio() != scale:
            self._sprite = self._image.scaledToHeight(pixels, Qt.SmoothTransformation)
            self._sprite.setDevicePixelRatio(scale)
        w = self._sprite.width() / scale
        x = (self.width() + w + 62) * t - w
        y = 4 + 2 * sin(tau * 3 * t)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(210, 241, 255))
            for i in range(12):
                p.setOpacity(.8 * (1 - i / 12))
                dy = (2 + i * .45) * sin(tau * 5 * t + i * 2.4)
                p.drawEllipse(QPointF(x + 4 - 5 * i, y + .81 * h + dy), 1.2, 1.2)
            p.setOpacity(1)
            p.drawPixmap(QPointF(round(x * scale) / scale, round(y * scale) / scale), self._sprite)
