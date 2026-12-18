"""The 会议 page: choose what to record, then watch the transcript grow.

MeetingHero takes the dictation card's place while the page is open: what will be recorded, a
meter for each source and the round start button. The page below it holds the live transcript.
"""

from __future__ import annotations

import bisect
import html
import math
import re
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QFileInfo, QObject, QPoint, QPointF, QRectF, QSize, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import (
    QFont,
    QFontMetrics,
    QGuiApplication,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
    QTextListFormat,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFileIconProvider,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .audio import AudioError
from .capture import AudioApp, audio_apps, loopback_supported
from .export import FORMATS
from .icons import draw_icon
from .meeting import (
    LABELS,
    ME,
    OTHERS,
    ROOM,
    SKIPPED,
    Line,
    MeetingRecorder,
    MeetingStore,
    Paragraph,
    SoundCheck,
    clock,
    list_meetings,
    paragraphs,
    run_on,
)
from .minutes import (
    PREPARE_FROM,
    TEMPLATES,
    Minutes,
    MinutesWriter,
    minutes_from_record,
    minutes_record,
    outline,
    to_text,
    todo_text,
)
from .models import get_model, models_ready
from .theme import hexed, retint, styled, tone
from .ui import (
    ACCENT,
    DISABLED,
    INK,
    MUTED,
    card,
    ComboBox,
    dialog_header,
    footer_bar,
    Glyph,
    HeroCard,
    label,
    make_button,
    MicButton,
    mix,
    pill_text,
    ResultMark,
    run_task,
    Segmented,
    Spinner,
    ThemedLabel,
    Tween,
    vrule,
)

TONES = {"idle": "#B5AC9F", "rec": "#E5654F", "busy": "#E0A040", "done": "#5A9E6F"}
FAINT = "#958C7F"
WAITING = "开始记录后，会议里说的话会实时出现在这里。"


def app_picture(path: str, size: int = 32) -> QPixmap | None:
    """The app's own icon, from its executable."""
    if not path:
        return None
    pixmap = QFileIconProvider().icon(QFileInfo(path)).pixmap(size, size)
    return None if pixmap.isNull() else pixmap


def meeting_title(moment: datetime) -> str:
    return f"{moment.month}月{moment.day}日 {moment:%H:%M} 的会议"


def duration_text(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分钟" if hours else f"{minutes} 分钟"


def meeting_meta(info: dict) -> str:
    """How long, how much was said and what was recorded, for the list of meetings."""
    parts = []
    if info.get("started"):
        moment = datetime.fromtimestamp(info["started"])
        if moment.year != datetime.now().year:
            parts.append(f"{moment.year} 年")
    if info.get("duration"):
        parts.append(duration_text(info["duration"]))
    elif not info.get("ended"):
        parts.append("没有正常结束")
    if info.get("characters") is not None:
        parts.append(f"{info['characters']:,} 字")
    parts.append(info.get("app") or "麦克风")
    return " · ".join(parts)


def app_note(app: AudioApp) -> str:
    if app.browser:
        return "浏览器 · 会录下所有标签页的声音"
    if app.playing:
        return "正在播放声音"
    return "会议软件" if app.meeting else "最近播放过声音"


# --- Choosing the app ---------------------------------------------------------------------------


class PickerRow(QAbstractButton):
    """One choice in the picker: icon, name, a grey note, and a tick when it is the current one."""

    HEIGHT = 50

    def __init__(self, title: str, note: str, picture: QPixmap | None = None, glyph: str = "", chosen: bool = False):
        super().__init__()
        self.title, self.note, self.picture, self.glyph, self.chosen = title, note, picture, glyph, chosen
        self.hover = Tween(self, duration=140)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(self.HEIGHT)

    def sizeHint(self):
        return QSize(320, self.HEIGHT)

    def enterEvent(self, event):
        self.hover.to(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hover.to(0.0, 220)
        super().leaveEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if self.hover.value > 0.01:
            painter.setBrush(mix(tone("#FFFCF7"), tone("#F1EBE1"), self.hover.value))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(4, 1, -4, -1), 10, 10)
        icon = QRectF(16, (self.height() - 28) / 2, 28, 28)
        if self.picture:
            painter.drawPixmap(icon, self.picture, QRectF(self.picture.rect()))
        else:
            painter.setBrush(tone("#F2ECE2"))
            painter.drawRoundedRect(icon, 8, 8)
            if self.glyph:
                draw_icon(painter, self.glyph, icon.adjusted(6, 6, -6, -6), MUTED)
            else:  # An app whose icon Windows would not give: its initial.
                initial = QFont(self.font())
                initial.setPixelSize(14)
                initial.setBold(True)
                painter.setFont(initial)
                painter.setPen(tone(MUTED))
                painter.drawText(icon, Qt.AlignmentFlag.AlignCenter, self.title[:1].upper())
        text_left = icon.right() + 12
        right = self.width() - (40 if self.chosen else 16)
        title = QFont(self.font())
        title.setPixelSize(14)
        painter.setFont(title)
        painter.setPen(tone(INK))
        top = 7 if self.note else 0
        height = 20 if self.note else self.height()
        painter.drawText(QRectF(text_left, top, right - text_left, height or self.height()),
                         Qt.AlignmentFlag.AlignVCenter, self.fontMetrics().elidedText(self.title, Qt.TextElideMode.ElideRight, int(right - text_left)))
        if self.note:
            note = QFont(self.font())
            note.setPixelSize(12)
            painter.setFont(note)
            painter.setPen(tone(FAINT))
            painter.drawText(QRectF(text_left, 26, right - text_left, 18), Qt.AlignmentFlag.AlignVCenter, self.note)
        if self.chosen:
            draw_icon(painter, Glyph.CHECK, QRectF(self.width() - 34, (self.height() - 16) / 2, 16, 16), ACCENT)


class AppPicker(QFrame):
    """A popup listing what a meeting can record: meeting apps first, then other apps playing
    sound, and the microphone alone for a meeting in a room."""

    chosen = Signal(object)  # The AudioApp, or None for the microphone alone.

    def __init__(self, apps: list[AudioApp], current: str, supported: bool, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 18)
        panel = QFrame()
        panel.setObjectName("pickerPanel")
        styled(panel, "QFrame#pickerPanel { background: #FFFCF7; border: 1px solid #E8E0D3; border-radius: 14px; }")
        shadow = QGraphicsDropShadowEffect(panel)
        shadow.setBlurRadius(30)
        shadow.setOffset(0, 8)
        shadow.setColor(tone(0, 0, 0, 38))
        panel.setGraphicsEffect(shadow)
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 10, 4, 6)
        layout.setSpacing(0)
        caption = label("会议的声音来自", "caption")
        caption.setContentsMargins(16, 0, 16, 6)
        layout.addWidget(caption)
        if not supported:
            note = label("这台电脑的 Windows 版本较旧，只能录麦克风。单独录制一个应用的声音需要 Windows 10 2004 或更新版本。",
                         "caption", wrap=True)
            note.setContentsMargins(16, 0, 16, 8)
            layout.addWidget(note)
        elif not apps:
            note = label("没有找到能录的应用。打开会议软件、进入会议后再点这里。", "caption", wrap=True)
            note.setContentsMargins(16, 0, 16, 8)
            layout.addWidget(note)
        for app in apps[:9] if supported else []:
            row = PickerRow(app.name, app_note(app), app_picture(app.path, 56), chosen=app.exe.lower() == current.lower())
            row.clicked.connect(lambda _checked=False, app=app: self._choose(app))
            layout.addWidget(row)
        rule = QFrame()
        rule.setFixedHeight(1)
        styled(rule, "background: #EEE7DB; margin: 0 16px;")
        layout.addSpacing(5)
        layout.addWidget(rule)
        layout.addSpacing(5)
        alone = PickerRow("不录应用，只录麦克风", "线下会议：录下会议室里每个人的声音", glyph=Glyph.MIC, chosen=not current)
        alone.clicked.connect(lambda: self._choose(None))
        layout.addWidget(alone)
        self.setFixedWidth(372)

    def _choose(self, app: AudioApp | None):
        self.chosen.emit(app)
        self.close()

    def show_below(self, anchor: QWidget):
        self.adjustSize()
        point = anchor.mapToGlobal(QPoint(-14, anchor.height() - 4))
        screen = (anchor.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        x = max(screen.left(), min(point.x(), screen.right() - self.width()))
        y = point.y() if point.y() + self.height() <= screen.bottom() else anchor.mapToGlobal(QPoint(0, 0)).y() - self.height()
        self.move(x, y)
        self.show()


# --- The transcript -----------------------------------------------------------------------------


class EdgeFade(QWidget):
    """White fading to clear over the edge of a scrolling text, so lines slide under the card's
    title instead of being cut off by it."""

    def __init__(self, parent: QWidget, top: bool):
        super().__init__(parent)
        self.top = top
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event):
        painter = QPainter(self)
        gradient = QLinearGradient(0, 0, 0, self.height())
        solid, clear = tone(255, 252, 247, 255), tone(255, 252, 247, 0)  # The card's paper.
        gradient.setColorAt(0.0, solid if self.top else clear)
        gradient.setColorAt(1.0, clear if self.top else solid)
        painter.fillRect(self.rect(), gradient)


class GuardedEdit(QTextEdit):
    """Text the user may edit within limits: every way of changing it (keys, an input method,
    pasting, the context menu) first asks `may_edit`. The program changes it only inside
    `quietly()`, so that only the user's changes count as edits and undo never takes back the
    program's."""

    edited = Signal()

    def __init__(self):
        super().__init__()
        self.quiet = 0
        self.dirty = False  # Edited since `dirty` was last cleared.
        self.setAcceptDrops(False)  # Dragged text could carry words across what must stay apart.
        self.setTabChangesFocus(True)
        self.document().contentsChange.connect(self._changed)
        self.set_editable(False)

    def retheme(self):
        with self.quietly():
            retint(self.document())

    @contextmanager
    def quietly(self):
        self.quiet += 1
        try:
            yield
        finally:
            self.quiet -= 1
            if not self.quiet:
                self.document().clearUndoRedoStacks()

    def set_editable(self, on: bool) -> None:
        if on == (not self.isReadOnly()):
            return
        self.setReadOnly(not on)
        # Read-only, it is selectable with the mouse only: the keyboard would bring a caret.
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextEditorInteraction if on else Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.viewport().setCursor(Qt.CursorShape.IBeamCursor)

    def may_edit(self, cursor: QTextCursor, step: int = 0) -> bool:
        """Whether the text may change at the cursor: its selection replaced by what is typed
        (step 0), or the character before (-1) or after (1) it deleted."""
        return True

    def may_break(self, cursor: QTextCursor) -> bool:
        """Whether Enter may start a new paragraph here (as Qt does it)."""
        return False

    def pasted(self, text: str) -> str:
        return text

    def _changed(self, position: int, removed: int, added: int) -> None:
        if self.quiet:
            return
        self.dirty = True
        self.changed_at(position, added)
        self.edited.emit()

    def changed_at(self, position: int, added: int) -> None:
        pass

    def keyPressEvent(self, event):
        if self.isReadOnly() or self._key_allowed(event):
            super().keyPressEvent(event)
        else:
            event.accept()

    def _key_allowed(self, event) -> bool:
        cursor = self.textCursor()
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return self.may_break(cursor)
        if event.matches(QKeySequence.StandardKey.Undo) or event.matches(QKeySequence.StandardKey.Redo):
            return True
        if key == Qt.Key.Key_Backspace:
            return self.may_edit(cursor, 0 if cursor.hasSelection() else -1)
        if key == Qt.Key.Key_Delete and not event.matches(QKeySequence.StandardKey.Cut):
            return self.may_edit(cursor, 0 if cursor.hasSelection() else 1)
        if event.matches(QKeySequence.StandardKey.Cut):
            return cursor.hasSelection() and self.may_edit(cursor)
        if event.matches(QKeySequence.StandardKey.Paste):
            return self.may_edit(cursor)
        if event.text() and event.text().isprintable():
            return self.may_edit(cursor)
        return True

    def inputMethodEvent(self, event):
        if self.isReadOnly():  # Qt would still take what an input method sends.
            event.ignore()
            return
        if event.commitString() or event.preeditString():
            cursor = self.textCursor()
            if not self.may_edit(cursor) and cursor.hasSelection():
                cursor.clearSelection()  # Typing then goes in where the cursor is.
                self.setTextCursor(cursor)
            if not self.may_edit(cursor):
                event.accept()
                return
        super().inputMethodEvent(event)

    def insertFromMimeData(self, source):
        cursor = self.textCursor()
        if not self.isReadOnly() and source.hasText() and self.may_edit(cursor):
            cursor.insertText(self.pasted(source.text()))
            self.ensureCursorVisible()

    def contextMenuEvent(self, event):
        """Qt's own menu is in English: this one in Chinese, offering only what may be done here."""
        cursor = self.textCursor()
        editable = not self.isReadOnly()
        selected = cursor.hasSelection()
        menu = QMenu(self)

        def add(text: str, key, slot, enabled: bool):
            shortcut = QKeySequence(key).toString(QKeySequence.SequenceFormat.NativeText)
            action = menu.addAction(f"{text}\t{shortcut}" if shortcut else text)
            action.setEnabled(enabled)
            action.triggered.connect(slot)

        if editable:
            add("撤销", QKeySequence.StandardKey.Undo, self.undo, self.document().isUndoAvailable())
            add("重做", QKeySequence.StandardKey.Redo, self.redo, self.document().isRedoAvailable())
            menu.addSeparator()
            add("剪切", QKeySequence.StandardKey.Cut, self.cut, selected and self.may_edit(cursor))
        add("复制", QKeySequence.StandardKey.Copy, self.copy, selected)
        if editable:
            add("粘贴", QKeySequence.StandardKey.Paste, self.paste, self.canPaste() and self.may_edit(cursor))
        menu.addSeparator()
        add("全选", QKeySequence.StandardKey.SelectAll, self.selectAll, not self.document().isEmpty())
        menu.exec(event.globalPos())


class TranscriptView(GuardedEdit):
    """The meeting's lines in the order they were said, in paragraphs (meeting.paragraphs). Lines
    that arrive late (the microphone waits for the others to be recognized) go where they belong.
    Each paragraph is a block holding only its words; who and when are painted above it, so that
    editing never touches them. Once the meeting is over the words can be edited a paragraph at a
    time: no paragraph is added, split or joined to another, and none of the notes about speech
    that could not be recognized."""

    HEAD = 21  # Room above a paragraph's words for who and when.
    GAP = 14  # Between one paragraph's words and the next one's head.

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        styled(self, "QTextEdit { background: transparent; border: none; padding: 0 10px 10px 14px;"
                           " selection-background-color: #D8DBEE; }")
        self.document().setDocumentMargin(4)
        self.lines: list[Line] = []
        self.shown: list[Paragraph] = []  # What the document holds, a block each.
        self.edits: set[int] = set()  # Paragraphs the user changed, not yet taken by take_edits.
        self.labels = True
        # Words on their way: three dots pulse below the last paragraph.
        self.pending = False
        self.phase = 0
        self.pulse = QTimer(self)
        self.pulse.setInterval(110)
        self.pulse.timeout.connect(self._pulse)
        self.fades = (EdgeFade(self, True), EdgeFade(self, False))
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(self._place_fades)
        bar.rangeChanged.connect(self._place_fades)
        self._place_fades()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_fades()

    def _place_fades(self, *_):
        """A fade only where there is more text past that edge."""
        area = self.viewport().geometry()
        bar = self.verticalScrollBar()
        self.fades[0].setGeometry(area.left(), area.top(), area.width(), 14)
        self.fades[1].setGeometry(area.left(), area.bottom() - 9, area.width(), 10)
        self.fades[0].setVisible(bar.value() > bar.minimum())
        self.fades[1].setVisible(bar.value() < bar.maximum())

    def reset(self, labels: bool, placeholder: str = ""):
        with self.quietly():
            self.clear()
        self.lines, self.shown = [], []
        self.edits.clear()
        self.dirty = False
        self.labels = labels
        self.setPlaceholderText(placeholder)

    def load(self, labels: bool, lines: list[Line], placeholder: str = "") -> None:
        """A saved meeting, all at once."""
        self.reset(labels, placeholder)
        self.lines = sorted(lines, key=lambda line: (line.start, line.end))
        self._render()
        self.verticalScrollBar().setValue(0)

    def set_pending(self, on: bool) -> None:
        if on == self.pending:
            return
        self.pending = on
        frame = self.document().rootFrame()
        spaced = frame.frameFormat()
        spaced.setBottomMargin(self.document().documentMargin() + (26 if on else 0))
        with self.quietly():
            frame.setFrameFormat(spaced)
        if on:
            self.pulse.start()
            bar = self.verticalScrollBar()
            if bar.value() >= bar.maximum() - 30:
                bar.setValue(bar.maximum())
        else:
            self.pulse.stop()
        self.viewport().update()

    def _pulse(self):
        self.phase += 1
        self.viewport().update()

    def characters(self) -> int:
        """What the paragraphs hold, as shown (edits included)."""
        total, block = 0, self.document().begin()
        for paragraph in self.shown:
            if paragraph.who != SKIPPED:
                total += len(block.text())
            block = block.next()
        return total

    def add(self, line: Line) -> None:
        bar = self.verticalScrollBar()
        following = bar.value() >= bar.maximum() - 4
        bisect.insort(self.lines, line, key=lambda item: (item.start, item.end))
        self._render()
        if following:
            bar.setValue(bar.maximum())

    def _render(self) -> None:
        """Bring the document in line with the lines, rewriting only from the first paragraph that
        changed. Mostly the last paragraph just grows: then only its new words are written, so a
        selection in it survives."""
        new = paragraphs(self.lines, self.labels)
        old = self.shown
        same = 0
        while same < min(len(old), len(new)) and old[same] == new[same]:
            same += 1
        with self.quietly():
            cursor = QTextCursor(self.document())
            if same == len(old) - 1 and same < len(new) and self._grows(old[same], new[same]):
                cursor.movePosition(QTextCursor.MoveOperation.End)
                cursor.insertText(new[same].text[len(old[same].text):], self._text_format(new[same]))
                same += 1
            elif same < len(old):
                if same:
                    block = self.document().findBlockByNumber(same - 1)
                    cursor.setPosition(block.position() + block.length() - 1)
                cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
            else:
                cursor.movePosition(QTextCursor.MoveOperation.End)
            for index in range(same, len(new)):
                if index:
                    cursor.insertBlock()
                self._write(cursor, new[index], index)
        self.shown = new
        self.viewport().update()

    @staticmethod
    def _grows(old: Paragraph, new: Paragraph) -> bool:
        return old.start == new.start and old.who == new.who and new.text.startswith(old.text)

    @staticmethod
    def _text_format(paragraph: Paragraph) -> QTextCharFormat:
        text = QTextCharFormat()
        text.setFontPointSize(11.5)
        text.setForeground(tone(FAINT if paragraph.who == SKIPPED else INK))
        text.setFontItalic(paragraph.who == SKIPPED)
        return text

    def _write(self, cursor: QTextCursor, paragraph: Paragraph, index: int) -> None:
        if not index:
            # Qt drops the first block's top margin: the room for its head is the frame's.
            frame = self.document().rootFrame()
            spaced = frame.frameFormat()
            spaced.setTopMargin(self.document().documentMargin() + self.HEAD)
            frame.setFrameFormat(spaced)
        block = QTextBlockFormat()
        block.setTopMargin(self.HEAD + self.GAP if index else 0)
        block.setLineHeight(150, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        cursor.setBlockFormat(block)
        cursor.insertText(paragraph.text, self._text_format(paragraph))

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.pending:
            self._paint_dots()
        if not self.shown:
            return
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        name_font, time_font = QFont(self.font()), QFont(self.font())
        name_font.setPointSizeF(9.5)
        name_font.setWeight(QFont.Weight.DemiBold)
        time_font.setPointSizeF(9)
        dx, dy = -self.horizontalScrollBar().value(), -self.verticalScrollBar().value()
        area = self.viewport().rect()
        block = self.document().begin()
        for paragraph in self.shown:
            if not block.isValid():
                break
            top = block.layout().position().y() + dy
            if top - self.HEAD > area.bottom():
                break
            if top >= area.top() - 4:
                left = block.layout().position().x() + dx
                head = QRectF(left, top - self.HEAD, area.width(), self.HEAD - 5)
                who = LABELS.get(paragraph.who, "") if self.labels else ""
                if who:
                    painter.setFont(name_font)
                    painter.setPen(tone(ACCENT if paragraph.who == ME else "#47413A"))
                    painter.drawText(head, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, who)
                    head.setLeft(head.left() + QFontMetrics(name_font).horizontalAdvance(who) + 8)
                painter.setFont(time_font)
                painter.setPen(tone(FAINT))
                painter.drawText(head, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, clock(paragraph.start))
            block = block.next()

    def _paint_dots(self):
        """Below the last paragraph, or the placeholder: a wave running through three dots."""
        last = self.document().lastBlock()
        if self.shown:
            layout = last.layout()
            top = layout.position().y() + layout.boundingRect().height() + 12
            left = layout.position().x()
        else:
            top, left = 34.0, self.document().documentMargin()
        top -= self.verticalScrollBar().value()
        left -= self.horizontalScrollBar().value()
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for index in range(3):
            lift = (math.sin((self.phase - index * 2) * 0.55) + 1) / 2
            color = tone(FAINT)
            color.setAlphaF(0.35 + 0.65 * lift)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(left + 4 + index * 11, top + 6 - 3 * lift), 3.2, 3.2)

    # Editing

    def may_edit(self, cursor: QTextCursor, step: int = 0) -> bool:
        document = self.document()
        block = document.findBlock(cursor.selectionStart())
        if document.findBlock(cursor.selectionEnd()) != block:
            return False
        index = block.blockNumber()
        if index >= len(self.shown) or self.shown[index].who == SKIPPED:
            return False
        if not cursor.hasSelection():
            inside = cursor.position() - block.position()
            if step < 0 and inside == 0 or step > 0 and inside >= block.length() - 1:
                return False  # It would join two paragraphs.
        return True

    def pasted(self, text: str) -> str:
        """Pasted lines run on in the paragraph."""
        joined = ""
        for part in text.splitlines():
            joined = run_on(joined, part.strip())
        return joined

    def changed_at(self, position: int, added: int) -> None:
        self.edits.add(self.document().findBlock(position).blockNumber())

    def take_edits(self) -> list[Line] | None:
        """The lines with each edited paragraph now one line of its edited words (an emptied one
        holds an empty line, so that the paragraphs stay as they are on the page), or None when
        nothing was edited since the last call."""
        if not self.edits:
            return None
        lines: list[Line] = []
        block = self.document().begin()
        for index, paragraph in enumerate(self.shown):
            held = self.lines[paragraph.first : paragraph.last + 1]
            if index in self.edits and paragraph.who != SKIPPED:
                text = block.text().strip()
                lines.append(Line(held[0].start, max(line.end for line in held), held[0].who, text))
            else:
                lines.extend(held)
            block = block.next()
        self.edits.clear()
        self.lines = lines
        self.shown = paragraphs(lines, self.labels)
        return lines

    def plain_text(self) -> str:
        """The transcript for copying: its paragraphs with time and speaker, a blank line apart."""
        rows = []
        block = self.document().begin()
        for paragraph in self.shown:
            text = block.text().strip()
            block = block.next()
            if paragraph.who == SKIPPED or not text:
                continue
            who = LABELS.get(paragraph.who, "") if self.labels else ""
            when = clock(paragraph.start)
            rows.append(f"[{when}] {who}：{text}" if who else f"[{when}] {text}")
        return "\n\n".join(rows)


# --- The page -----------------------------------------------------------------------------------


def card_column(title: str, accent: bool) -> tuple[QFrame, QVBoxLayout, QHBoxLayout]:
    """A card with a titled header row, as on the text page; returns the card, its column
    and the header row (for whatever goes on the right of the title)."""
    frame = card(accent)
    column = QVBoxLayout(frame)
    column.setContentsMargins(8, 16, 8, 6)
    column.setSpacing(8)
    head = QHBoxLayout()
    head.setContentsMargins(14, 0, 12, 0)
    head.setSpacing(9)
    head.addWidget(label(title, "cardTitle"))
    head.addStretch()
    column.addLayout(head)
    return frame, column, head


class MinutesView(GuardedEdit):
    """The minutes as a document the user may edit once they are written. Each block keeps what
    kind of block it is (KIND, outline's kinds plus "points" under a chapter), so that the edited
    minutes read back as outline's blocks for copying and export; Enter makes a block of the
    kind that follows. The line with the date and the template stays as the program wrote it."""

    KIND = QTextFormat.Property.UserProperty + 1
    EMPTY = (
        "开会途中或会议结束后，选一个模板，点“生成纪要”。",
        "纪要只根据会议文字来写，没听清、没说定的会列进“待确认”。生成时会把会议文字发给所选 API；"
        "超过一小时的会议，说完的部分每 15 分钟左右先整理一次，结束时更快。",
    )
    WRITING = ("正在根据会议文字生成纪要，一般要十几秒，会议很长时会久一些。", "可以继续记录，不影响识别。")

    def __init__(self, size: int = 14):
        super().__init__()
        self.size = size  # Of the text, in pixels; previews are smaller.
        self.setFrameShape(QFrame.Shape.NoFrame)
        styled(self, "QTextEdit { background: transparent; border: none; padding: 0 10px 10px 14px;"
                           f" font-size: {size}px; selection-background-color: #D8DBEE; }}")
        self.document().setIndentWidth(16)
        self.showing = False  # Minutes, not an explanation in their place.
        self.empty(self.EMPTY)

    def empty(self, paragraphs: tuple[str, ...]):
        """Grey explanatory text in place of the minutes."""
        with self.quietly():
            self.setHtml("".join(
                f"<p style='color:{hexed(MUTED)}; margin:0 0 10px 0; line-height:150%'>{html.escape(text)}</p>"
                for text in paragraphs
            ))
        self.showing = False
        self.dirty = False
        self.set_editable(False)

    def show_blocks(self, blocks: list[tuple[str, object]]) -> None:
        """outline's blocks after the title."""
        with self.quietly():
            self.clear()
            cursor = QTextCursor(self.document())
            first = True
            for kind, value in blocks:
                if kind == "chapter":
                    when, title, points = value
                    self._block(cursor, "chapter", first)
                    cursor.insertText(when, self._char("time"))
                    cursor.insertText("  " + title if when else title, self._char("bold"))
                    if points:
                        self._block(cursor, "points", False)
                        cursor.insertText(points, self._char("points"))
                elif kind in ("meta", "heading", "paragraph", "item", "todo"):
                    self._block(cursor, kind, first)
                    text = todo_text(*value) if kind == "todo" else value
                    cursor.insertText(text, self._char(kind))
                else:
                    continue
                first = False
            self.verticalScrollBar().setValue(0)
        self.showing = True
        self.dirty = False

    def _block(self, cursor: QTextCursor, kind: str, first: bool) -> None:
        if not first:
            cursor.insertBlock()
        cursor.setBlockFormat(self._format(kind))
        if kind in ("item", "todo"):
            previous = cursor.block().previous()
            listed = previous.textList() if previous.isValid() else None
            if listed is not None and previous.blockFormat().property(self.KIND) == kind:
                listed.add(cursor.block())
            else:
                style = QTextListFormat()
                style.setStyle(QTextListFormat.Style.ListDisc)
                style.setIndent(1)
                cursor.createList(style)

    def _format(self, kind: str) -> QTextBlockFormat:
        block = QTextBlockFormat()
        block.setProperty(self.KIND, kind)
        top, bottom = {
            "meta": (0, 6), "heading": (16 if self.size >= 14 else 9, 4), "paragraph": (0, 2), "chapter": (4, 0), "points": (0, 4),
            "item": (2, 2), "todo": (2, 2),
        }[kind]
        block.setTopMargin(top)
        block.setBottomMargin(bottom)
        if kind != "meta":
            block.setLineHeight(150, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        if kind == "todo":
            block.setMarker(QTextBlockFormat.MarkerType.Unchecked)
        return block

    def _char(self, kind: str) -> QTextCharFormat:
        text = QTextCharFormat()
        base = self.size
        size, color, weight = {
            "meta": (base - 2, FAINT, QFont.Weight.Normal),
            "heading": (base, INK, QFont.Weight.Bold),
            "time": (base, ACCENT, QFont.Weight.DemiBold),
            "bold": (base, INK, QFont.Weight.Bold),
            "points": (base, "#47413A", QFont.Weight.Normal),
        }.get(kind, (base, INK, QFont.Weight.Normal))
        text.setProperty(QTextFormat.Property.FontPixelSize, size)
        text.setForeground(tone(color))
        text.setFontWeight(weight)
        return text

    def blocks(self) -> list[tuple[str, object]]:
        """What the document holds, as outline's blocks (without the title and the meta line)."""
        out: list[tuple[str, object]] = []
        block = self.document().begin()
        while block.isValid():
            kind = block.blockFormat().property(self.KIND) or "paragraph"
            text = block.text().replace("\u2028", " ").strip()
            if block.textList() is not None:
                marked = block.blockFormat().marker() != QTextBlockFormat.MarkerType.NoMarker
                kind = "todo" if marked else "item"
            elif kind in ("item", "todo"):
                kind = "paragraph"  # Taken out of its list.
            block = block.next()
            if not text or kind == "meta":
                continue
            if kind == "chapter":
                found = re.match(r"(\d{1,2}:\d{2}(?::\d{2})?)\s*(.*)", text)
                out.append(("chapter", (found.group(1), found.group(2), "") if found else ("", text, "")))
            elif kind == "points" and out and out[-1][0] == "chapter" and not out[-1][1][2]:
                when, title, _ = out[-1][1]
                out[-1] = ("chapter", (when, title, text))
            elif kind == "todo":
                out.append(("todo", (text, "", "")))
            else:
                out.append(("paragraph" if kind == "points" else kind, text))
        return out

    # Editing

    def may_edit(self, cursor: QTextCursor, step: int = 0) -> bool:
        if not self.showing:
            return False
        meta = self.document().begin()
        if meta.blockFormat().property(self.KIND) != "meta":
            return True
        after = meta.position() + meta.length()  # Where the block after the meta line starts.
        start = cursor.selectionStart()
        return start >= after and not (step < 0 and not cursor.hasSelection() and start == after)

    def may_break(self, cursor: QTextCursor) -> bool:
        """After a heading comes a paragraph and after a chapter its points, not another of the
        same; elsewhere Enter does what it does in Qt (in a list, a new item)."""
        if not self.may_edit(cursor):
            return False
        kind = cursor.block().blockFormat().property(self.KIND)
        if cursor.block().textList() is None and kind in ("heading", "chapter") and cursor.atBlockEnd():
            following = "paragraph" if kind == "heading" else "points"
            cursor.insertBlock(self._format(following), self._char(following))
            self.setTextCursor(cursor)
            return False
        return True


# --- Choosing a template ------------------------------------------------------------------------

# What each template suits, in a line for the list.
TEMPLATE_USES = {
    "general": "临时讨论、没有固定流程的会",
    "project": "周会、站会、项目进度同步",
    "client": "见客户、合作方，谈需求和方案",
    "decision": "比较几个方案、需要拍板的会",
    "lecture": "上课、培训、分享和讲座",
}

# What each template writes for a short meeting of the kind it suits, beyond what all of them
# write (the summary, chapters and points to confirm): shown as its preview.
TEMPLATE_SAMPLES = {
    "general": {
        "sections": [{"heading": "要点", "items": ["月中周六人最齐。", "郊区一日游比聚餐更受欢迎。"]},
                     {"heading": "决定事项", "items": ["团建定在 15 日（周六），每人预算 300 元以内。"]}],
        "todos": [{"task": "收集忌口和交通需求", "owner": "小林", "due": "周三"}],
    },
    "project": {
        "sections": [{"heading": "各项进展", "items": ["前端：导出功能完成 80%，周四提测。", "后端：支付接口在联调。"]},
                     {"heading": "风险与问题", "items": ["对方接口文档有变动，联调可能延期一周。"]},
                     {"heading": "决定事项", "items": ["2.3 先发不含支付的版本。"]}],
        "todos": [{"task": "整理支付接口的变动清单", "owner": "我", "due": "明天"}],
    },
    "client": {
        "sections": [{"heading": "客户需求", "items": ["6 月底前上线门店版。", "能按门店导出报表。"]},
                     {"heading": "客户的顾虑", "items": ["历史数据迁移会不会丢单。"]},
                     {"heading": "我方承诺", "items": ["下周给出迁移方案，并先做一次演练。"]}],
        "todos": [{"task": "把迁移方案发给客户", "owner": "我", "due": "下周三"}],
    },
    "decision": {
        "sections": [{"heading": "讨论过的方案", "items": ["自建：可定制，需要 3 个月和 2 名开发。", "外采：两周可用，按坐席年付。"]},
                     {"heading": "决定及理由", "items": ["先外采：上线快、成本可控，先验证需求。"]},
                     {"heading": "分歧与未定事项", "items": ["运营希望保留自建的可能，半年后再议。"]}],
        "todos": [{"task": "约两家供应商演示", "owner": "其他参会人", "due": "周五"}],
    },
    "lecture": {
        "sections": [{"heading": "知识点", "items": ["弹性 = 需求量变化率 ÷ 价格变化率。", "大于 1 为富有弹性。"]},
                     {"heading": "例子", "items": ["打车涨价 20%，订单下降 30%，弹性为 1.5。"]},
                     {"heading": "课上的问题", "items": ["必需品的弹性为什么小？"]}],
        "todos": [{"task": "完成第 3 章习题 1 到 5", "owner": "", "due": "下周一"}],
    },
}


def template_sample(template) -> list[tuple[str, object]]:
    """The preview of a template: what it writes for its sample meeting, as the page shows it."""
    from .minutes import Notes, tidy

    notes = tidy(Notes.model_validate(TEMPLATE_SAMPLES[template.id]), template)
    return outline(Minutes(notes, template.id, 0, 0), {})[2:]


class TemplateRow(PickerRow):
    """A template in the picker: its name, what it suits, a tick when chosen. Hovering previews it."""

    hovered = Signal()

    def __init__(self, template, chosen: bool):
        super().__init__(template.name, TEMPLATE_USES.get(template.id, ""), chosen=chosen)
        self.template = template
        self.current = False  # The one previewed.

    def enterEvent(self, event):
        self.hovered.emit()
        super().enterEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        shade = max(self.hover.value, 1.0 if self.current else 0.0)
        if shade > 0.01:
            painter.setBrush(mix(tone("#FFFCF7"), tone("#F1EBE1"), shade))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(4, 1, -4, -1), 10, 10)
        left, right = 16, self.width() - (40 if self.chosen else 16)
        title = QFont(self.font())
        title.setPixelSize(14)
        if self.chosen:
            title.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title)
        painter.setPen(tone(INK))
        painter.drawText(QRectF(left, 7, right - left, 20), Qt.AlignmentFlag.AlignVCenter, self.title)
        note = QFont(self.font())
        note.setPixelSize(12)
        painter.setFont(note)
        painter.setPen(tone(FAINT))
        elided = QFontMetrics(note).elidedText(self.note, Qt.TextElideMode.ElideRight, int(right - left))
        painter.drawText(QRectF(left, 26, right - left, 18), Qt.AlignmentFlag.AlignVCenter, elided)
        if self.chosen:
            draw_icon(painter, Glyph.CHECK, QRectF(self.width() - 34, (self.height() - 16) / 2, 16, 16), ACCENT)


class TemplatePicker(QFrame):
    """A popup with the templates on the left and, on the right, what the one under the mouse
    is for and a sample of the minutes it writes."""

    chosen = Signal(int)  # Index into TEMPLATES.

    def __init__(self, current: int, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 18)
        panel = QFrame()
        panel.setObjectName("pickerPanel")
        styled(panel, "QFrame#pickerPanel { background: #FFFCF7; border: 1px solid #E8E0D3; border-radius: 14px; }")
        shadow = QGraphicsDropShadowEffect(panel)
        shadow.setBlurRadius(30)
        shadow.setOffset(0, 8)
        shadow.setColor(tone(0, 0, 0, 38))
        panel.setGraphicsEffect(shadow)
        outer.addWidget(panel)
        columns = QHBoxLayout(panel)
        columns.setContentsMargins(4, 12, 0, 8)
        columns.setSpacing(0)
        listing = QVBoxLayout()
        listing.setSpacing(0)
        caption = label("纪要模板", "caption")
        caption.setContentsMargins(16, 0, 16, 6)
        listing.addWidget(caption)
        self.rows = []
        for index, template in enumerate(TEMPLATES):
            row = TemplateRow(template, index == current)
            row.setFixedWidth(250)
            row.hovered.connect(lambda index=index: self.preview(index))
            row.clicked.connect(lambda _checked=False, index=index: self._choose(index))
            listing.addWidget(row)
            self.rows.append(row)
        listing.addStretch()
        columns.addLayout(listing)
        rule = QFrame()
        rule.setFixedWidth(1)
        styled(rule, "background: #EEE7DB;")
        columns.addWidget(rule)
        side = QVBoxLayout()
        side.setContentsMargins(18, 2, 12, 8)
        side.setSpacing(6)
        self.name = label("", "cardTitle")
        side.addWidget(self.name)
        self.focus = label("", "muted", wrap=True)
        self.focus.setFixedWidth(360)
        side.addWidget(self.focus)
        side.addSpacing(4)
        # The sample on a sheet of its own, so it reads as an example.
        sheet = QFrame()
        sheet.setObjectName("templateSheet")
        styled(sheet, "QFrame#templateSheet { background: #F8F4ED; border-radius: 10px; }")
        inside = QVBoxLayout(sheet)
        inside.setContentsMargins(14, 10, 8, 6)
        inside.setSpacing(0)
        inside.addWidget(label("示例", "caption"))
        self.sample = MinutesView(size=12)
        self.sample.setFixedSize(332, 252)
        self.sample.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        styled(self.sample, self.sample.property("paperStyle").replace("padding: 0 10px 10px 14px", "padding: 0"))
        inside.addWidget(self.sample)
        side.addWidget(sheet)
        side.addWidget(label("每个模板还都会写会议概要、带时间的章节速览和待确认。", "caption"))
        side.addStretch()
        columns.addLayout(side)
        self.preview(current)

    def preview(self, index: int) -> None:
        template = TEMPLATES[index]
        for number, row in enumerate(self.rows):
            if row.current != (number == index):
                row.current = number == index
                row.update()
        self.name.setText(template.name)
        self.focus.setText(template.focus)
        self.sample.show_blocks(template_sample(template))

    def _choose(self, index: int):
        self.chosen.emit(index)
        self.close()

    def show_near(self, anchor: QWidget):
        """Above the anchor (it sits at the bottom of the window), right edges lined up."""
        self.adjustSize()
        screen = (anchor.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        corner = anchor.mapToGlobal(QPoint(anchor.width() + 14, 0))
        x = max(screen.left(), min(corner.x() - self.width(), screen.right() - self.width()))
        y = corner.y() - self.height() + 10
        if y < screen.top():
            y = anchor.mapToGlobal(QPoint(0, anchor.height() - 4)).y()
        self.move(x, y)
        self.show()


class TemplateBox(ComboBox):
    """The template choice: looks like the other choices, but opens TemplatePicker."""

    def showPopup(self):
        picker = TemplatePicker(self.currentIndex(), self)
        picker.chosen.connect(self.setCurrentIndex)
        picker.show_near(self)

    def hidePopup(self):
        pass


# What each format is good for, and how its badge looks: the extension on a tint.
FORMAT_NOTES = {
    "docx": ("方便继续修改、发给别人", "#3C488E", "#ECEDF5"),
    "pdf": ("版式固定，适合打印", "#C9533F", "#FAE9E4"),
    "md": ("适合 Obsidian 等笔记", "#47413A", "#EEE7DB"),
    "txt": ("不带格式，哪里都能打开", "#776F63", "#F2ECE2"),
}


class FormatTile(QAbstractButton):
    """A format to export as: its extension as a badge, its name and what it is good for."""

    chosen = Signal(str)  # Double-clicked: export as this right away.

    def __init__(self, kind: str):
        super().__init__()
        self.kind = kind
        self.name = FORMATS[kind][0]
        self.note, self.ink, self.tint = FORMAT_NOTES[kind]
        self.hover = Tween(self, duration=140)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(206, 60)

    def enterEvent(self, event):
        self.hover.to(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hover.to(0.0, 220)
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.chosen.emit(self.kind)
        else:
            super().mouseDoubleClickEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.isChecked():
            painter.setPen(QPen(tone(ACCENT, dark="#7F8BDB"), 1.5))
            painter.setBrush(tone("#F3F3F8"))
        else:
            painter.setPen(QPen(tone("#E8E0D3"), 1))
            painter.setBrush(mix(tone("#FFFCF7"), tone("#F8F4ED"), self.hover.value))
        painter.drawRoundedRect(box, 11, 11)
        badge = QRectF(12, (self.height() - 36) / 2, 36, 36)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tone(self.tint))
        painter.drawRoundedRect(badge, 9, 9)
        small = QFont(self.font())
        small.setPixelSize(10 if len(self.kind) > 3 else 11)
        small.setWeight(QFont.Weight.Bold)
        painter.setFont(small)
        painter.setPen(tone(self.ink))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, self.kind.upper())
        left = badge.right() + 12
        title = QFont(self.font())
        title.setPixelSize(14)
        title.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title)
        painter.setPen(tone(INK))
        painter.drawText(QRectF(left, 11, self.width() - left - 10, 20), Qt.AlignmentFlag.AlignVCenter, self.name)
        note = QFont(self.font())
        note.setPixelSize(12)
        painter.setFont(note)
        painter.setPen(tone(FAINT))
        elided = QFontMetrics(note).elidedText(self.note, Qt.TextElideMode.ElideRight, int(self.width() - left - 10))
        painter.drawText(QRectF(left, 31, self.width() - left - 10, 18), Qt.AlignmentFlag.AlignVCenter, elided)


class ExportPanel(QFrame):
    """A popup to export the meeting: first what goes in the file, then the format, then the
    button that asks where to save it. Both choices are remembered."""

    export = Signal(str)  # The format chosen.
    content_changed = Signal(bool)  # Whether the transcript goes along.

    def __init__(self, minutes: bool, transcript: bool, kind: str, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 18)
        panel = QFrame()
        panel.setObjectName("pickerPanel")
        styled(panel, "QFrame#pickerPanel { background: #FFFCF7; border: 1px solid #E8E0D3; border-radius: 14px; }")
        shadow = QGraphicsDropShadowEffect(panel)
        shadow.setBlurRadius(30)
        shadow.setOffset(0, 8)
        shadow.setColor(tone(0, 0, 0, 38))
        panel.setGraphicsEffect(shadow)
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(0)
        layout.addWidget(label("导出会议", "cardTitle"))
        layout.addSpacing(14)
        layout.addWidget(label("内容", "caption"))
        layout.addSpacing(6)
        self.content = Segmented(("纪要", "纪要和会议文字"))
        self.content.set_current(1 if transcript else 0, animate=False)
        self.content.changed.connect(lambda index: self.content_changed.emit(index == 1))
        self.alone = label("还没有生成纪要，这次只导出会议文字。", "muted", wrap=True)
        if minutes:
            layout.addWidget(self.content, 0, Qt.AlignmentFlag.AlignLeft)
            self.alone.hide()
        else:
            self.content.hide()
            layout.addWidget(self.alone)
        layout.addSpacing(16)
        layout.addWidget(label("格式", "caption"))
        layout.addSpacing(6)
        grid = QGridLayout()
        grid.setSpacing(8)
        self.tiles = QButtonGroup(self)
        for index, format_kind in enumerate(FORMATS):
            tile = FormatTile(format_kind)
            tile.setToolTip("双击直接导出")
            tile.chosen.connect(self._export_as)
            self.tiles.addButton(tile, index)
            grid.addWidget(tile, index // 2, index % 2)
            tile.setChecked(format_kind == kind)
        if self.tiles.checkedButton() is None:
            self.tiles.buttons()[0].setChecked(True)
        layout.addLayout(grid)
        layout.addSpacing(16)
        foot = QHBoxLayout()
        foot.setSpacing(12)
        foot.addWidget(label("导出的文件不加密，保存在你选的位置。", "caption"))
        foot.addStretch()
        self.button = make_button("导出…", Glyph.EXPORT, "primary")
        self.button.clicked.connect(self._export)
        foot.addWidget(self.button)
        layout.addLayout(foot)

    @property
    def kind(self) -> str:
        return self.tiles.checkedButton().kind

    def _export(self):
        self._export_as(self.kind)

    def _export_as(self, kind: str):
        self.close()
        self.export.emit(kind)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._export()
        else:
            super().keyPressEvent(event)

    def show_above(self, anchor: QWidget):
        """Above the anchor (it sits at the bottom of the window), left edges lined up."""
        self.adjustSize()
        screen = (anchor.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        corner = anchor.mapToGlobal(QPoint(-14, 0))
        x = max(screen.left(), min(corner.x(), screen.right() - self.width()))
        y = corner.y() - self.height() + 10
        if y < screen.top():
            y = anchor.mapToGlobal(QPoint(0, anchor.height() - 4)).y()
        self.move(x, y)
        self.show()


class MeetingRow(QWidget):
    """One meeting in the list: its title, below it how long and how much, and whether it has
    minutes."""

    def __init__(self, info: dict, minutes: bool):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)  # Clicks select the row.
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 9, 14, 9)
        layout.setSpacing(10)
        column = QVBoxLayout()
        column.setSpacing(3)
        title = label(info.get("title") or "会议")
        styled(title, f"font-size: 14px; font-weight: 600; color: {INK};")
        column.addWidget(title)
        column.addWidget(label(meeting_meta(info), "caption"))
        layout.addLayout(column, 1)
        if minutes:
            layout.addWidget(label("已有纪要", "tag"), 0, Qt.AlignmentFlag.AlignVCenter)


class MeetingEvents(QObject):
    """Brings the recorder's callbacks, made on its threads, to the interface thread."""

    line = Signal(object)
    problem = Signal(str)
    finished = Signal()


class Waveform(QWidget):
    """What is being heard, as bars scrolling to the left, mirrored about the middle: indigo while
    the user speaks, coral while the others do. Fed a level per source about twenty times a
    second while recording."""

    STEP = 6  # A bar and the gap after it, in pixels.
    COLORS = {ME: "#3C488E", OTHERS: "#F2755F"}

    def __init__(self):
        super().__init__()
        self.bars: deque[tuple[float, str]] = deque(maxlen=200)
        self.setMinimumWidth(120)
        self.setFixedHeight(56)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def clear(self):
        self.bars.clear()
        self.update()

    def push(self, others: float, mine: float) -> None:
        level, who = (mine, ME) if mine >= others else (others, OTHERS)
        self.bars.append((math.sqrt(max(0.0, min(1.0, level))), who))  # Quiet speech stays visible.
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        middle, room = self.height() / 2, self.height() - 4
        count = int(self.width() // self.STEP)
        fade = max(1, count // 4)  # The oldest quarter fades out to the left.
        shown = list(self.bars)[-count:]
        start = count - len(shown)
        for index in range(count):
            level, who = shown[index - start] if index >= start else (0.0, ME)
            x = self.width() - (count - index) * self.STEP + 1.5
            alpha = min(1.0, (index + 1) / fade)
            if level > 0.03:
                color = tone(self.COLORS[who])
                height = max(4.0, level * room)
            else:
                color = tone(DISABLED)
                height = 3.0
            color.setAlphaF(alpha * (0.95 if level > 0.03 else 0.7))
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(x, middle - height / 2, 3, height), 1.5, 1.5)


class SourceIcon(QWidget):
    """A source chip's leading picture: the app's own icon, or a line glyph."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(16, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.picture: QPixmap | None = None
        self.glyph = ""
        self.color = MUTED

    def show_picture(self, picture: QPixmap | None, glyph: str, color: str):
        self.picture, self.glyph, self.color = picture, glyph, color
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self.picture is not None:
            painter.drawPixmap(QRectF(self.rect()), self.picture, QRectF(self.picture.rect()))
        elif self.glyph:
            draw_icon(painter, self.glyph, QRectF(self.rect()), self.color)


class ChipMeter(QWidget):
    """Three bars that move with a source's level, as on a participant's tile in a call. Short
    and grey while it is quiet. Takes levels like a QProgressBar (0 to 100)."""

    WEIGHTS = (0.62, 1.0, 0.8)
    REST = "#CFC6B8"

    def __init__(self, color: str):
        super().__init__()
        self.color = color
        self.setFixedSize(15, 14)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._value = 0
        self.level = 0.0
        self.target = 0.0
        self.phase = 0.0
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._advance)

    def setValue(self, value: int):
        self._value = max(0, min(100, int(value)))
        self.target = max(self.target, math.sqrt(self._value / 100))  # Quiet talkers stay visible.
        if (self.target or self.level) and not self.timer.isActive():
            self.timer.start()

    def value(self) -> int:
        return self._value

    def _advance(self):
        rising = self.target > self.level
        self.level += (self.target - self.level) * (0.6 if rising else 0.22)
        self.target *= 0.6
        self.phase += 0.35
        if self.level < 0.01 and self.target < 0.01:
            self.level = self.target = 0.0
            self.timer.stop()
        self.update()

    def hideEvent(self, event):
        self.timer.stop()
        self.level = self.target = 0.0
        super().hideEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(mix(tone(self.REST), tone(self.color), min(1.0, self.level * 3)))
        full, rest = float(self.height()), 5.0
        for index, weight in enumerate(self.WEIGHTS):
            wobble = 0.78 + 0.22 * math.sin(self.phase * (1 + 0.37 * index) + index * 1.9)
            height = min(full, rest + (full - rest) * self.level * weight * wobble)
            x = index * 6.0
            painter.drawRoundedRect(QRectF(x, (full - height) / 2, 3, height), 1.5, 1.5)


class SourceChip(QAbstractButton):
    """One source of a meeting's sound: what it is, how loud it is while trying or recording, and
    whether the sound check heard it. A source in use is filled, one left out is only outlined.
    The app's chip opens a list; the microphone's is switched on and off by clicking it."""

    FILL = "#F2ECE2"
    FILL_HOVER = "#EEE7DB"
    OUTLINE = "#E2D9CA"
    OUTLINE_HOVER = "#F8F4ED"
    PRESSED = "#E7DFD1"

    def __init__(self, text: str, glyph: str, color: str, off_glyph: str = "", menu: bool = False,
                 checkable: bool = False):
        super().__init__()
        self.glyph, self.off_glyph, self.tint = glyph, off_glyph or glyph, color
        self.picture: QPixmap | None = None
        self.active = False
        self.locked = False
        self.keyboard_focus = False
        self.setCheckable(checkable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(32)
        self.hover = Tween(self)
        self.press = Tween(self)
        self.fill = Tween(self, duration=200)
        self.pressed.connect(lambda: self.press.to(1.0, 90))
        self.released.connect(lambda: self.press.to(0.0, 300))
        self.toggled.connect(self.set_active)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 0, 12, 0)
        layout.setSpacing(7)
        self.icon = SourceIcon()
        layout.addWidget(self.icon)
        self.title = QLabel(text)
        self.title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.title)
        # While trying or recording: how loud this source is, in its waveform color.
        self.meter = ChipMeter(color)
        self.meter.hide()
        layout.addWidget(self.meter)
        self.mark = ResultMark(15)
        self.mark.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.mark.hide()
        layout.addWidget(self.mark)
        self.chevron = SourceIcon() if menu else None
        if self.chevron is not None:
            self.chevron.setFixedSize(11, 11)
            self.chevron.show_picture(None, Glyph.CHEVRON_DOWN, MUTED)
            layout.addSpacing(-2)
            layout.addWidget(self.chevron)
        super().setText(text)
        self._restyle()

    def setText(self, text: str):
        super().setText(text)
        self.title.setText(text)

    def set_picture(self, picture: QPixmap | None):
        self.picture = picture
        self._restyle()

    def set_active(self, on: bool):
        self.active = bool(on)
        self.fill.to(float(self.active), animate=self.isVisible())
        self._restyle()

    def set_locked(self, locked: bool):
        """While recording the chips say what is being recorded, but cannot be changed."""
        self.locked = locked
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, locked)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus if locked else Qt.FocusPolicy.TabFocus)
        if locked:
            self.hover.to(0.0, animate=False)
        if self.chevron is not None:
            self.chevron.setVisible(not locked)

    def _restyle(self):
        enabled = self.isEnabled()
        on = self.active and enabled
        color = self.tint if on else (MUTED if enabled else DISABLED)
        self.icon.show_picture(self.picture if enabled else None, self.glyph if on else self.off_glyph, color)
        text = INK if on else (MUTED if enabled else DISABLED)
        styled(self.title, f"color: {text}; font-size: 13px; background: transparent;")
        self.update()

    def enterEvent(self, event):
        self.hover.to(1.0, 140)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hover.to(0.0, 260)
        super().leaveEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.EnabledChange:
            self.press.to(0.0, animate=False)
            self._restyle()
        super().changeEvent(event)

    def focusInEvent(self, event):
        self.keyboard_focus = event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2
        live = self.isEnabled() and not self.locked
        hover = self.hover.value if live else 0.0
        press = max(0.0, min(1.0, self.press.value)) if live else 0.0
        fill = max(0.0, min(1.0, self.fill.value))
        idle = mix(tone("#FFFCF7"), tone(self.OUTLINE_HOVER), hover)
        busy = mix(tone(self.FILL), tone(self.FILL_HOVER), hover)
        background = mix(mix(idle, busy, fill), tone(self.PRESSED), press)
        border = tone(self.OUTLINE)
        border.setAlphaF(1.0 - fill)
        painter.setPen(QPen(border, 1) if border.alpha() else Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(rect, radius, radius)
        if self.hasFocus() and self.keyboard_focus:
            ring = tone(ACCENT, dark="#7F8BDB")
            ring.setAlphaF(0.55)
            painter.setPen(QPen(ring, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1.5, 1.5, -1.5, -1.5), radius - 1.5, radius - 1.5)


class MeetingHero(HeroCard):
    def __init__(self):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(28, 18, 22, 16)
        layout.setSpacing(20)
        column = QVBoxLayout()
        column.setSpacing(6)
        self.pill = ThemedLabel("", "pill")
        column.addWidget(self.pill)
        self.status = label("记录一场会议", "status")
        column.addWidget(self.status)
        self.hint = label("", "heroHint", wrap=True)
        column.addWidget(self.hint)
        column.addSpacing(6)
        sources = QWidget()
        sources.setFixedHeight(34)
        row = QHBoxLayout(sources)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        # The two sources, alike: the meeting app's sound and the user's microphone.
        self.app_chip = SourceChip("选择会议软件", Glyph.SPEAKER, Waveform.COLORS[OTHERS], menu=True)
        self.app_chip.setToolTip("选择要记录哪个应用的声音")
        row.addWidget(self.app_chip)
        self.mic_chip = SourceChip("我的麦克风", Glyph.MIC, Waveform.COLORS[ME], Glyph.MIC_OFF, checkable=True)
        row.addWidget(self.mic_chip)
        self.app_meter, self.app_mark = self.app_chip.meter, self.app_chip.mark
        self.mic_meter, self.mic_mark = self.mic_chip.meter, self.mic_chip.mark
        row.addSpacing(6)
        self.check_button = make_button("试音", Glyph.HEADPHONES, "link")
        self.check_button.setToolTip("听几秒，确认会议软件的声音和你的麦克风都能录到")
        row.addWidget(self.check_button)
        row.addStretch()
        column.addWidget(sources)
        layout.addLayout(column, 3)
        # While recording: the sound as it is heard, and whose it is.
        self.wave_column = QWidget()
        waves = QVBoxLayout(self.wave_column)
        waves.setContentsMargins(0, 0, 0, 0)
        waves.setSpacing(4)
        waves.addStretch()
        self.wave = Waveform()
        waves.addWidget(self.wave)
        self.legend = QWidget()
        keys = QHBoxLayout(self.legend)
        keys.setContentsMargins(0, 0, 0, 0)
        keys.setSpacing(14)
        keys.addStretch()
        for who, color in Waveform.COLORS.items():
            key = ThemedLabel(f"<span style='color:{color}'>●</span>&nbsp;{LABELS[who]}", "caption")
            keys.addWidget(key)
        keys.addStretch()
        waves.addWidget(self.legend)
        waves.addStretch()
        self.wave_column.hide()
        layout.addWidget(self.wave_column, 2)
        controls = QVBoxLayout()
        controls.setSpacing(4)
        controls.addStretch()
        self.button = MicButton("开始记录")
        self.button.setObjectName("primary")
        controls.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        # The same height as the dictation card's cancel button, so the two cards match.
        spacer = QWidget()
        spacer.setFixedHeight(30)
        controls.addWidget(spacer)
        controls.addStretch()
        layout.addLayout(controls)

    def set_pill(self, tone: str, text: str):
        self.pill.setText(pill_text(TONES[tone], text, tone == "rec"))


class MeetingPage(QWidget):
    """The transcript below MeetingHero, and the meeting itself: sources, recorder and state.
    `state` is idle, recording, finishing (recognizing what was heard after stopping) or done."""

    recording_changed = Signal(bool)

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.hero = MeetingHero()
        self.events = MeetingEvents()
        self.events.line.connect(self.on_line)
        self.events.problem.connect(self.on_problem)
        self.events.finished.connect(self.on_finished)
        self.recorder: MeetingRecorder | None = None
        self.store: MeetingStore | None = None
        self.state = "idle"
        self.app: AudioApp | None = None
        self.chose = False  # The user picked a source on this page (not just the remembered one).
        self.ended = 0.0
        self.duration = 0.0
        self.silent_notice = ""
        self.supported = loopback_supported()
        self.minutes: Minutes | None = None
        self.writing: threading.Event | None = None  # Set to cancel the minutes being written.
        self.preparing = False  # Notes on a long meeting's finished parts are being written.
        self.parts: dict = {}  # Those notes, for the meeting in self.store (saved as parts.dat).
        # Guards self.parts: prepare_minutes and write_minutes may both be filling it.
        self.parts_lock = threading.Lock()
        self.stopping = threading.Event()  # Set on quitting, to stop writing notes.
        self.next_prepare = 0.0
        self.opened = ""  # The title of a meeting opened from the list (not just recorded).
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(16)
        splitter.setChildrenCollapsible(False)
        frame, column, head = card_column("会议文字", False)
        self.progress = label("", "caption")
        head.addWidget(self.progress)
        self.count = label("0 字", "count")
        head.addWidget(self.count)
        self.transcript = TranscriptView()
        self.transcript.reset(True, WAITING)
        column.addWidget(self.transcript, 1)
        splitter.addWidget(frame)
        frame, column, head = card_column("会议纪要", True)
        self.spinner = Spinner(14)
        self.spinner.hide()
        head.addWidget(self.spinner)
        self.minutes_status = label("", "caption")
        head.addWidget(self.minutes_status)
        self.minutes_view = MinutesView()
        column.addWidget(self.minutes_view, 1)
        splitter.addWidget(frame)
        splitter.setSizes([560, 460])
        layout.addWidget(splitter, 1)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.history_button = make_button("全部会议", Glyph.HISTORY, "ghost")
        self.history_button.setToolTip("打开以前记录的会议")
        self.history_button.clicked.connect(self.open_meetings)
        actions.addWidget(self.history_button)
        actions.addWidget(vrule(), 0, Qt.AlignmentFlag.AlignVCenter)
        self.copy_button = make_button("复制全文", Glyph.COPY, "ghost")
        self.copy_button.clicked.connect(self.copy_all)
        actions.addWidget(self.copy_button)
        actions.addWidget(vrule(), 0, Qt.AlignmentFlag.AlignVCenter)
        self.export_button = make_button("导出", Glyph.EXPORT, "ghost")
        self.export_button.set_trailing(Glyph.CHEVRON_DOWN)
        self.export_button.setToolTip("把纪要和会议文字存成 Word、PDF、Markdown 或纯文本文件")
        self.export_button.clicked.connect(self.open_export)
        actions.addWidget(self.export_button)
        actions.addStretch()
        self.copy_minutes_button = make_button("复制纪要", Glyph.COPY, "ghost")
        self.copy_minutes_button.clicked.connect(self.copy_minutes)
        actions.addWidget(self.copy_minutes_button)
        self.template_box = TemplateBox()
        for template in TEMPLATES:
            self.template_box.addItem(template.name, template.id)
        chosen = next((i for i, t in enumerate(TEMPLATES) if t.id == main.settings.meeting_template), 0)
        self.template_box.setCurrentIndex(chosen)
        self.template_box.setToolTip("纪要的写法。点开可以看每个模板适合什么会，以及写出来的样子")
        self.template_box.currentIndexChanged.connect(
            lambda _index: self._save(meeting_template=self.template_box.currentData())
        )
        actions.addWidget(self.template_box)
        self.write_button = make_button("生成纪要", Glyph.EDIT, "primary")
        self.write_button.clicked.connect(self.write_minutes)
        actions.addWidget(self.write_button)
        layout.addLayout(actions)

        self.hero.app_chip.clicked.connect(self.pick_app)
        self.hero.mic_chip.setChecked(main.settings.meeting_microphone)
        self.hero.mic_chip.toggled.connect(self.mic_toggled)
        self.hero.button.clicked.connect(self.toggle)
        self.hero.check_button.clicked.connect(self.toggle_check)
        # Trying the sources before a meeting.
        self.check: SoundCheck | None = None
        self.check_note = ""
        self.check_all_heard: float | None = None  # When every source had been heard.
        self.check_timer = QTimer(self)
        self.check_timer.setInterval(50)
        self.check_timer.timeout.connect(self.check_tick)
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.tick)
        # Edits are saved once the user pauses typing, and before anything reads them.
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(800)
        self.save_timer.timeout.connect(self.save_edits)
        self.saved_timer = QTimer(self)
        self.saved_timer.setSingleShot(True)
        self.saved_timer.setInterval(2000)
        self.saved_timer.timeout.connect(lambda: self.progress.setText(""))
        self.transcript.edited.connect(self.transcript_edited)
        self.minutes_view.edited.connect(self.save_timer.start)
        self.refresh()

    # Sources

    def remember_app(self):
        """Pick the remembered app if it runs, else a meeting app in a call, else leave it open."""
        if self.state != "idle" or self.chose or not self.supported:
            return
        apps = audio_apps()
        saved = self.main.settings.meeting_app.lower()
        found = next((app for app in apps if saved and app.exe.lower() == saved), None)
        if found is None and saved != "-":
            found = next((app for app in apps if app.meeting and app.playing), None)
        self.app = found
        self.refresh()

    def pick_app(self):
        apps = audio_apps() if self.supported else []
        current = self.app.exe if self.app else ""
        picker = AppPicker(apps, current, self.supported, self)
        picker.chosen.connect(self.choose_app)
        picker.show_below(self.hero.app_chip)

    def choose_app(self, app: AudioApp | None):
        self.end_check(None)
        self.app = app
        self.chose = True
        if app is None and not self.hero.mic_chip.isChecked():
            self.hero.mic_chip.setChecked(True)  # The microphone alone was chosen.
        self._save(meeting_app=app.exe if app else "-")
        self.refresh()

    def mic_toggled(self, on: bool):
        self.end_check(None)
        self._save(meeting_microphone=on)
        self.refresh()

    # Trying the sources

    def toggle_check(self):
        if self.check is not None:
            self.end_check(self.check)
        else:
            self.start_check()

    def start_check(self):
        """Listen to the chosen sources for a few seconds; the meters show what comes in."""
        if self.state not in ("idle", "done") or (self.app is None and not self.hero.mic_chip.isChecked()):
            return
        self.end_check(None)
        check = SoundCheck()
        try:
            if self.app is not None:
                check.add_app(self.app.pids)
            if self.hero.mic_chip.isChecked():
                check.add_microphone(self.main.settings.microphone)
        except AudioError as error:
            check.stop()
            self.main.set_notice(str(error))
            return
        self.main.set_notice("")
        self.check = check
        self.check_all_heard = None
        self.check_timer.start()
        self.refresh()

    def check_tick(self):
        check = self.check
        if check is None:
            return
        hero = self.hero
        if OTHERS in check.sources:
            hero.app_meter.setValue(int(check.take_level(OTHERS) * 100))
        if ME in check.sources:
            hero.mic_meter.setValue(int(check.take_level(ME) * 100))
        # Done once every source was heard (shown a moment longer, so the meters can be seen), or
        # when the time is up.
        if all(check.heard(who) for who in check.sources):
            if self.check_all_heard is None:
                self.check_all_heard = check.elapsed
            if check.elapsed - self.check_all_heard >= 1.5:
                self.end_check(check)
                return
        if check.elapsed >= check.SECONDS:
            self.end_check(check)
            return
        left = max(1, math.ceil(check.SECONDS - check.elapsed))
        hero.set_pill("busy", f"正在试音 · {left} 秒")

    def end_check(self, check: SoundCheck | None):
        """Stop listening; with the check given, say what was heard, else just stop."""
        hero = self.hero
        running, self.check = self.check, None
        if running is not None:
            running.stop()
            self.check_timer.stop()
            hero.app_meter.setValue(0)
            hero.mic_meter.setValue(0)
        hero.app_mark.hide()
        hero.mic_mark.hide()
        self.check_note = ""
        if check is not None and check is running:
            self.check_note = self.check_result(check)
            self.main.achieve(lambda tally: tally.add("sound_checks"))
            if OTHERS in check.sources:
                hero.app_mark.play(check.heard(OTHERS))
            if ME in check.sources:
                hero.mic_mark.play(check.heard(ME))
        self.refresh()

    def check_result(self, check: SoundCheck) -> str:
        name = self.app.name if self.app else "会议软件"
        app_ok = check.heard(OTHERS) if OTHERS in check.sources else None
        mic_ok = check.heard(ME) if ME in check.sources else None
        if app_ok is not False and mic_ok is not False:
            heard = "和".join(
                part for part, on in ((f"{name}的声音", app_ok), ("你的声音", mic_ok)) if on
            )
            return f"试音通过：听到了{heard}，可以开始记录。"
        advice = []
        if app_ok is False:
            advice.append(
                f"没听到{name}的声音。请让会议里有人说话，或在{name}的设置里点“测试扬声器”，"
                "并确认它没有在 Windows 音量合成器里静音。"
            )
        if mic_ok is False:
            advice.append("没听到你的声音。请对着麦克风说句话再试；还是不行的话，在“设置”里换一个麦克风，或检查 Windows 的麦克风权限。")
        return "".join(advice)

    def _save(self, **changes):
        window = self.main
        window.settings = replace(window.settings, **changes)
        try:
            window.settings.save()
        except OSError:
            pass

    # Recording

    def ready(self) -> tuple[bool, str]:
        settings = self.main.settings
        if not models_ready(settings.models, model=settings.asr_model):
            return False, f"先在“语音模型”里下载 {get_model(settings.asr_model).name}，会议文字在本机识别。"
        if self.app is None and not self.hero.mic_chip.isChecked():
            return False, "先选择会议软件，或打开“我的麦克风”。"
        return True, ""

    def toggle(self):
        if self.state == "recording":
            self.stop()
        elif self.state in ("idle", "done"):
            self.start()

    def start(self):
        ok, why = self.ready()
        if not ok:
            self.main.set_notice(why)
            return
        self.end_check(None)  # Its captures close before the meeting's open.
        self.save_edits()
        from .vocabulary import Vocabulary

        window = self.main
        mic = self.hero.mic_chip.isChecked()
        app = self.app
        labels = bool(app and mic)
        settings = window.settings
        vocabulary = Vocabulary.for_settings(settings)
        started = time.time()
        info = {
            "started": started,
            "title": meeting_title(datetime.fromtimestamp(started)),
            "app": app.name if app else "",
            "exe": app.exe if app else "",
            "microphone": mic,
            "labels": labels,
            "model": get_model(settings.asr_model).name,
        }
        try:
            self.store = MeetingStore.create(info)
        except OSError:
            window.set_notice("无法创建会议记录文件夹，请检查磁盘空间和权限。")
            return
        recorder = MeetingRecorder(
            self.store,
            settings.models,
            lambda clip: window.pipeline.recognize_clip(window.settings, clip, vocabulary),
            self.events.line.emit,
            self.events.problem.emit,
            self.events.finished.emit,
        )
        try:
            if app:
                recorder.add_app(app.pids, app.exe)
            if mic:
                recorder.add_microphone(settings.microphone, ME if app else ROOM)
        except AudioError as error:
            recorder.close(0)
            self._discard_store()
            window.set_notice(str(error))
            return
        recorder.start()
        self.recorder = recorder
        self.opened = ""
        self.ended = self.duration = 0.0
        self.silent_notice = ""
        self.parts = {}
        self.next_prepare = time.monotonic() + 60
        self.show_minutes(None)
        self.state = "recording"
        window.set_notice("")
        self.transcript.reset(labels, "正在听。有人说话时，文字会在几秒内出现在这里。")
        self.timer.start()
        self.refresh()
        self.recording_changed.emit(True)

    def _discard_store(self):
        import shutil

        if self.store is not None:
            shutil.rmtree(self.store.folder, ignore_errors=True)
            self.store = None

    def stop(self):
        if self.recorder is None or self.state != "recording":
            return
        self.recorder.stop()
        self.ended = time.time()
        self.state = "finishing"
        self.refresh()

    def on_line(self, line: Line):
        self.transcript.add(line)
        self.refresh_count()

    def on_problem(self, message: str):
        self.main.set_notice(message)

    def on_finished(self):
        recorder, self.recorder = self.recorder, None
        if recorder is None:
            return
        if self.store is not None:
            info = self.store.info()
            ended = self.ended or time.time()
            self.duration = ended - info.get("started", ended)
            info.update(ended=ended, duration=self.duration, characters=self.transcript.characters())
            try:
                self.store.save_info(info)
            except OSError:
                pass
            if not self.transcript.lines:
                self._discard_store()  # Nothing was said: no empty meeting in the history.
        self.state = "done" if self.transcript.lines else "idle"
        if self.transcript.lines:
            seconds = self.duration
            self.main.achieve(lambda tally: tally.meeting_ended(seconds, datetime.now()))
        self.timer.stop()
        self.transcript.set_pending(False)
        self.hero.app_meter.setValue(0)
        self.hero.mic_meter.setValue(0)
        if not self.transcript.lines:
            self.transcript.reset(True, "这次没有记下文字。检查所选应用是否在播放声音、麦克风是否打开。")
        self.refresh()
        self.recording_changed.emit(False)

    def shutdown(self):
        """Quitting: stop now; lines already heard are on disk, speech still waiting is dropped."""
        self.end_check(None)
        self.save_edits()
        self.stopping.set()
        if self.writing is not None:
            self.writing.set()
        if self.recorder is not None:
            self.ended = self.ended or time.time()
            recorder = self.recorder
            recorder.close()
            if self.recorder is not None:  # on_finished did not run: the threads are gone.
                self.on_finished()

    @property
    def recording(self) -> bool:
        return self.state in ("recording", "finishing")

    # Display

    def tick(self):
        recorder = self.recorder
        if recorder is None:
            return
        others, mine = recorder.level(OTHERS), max(recorder.level(ME), recorder.level(ROOM))
        self.hero.app_meter.setValue(int(others * 100))
        self.hero.mic_meter.setValue(int(mine * 100))
        if self.state == "recording":
            self.hero.wave.push(others, mine)
        self.transcript.set_pending(recorder.pending)
        if self.state == "recording":
            self.hero.set_pill("rec", f"记录中&nbsp;&nbsp;{clock(recorder.elapsed)}")
        backlog = recorder.backlog
        self.progress.setText(f"识别中，还有 {round(backlog)} 秒的话" if backlog >= 15 else "")
        if self.state == "recording" and time.monotonic() >= self.next_prepare:
            self.next_prepare = time.monotonic() + 60
            self.prepare_minutes()
        # Windows records an app after its volume-mixer slider: muted there, it records nothing.
        if self.app and self.state == "recording":
            silent = recorder.elapsed > 40 and not recorder.heard(OTHERS)
            if silent and not self.silent_notice:
                self.silent_notice = (
                    f"还没听到{self.app.name}的声音。如果在 Windows 音量合成器里把它调成了静音或很小的音量，"
                    "这里也会听不到，请调回来。"
                )
                self.main.set_notice(self.silent_notice)
            elif not silent and self.silent_notice:
                self.silent_notice = ""
                self.main.set_notice("")

    def refresh_count(self):
        characters = self.transcript.characters()
        self.count.setText(f"{characters:,} 字")
        self.copy_button.setEnabled(bool(self.transcript.lines))
        self.refresh_minutes()

    def refresh(self):
        hero = self.hero
        mic = hero.mic_chip.isChecked()
        app = self.app
        if app:
            hero.app_chip.setText(app.name)
            hero.app_chip.set_picture(app_picture(app.path, 32))
        else:
            hero.app_chip.setText("选择会议软件" if self.supported else "只能录麦克风")
            hero.app_chip.set_picture(None)
        editable = self.state in ("idle", "done")
        self.transcript.set_editable(self.state == "done" and bool(self.transcript.lines))
        # While recording the sources stay as they look, as a statement of what is recorded, but
        # cannot be changed.
        hero.app_chip.setEnabled(self.supported)
        hero.app_chip.set_active(app is not None)
        hero.mic_chip.setToolTip("同时记录你自己说的话。点一下关闭" if mic else "点一下打开，同时记录你自己说的话")
        for chip in (hero.app_chip, hero.mic_chip):
            chip.set_locked(not editable)
        # The meters only while there is something to hear: trying the sources or recording.
        checking = self.check is not None
        listening = checking or self.state == "recording"
        hero.app_meter.setVisible(listening and app is not None)
        hero.mic_meter.setVisible(listening and mic)
        hero.check_button.setVisible(editable and (app is not None or mic))
        hero.check_button.setText("停止试音" if checking else "试音")
        hero.check_button.set_icon(Glyph.STOP if checking else Glyph.HEADPHONES)
        hero.check_button.setEnabled(editable)
        if self.state == "recording" and not hero.wave_column.isVisible():
            hero.wave.clear()
        hero.wave_column.setVisible(self.state == "recording")
        hero.legend.setVisible(bool(app and mic))  # One color only, with one source.
        ok, why = self.ready()
        hero.button.setEnabled(self.state == "recording" or (editable and ok))
        hero.button.setText("结束记录" if self.state == "recording" else "开始记录")
        hero.button.setObjectName("recording" if self.state == "recording" else "primary")
        hero.button.set_busy(self.state == "finishing")
        hero.set_mode({"recording": "recording", "finishing": "busy"}.get(self.state, "idle"))
        sources = "和你的麦克风" if mic else ""
        if self.state == "recording":
            hero.status.setText("正在记录")
            if app and app.browser:
                hero.hint.setText(f"正在录下 {app.name} 所有标签页的声音{sources}。请先暂停其他标签页里的视频。")
            elif app:
                hero.hint.setText(f"正在录下{app.name}的声音{sources}。说的话会在几秒内出现在下方。")
            else:
                hero.hint.setText("正在录下麦克风听到的声音。说的话会在几秒内出现在下方。")
        elif self.state == "finishing":
            hero.set_pill("busy", "正在识别最后几句")
            hero.status.setText("马上就好")
            hero.hint.setText("已经停止录音，正在把刚才听到的话转成文字。")
        else:
            if self.state == "done":
                hero.set_pill("done", "已结束")
                size = f"共 {duration_text(self.duration)}，{self.transcript.characters():,} 字。"
                if self.opened:
                    hero.status.setText(self.opened)
                    hero.hint.setText(size + "文字和纪要都可以直接修改，也可以导出成文件。")
                else:
                    hero.status.setText("会议记好了")
                    hero.hint.setText(size + "文字已加密保存在本机，可以直接修改。")
            else:
                hero.set_pill("idle", "未开始")
                hero.status.setText("记录一场会议")
                if not ok:
                    hero.hint.setText(why)
                elif app:
                    hero.hint.setText(f"录下{app.name}的声音{sources}，实时转成文字。不保存录音；开始前请告知参会人。")
                else:
                    hero.hint.setText("录下麦克风听到的声音，适合线下会议。不保存录音；开始前请告知参会人。")
            if checking:
                hero.set_pill("busy", f"正在试音 · {math.ceil(SoundCheck.SECONDS - self.check.elapsed)} 秒")
                if app and mic:
                    hero.hint.setText(f"正在试音：请让{app.name}里有人说话或播放一段声音，你也对着麦克风说句话。")
                elif app:
                    hero.hint.setText(f"正在试音：请让{app.name}里有人说话或播放一段声音。")
                else:
                    hero.hint.setText("正在试音：请对着麦克风说句话。")
            elif self.check_note:
                hero.hint.setText(self.check_note)
        self.refresh_count()

    # Minutes

    def write_minutes(self):
        """Minutes of what has been said so far, with the chosen template, on a worker thread."""
        if self.writing is not None or self.store is None or not self.transcript.lines:
            return
        self.save_edits()  # The transcript as edited goes in; edits to the minutes count as made.
        if self.minutes is not None and self.minutes.edited is not None and not self.confirm_rewrite():
            return
        from .cleanup import CleanupError

        lines = [line for line in self.transcript.lines if line.text.strip() or line.who == SKIPPED]
        labels = self.transcript.labels
        template = self.template_box.currentData()
        store, cache = self.store, self.parts
        try:
            writer = self._writer(cache, lines)
        except CleanupError as error:
            self.main.set_notice(str(error))
            return
        cancel = self.writing = threading.Event()

        def work(report):
            try:
                return writer.write(lines, template, labels, cancel, report)
            except Exception as error:  # Shown in the notice; MinutesError says what to do.
                return error

        def done(result):
            self.writing = None
            self.spinner.stop()
            self.spinner.hide()
            if not isinstance(result, Exception):
                self.main.record_minutes_usage(result.usage)
                self.main.achieve(lambda tally: tally.minutes_written(result.template))
                try:
                    store.save("parts", self.parts_copy(cache))
                    store.save("minutes", minutes_record(result))
                except OSError:
                    pass
            if cancel.is_set() or store is not self.store:
                self.refresh_minutes()
                return
            if isinstance(result, Exception):
                self.main.set_notice(str(result) if isinstance(result, CleanupError) else "纪要没有生成，请稍后重试。")
                self.show_minutes(self.minutes)
            else:
                self.show_minutes(result)

        self.main.set_notice("")
        self.spinner.show()
        self.spinner.start()
        self.minutes_status.setText("正在生成纪要…")
        if self.minutes is None:
            self.minutes_view.empty(MinutesView.WRITING)
        run_task(self, work, done, lambda text: self.writing is cancel and self.minutes_status.setText(text))
        self.refresh_minutes()

    def confirm_rewrite(self) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, "重新生成纪要", "这份纪要你修改过。重新生成会按会议文字重写，你的修改会被替换。", parent=self)
        again = box.addButton("重新生成", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton("取消", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        return box.clickedButton() is again

    def _writer(self, cache: dict, lines: list[Line]) -> MinutesWriter:
        from .cleanup import ApiCleaner
        from .settings import read_key
        from .vocabulary import Vocabulary

        settings = self.main.settings
        client = ApiCleaner(
            read_key(api_base_url=settings.api_base_url), settings.model, max(settings.api_timeout, 180),
            base_url=settings.api_base_url,
        )
        glossary = Vocabulary.for_settings(settings).glossary_for(" ".join(line.text for line in lines[-200:]))
        return MinutesWriter(client, cache, glossary, self.parts_lock)

    def prepare_minutes(self):
        """Every minute of a long meeting: note the parts already finished, in the background."""
        if self.preparing or self.writing is not None or self.store is None:
            return
        if self.transcript.characters() < PREPARE_FROM:
            return
        from .cleanup import CleanupError

        lines = list(self.transcript.lines)
        labels = self.transcript.labels
        store, cache = self.store, self.parts
        try:
            writer = self._writer(cache, lines)
        except CleanupError:
            return
        if not writer.client.key:
            return
        self.preparing = True

        def work(_report):
            try:
                return writer.prepare(lines, labels, self.stopping)
            except Exception:  # Tried again in a minute; the minutes button says what is wrong.
                return {}

        def done(usage):
            self.preparing = False
            if usage:
                self.main.record_minutes_usage(usage)
                try:
                    store.save("parts", self.parts_copy(cache))
                except OSError:
                    pass

        run_task(self, work, done)

    def parts_copy(self, cache: dict) -> dict:
        """The cache as it is now, to be saved while a writer may still be adding to it."""
        with self.parts_lock:
            return dict(cache)

    def show_minutes(self, minutes: Minutes | None):
        self.minutes = minutes
        if minutes is None:
            self.minutes_view.empty(MinutesView.EMPTY)
        else:
            info = self.store.info() if self.store else {}
            if self.recorder is not None:
                info.pop("duration", None)  # Still going: the length so far says little.
            self.minutes_view.show_blocks([block for block in outline(minutes, info) if block[0] != "title"])
        self.refresh_minutes()

    def refresh_minutes(self):
        busy = self.writing is not None
        self.write_button.setEnabled(not busy and bool(self.transcript.lines) and self.store is not None)
        self.write_button.setText("生成中…" if busy else ("重新生成" if self.minutes else "生成纪要"))
        self.template_box.setEnabled(not busy)
        self.copy_minutes_button.setEnabled(self.minutes is not None)
        self.export_button.setEnabled(bool(self.transcript.lines) and self.store is not None)
        self.history_button.setEnabled(not self.recording and not busy)
        # Not while new minutes are on their way: they would replace what is typed.
        self.minutes_view.set_editable(self.minutes is not None and not busy)
        if busy:
            return
        minutes = self.minutes
        if minutes is None:
            self.minutes_status.setText("")
        elif minutes.edited is not None:
            self.minutes_status.setText("已修改")
        elif minutes.lines < len(self.transcript.lines):
            self.minutes_status.setText(f"截至 {clock(minutes.through)} · 之后的话还没写进去")
        else:
            self.minutes_status.setText(f"截至 {clock(minutes.through)}" if self.recording else "整场会议")

    # Editing

    def transcript_edited(self):
        self.save_timer.start()
        self.count.setText(f"{self.transcript.characters():,} 字")

    def save_edits(self):
        """What the user changed in either panel, into the meeting's files."""
        self.save_timer.stop()
        store = self.store
        if store is None:
            return
        try:
            lines = self.transcript.take_edits()
            if lines is not None:
                store.replace_lines([line for line in lines if line.text.strip() or line.who == SKIPPED])
                info = store.info()
                info["characters"] = self.transcript.characters()
                store.save_info(info)
                self.refresh()  # The count of characters above the panels.
                self.progress.setText("已保存修改")
                self.saved_timer.start()
            if self.minutes is not None and self.minutes_view.dirty:
                self.minutes_view.dirty = False
                self.minutes.edited = self.minutes_view.blocks()
                store.save("minutes", minutes_record(self.minutes))
                self.refresh_minutes()
        except OSError:
            self.main.set_notice("修改没能保存，请检查磁盘空间和权限。")

    def copy_minutes(self):
        self.save_edits()
        if self.minutes is None:
            return
        info = self.store.info() if self.store else {}
        QApplication.clipboard().setText(to_text(outline(self.minutes, info)))
        self.copy_minutes_button.flash("已复制")

    def copy_all(self):
        self.save_edits()
        text = self.transcript.plain_text()
        if text:
            QApplication.clipboard().setText(text)
            self.copy_button.flash("已复制")

    # Saving as a file

    def open_export(self):
        """The panel that asks what goes in the file and in which format."""
        settings = self.main.settings
        panel = ExportPanel(self.minutes is not None, settings.meeting_export_transcript, settings.meeting_export_format, self)
        panel.content_changed.connect(lambda transcript: self._save(meeting_export_transcript=transcript))
        panel.export.connect(self.export_meeting)
        panel.show_above(self.export_button)

    def export_meeting(self, kind: str):
        """The minutes, with the transcript if asked for (or alone, before there are minutes)."""
        if self.store is None or not self.transcript.lines:
            return
        self.save_edits()
        from .export import document_blocks, file_name, save

        settings = self.main.settings
        info = self.store.info()
        if self.recorder is not None:
            info.pop("duration", None)
        folder = settings.meeting_export_dir
        if not folder or not Path(folder).is_dir():
            folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        suggested = Path(folder) / f"{file_name(info.get('title') or '会议')}.{kind}"
        chosen, _ = QFileDialog.getSaveFileName(self, "导出会议", str(suggested), FORMATS[kind][1])
        if not chosen:
            return
        path = Path(chosen)
        if path.suffix.lower() != f".{kind}":
            path = path.with_name(f"{path.name}.{kind}")
        transcript = settings.meeting_export_transcript or self.minutes is None
        lines = [line for line in self.transcript.lines if line.text.strip() or line.who == SKIPPED]
        blocks = document_blocks(info, self.minutes, lines, self.transcript.labels, transcript)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            save(path, blocks)
        except OSError:
            self.main.set_notice("文件没有保存成功。如果同名文件正在 Word 或其他程序里打开，请先关掉它，或换个位置再试。")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._save(meeting_export_dir=str(path.parent), meeting_export_format=kind)
        self.main.set_notice("")
        self.export_button.flash("已导出")
        self.main.achieve(lambda tally: tally.add("exports"))

    # Earlier meetings

    def open_meetings(self):
        if self.recording or self.writing is not None:
            return
        stores = list_meetings()
        dialog = QDialog(self)
        dialog.setWindowTitle("全部会议 · 好好说")
        dialog.resize(600, 520)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(dialog_header("全部会议", "会议文字和纪要加密保存在本机，只有当前 Windows 用户能打开。"))
        body = QVBoxLayout()
        body.setContentsMargins(30, 6, 30, 22)
        listing = QListWidget()
        listing.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        styled(listing, "QListWidget::item { padding: 0; }")  # MeetingRow has its own.
        for store in stores:
            row = MeetingRow(store.info(), (store.folder / "minutes.dat").is_file())
            item = QListWidgetItem()
            item.setSizeHint(row.sizeHint())
            listing.addItem(item)
            listing.setItemWidget(item, row)
        shown = next((i for i, store in enumerate(stores) if self.store and store.folder == self.store.folder), 0)
        if stores:
            listing.setCurrentRow(shown)
        empty = label("还没有记录过会议。", "muted")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(listing, 1)
        body.addWidget(empty, 1)
        layout.addLayout(body, 1)
        footer, actions = footer_bar()
        delete_button = make_button("删除", Glyph.DELETE, "danger")
        open_button = make_button("打开", None, "primary")
        actions.addWidget(delete_button)
        actions.addStretch()
        actions.addWidget(open_button)
        layout.addWidget(footer)

        def update():
            listing.setVisible(bool(stores))
            empty.setVisible(not stores)
            delete_button.setEnabled(listing.currentRow() >= 0)
            open_button.setEnabled(listing.currentRow() >= 0)

        def open_chosen():
            index = listing.currentRow()
            if 0 <= index < len(stores):
                dialog.accept()
                self.open_meeting(stores[index])

        def delete_chosen():
            index = listing.currentRow()
            if not 0 <= index < len(stores):
                return
            title = stores[index].info().get("title") or "这场会议"
            answer = QMessageBox.question(
                dialog, "删除会议", f"删除“{title}”？\n\n会议文字和纪要都会从本机删除，无法恢复。"
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            if not self.delete_meeting(stores[index]):
                QMessageBox.warning(dialog, "未能删除", "会议文件正在使用或没有权限，请稍后重试。")
                return
            stores.pop(index)
            listing.takeItem(index)
            update()

        listing.currentRowChanged.connect(lambda _row: update())
        listing.itemDoubleClicked.connect(lambda _item: open_chosen())
        open_button.clicked.connect(open_chosen)
        delete_button.clicked.connect(delete_chosen)
        update()
        dialog.exec()

    def open_meeting(self, store: MeetingStore):
        """A meeting from the list, as it was left: its transcript, minutes and notes."""
        if self.recording or self.writing is not None:
            return
        self.save_edits()
        info = store.info()
        lines = store.lines()
        self.store = store
        self.opened = info.get("title") or "会议"
        self.transcript.load(bool(info.get("labels")), lines, "这场会议没有记下文字。")
        self.duration = info.get("duration") or (lines[-1].end if lines else 0.0)
        parts = store.load("parts")
        self.parts = parts if isinstance(parts, dict) else {}
        minutes = minutes_from_record(store.load("minutes"))
        index = next((i for i, t in enumerate(TEMPLATES) if minutes and t.id == minutes.template), None)
        if index is not None:
            # The meeting's own template for writing it again; the remembered choice stays.
            self.template_box.blockSignals(True)
            self.template_box.setCurrentIndex(index)
            self.template_box.blockSignals(False)
        self.state = "done"
        self.main.set_notice("")
        self.show_minutes(minutes)
        self.refresh()

    def delete_meeting(self, store: MeetingStore) -> bool:
        import shutil

        try:
            shutil.rmtree(store.folder)
        except OSError:
            return False
        if self.store is not None and self.store.folder == store.folder:
            self.save_timer.stop()
            self.store = None
            self.parts = {}
            self.opened = ""
            self.state = "idle"
            self.duration = 0.0
            self.transcript.reset(True, WAITING)
            self.show_minutes(None)
            self.refresh()
        return True
