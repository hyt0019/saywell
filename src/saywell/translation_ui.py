"""Selection translation on screen: the small button that appears after selecting text, the
popup with the translation, and the controller that ties reading, translating, copying and
replacing together.

Both windows never take the focus: the program the text was selected in stays in front with
its selection, so 替换 can type over it and the user can keep working with the popup open.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import datetime

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QGuiApplication,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .brand import bird_rect, draw_swallow, draw_tile, squircle
from .translation import LANGUAGES, STYLES, Translation, target_language
from .theme import is_dark, styled, tone
from .ui import INK, Glyph, LogoLabel, Segmented, Spinner, ThemedLabel, Tween, label, make_button

FAINT = "#958C7F"
WIDTH = 384  # The panel's width until it is resized by hand.
MIN_WIDTH, MIN_ROOM = 320, 60
EDGE = 8  # How close to the panel's right or bottom edge the pointer resizes it.
ICON_SECONDS = 4.0  # The button goes away unless it is used or hovered.
ICON_SIZES = {"small": 24, "medium": 30, "large": 38}
NEAR = 120  # How close (physical pixels) the mouse must be to the selection for it to count.
STYLE_KEYS = tuple(STYLES)


def to_logical(x: int, y: int) -> QPoint:
    """A point in physical pixels (hooks, UI Automation) as Qt places windows. Qt keeps each
    screen's top-left corner in physical pixels and scales from there."""
    for screen in QGuiApplication.screens():
        area, ratio = screen.geometry(), screen.devicePixelRatio()
        left, top = area.x(), area.y()
        if left <= x < left + area.width() * ratio and top <= y < top + area.height() * ratio:
            return QPoint(round(left + (x - left) / ratio), round(top + (y - top) / ratio))
    return QPoint(x, y)


def logical_rect(rect: tuple[int, int, int, int]) -> QRect:
    top_left = to_logical(rect[0], rect[1])
    bottom_right = to_logical(rect[2], rect[3])
    return QRect(top_left, bottom_right)


def near(point: tuple[int, int], area: tuple[int, int, int, int] | None) -> bool:
    if area is None:
        return True  # The program does not say where; trust the gesture.
    x, y = point
    left, top, right, bottom = area
    return left - NEAR <= x <= right + NEAR and top - NEAR <= y <= bottom + NEAR


class Floating(QWidget):
    """A window that stays on top and is never activated, so clicks on it leave the focus
    where it was."""

    def __init__(self):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fade = Tween(self, duration=160, on_change=self._faded)

    def appear(self):
        if not self.isVisible():
            self.fade.to(0.0, animate=False)
            self.setWindowOpacity(0.0)
            self.show()
        self.fade.to(1.0)

    def vanish(self):
        if self.isVisible():
            self.fade.to(0.0, 140)

    def _faded(self):
        self.setWindowOpacity(max(0.0, min(1.0, self.fade.value)))
        if self.fade.value <= 0.001 and self.fade.target == 0.0 and self.isVisible():
            self.hide()

    def contains_physical(self, x: int, y: int) -> bool:
        return self.isVisible() and self.frameGeometry().contains(to_logical(x, y))


class SelectionIcon(Floating):
    """A small button beside the selection: the app's own swallow, so it is plainly ours. Click it
    to translate."""

    clicked = Signal()
    MARGIN = 8  # Room for the shadow.

    def __init__(self):
        super().__init__()
        self.size = ICON_SIZES["medium"]
        self.opacity = 1.0  # Until the mouse comes over it.
        self.setFixedSize(self.size + 2 * self.MARGIN, self.size + 2 * self.MARGIN)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("翻译选中的文字")
        self.hover = Tween(self, duration=120)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.vanish)

    def set_look(self, size: str, opacity: int):
        """Its size ("small", "medium" or "large") and opacity in percent, as the settings say."""
        self.size = ICON_SIZES.get(size, ICON_SIZES["medium"])
        self.opacity = max(0.3, min(1.0, opacity / 100))
        self.setFixedSize(self.size + 2 * self.MARGIN, self.size + 2 * self.MARGIN)
        self.update()

    def show_at(self, point: QPoint):
        """Just below and right of where the mouse let go, inside the screen."""
        screen = (QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()).availableGeometry()
        x = min(point.x() + 6, screen.right() - self.width())
        y = point.y() + 10
        if y + self.height() > screen.bottom():
            y = point.y() - self.height() - 6
        self.move(x, y)
        self.appear()
        self.timer.start(int(ICON_SECONDS * 1000))

    def enterEvent(self, event):
        self.hover.to(1.0)
        self.timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hover.to(0.0, 200)
        self.timer.start(1500)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.timer.stop()
            self.hide()
            self.clicked.emit()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_selection_button(painter, QRectF(self.MARGIN, self.MARGIN, self.size, self.size),
                               self.hover.value, self.opacity)


def paint_selection_button(painter: QPainter, box: QRectF, hover: float, opacity: float) -> None:
    """The button beside a selection, in box: the app's tile with a soft shadow, as opaque as
    asked until the mouse is over it (hover 1), and the dark tile in the dark theme."""
    night = is_dark()
    painter.save()
    painter.setOpacity(opacity + (1 - opacity) * hover)
    lift = 1.2 * hover  # Rises a little under the mouse.
    box = box.translated(0, -lift)
    painter.setPen(Qt.PenStyle.NoPen)
    # A soft shadow on whatever is below: many faint layers, so it has no edge.
    shade = (0, 0, 0, 14 + round(4 * hover)) if night else (60, 42, 20, 8 + round(3 * hover))
    for step in range(7):
        spread = 0.6 + step * 0.85
        painter.setBrush(QColor(*shade))
        painter.drawPath(squircle(box.adjusted(-spread, -spread + 2.2 + lift, spread, spread + 2.2 + lift)))
    draw_tile(painter, box, rim=36, night=night)  # The shadow already sets it apart.
    draw_swallow(painter, bird_rect(box), night=night)
    painter.restore()


class SelectionButtonPreview(QWidget):
    """The settings' preview of the button: a line of selected text with the button after it,
    at the chosen size and opacity; it turns fully opaque under the mouse, as the real one does."""

    LEAD, CHOSEN, AFTER = "在别的程序里选中", "一段文字", "鼠标移到按钮上时完全不透明"

    def __init__(self):
        super().__init__()
        self.size = ICON_SIZES["medium"]
        self.opacity = 1.0
        self.hover = Tween(self, duration=120)
        self.setMouseTracking(True)
        self.setFixedHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_look(self, size: str, opacity: int):
        self.size = ICON_SIZES.get(size, ICON_SIZES["medium"])
        self.opacity = max(0.3, min(1.0, opacity / 100))
        self.update()

    def text_font(self) -> QFont:
        font = self.font()
        font.setPixelSize(13)
        return font

    def button_rect(self) -> QRectF:
        metrics = QFontMetricsF(self.text_font())
        x = 18 + metrics.horizontalAdvance(self.LEAD + self.CHOSEN) + 6
        return QRectF(x, (self.height() - self.size) / 2 + 1, self.size, self.size)

    def mouseMoveEvent(self, event):
        inside = self.button_rect().adjusted(-4, -4, 4, 4).contains(event.position())
        self.hover.to(1.0 if inside else 0.0, None if inside else 200)

    def leaveEvent(self, event):
        self.hover.to(0.0, 200)
        super().leaveEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(tone("#E8E0D3"), 1))
        painter.setBrush(tone("#F6F1E8"))
        painter.drawRoundedRect(area, 10, 10)
        font = self.text_font()
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        baseline = self.height() / 2 + (metrics.ascent() - metrics.descent()) / 2
        x = 18.0
        painter.setPen(tone(INK))
        painter.drawText(QPointF(x, baseline), self.LEAD)
        x += metrics.horizontalAdvance(self.LEAD)
        width = metrics.horizontalAdvance(self.CHOSEN)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tone("#D8DBEE"))
        painter.drawRoundedRect(QRectF(x - 1, baseline - metrics.ascent() - 1, width + 2, metrics.height() + 2), 3, 3)
        painter.setPen(tone(INK))
        painter.drawText(QPointF(x, baseline), self.CHOSEN)
        button = self.button_rect()
        paint_selection_button(painter, button, self.hover.value, self.opacity)
        painter.setPen(tone(FAINT))
        painter.drawText(QPointF(button.right() + 12, baseline), self.AFTER)


class ResizeGrip(QWidget):
    """Three faint dots in the panel's bottom-right corner, saying it can be pulled bigger.
    Only drawn: the panel's own edges take the drag."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFixedSize(14, 14)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tone("#CFC6B8"))
        for x, y in ((9, 4), (4, 9), (9, 9)):
            painter.drawEllipse(QRectF(x - 1.2, y - 1.2, 2.4, 2.4))


class TranslationPopup(Floating):
    """The translation beside the selection: where it goes, the original in brief, the
    translation (with senses for a single word), and copy and replace. Its right and bottom
    edges resize it: the width is kept as set, the height becomes the most the translation
    may take before it scrolls."""

    copy = Signal()
    replace_selection = Signal()
    language = Signal(str)  # Another target language was chosen.
    style = Signal(str)  # Another style was chosen.
    retry = Signal()
    closed = Signal()
    resized = Signal(int, int)  # Width and room, once a resize by hand is let go.

    def __init__(self):
        super().__init__()
        self.panel_width = WIDTH
        self.room = 0  # 0: grow to about half the screen.
        self.resizing: tuple | None = None  # (right, bottom, where it began, width, room)
        self.setFixedWidth(WIDTH + 28)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 8, 14, 20)
        self.panel = QFrame()
        self.panel.setObjectName("translationPanel")
        styled(self.panel, 
            "QFrame#translationPanel { background: #FFFCF7; border: 1px solid #E8E0D3; border-radius: 14px; }"
        )
        shadow = QGraphicsDropShadowEffect(self.panel)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 40))
        self.panel.setGraphicsEffect(shadow)
        self.panel.setMouseTracking(True)
        self.panel.installEventFilter(self)
        outer.addWidget(self.panel)
        self.grip = ResizeGrip(self.panel)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(16, 10, 10, 12)
        layout.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(6)
        mark = LogoLabel(18)
        mark.setToolTip("好好说 · 划词翻译")
        head.addWidget(mark)
        head.addSpacing(-2)
        self.route = make_button("", None, "heroChip")
        self.route.set_trailing(Glyph.CHEVRON_DOWN)
        self.route.setToolTip("换一种目标语言")
        self.route.clicked.connect(self.toggle_languages)
        head.addWidget(self.route)
        head.addStretch()
        # The style, one click away; small, so the head stays one line.
        self.styles = Segmented(tuple(name for name, _rule in STYLES.values()))
        for button in self.styles.buttons:
            button.look = replace(button.look, height=24, padding=9, size=12)
            button.setMinimumWidth(0)
            button.updateGeometry()
        self.styles.setToolTip("自然：地道通顺；正式：适合邮件和文档；直译：贴近原文，方便对照学习")
        self.styles.changed.connect(lambda index: self.style.emit(STYLE_KEYS[index]))
        head.addWidget(self.styles, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addSpacing(2)
        self.close_button = make_button("", Glyph.CANCEL, "heroChip")
        self.close_button.setFixedWidth(30)
        self.close_button.setToolTip("关闭（Esc）")
        self.close_button.clicked.connect(self.dismiss)
        head.addWidget(self.close_button)
        layout.addLayout(head)

        self.languages = QWidget()
        grid = QGridLayout(self.languages)
        grid.setContentsMargins(0, 6, 6, 4)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(4)
        self.language_buttons = {}
        for index, name in enumerate(LANGUAGES):
            button = make_button(name, None, "chip")
            button.setCheckable(True)
            button.setMinimumWidth(0)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda _checked=False, name=name: self._choose(name))
            grid.addWidget(button, index // 3, index % 3)
            self.language_buttons[name] = button
        self.languages.hide()
        layout.addWidget(self.languages)

        layout.addSpacing(6)
        self.original = label("", "translationOriginal", wrap=True)
        styled(self.original, f"color: {FAINT}; font-size: 12px;")
        layout.addWidget(self.original)
        layout.addSpacing(8)

        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 6, 0)
        body.setSpacing(8)
        self.result = QLabel()
        self.result.setTextFormat(Qt.TextFormat.PlainText)
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.result.setCursor(Qt.CursorShape.IBeamCursor)
        styled(self.result, f"color: {INK}; font-size: 15px;")
        self.result.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.result.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        body.addWidget(self.result)
        self.senses = ThemedLabel()
        self.senses.setWordWrap(True)
        styled(self.senses, f"color: {INK}; font-size: 13px;")
        self.senses.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        body.addWidget(self.senses)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.body)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        layout.addWidget(self.scroll)

        self.waiting = QWidget()
        row = QHBoxLayout(self.waiting)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(8)
        self.spinner = Spinner(15)
        row.addWidget(self.spinner)
        self.waiting_text = label("正在翻译…", "muted")
        row.addWidget(self.waiting_text)
        row.addStretch()
        layout.addWidget(self.waiting)

        self.problem = QWidget()
        trouble = QHBoxLayout(self.problem)
        trouble.setContentsMargins(0, 0, 6, 0)
        trouble.setSpacing(10)
        self.problem_text = label("", "checkText", wrap=True)
        self.problem_text.setProperty("tone", "fail")
        trouble.addWidget(self.problem_text, 1)
        self.retry_button = make_button("重试", Glyph.REFRESH, "heroGhost")
        self.retry_button.clicked.connect(self.retry.emit)
        trouble.addWidget(self.retry_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.problem)

        layout.addSpacing(10)
        foot = QHBoxLayout()
        foot.setSpacing(4)
        self.copy_button = make_button("复制", Glyph.COPY, "heroChip")
        self.copy_button.clicked.connect(self.copy.emit)
        foot.addWidget(self.copy_button)
        self.replace_button = make_button("替换原文", Glyph.SEND, "heroChip")
        self.replace_button.setToolTip("用译文替换选中的文字")
        self.replace_button.clicked.connect(self.replace_selection.emit)
        foot.addWidget(self.replace_button)
        foot.addStretch()
        self.note = label("", "caption")
        foot.addWidget(self.note)
        foot.addSpacing(6)
        layout.addLayout(foot)
        self.target = ""
        self.anchor: QRect | None = None
        self.dragging: QPoint | None = None

    # What it shows

    def show_waiting(self, original: str, target: str, editable: bool | None, cut: bool, style: str = "natural"):
        self.target = target
        self.route.setText(f"译成{target}")
        self.styles.set_current(STYLE_KEYS.index(style) if style in STYLES else 0, animate=self.isVisible())
        for name, button in self.language_buttons.items():
            button.setChecked(name == target)
        # Two lines of it at most: enough to see what is being translated.
        brief = " ".join(original.split())
        metrics = QFontMetrics(self.original.font())
        self.original.setText(metrics.elidedText(brief, Qt.TextElideMode.ElideRight, 2 * (self.panel_width - 40) - 30))
        self.result.clear()
        self.senses.clear()
        self.senses.hide()
        self.scroll.hide()
        self.problem.hide()
        self.waiting.show()
        self.spinner.start()
        self.copy_button.setEnabled(False)
        self.replace_button.setVisible(editable is not False)
        self.replace_button.setEnabled(False)
        self.note.setText(f"只译了前 {len(original):,} 字" if cut else "")
        self._fit()

    def show_translation(self, translation: Translation):
        self.spinner.stop()
        self.waiting.hide()
        self.problem.hide()
        self.result.setText(translation.text)
        if translation.senses:
            rows = "".join(
                f"<tr><td style='color:{FAINT}; padding-right:8px'>{pos}</td><td>{meaning}</td></tr>"
                for pos, meaning in ((self._escape(p), self._escape(m)) for p, m in translation.senses)
            )
            self.senses.setText(f"<table cellspacing='0' cellpadding='1'>{rows}</table>")
            self.senses.show()
        self.scroll.show()
        self.copy_button.setEnabled(True)
        self.replace_button.setEnabled(True)
        self._fit()

    def show_problem(self, message: str, can_retry: bool = True):
        self.spinner.stop()
        self.waiting.hide()
        self.scroll.hide()
        self.problem_text.setText(message)
        self.retry_button.setVisible(can_retry)
        self.problem.show()
        self.copy_button.setEnabled(False)
        self.replace_button.setEnabled(False)
        self._fit()

    @staticmethod
    def _escape(text: str) -> str:
        import html

        return html.escape(text)

    def toggle_languages(self):
        self.languages.setVisible(not self.languages.isVisible())
        self._fit()

    def _choose(self, name: str):
        self.languages.hide()
        if name != self.target:
            self.language.emit(name)
        else:
            self.language_buttons[name].setChecked(True)
            self._fit()

    def _fit(self):
        """Grow with the translation up to about half the screen, then scroll."""
        screen = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        if self.scroll.isVisible():
            room = self.room or max(160, screen.height() // 2 - 160)
            room = max(MIN_ROOM, min(room, screen.height() - 200))
            width = self.panel_width - 32
            needed = self._height(width - 6)
            if needed > room:  # Scrolling: the bar takes some of the width.
                width -= 8
                needed = self._height(width - 6)
            self.body.setFixedWidth(width)
            self.scroll.setFixedHeight(min(needed, room))
        self.adjustSize()
        if self.anchor is not None and self.isVisible():
            self._place()

    def _height(self, width: int) -> int:
        """What the translation and its senses take at this width; each label is given its
        own height (a word-wrapped label left to itself asks for more and centers its text)."""
        box = QRect(0, 0, width, 100_000)
        flags = int(Qt.TextFlag.TextWordWrap)
        text = QFontMetrics(self.result.font()).boundingRect(box, flags, self.result.text()).height() + 4
        self.result.setFixedHeight(text)
        height = text
        if self.senses.isVisible():
            senses = self.senses.heightForWidth(width) + 2
            self.senses.setFixedHeight(senses)
            height += 8 + senses
        return height

    # Resized by hand

    def set_size(self, width: int, room: int):
        """The size kept from last time (0, 0 for the built-in one)."""
        screen = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        self.panel_width = max(MIN_WIDTH, min(width or WIDTH, screen.width() - 80))
        self.room = max(MIN_ROOM, room) if room else 0
        self.setFixedWidth(self.panel_width + 28)
        if self.isVisible():
            self._fit()

    def _edges(self, position: QPoint) -> tuple[bool, bool]:
        """Whether a point in the panel is on its right edge, its bottom edge, or both."""
        right = position.x() >= self.panel.width() - EDGE
        bottom = position.y() >= self.panel.height() - EDGE and self.scroll.isVisible()
        corner = position.x() >= self.panel.width() - 16 and position.y() >= self.panel.height() - 16
        return right or corner, bottom or (corner and self.scroll.isVisible())

    def eventFilter(self, watched, event):
        if watched is not self.panel:
            return False
        kind = event.type()
        if kind == QEvent.Type.Resize:
            self.grip.move(self.panel.width() - self.grip.width() - 3, self.panel.height() - self.grip.height() - 3)
        elif kind == QEvent.Type.MouseMove:
            position = event.position().toPoint()
            if self.resizing is not None:
                self._resize_to(event.globalPosition().toPoint())
                return True
            right, bottom = self._edges(position)
            shapes = {(True, True): Qt.CursorShape.SizeFDiagCursor, (True, False): Qt.CursorShape.SizeHorCursor,
                      (False, True): Qt.CursorShape.SizeVerCursor}
            if (right, bottom) in shapes:
                self.panel.setCursor(shapes[right, bottom])
            else:
                self.panel.unsetCursor()
        elif kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            right, bottom = self._edges(event.position().toPoint())
            if right or bottom:
                self.resizing = (right, bottom, event.globalPosition().toPoint(), self.panel_width,
                                 self.scroll.height() if self.scroll.isVisible() else 0)
                self.anchor = None  # Sized by hand: it stays where it is.
                return True
        elif kind == QEvent.Type.MouseButtonRelease and self.resizing is not None:
            self.resizing = None
            self.resized.emit(self.panel_width, self.room)
            return True
        elif kind == QEvent.Type.Leave and self.resizing is None:
            self.panel.unsetCursor()
        return False

    def _resize_to(self, pointer: QPoint):
        right, bottom, start, width, room = self.resizing
        moved = pointer - start
        screen = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        if right:
            self.panel_width = max(MIN_WIDTH, min(width + moved.x(), screen.right() - self.x() - 40))
            self.setFixedWidth(self.panel_width + 28)
        if bottom and room:
            self.room = max(MIN_ROOM, min(room + moved.y(), screen.bottom() - self.y() - 140))
        self._fit()
        if bottom and room:
            self.scroll.setFixedHeight(self.room)  # Follows the pointer, even past the text.
            self.adjustSize()

    # Where it goes

    def show_near(self, anchor: QRect):
        """Below the selection, or above it when there is no room; inside the screen."""
        self.anchor = anchor
        self.adjustSize()
        self._place()
        self.appear()

    def _place(self):
        anchor = self.anchor
        screen = (QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()).availableGeometry()
        x = max(screen.left(), min(anchor.left() - 14, screen.right() - self.width()))
        y = anchor.bottom() + 4
        if y + self.height() > screen.bottom():
            y = max(screen.top(), anchor.top() - self.height() + 4)
        self.move(x, y)

    def dismiss(self):
        self.spinner.stop()
        self.vanish()
        self.closed.emit()

    # Moved by its empty parts

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.dragging = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event):
        if self.dragging is not None:
            self.anchor = None  # Placed by hand: it stays where it was put.
            self.move(event.globalPosition().toPoint() - self.dragging)

    def mouseReleaseEvent(self, event):
        self.dragging = None


class SelectionTranslate:
    """Watches for selections (as the settings say), reads them, and shows and fills the icon
    and the popup. The window owns the hotkeys: it calls hotkey() and escape()."""

    HOTKEY, ESCAPE = 4, 5

    def __init__(self, window):
        from .selection import MouseWatcher, SelectionReader

        self.window = window
        self.reader = SelectionReader()
        self.reader.read.connect(self._read)
        self.watcher: MouseWatcher | None = None
        self.make_watcher = MouseWatcher
        self.icon = SelectionIcon()
        self.icon.clicked.connect(self._icon_clicked)
        self.popup = TranslationPopup()
        self.popup.copy.connect(self.copy)
        self.popup.replace_selection.connect(self.replace)
        self.popup.language.connect(self._retarget)
        self.popup.style.connect(self._restyle)
        self.popup.retry.connect(lambda: self.translate(self.target_language))
        self.popup.closed.connect(self._closed)
        self.popup.resized.connect(self._resized)
        self.popup.set_size(window.settings.selection_popup_width, window.settings.selection_popup_height)
        self.pending = None  # The Selection shown in the icon, waiting for a click.
        self.current = None  # The Selection in the popup.
        self.target = None  # Where it was selected, for 替换.
        self.target_language = ""
        self.translation: Translation | None = None
        self.made: dict[tuple[str, str], Translation] = {}  # This selection's, by language and style.
        self.generation = 0
        self.cancel: threading.Event | None = None
        self.mouse_timer = QTimer()
        self.mouse_timer.setSingleShot(True)
        self.mouse_timer.setInterval(120)  # Let the program settle its selection first.
        self.mouse_timer.timeout.connect(lambda: self.reader.ask(("mouse", self.mouse_at)))
        self.mouse_at = (0, 0)
        self.enabled = False
        # A shortcut that is one key on its own (a tap of right Alt) is watched by its own hook.
        self.solo = None
        self.solo_down = 0.0
        self.solo_chord = False

    @property
    def settings(self):
        return self.window.settings

    # Turning it on and off

    def configure(self) -> str:
        """Follow the settings; returns a problem to show, or ""."""
        from .shortcuts import parse_shortcut, shortcut_label

        settings = self.settings
        hotkeys = self.window.hotkeys
        self.enabled = settings.selection_translate
        self.icon.set_look(settings.selection_icon_size, settings.selection_icon_opacity)
        problem = ""
        if hotkeys:
            hotkeys.unregister(self.HOTKEY)
            self._listen_solo(None)
            if self.enabled:
                shortcut = parse_shortcut(settings.selection_hotkey)
                if shortcut is not None and shortcut.name == settings.hotkey:
                    problem = "划词翻译的快捷键和录音快捷键相同，请在设置中更换。"
                elif shortcut is None or not (
                    self._listen_solo(shortcut) if shortcut.solo
                    else hotkeys.register(self.HOTKEY, shortcut.modifiers, shortcut.key)
                ):
                    problem = f"划词翻译的快捷键 {shortcut_label(settings.selection_hotkey)} 被其他程序占用，请在设置中更换。"
        self._watch(self.enabled and settings.selection_trigger in ("icon", "direct"))
        if not self.enabled:
            self.icon.hide()
            if self.popup.isVisible():
                self.popup.hide()
                self._closed()  # Esc must not stay taken from every program.
        return problem

    def suspend(self):
        """Stop listening for the shortcut until configure() runs again."""
        if self.window.hotkeys:
            self.window.hotkeys.unregister(self.HOTKEY)
        self._listen_solo(None)

    def _listen_solo(self, shortcut) -> bool:
        """Watch a lone key (None stops watching). A tap translates; CapsLock is kept from
        other programs and re-sent when it was not tapped, so translating does not flip it."""
        from .windows import SoloKeyHook

        if self.solo is not None:
            self.solo.stop()
            self.solo = None
        if shortcut is None:
            return True
        hook = SoloKeyHook(shortcut.key, swallow=shortcut.name == "CapsLock", mask=shortcut.name == "RightAlt")
        hook.events.pressed.connect(self._solo_pressed)
        hook.events.chorded.connect(self._solo_chorded)
        hook.events.released.connect(self._solo_released)
        if not hook.start():
            return False
        self.solo = hook
        return True

    def _solo_pressed(self):
        self.solo_down, self.solo_chord = time.monotonic(), False

    def _solo_chorded(self):
        self.solo_chord = True

    def _solo_released(self):
        from .shortcuts import SOLO_TAP_MS
        from .windows import tap_key

        if not self.solo_chord and time.monotonic() - self.solo_down < SOLO_TAP_MS / 1000:
            self.hotkey()
        elif self.solo is not None and self.solo.swallow:
            tap_key(self.solo.key)

    def _watch(self, on: bool):
        if on and self.watcher is None:
            watcher = self.make_watcher()
            watcher.events.selected.connect(self._mouse_selected)
            watcher.events.pressed.connect(self._mouse_pressed)
            if watcher.start():
                self.watcher = watcher
        elif not on and self.watcher is not None:
            self.watcher.stop()
            self.watcher = None

    def shutdown(self):
        self._listen_solo(None)
        self._watch(False)
        self.reader.stop()
        if self.cancel:
            self.cancel.set()
        self.icon.hide()
        self.popup.hide()

    # Where a selection comes from

    def _mouse_selected(self, x: int, y: int):
        if not self.enabled or self.settings.selection_trigger == "hotkey":
            return
        if self.popup.contains_physical(x, y) or self.icon.contains_physical(x, y):
            return  # Selecting inside the popup itself.
        self.mouse_at = (x, y)
        self.mouse_timer.start()

    def _mouse_pressed(self, x: int, y: int):
        if self.icon.isVisible() and not self.icon.contains_physical(x, y):
            self.icon.vanish()
        if self.popup.isVisible() and not self.popup.contains_physical(x, y):
            self.popup.dismiss()

    def hotkey(self):
        if not self.enabled:
            return
        from .selection import cursor

        self.icon.hide()
        self.reader.ask(("hotkey", cursor()))

    def escape(self):
        self.icon.hide()
        if self.popup.isVisible():
            self.popup.dismiss()

    def _read(self, request, found):
        from .windows import current_target

        kind, point = request
        if found is None or found.exe in self.settings.selection_excluded:
            if kind == "hotkey" and found is not None:
                self._message(point, "这个程序在设置里排除了，不做划词翻译。")
            return
        if kind == "mouse":
            if not found.text or found.blocked or not near(point, found.area):
                return
            if self.popup.isVisible() and self.current and found.text == self.current.text:
                return  # The same selection again.
            self.target = current_target()
            if self.settings.selection_trigger == "direct":
                self.open(found, point)
            else:
                self.pending = (found, point)
                self.icon.show_at(to_logical(*point))
            return
        if found.blocked:
            self._message(point, "密码框和密码管理器里的文字不会读取。")
            return
        self.target = current_target()
        if found.text:
            self.open(found, point)
            return
        self._copy_fallback(found, point)

    def _copy_fallback(self, found, point):
        """The program offers no text: copy it, if that is safe here."""
        from .selection import clip, may_copy
        from .windows import is_password, modifiers_held, send_keys, user32

        why = may_copy(found.window, found.exe)
        if not why and self.target is not None and is_password(self.target):
            why = "密码框和密码管理器里的文字不会读取。"
        if why:
            self._message(point, why)
            return
        from .selection import copy_selection

        def copied(text: str):
            text, cut = clip(text)
            if not text:
                self._message(point, "没有读到选中的文字。先选中文字，再按快捷键。")
                return
            self.open(replace(found, text=text, cut=cut, via="clipboard"), point)

        foreground = user32.GetForegroundWindow()

        def send_copy() -> bool:
            # Waiting for the keys can take a moment: Ctrl+C only goes to the window that was
            # checked, never to one switched to meanwhile, such as a terminal it would interrupt.
            if user32.GetForegroundWindow() != foreground:
                return False
            return send_keys((0x11, 0), (0x43, 0), (0x43, 2), (0x11, 2))

        copy_selection(
            QApplication.clipboard(), copied, modifiers_held, send_copy,
            user32.GetClipboardSequenceNumber, QTimer.singleShot,
        )

    def _icon_clicked(self):
        if self.pending:
            found, point = self.pending
            self.pending = None
            self.open(found, point)

    # The popup

    def open(self, found, point):
        self.current = found
        self.target_language = target_language(found.text, self.settings.selection_native, self.settings.selection_foreign)
        anchor = logical_rect(found.rect) if found.rect and near(point, found.area) else None
        if anchor is None:
            spot = to_logical(*point)
            anchor = QRect(spot.x(), spot.y() - 10, 1, 20)
        self.made = {}
        self.popup.show_waiting(found.text, self.target_language, found.editable, found.cut, self.settings.selection_style)
        self.popup.show_near(anchor)
        self._register_escape(True)
        self._watch_for_outside_clicks()
        self.translate(self.target_language)

    def _message(self, point, text: str):
        spot = to_logical(*point)
        self.current = None
        self.popup.show_waiting("", self.target_language or self.settings.selection_foreign, False, False)
        self.popup.show_problem(text, can_retry=False)
        self.popup.route.hide()
        self.popup.styles.hide()
        self.popup.show_near(QRect(spot.x(), spot.y() - 10, 1, 20))
        self._register_escape(True)
        self._watch_for_outside_clicks()
        QTimer.singleShot(3500, lambda: self._expire(text))

    def _expire(self, shown: str):
        if self.current is None and self.popup.isVisible() and self.popup.problem_text.text() == shown:
            self.popup.dismiss()

    def _retarget(self, language: str):
        self.target_language = language
        if self.current:
            self.popup.show_waiting(self.current.text, language, self.current.editable, self.current.cut,
                                    self.settings.selection_style)
            self.translate(language)

    def _resized(self, width: int, room: int):
        """The popup was resized by hand: the next ones open at that size."""
        window = self.window
        window.settings = replace(window.settings, selection_popup_width=width, selection_popup_height=room)
        try:
            window.settings.save()
        except OSError:
            pass

    def _restyle(self, style: str):
        """Another style from the popup: kept for next time, like the one in the settings."""
        window = self.window
        if style != window.settings.selection_style:
            window.settings = replace(window.settings, selection_style=style)
            try:
                window.settings.save()
            except OSError:
                pass
        if self.current:
            self.popup.show_waiting(self.current.text, self.target_language, self.current.editable,
                                    self.current.cut, style)
            self.translate(self.target_language)

    def translate(self, language: str):
        from .cleanup import ApiCleaner, CleanupError
        from .settings import read_key
        from .ui import run_task
        from .vocabulary import Vocabulary

        if self.current is None:
            return
        from . import translation as translating

        self.popup.route.show()
        self.popup.styles.show()
        self.generation += 1
        generation, text = self.generation, self.current.text
        if self.cancel:
            self.cancel.set()
        cancel = self.cancel = threading.Event()
        settings = self.settings
        style = settings.selection_style
        self.translation = None
        made = self.made.get((language, style))
        if made is not None:  # Switched back: no need to ask again.
            self.translation = made
            self.popup.show_translation(made)
            return

        def work(_report):
            from .checks import CheckResult

            try:
                cleaner = ApiCleaner(read_key(api_base_url=settings.api_base_url), settings.model,
                                     settings.api_timeout, base_url=settings.api_base_url)
                glossary = Vocabulary.for_settings(settings).glossary_for(text)
                return translating.translate(cleaner, text, language, style, glossary, cancel)
            except CleanupError as error:
                return CheckResult(False, str(error))

        def done(value):
            if generation != self.generation or cancel.is_set():
                return
            if isinstance(value, Translation):
                self.translation = value
                self.made[(language, style)] = value
                self.popup.show_translation(value)
                self.window.record_api_usage(value.usage)
                self.window.achieve(lambda tally: tally.translated(language, style, datetime.now()))
            else:
                self.popup.show_problem(getattr(value, "message", "翻译没有完成，请重试。"))

        run_task(self.window, work, done)

    def copy(self):
        if self.translation:
            QApplication.clipboard().setText(self.translation.text)
            self.popup.copy_button.flash("已复制")

    def replace(self):
        from .windows import PasteError, paste_text

        if not self.translation or self.target is None:
            return
        try:
            paste_text(self.translation.text, self.target, QApplication.clipboard(),
                       keep_result=self.settings.keep_in_clipboard, single_line=False)
        except PasteError as error:
            self.popup.show_problem(str(error), can_retry=False)
            return
        self.popup.dismiss()
        self.window.achieve(lambda tally: tally.add("replacements"))

    def _closed(self):
        if self.cancel:
            self.cancel.set()
        self.current = None
        self._register_escape(False)
        if self.settings.selection_trigger == "hotkey":
            self._watch(False)

    def _register_escape(self, on: bool):
        hotkeys = self.window.hotkeys
        if not hotkeys:
            return
        if on:
            if self.ESCAPE not in hotkeys.registered:
                hotkeys.register(self.ESCAPE, 0, 0x1B)
        else:
            hotkeys.unregister(self.ESCAPE)

    def _watch_for_outside_clicks(self):
        """With the shortcut alone the mouse is not watched, except while the popup is open, so a
        click elsewhere can close it."""
        if self.watcher is None and self.enabled:
            self._watch(True)

