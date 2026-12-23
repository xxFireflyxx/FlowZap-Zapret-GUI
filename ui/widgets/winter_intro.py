"""Зимняя заставка при запуске FlowZap."""

from datetime import date

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from ui.theme import theme
from ui.widgets.animation import IntroSplash
from ui.widgets.snow import snow_in_season


class WinterIntroSplash(IntroSplash):
    """Название проявляется за санями, пока они пересекают окно."""

    DELAY_MS, FADE_IN_MS, HOLD_MS, FADE_OUT_MS = 80, 2020, 500, 400
    SLEIGH_HEIGHT = 90

    def __init__(self, parent: QWidget, icon: QIcon, on_fade_out, sleigh: QPixmap) -> None:
        super().__init__(parent, icon, on_fade_out)
        self._sleigh = sleigh
        self._flight = 0.0

    def _step_in(self, t) -> None:
        # Плавный разгон в начале пролёта.
        t = float(t)
        self._flight = t - 0.22 * t * (1 - t) ** 3
        self._opacity = 1.0
        self.update()

    def paintEvent(self, _event) -> None:
        if self._opacity <= 0.0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setOpacity(self._opacity)
        width = self.width()
        height = self.SLEIGH_HEIGHT
        half_width = self._sleigh.width() * height / self._sleigh.height() / 2
        left_margin, right_margin = half_width, half_width + 95
        x = self._flight * (width + left_margin + right_margin) - left_margin
        rear_x = x - half_width
        y = self.height() / 2
        title = QRectF(width / 2 - 125, y - 27 - self._lift, 250, 54)

        # Буквы открываются, когда сани проезжают дальше.
        painter.save()
        reveal_edge = rear_x + 2
        reveal = min(title.width(), max(0.0, reveal_edge - title.left()))
        painter.setClipRect(QRectF(title.left(), title.top(), reveal, title.height()))
        font = QFont(theme.typography.family_ui)
        font.setPixelSize(40)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(theme.palette.text_primary))
        painter.drawText(title, Qt.AlignCenter, "FlowZap")
        painter.restore()

        if self._flight < 1:
            color = QColor("#d8f6ff" if theme.palette.is_dark else "#357da2")
            painter.setBrush(color)
            painter.setPen(Qt.NoPen)
            for offset, dy, radius, opacity in (
                (64, 11, 2.4, .94), (78, 20, 1.5, .76), (89, 5, 2.2, .79),
                (105, 15, 1.8, .64), (120, 26, 1.2, .48), (133, 9, 1.6, .42),
                (148, 17, 1.2, .30),
            ):
                painter.setOpacity(opacity * self._opacity)
                painter.drawEllipse(QPointF(rear_x + 65 - offset, y + 23 + dy), radius, radius)

            painter.setOpacity(self._opacity)
            area = QRectF(rear_x, y - height / 2, half_width * 2, height)
            painter.drawPixmap(area, self._sleigh, QRectF(self._sleigh.rect()))
        painter.end()


def create_winter_intro(
    parent: QWidget, icon: QIcon, on_fade_out, sleigh_path: str
) -> WinterIntroSplash | None:
    if not snow_in_season(date.today()):
        return None
    sleigh = QPixmap(sleigh_path)
    if sleigh.isNull():
        return None
    return WinterIntroSplash(parent, icon, on_fade_out, sleigh)
