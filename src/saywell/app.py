from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import QEvent, QLockFile, QTimer, Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .achievements import Achievements
from .achievements_ui import AchievementToast
from .announcement import AnnouncementDialog
from .api_config import is_deepseek_api
from .audio import AudioError, Recorder
from .cleanup import TRANSLATE_LANGUAGES, ApiCleaner, CleanupError
from .core import CleanupResult, finish_text, single_line_text
from .dashboard import Overview
from .history import HistoryStore
from .meeting_ui import MeetingPage
from .models import get_model, models_ready
from .pipeline import Events, ModelDownloads, Pipeline
from .session import SessionGate
from .settings import Settings, data_dir, read_key
from .shortcuts import DEFAULT_HOTKEY, INSERT_HOTKEY, SOLO_HOLD_MS, SOLO_TAP_MS, parse_shortcut, shortcut_label
from .startup import (
    StartupError,
    migrate_legacy_entry,
    register_identity,
    save_settings_with_startup,
    startup_enabled,
)
from .stats import StatsStore
from .theme import apply as apply_theme
from .theme import install as install_style
from .translate_page import TranslatePage
from .ui import (
    ACCENT,
    ASSETS,
    RECORD,
    STYLE,
    Glyph,
    HeroCard,
    KeyHint,
    LevelBars,
    LogoLabel,
    MicButton,
    ModelDialog,
    SettingsDialog,
    TabBar,
    ThemedLabel,
    Toast,
    app_icon,
    dialog_header,
    fade_in,
    footer_bar,
    glyph_label,
    hrule,
    label,
    load_fonts,
    load_translations,
    make_button,
    pill_text,
    run_task,
    text_column,
    tray_icon,
    vrule,
)
from .overlay import RecordingOverlay
from .updates import (
    Release,
    UpdateError,
    changelog_page,
    download_release,
    fetch_release,
    installed_here,
    is_newer,
    remove_old_installers,
    shipped_notes,
    start_install,
    whats_new_due,
)
from .vocabulary import delete_lexicons, warm
from .windows import (
    Hotkeys,
    PasteError,
    SoloKeyHook,
    current_target,
    mask_alt_release,
    modifiers_held,
    paste_text,
    shortcut_held,
    tap_key,
)

IDLE_STATS = "音频只在本机识别，录音不落盘；整理时仅发送文字至所选 API。"


class FittedStack(QStackedWidget):
    """A stack as tall as the page it shows, not as its tallest page."""

    def __init__(self):
        super().__init__()
        self.currentChanged.connect(lambda _index: self.updateGeometry())

    def sizeHint(self):
        current = self.currentWidget()
        return current.sizeHint() if current else super().sizeHint()

    def minimumSizeHint(self):
        current = self.currentWidget()
        return current.minimumSizeHint() if current else super().minimumSizeHint()


def earlier_meetings() -> list[tuple[dict, str]]:
    """The meetings on this computer, for achievements counted the first time: each one's
    info and the template of its minutes (or "")."""
    from .meeting import list_meetings

    found = []
    for store in list_meetings():
        minutes = store.load("minutes")
        found.append((store.info(), minutes.get("template", "") if isinstance(minutes, dict) else ""))
    return found


class MainWindow(QMainWindow):
    PILLS = {
        "recording": ("rec", "录音中"),
        "busy": ("busy", "处理中"),
        "waiting": ("busy", "等待选择输入框"),
    }
    TONES = {"idle": "#B5AC9F", "rec": "#E5654F", "busy": "#E0A040", "done": "#5A9E6F"}

    def __init__(self, settings: Settings | None = None, native: bool = True):
        super().__init__()
        self.settings = settings or Settings.load()
        apply_theme(self.settings.appearance)  # Before anything is built, so it is built in it.
        # Announcements wait until the window is in front and idle: what is new in this version,
        # once after an update, then a newer release found by a check.
        self.pending_whats_new = False
        self.pending_release: Release | None = None
        self.announcing = False
        if native:
            self.note_version()
        self.gate = SessionGate()
        self.events = Events()
        self.pipeline = Pipeline(self.events)
        self.downloads = ModelDownloads()
        self.model_dialog: ModelDialog | None = None
        self.recorder = Recorder(self.events.level.emit)
        self.state = "idle"
        self.target = None
        self.from_hotkey = False
        self.extra_warnings: list[str] = []
        self.quitting = False
        self.native = native
        self.hotkeys = Hotkeys() if native else None
        self.selection = None  # Selection translation, with the hotkeys (native only).
        # A recording key used on its own (right Ctrl, right Alt, CapsLock): when holding to talk, a
        # press only starts recording after SOLO_HOLD_MS; in tap mode only a tap shorter than
        # SOLO_TAP_MS counts. Either way the other use, and shortcuts such as right Ctrl+C, keep working.
        self.solo: SoloKeyHook | None = None
        # "pending" while waiting, "chord" if another key came, "active" once started, "held" when
        # held too long for a tap.
        self.solo_state = ""
        self.solo_timer = QTimer(self)
        self.solo_timer.setSingleShot(True)
        self.solo_timer.timeout.connect(self.solo_long_press)
        self.overlay = RecordingOverlay()
        self.overlay.apply(self.settings)
        self.overlay.moved.connect(self.remember_overlay_position)
        self.usage = StatsStore() if self.settings.collect_stats else None
        # Achievements are counted with the statistics, and only while they are kept.
        self.achievements = Achievements() if self.settings.collect_stats else None
        self.badge_toast = AchievementToast()
        self.badge_toast.ready = lambda: self.state != "recording" and not self.meeting.recording
        self.badge_toast.clicked.connect(self.show_achievements)
        self.balance: str | None = None
        self.balance_time = 0.0
        # Graphics card the speech model last ran on; "CPU" after GPU acceleration fell back, "" if unknown.
        self.device = ""
        # A newer release found by a check and offered by the 更新 button; `updating` while it
        # downloads and installs.
        self.release: Release | None = None
        self.updating = False
        self.update_cancel = Event()
        self.update_percent = 0
        self.update_downloaded = False
        self.checking_update = False
        # The settings dialog while it is open, which shows how an update started there is going.
        self.settings_dialog = None
        self.announced_release = ""
        load_fonts()  # Also when built without main(), as the screenshot scripts do.
        self.setWindowTitle("好好说 Saywell")
        self.setWindowIcon(app_icon())
        available = self.screen().availableGeometry().height() if self.screen() else 900
        self.resize(1100, max(680, min(860, available - 40)))
        self.setMinimumSize(860, 620)
        self._build_ui()
        self.events.stage.connect(self.on_stage)
        self.events.transcript.connect(self.on_transcript)
        self.events.completed.connect(self.on_complete)
        self.events.failed.connect(self.on_error)
        self.events.level.connect(self.on_level)
        self.downloads.progress.connect(self.on_download_progress)
        self.downloads.finished.connect(self.on_download_finished)
        self.downloads.failed.connect(self.on_download_failed)
        self.timer = QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.escape = QShortcut(QKeySequence("Escape"), self)
        self.escape.activated.connect(self.cancel)
        self.tray = QSystemTrayIcon(tray_icon(), self)
        self.tray.setToolTip("好好说 Saywell · 语音输入")
        menu = QMenu(self)
        show = QAction("打开好好说", self)
        show.triggered.connect(self.reveal)
        menu.addAction(show)
        check = QAction("检查更新", self)
        check.triggered.connect(lambda: self.check_for_update(manual=True))
        menu.addAction(check)
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self.quit_app)
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.reveal() if reason == QSystemTrayIcon.ActivationReason.Trigger else None
        )
        self.tray.messageClicked.connect(self.reveal)
        if native:
            self.tray.show()
            QApplication.instance().installNativeEventFilter(self.hotkeys)
            self.hotkeys.events.triggered.connect(self.on_hotkey)
            from .translation_ui import SelectionTranslate

            self.selection = SelectionTranslate(self)
            self.configure_hotkeys()
        self.find_dropped_models()
        self.refresh_controls()
        self.refresh_overview()
        # The first time, achievements already earned by earlier use are counted (and said once).
        QTimer.singleShot(4000 if native else 0, self.achieve)
        if native:
            QTimer.singleShot(1500, self.update_balance)
        self.update_timer = QTimer(self)
        self.update_timer.setInterval(24 * 60 * 60 * 1000)
        self.update_timer.timeout.connect(self.check_for_update)
        if native:
            remove_old_installers()
            self.schedule_update_checks()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(28, 22, 28, 16)
        layout.setSpacing(16)
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(LogoLabel(46))
        header.addSpacing(4)
        brand = QVBoxLayout()
        brand.setSpacing(0)
        name = QHBoxLayout()
        name.setSpacing(8)
        name.addWidget(label("好好说", "brand"))
        name.addWidget(label("Saywell", "brandLatin"), 0, Qt.AlignmentFlag.AlignBottom)
        name.addStretch()
        brand.addLayout(name)
        brand.addWidget(label("保留你的意思，整理你的表达。", "muted"))
        header.addLayout(brand)
        header.addStretch()
        self.page_switch = TabBar(("概览", "文字", "会议", "翻译"))
        self.page_group, self.page_buttons = self.page_switch.group, self.page_switch.buttons
        self.page_switch.changed.connect(self.show_page)
        header.addWidget(self.page_switch)
        header.addStretch()
        self.history_button = make_button("历史", Glyph.HISTORY, "toolbar")
        self.history_button.clicked.connect(self.open_history)
        self.import_button = make_button("导入录音", Glyph.IMPORT, "toolbar")
        self.import_button.clicked.connect(self.import_audio)
        self.models_button = make_button("语音模型", Glyph.MODEL, "toolbar")
        self.models_button.clicked.connect(self.open_models)
        self.settings_button = make_button("设置", Glyph.SETTINGS, "toolbar")
        self.settings_button.clicked.connect(lambda: self.open_settings())
        # Shown once a check finds a newer version; short, so the header still fits at the minimum width.
        self.update_button = make_button("", Glyph.DOWNLOAD, "toolbar", ACCENT)
        self.update_button.clicked.connect(lambda: self.release and self.announce(self.release))
        self.update_button.hide()
        header.addWidget(self.update_button)
        self.toolbar = (self.history_button, self.import_button, self.models_button, self.settings_button)
        for button in self.toolbar:
            button.full_text = button.text()
            header.addWidget(button)
        layout.addLayout(header)

        self.hero = hero = HeroCard()
        recording = QHBoxLayout(hero)
        recording.setContentsMargins(28, 18, 22, 16)
        recording.setSpacing(20)
        status_layout = QVBoxLayout()
        status_layout.setSpacing(6)
        self.pill = ThemedLabel("", "pill")
        status_layout.addWidget(self.pill)
        self.status = label("准备好，慢慢说", "status")
        self.hint = label(
            "按住快捷键说话，松开后自动整理并输入。停顿和改口都没关系。"
            if self.settings.hold_to_talk
            else "按一下快捷键开始说话，再按一下结束，自动整理并输入。停顿和改口都没关系。",
            "heroHint",
            wrap=True,
        )
        status_layout.addWidget(self.status)
        status_layout.addWidget(self.hint)
        status_layout.addSpacing(6)
        # At rest the bottom line shows the shortcuts; while listening it becomes the voice level.
        self.hero_bottom = QStackedWidget()
        self.hero_bottom.setFixedHeight(34)
        meta = QWidget()
        chips = QHBoxLayout(meta)
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(14)
        self.shortcut_label = KeyHint()
        self.insert_label = KeyHint(INSERT_HOTKEY, "补输结果")
        self.model_chip = make_button("", Glyph.MODEL, "heroChip")
        self.model_chip.setToolTip("更换或下载本地语音模型")
        self.model_chip.clicked.connect(self.open_models)
        chips.addWidget(self.shortcut_label)
        chips.addWidget(vrule(), 0, Qt.AlignmentFlag.AlignVCenter)
        chips.addWidget(self.insert_label)
        chips.addWidget(vrule(), 0, Qt.AlignmentFlag.AlignVCenter)
        chips.addSpacing(-8)  # The chip's own padding is room enough.
        chips.addWidget(self.model_chip)
        chips.addStretch()
        self.hero_bottom.addWidget(meta)
        self.meter = LevelBars(56)
        self.hero_bottom.addWidget(self.meter)
        status_layout.addWidget(self.hero_bottom)
        recording.addLayout(status_layout, 1)
        controls = QVBoxLayout()
        controls.setSpacing(4)
        controls.addStretch()
        self.record_button = MicButton("开始录音")
        self.record_button.setObjectName("primary")
        self.record_button.clicked.connect(lambda: self.toggle_recording(False))
        controls.addWidget(self.record_button, 0, Qt.AlignmentFlag.AlignHCenter)
        self.cancel_button = make_button("取消", None, "heroGhost")
        policy = self.cancel_button.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.cancel_button.setSizePolicy(policy)
        self.cancel_button.clicked.connect(self.cancel)
        controls.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignHCenter)
        controls.addStretch()
        recording.addLayout(controls)
        # The 会议 page shows its own card here instead.
        self.hero_stack = FittedStack()
        self.hero_stack.addWidget(hero)
        layout.addWidget(self.hero_stack)

        self.notice = QLabel()
        self.notice.setObjectName("notice")
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        self.notice.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notice.hide()
        layout.addWidget(self.notice)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)

        self.overview = Overview()
        self.overview.open_text.connect(lambda: self.show_page(1))
        self.overview.copy_latest.connect(lambda: self.copy_text(True))
        self.overview.insert_latest.connect(self.schedule_manual_insert)
        self.overview.refresh_balance.connect(lambda: self.update_balance(force=True))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        holder_layout = QVBoxLayout(holder)
        holder_layout.setContentsMargins(0, 0, 6, 4)
        holder_layout.addWidget(self.overview)
        scroll.verticalScrollBar().valueChanged.connect(self.overview.achievements.reel.disarm)
        holder_layout.addStretch()
        scroll.setWidget(holder)
        self.pages.addWidget(scroll)

        text_page = QWidget()
        text_layout = QVBoxLayout(text_page)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(14)
        self.pages.addWidget(text_page)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(16)
        splitter.setChildrenCollapsible(False)
        original_widget, self.original, _ = text_column(
            "原始识别", "录音后，原始识别文字会出现在这里。\n\n也可以粘贴一段文字，直接测试整理效果。"
        )
        result_widget, self.result, _ = text_column(
            "整理结果", "结巴、重复和明确的改口会被整理。\n\n原文保留在左侧，结果可以直接编辑。", accent=True
        )
        splitter.addWidget(original_widget)
        splitter.addWidget(result_widget)
        splitter.setSizes([500, 500])
        text_layout.addWidget(splitter, 1)
        self.original.textChanged.connect(self.refresh_controls)
        self.result.textChanged.connect(self.result_edited)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.clean_button = make_button("整理文字", Glyph.EDIT)
        self.clean_button.clicked.connect(self.clean_text)
        self.copy_original_button = make_button("复制原文", Glyph.COPY, "ghost")
        self.copy_original_button.clicked.connect(lambda: self.copy_text(False))
        self.clear_button = make_button("清空", Glyph.CLEAR, "ghost")
        self.clear_button.clicked.connect(self.clear)
        actions.addWidget(self.clean_button)
        actions.addWidget(self.copy_original_button)
        actions.addWidget(self.clear_button)
        actions.addStretch()
        # 翻译：把（改好的）整理结果交给 API 译成所选语言，替换右侧内容，Ctrl+Z 可撤销。
        self.translating = False
        self.translate_button = make_button("翻译", Glyph.TRANSLATE)
        self.translate_menu = QMenu(self.translate_button)
        self.translate_menu.aboutToShow.connect(self.fill_translate_menu)
        self.translate_button.setMenu(self.translate_menu)
        actions.addWidget(self.translate_button)
        self.copy_button = make_button("复制结果", Glyph.COPY)
        self.copy_button.clicked.connect(lambda: self.copy_text(True))
        self.insert_button = make_button("输入到其他窗口", Glyph.SEND, "primary")
        self.insert_button.clicked.connect(self.schedule_manual_insert)
        actions.addWidget(self.copy_button)
        actions.addWidget(self.insert_button)
        text_layout.addLayout(actions)
        self.meeting = MeetingPage(self)
        self.meeting.recording_changed.connect(self.meeting_changed)
        self.pages.addWidget(self.meeting)
        self.hero_stack.addWidget(self.meeting.hero)
        # 翻译: the guide to selection translation in place of the recording card, and long texts.
        self.translate_page = TranslatePage(self)
        self.translate_page.guide.open_settings.connect(lambda: self.open_settings("translate"))
        self.translate_page.guide.turn_on.connect(self.turn_on_selection_translation)
        self.pages.addWidget(self.translate_page)
        self.hero_stack.addWidget(self.translate_page.guide)
        self.toast = Toast(central)
        self.show_page(0)

        layout.addWidget(hrule())
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(glyph_label(Glyph.LOCK, "#958C7F", 13))
        self.stats = label(IDLE_STATS, "caption")
        self.stats.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bottom.addWidget(self.stats, 1)
        self.download_status = label("", "caption")
        self.download_status.hide()
        bottom.addWidget(self.download_status)
        self.download_progress = QProgressBar()
        self.download_progress.setTextVisible(False)
        self.download_progress.setRange(0, 100)
        self.download_progress.setFixedWidth(140)
        self.download_progress.hide()
        bottom.addWidget(self.download_progress)
        self.download_button = make_button("下载语音模型", Glyph.DOWNLOAD, "footer")
        self.download_button.clicked.connect(self.open_models)
        bottom.addWidget(self.download_button)
        layout.addLayout(bottom)

    def show_page(self, index: int):
        changed = self.pages.currentIndex() != index
        self.pages.setCurrentIndex(index)
        self.page_switch.set_current(index)
        hero = {2: 1, 3: 2}.get(index, 0)
        if self.hero_stack.currentIndex() != hero:
            self.hero_stack.setCurrentIndex(hero)
            if self.isVisible():
                fade_in(self.hero_stack.currentWidget(), 200)
        if changed and self.isVisible():
            fade_in(self.pages.currentWidget(), 200)
        if index == 1:
            self.original.setFocus()
        if index == 3 and not self.translate_page.original.toPlainText():
            self.translate_page.original.setFocus()
        if index == 2 and self.native:
            self.meeting.remember_app()

    def turn_on_selection_translation(self):
        """From the 翻译 page: on, with the rest of its settings as they are."""
        self.settings = replace(self.settings, selection_translate=True)
        try:
            self.settings.save()
        except OSError:
            self.set_notice("无法写入本地设置，请检查用户目录权限。")
        self.configure_hotkeys()
        self.translate_page.refresh()
        self.toast.show_text("已开启划词翻译")

    def meeting_changed(self, recording: bool):
        """A meeting being recorded shows on its tab and in the tray, whatever page is open."""
        self.page_buttons[2].set_badge(RECORD if recording else "")
        self.tray.setToolTip("好好说 Saywell · 正在记录会议" if recording else "好好说 Saywell · 语音输入")

    def refresh_overview(self):
        try:
            deepseek = is_deepseek_api(self.settings.api_base_url)
        except ValueError:
            deepseek = False
        self.overview.refresh(self.usage, date.today(), deepseek, self.usage is not None)
        self.overview.achievements.refresh(self.achievements, self.usage, self.settings)
        provider = "DeepSeek" if deepseek else self.provider_name()
        updated = time.strftime("%H:%M 更新", time.localtime(self.balance_time)) if self.balance else ""
        self.overview.set_balance(self.balance if deepseek else None, provider, updated)

    def provider_name(self) -> str:
        from urllib.parse import urlsplit

        host = urlsplit(self.settings.api_base_url).hostname or ""
        parts = host.removeprefix("api.").split(".")
        return parts[0].capitalize() if parts and parts[0] else ""

    def update_balance(self, force: bool = False):
        """Fetch the DeepSeek balance in the background, at most once a minute unless asked."""
        try:
            if not is_deepseek_api(self.settings.api_base_url):
                return
        except ValueError:
            return
        if not force and time.time() - self.balance_time < 60:
            return
        from .checks import fetch_balance

        base_url = self.settings.api_base_url
        self.overview.refresh_button.setEnabled(False)

        def work(_report):
            return fetch_balance(base_url, read_key(api_base_url=base_url))

        def done(value):
            self.overview.refresh_button.setEnabled(True)
            if isinstance(value, str):
                self.balance, self.balance_time = value, time.time()
            self.refresh_overview()

        run_task(self, work, done)

    def schedule_update_checks(self):
        """Check a little after the start, so the start is never slowed, and then once a day."""
        if not self.settings.check_updates:
            self.update_timer.stop()
        elif not self.update_timer.isActive():
            self.update_timer.start()
            QTimer.singleShot(20_000, self.check_for_update)

    def check_for_update(self, manual: bool = False):
        """Look for a newer release in the background. A check asked for in the tray menu reports its
        result there; the daily one speaks up only when it finds something."""
        from .checks import CheckResult

        if self.checking_update or self.updating or not (manual or self.settings.check_updates):
            return
        self.checking_update = True

        def work(_report):
            try:
                return fetch_release()
            except UpdateError as exc:
                return CheckResult(False, str(exc))

        def done(value):
            self.checking_update = False
            if isinstance(value, Release):
                self.offer_release(value, manual)
            elif manual and self.native:
                self.notify("好好说", value.message, 4000, warning=True)

        run_task(self, work, done)

    def offer_release(self, release: Release, manual: bool = False, quiet: bool = False):
        """Show the 更新 button for a newer release and, unless quiet (found in the settings, which
        offer it themselves), announce it."""
        if not is_newer(release.version):
            if manual and self.native:
                self.notify("好好说", f"已是最新版本（{__version__}）。")
            return
        self.release = release
        if not self.updating:
            self.update_button.setText("更新")
        self.update_button.setToolTip(f"有新版本 {release.version}：{release.notes}")
        self.update_button.show()
        if quiet or self.updating or not manual and release.version in (self.announced_release, self.settings.skipped_release):
            return
        self.announced_release = release.version
        self.pending_release = release
        if manual and self.native and not QApplication.activeModalWidget():
            self.reveal()
        elif self.native and not self.isVisible():
            self.notify(f"好好说 {release.version} 已发布", f"{release.notes}打开主窗口看看新内容。", 6000)
        self.announce_soon()

    def note_version(self):
        """Remember the version that ran; the first start of a newer one shows what is new."""
        previous = self.settings.last_version
        if previous == __version__:
            return
        existing = (data_dir() / "settings.json").is_file()
        self.pending_whats_new = whats_new_due(previous, __version__, existing) and bool(shipped_notes()[0])
        self.settings = replace(self.settings, last_version=__version__)
        if existing:  # A fresh install keeps no settings file until something is changed.
            try:
                self.settings.save()
            except OSError:
                pass

    def announce_soon(self):
        QTimer.singleShot(450, self.show_announcement)

    def show_announcement(self):
        """Show what is waiting, but only while the window is in front with nothing else going on,
        so dictation into another program is never interrupted; otherwise the next time it is."""
        if not (self.pending_whats_new or self.pending_release) or self.announcing or self.quitting:
            return
        if not self.isVisible() or not self.isActiveWindow() or self.state != "idle" or QApplication.activeModalWidget():
            return
        if self.pending_whats_new:
            self.pending_whats_new = False
            summary, highlights = shipped_notes()
            self.announcing = True
            try:
                AnnouncementDialog(
                    __version__, summary, highlights, changelog=changelog_page(__version__), after_update=True, parent=self
                ).exec()
            finally:
                self.announcing = False
            if self.pending_release:
                self.announce_soon()
            return
        release, self.pending_release = self.pending_release, None
        if is_newer(release.version) and not self.updating:
            self.announce(release)

    def announce(self, release: Release):
        """The announcement of a newer release, which is also where the update is started."""
        if self.updating or self.announcing:
            return
        self.pending_release = None
        dialog = AnnouncementDialog(
            release.version,
            release.notes,
            release.highlights,
            changelog=changelog_page(release.version),
            date=release.date,
            size=release.size,
            installable=installed_here(),
            parent=self,
        )
        self.announcing = True
        try:
            dialog.exec()
        finally:
            self.announcing = False
        if dialog.skipped and self.settings.skipped_release != release.version:
            self.settings = replace(self.settings, skipped_release=release.version)
            try:
                self.settings.save()
            except OSError:
                self.set_notice("无法写入本地设置，请检查用户目录权限。")
        if dialog.choice == "update":
            self.start_update()

    def start_update(self):
        from .checks import CheckResult

        release = self.release
        if release is None or self.updating:
            return
        if not installed_here():
            # A copy run from the cloud-drive folder or a build cannot replace itself.
            QDesktopServices.openUrl(QUrl(release.page))
            return
        self.updating = True
        self.update_downloaded = False
        self.update_cancel.clear()
        self.update_button.setEnabled(False)
        self.update_button.setText("更新中…")
        self.update_progress("0")
        shown = [-1]

        def work(report):
            def progress(received: int):
                percent = received * 100 // release.size
                if percent != shown[0]:
                    shown[0] = percent
                    report(str(percent))

            try:
                return download_release(release, progress, self.update_cancel)
            except UpdateError as exc:
                return CheckResult(False, str(exc))

        def done(value):
            if isinstance(value, Path):
                self.update_button.setText("正在安装…")
                self.update_downloaded = True
                if self.settings_dialog is not None:
                    self.settings_dialog.show_downloaded()
                self.install_update(value, release.version)
            else:
                self.update_failed(f"更新没有完成：{value.message}")

        run_task(self, work, done, self.update_progress)

    def update_progress(self, percent: str):
        self.update_percent = int(percent)
        self.update_button.setText(f"更新中 {percent}%")
        if self.settings_dialog is not None:
            self.settings_dialog.show_download(self.update_percent)

    def update_failed(self, message: str):
        self.updating = False
        self.update_button.setEnabled(True)
        self.update_button.setText("更新")
        if self.settings_dialog is not None:
            self.settings_dialog.show_update_failed(message)
        if not self.quitting:
            self.set_notice(message)

    def install_update(self, installer: Path, version: str):
        """Let the installer replace the program once nothing is being recorded, typed or edited.
        The installer stops the running program, so a meeting being recorded, minutes being
        written or a translation under way are waited for as well."""
        if self.quitting or self.update_cancel.is_set():  # Shut down while waiting.
            return
        busy = (
            self.state != "idle" or self.translating or self.meeting.recording
            or self.meeting.writing is not None or self.translate_page.running
        )
        if busy or QApplication.activeModalWidget():
            QTimer.singleShot(1000, lambda: self.install_update(installer, version))
            return
        try:
            start_install(installer, version)
        except OSError:
            self.update_failed("无法启动安装程序，请从发布页下载安装包手动更新。")
            return
        self.quit_app()

    def report_update(self, version: str):
        """Started again by the installer: say whether the new version is now the one running."""
        if version == __version__:
            self.status.setText(f"已更新到 {__version__}")
            self.toast.show_text(f"已更新到 {__version__}")
        else:
            self.set_notice(
                f"更新到 {version} 没有完成，仍是 {__version__}。可以稍后再试，或从发布页下载安装包；"
                f"安装记录在 {data_dir() / 'update-install.log'}。"
            )

    def record_usage(self, data: dict):
        if self.usage is None:
            return
        result = data["result"]
        if data.get("duration"):
            self.usage.record_dictation(result.original, data["duration"])
        self.usage.record_request(result.usage, self.settings.api_base_url, self.settings.model)
        try:
            self.usage.save()
        except OSError:
            pass
        if data.get("duration"):
            imported = data.get("kind") == "file"

            def dictated(tally: Achievements):
                # An imported recording was not said in one breath here, nor at this hour.
                if imported:
                    tally.add("imports")
                    tally.use("dictation", datetime.now())
                else:
                    tally.dictated(data["duration"], datetime.now(), bool(result.translated_to), data.get("device") or "")

            self.achieve(dictated)

    def achieve(self, record=None):
        """Note something done towards an achievement (`record` gets the tally), then show any
        newly reached. Nothing is kept while the statistics are off."""
        tally = self.achievements
        if tally is None or self.usage is None:
            return
        if record is not None:
            record(tally)
        fresh = tally.fresh
        if fresh:
            tally.count_meetings(earlier_meetings())
        reached = tally.check(self.usage, self.settings)
        self.overview.achievements.refresh(tally, self.usage, self.settings)
        if not reached or not self.settings.achievement_popups:
            return
        if fresh:
            self.badge_toast.push_summary(reached)
        else:
            for achievement in reached:
                self.badge_toast.push(achievement)

    def show_achievements(self):
        """From the card at the bottom right: the 成就 section, opened."""
        self.reveal()
        self.show_page(0)
        self.overview.achievements.set_open(True, reveal=True)

    def record_minutes_usage(self, usage: dict):
        """Meeting minutes count as one API request in the statistics."""
        self.record_api_usage(usage)

    def record_api_usage(self, usage: dict):
        """One API request (minutes, a selection translated) in the statistics."""
        if self.usage is None or not usage:
            return
        self.usage.record_request(usage, self.settings.api_base_url, self.settings.model)
        try:
            self.usage.save()
        except OSError:
            pass
        self.refresh_overview()

    def refresh_controls(self):
        if not hasattr(self, "insert_button"):  # Still building the window.
            return
        idle = self.state == "idle"
        self.record_button.setEnabled(self.state in ("idle", "recording"))
        self.record_button.setText("结束并整理" if self.state == "recording" else "开始录音")
        self.record_button.setObjectName("recording" if self.state == "recording" else "primary")
        self.record_button.set_busy(self.state == "busy")
        self.hero.set_mode(self.state)
        self.cancel_button.setVisible(not idle)
        self.import_button.setEnabled(idle)
        self.settings_button.setEnabled(idle)
        self.history_button.setEnabled(idle)
        self.models_button.setEnabled(idle)
        self.model_chip.setEnabled(idle)
        self.clean_button.setEnabled(idle and bool(self.original.toPlainText().strip()))
        self.copy_original_button.setEnabled(bool(self.original.toPlainText().strip()))
        self.copy_button.setEnabled(bool(self.result.toPlainText().strip()))
        self.insert_button.setEnabled(
            idle and bool(self.result.toPlainText().strip()) and not self.gate.inserted and not self.translating
        )
        self.translate_button.setEnabled(idle and bool(self.result.toPlainText().strip()) and not self.translating)
        self.clear_button.setEnabled(idle and not self.translating)
        self.original.setReadOnly(not idle)
        self.result.setReadOnly(not idle or self.translating)
        model = get_model(self.settings.asr_model)
        ready = models_ready(self.settings.models, model=model.id)
        self.download_button.setVisible(not ready and self.downloads.active is None)
        self.download_button.setEnabled(idle)
        if not ready:
            where = "未下载"
        elif model.gpu and self.settings.gpu_acceleration and self.device != "CPU":
            where = "GPU 加速"
        else:
            where = "本机识别"
        self.model_chip.setText(f"{model.name} · {where}")
        if self.state in self.PILLS:
            tone, text = self.PILLS[self.state]
        else:
            tone, text = ("done", "已整理") if self.result.toPlainText().strip() else ("idle", "就绪")
        self.pill.setText(pill_text(self.TONES[tone], text, tone == "rec"))
        self.pill.setProperty("tone", tone)
        bottom = 1 if self.state == "recording" else 0
        if self.hero_bottom.currentIndex() != bottom:
            self.hero_bottom.setCurrentIndex(bottom)
            if self.isVisible():
                fade_in(self.hero_bottom.currentWidget(), 280)
        action ="按住说话" if self.settings.hold_to_talk else "按一下开始，再按结束"
        self.shortcut_label.set_hint(shortcut_label(self.settings.hotkey), action)

    def result_edited(self):
        if self.state == "idle":
            self.gate.inserted = False
        self.refresh_controls()

    def set_notice(self, text: str = ""):
        appearing = bool(text) and not self.notice.isVisible() and self.isVisible()
        self.notice.setText(text)
        self.notice.setVisible(bool(text))
        if appearing:
            fade_in(self.notice, 320)

    def configure_hotkeys(self):
        if not self.hotkeys:
            return
        if not self.activate_hotkey(self.settings.hotkey):
            self.set_notice("录音快捷键被其他程序占用，请在设置中更换。仍可点击开始录音。")
        if not self.hotkeys.register(2, 0x0001, ord("V")):
            self.set_notice(f"{INSERT_HOTKEY} 被其他程序占用，请使用复制结果或输入按钮。")
        if self.selection is not None:
            problem = self.selection.configure()
            if problem:
                self.set_notice(problem)

    def activate_hotkey(self, name: str) -> bool:
        """Listen for the recording shortcut name instead of the current one."""
        self.suspend_hotkey()
        shortcut = parse_shortcut(name) or parse_shortcut(DEFAULT_HOTKEY)
        if not shortcut.solo:
            return self.hotkeys.register(1, shortcut.modifiers, shortcut.key)
        # CapsLock is kept from other programs and re-sent when it was not used to record, so
        # recording does not flip it; the right-hand modifiers pass through untouched.
        self.solo = SoloKeyHook(
            shortcut.key,
            swallow=shortcut.name == "CapsLock",
            mask=shortcut.name == "RightAlt" and not self.settings.hold_to_talk,
        )
        self.solo.events.pressed.connect(self.solo_pressed)
        self.solo.events.released.connect(self.solo_released)
        self.solo.events.chorded.connect(self.solo_chorded)
        if self.solo.start():
            return True
        self.solo = None
        return False

    def suspend_hotkey(self):
        """Stop listening for the recording shortcut, e.g. while settings are open."""
        if self.hotkeys:
            self.hotkeys.unregister(1)
        if self.solo:
            self.solo.stop()
            self.solo = None
        self.solo_timer.stop()
        self.solo_state = ""

    def hotkey_active(self) -> bool:
        return bool(self.solo) or bool(self.hotkeys and 1 in self.hotkeys.registered)

    def background_problem(self) -> str:
        """Why dictation would not work after starting at login with no window; empty when it would.
        A missing API key is no reason: dictation then types what was heard, and says so each time."""
        model = get_model(self.settings.asr_model)
        if not models_ready(self.settings.models, model=model.id):
            return f"还没有语音模型，点这里下载 {model.name}。"
        if not self.hotkey_active():
            return f"录音快捷键 {shortcut_label(self.settings.hotkey)} 被其他程序占用，点这里换一个。"
        return ""

    def hotkey_held(self) -> bool:
        if self.solo:
            return self.solo.held
        return shortcut_held(self.settings.hotkey)

    def solo_pressed(self):
        self.solo_state = "pending"
        self.solo_timer.start(SOLO_HOLD_MS if self.settings.hold_to_talk else SOLO_TAP_MS)

    def solo_chorded(self):
        if self.solo_state == "pending":
            self.solo_timer.stop()
            self.solo_state = "chord"

    def solo_long_press(self):
        if self.solo_state != "pending" or not self.solo:
            return
        if not self.settings.hold_to_talk:
            self.solo_state = "held"  # Too long for a tap: the key keeps its usual job.
            return
        self.solo_state = "active"
        if self.settings.hotkey == "RightAlt":
            mask_alt_release()
        self.on_hotkey(1)

    def solo_released(self):
        state, self.solo_state = self.solo_state, ""
        self.solo_timer.stop()
        if state == "pending" and not self.settings.hold_to_talk:
            self.on_hotkey(1)  # A tap starts or stops recording.
            return
        # A swallowed CapsLock that was not used to record (a tap when holding to talk, a long
        # press in tap mode, or part of a shortcut) still toggles.
        if state in ("pending", "chord", "held") and self.solo and self.solo.swallow:
            tap_key(self.solo.key)
        # Hold-to-talk notices the release in tick() through hotkey_held().

    def on_hotkey(self, identifier: int):
        if identifier == 1:
            if self.state == "recording" and self.settings.hold_to_talk:
                return
            self.toggle_recording(True)
        elif identifier == 2 and self.state == "idle" and self.result.toPlainText().strip() and not self.gate.inserted:
            target = current_target()
            if target and target.process != os.getpid():
                self.from_hotkey = True
                self.attempt_insert(self.gate.generation, target)
                self.achieve(lambda tally: tally.add("paste_again"))
        elif identifier == 3:
            self.cancel()
        elif self.selection is not None and identifier == self.selection.HOTKEY:
            self.selection.hotkey()
        elif self.selection is not None and identifier == self.selection.ESCAPE:
            self.selection.escape()

    def begin(self, kind: str):
        job, cancel = self.gate.begin()
        self.state = kind
        self.set_notice()
        self.extra_warnings = []
        self.result.clear()
        if self.hotkeys:
            self.hotkeys.register(3, 0, 0x1B)
        self.refresh_controls()
        return job, cancel

    def toggle_recording(self, from_hotkey: bool):
        if self.state == "recording":
            self.stop_recording()
            return
        if self.state != "idle":
            return
        self.from_hotkey = from_hotkey
        if not models_ready(self.settings.models, model=self.settings.asr_model):
            self.find_dropped_models()
        model = get_model(self.settings.asr_model)
        if not models_ready(self.settings.models, model=model.id):
            if self.downloads.active == model.id:
                self.set_notice(f"{model.name} 正在下载，完成后即可录音。")
            else:
                self.set_notice(f"请先点击“下载语音模型”，下载 {model.name}（{model.size_label}）。")
            self.feedback("语音模型未就绪", "点击托盘图标，下载语音模型", tone="warn")
            return
        target = current_target() if from_hotkey else None
        self.target = target if target and target.process != os.getpid() else None
        self.begin("recording")
        self.original.clear()
        try:
            self.recorder.start(self.settings.microphone)
        except AudioError as exc:
            self.on_error(self.gate.generation, str(exc))
            return
        self.status.setText("正在听，慢慢说")
        self.hint.setText("最长 2 分钟；停顿不会自动结束。Esc 取消本次录音。")
        self.overlay.listen(
            "松开快捷键结束，Esc 取消"
            if from_hotkey and self.settings.hold_to_talk
            else "再次按快捷键结束，Esc 取消"
        )

    def stop_recording(self):
        if self.state != "recording":
            return
        try:
            samples = self.recorder.stop()
        except Exception:
            self.on_error(self.gate.generation, "录音设备已断开，请重新选择麦克风。")
            return
        if self.recorder.overflow:
            self.extra_warnings.append("录音期间设备报告丢帧，请检查原文是否完整。")
        self.state = "busy"
        self.status.setText("正在本地识别…")
        self.hint.setText("原始转写会保留，识别后再整理整段表达。")
        self.overlay.working("正在识别和整理…", "Esc 取消本次处理")
        self.refresh_controls()
        self.pipeline.start(self.gate.generation, self.gate.cancel_event, self.settings, samples, "audio")

    def tick(self):
        if self.state == "recording":
            seconds = int(time.monotonic() - self.recorder.started)
            self.overlay.set_elapsed(seconds)
            if self.recorder.limit_reached.is_set():
                self.stop_recording()
                self.set_notice("已达到 2 分钟上限，正在处理刚才的录音。")
            elif self.from_hotkey and self.settings.hold_to_talk and not self.hotkey_held():
                self.stop_recording()

    def on_level(self, level: float):
        if self.state == "recording":
            self.meter.setValue(int(level * 100))
            self.overlay.set_level(int(level * 100))

    def on_stage(self, job: int, message: str):
        if self.gate.accepts(job):
            self.status.setText(message)
            self.overlay.set_stage(message)

    def on_transcript(self, job: int, text: str):
        if self.gate.accepts(job):
            self.original.setPlainText(text)

    def finish_ui(self):
        self.state = "idle"
        self.overlay.dismiss()
        self.meter.setValue(0)
        if self.hotkeys:
            self.hotkeys.unregister(3)
        self.refresh_controls()

    def on_complete(self, job: int, data: dict):
        # A duplicate completion must not reset the insert guard via textChanged.
        if not self.gate.accepts(job) or self.state != "busy":
            return
        result = data["result"]
        self.original.setPlainText(result.original)
        self.result.setPlainText(result.text)
        if data.get("device") is not None and get_model(self.settings.asr_model).gpu:
            self.device = data.get("device") or "CPU"
        self.finish_ui()
        warnings = list(result.warnings) + self.extra_warnings
        if data.get("gpu_problem"):
            warnings.append(f"GPU 加速未能启用（{data['gpu_problem']}），已改用 CPU 识别。")
        model = get_model(self.settings.asr_model).name
        self.stats.setText(
            f"{model} 识别 {data['asr_seconds']:.1f} 秒    文字整理 {result.elapsed:.1f} 秒    "
            f"本次 {result.usage.get('total_tokens', 0)} tokens"
        )
        self.record_usage(data)
        meta = f"{time.strftime('%H:%M')} · 识别 {data['asr_seconds']:.1f} 秒 · 整理 {result.elapsed:.1f} 秒"
        self.overview.set_latest(result.text, meta)
        self.refresh_overview()
        if self.native:
            self.update_balance()
        if self.settings.save_history:
            try:
                HistoryStore().append(result.original, result.text)
            except Exception:
                warnings.append("本次历史记录保存失败，当前结果仍可使用。")
        if data.get("used_original"):
            self.status.setText("识别原文已就绪")
        elif result.translated_to:
            self.status.setText(f"整理好了，已翻译为{result.translated_to}")
        else:
            self.status.setText("整理好了")
        self.hint.setText(f"可以直接编辑结果，或回到输入框按 {INSERT_HOTKEY}。")
        self.set_notice("\n".join(warnings))
        if self.from_hotkey and self.target:
            self.attempt_insert(job, self.target)
        elif self.from_hotkey and self.settings.keep_in_clipboard:
            QApplication.clipboard().setText(single_line_text(result.text))
            self.feedback("整理好了，结果已复制", "打开输入框后按 Ctrl+V 粘贴")
        else:
            self.feedback("整理好了，结果已保留", f"在目标输入框按 {INSERT_HOTKEY} 输入")

    def feedback(self, title: str, hint: str, milliseconds: int = 4500, tone: str = "done", brief: bool = False):
        """Global dictation never activates the main window, including failures. A brief one,
        the words typed, is only a tick on the minimal overlay."""
        if self.from_hotkey:
            self.overlay.show_message(title, hint, milliseconds, tone, brief)
            self.tray.setToolTip(f"好好说 · {title}")
        else:
            self.reveal()

    def attempt_insert(self, job: int, target, tries: int = 0):
        if not self.gate.accepts(job) or self.gate.inserted or self.state != "idle":
            return
        if modifiers_held() and tries < 30:
            QTimer.singleShot(60, lambda: self.attempt_insert(job, target, tries + 1))
            return
        if not self.gate.claim_insert(job):
            return
        keep = self.settings.keep_in_clipboard
        try:
            paste_text(self.result.toPlainText(), target, QApplication.clipboard(), keep_result=keep)
            self.status.setText("已提交输入")
            self.hint.setText("请在目标应用查看文字。可继续按录音快捷键输入下一段。")
            self.refresh_controls()
            if self.from_hotkey:
                self.feedback("已输入，剪贴板里也有一份" if keep else "已输入", "可以继续按快捷键说下一段", 1200, brief=True)
        except PasteError as exc:
            self.gate.inserted = False
            self.set_notice(str(exc))
            self.refresh_controls()
            if keep:
                QApplication.clipboard().setText(single_line_text(self.result.toPlainText()))
                self.feedback("未能自动输入，结果已复制", "打开输入框后按 Ctrl+V 粘贴", tone="warn")
            else:
                self.feedback("未能自动输入，结果已保留", "点击托盘图标查看原因或复制结果", tone="warn")

    def schedule_manual_insert(self):
        if self.state != "idle" or not self.result.toPlainText().strip() or self.gate.inserted:
            return
        job = self.gate.generation
        self.from_hotkey = False
        self.state = "waiting"
        self.status.setText("请在 3 秒内点击目标输入框")
        self.refresh_controls()

        def insert():
            if not self.gate.accepts(job) or self.state != "waiting":
                return
            self.state = "idle"
            target = current_target()
            if target and target.process != os.getpid():
                self.attempt_insert(job, target)
            else:
                self.set_notice(f"未选中其他窗口，请切换到目标输入框后按 {INSERT_HOTKEY}。")
            self.refresh_controls()

        QTimer.singleShot(3000, insert)

    def fill_translate_menu(self):
        self.translate_menu.clear()
        title = self.translate_menu.addAction("把整理结果翻译成")
        title.setEnabled(False)
        for language in TRANSLATE_LANGUAGES:
            action = self.translate_menu.addAction(language)
            action.setCheckable(True)
            action.setChecked(language == self.settings.translate_language)
            action.triggered.connect(lambda _checked=False, language=language: self.translate_result(language))

    def translate_result(self, language: str):
        text = self.result.toPlainText().strip()
        if self.state != "idle" or not text or self.translating:
            return
        if language != self.settings.translate_language:
            self.settings = replace(self.settings, translate_language=language)
            try:
                self.settings.save()
            except OSError:
                pass  # Only the remembered choice is lost.
        settings, generation = self.settings, self.gate.generation
        self.translating = True
        self.translate_button.setText("正在翻译…")
        self.set_notice()
        self.refresh_controls()

        def work(_report):
            from .checks import CheckResult

            try:
                cleaner = ApiCleaner(
                    read_key(api_base_url=settings.api_base_url),
                    settings.model,
                    settings.api_timeout,
                    base_url=settings.api_base_url,
                )
                return cleaner.translate(text, language)
            except CleanupError as exc:
                return CheckResult(False, str(exc))

        def done(value):
            self.translating = False
            self.translate_button.setText("翻译")
            if not isinstance(value, CleanupResult):
                if self.gate.generation == generation:  # Not over a newer dictation's notice.
                    self.set_notice(f"翻译未完成：{value.message}")
            elif self.gate.generation == generation and self.result.toPlainText().strip() == text:
                # Replace through the cursor so Ctrl+Z brings the untranslated text back.
                cursor = self.result.textCursor()
                cursor.beginEditBlock()
                cursor.select(QTextCursor.SelectionType.Document)
                cursor.insertText(finish_text(value.text, settings.no_punctuation, settings.no_english_punctuation))
                cursor.endEditBlock()
                self.status.setText(f"已翻译为{language}")
                self.toast.show_text(f"已翻译为{language}，Ctrl+Z 可撤销")
                self.record_usage({"result": value})
                self.refresh_overview()
            self.refresh_controls()

        run_task(self, work, done)

    def clean_text(self):
        text = self.original.toPlainText().strip()
        if self.state != "idle" or not text:
            return
        self.target = None
        self.from_hotkey = False
        job, cancel = self.begin("busy")
        self.pipeline.start(job, cancel, self.settings, text, "text")

    def import_audio(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择录音（最长 2 分钟）",
            "",
            "音频文件 (*.wav *.m4a *.mp3 *.flac *.ogg *.aac);;所有文件 (*)",
        )
        if path:
            self.process_file(path)

    def process_file(self, path: str):
        if self.state != "idle":
            return
        if not models_ready(self.settings.models, model=self.settings.asr_model):
            self.find_dropped_models()
        if not models_ready(self.settings.models, model=self.settings.asr_model):
            self.set_notice("请先在“语音模型”中下载当前选择的模型。")
            return
        self.target = None
        self.from_hotkey = False
        job, cancel = self.begin("busy")
        self.original.clear()
        self.pipeline.start(job, cancel, self.settings, path, "file")

    def open_models(self):
        if self.state != "idle":
            return
        dialog = ModelDialog(self.settings, self.downloads, self.apply_model_settings, self, self.release_model)
        self.model_dialog = dialog
        try:
            dialog.exec()
        finally:
            self.model_dialog = None
        self.refresh_controls()

    def find_dropped_models(self):
        """Use model folders copied into the download location by hand, such as from the cloud drive."""
        found = self.settings.with_found_models()
        if found != self.settings:
            self.apply_model_settings(found)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Narrow windows: the toolbar keeps its icons and says the rest in tooltips, so the header
        # with its three tabs still fits.
        compact = self.width() < 1010
        for button in getattr(self, "toolbar", ()):
            button.setText("" if compact else button.full_text)
            button.setToolTip(button.full_text if compact else "")

    def changeEvent(self, event):
        # Back from Explorer, where a model folder may have just been copied in.
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and self.state == "idle":
            self.find_dropped_models()
            self.announce_soon()
        super().changeEvent(event)

    def release_model(self) -> bool:
        """Unload the speech model so its files can be deleted; False while it is recognizing."""
        if not self.pipeline.release_recognizer():
            return False
        self.device = ""
        return True

    def apply_model_settings(self, new: Settings) -> bool:
        try:
            new.save()
        except OSError:
            return False
        previous = self.settings
        self.settings = new
        if (new.asr_model, new.models) != (previous.asr_model, previous.models):
            self.pipeline.release_recognizer()  # Loaded again on the next recognition.
            self.device = ""
        if new.asr_model != previous.asr_model and models_ready(previous.models, model=previous.asr_model):
            # Chosen over one that worked (not the first download taking over).
            self.achieve(lambda tally: tally.add("model_switches"))
        self.refresh_controls()
        return True

    def on_download_progress(self, model_id: str, percent: int):
        self.download_status.setText(f"正在{self.downloads.verb} {get_model(model_id).name}  {percent}%")
        self.download_progress.setValue(percent)
        self.download_status.show()
        self.download_progress.show()
        self.download_button.hide()

    def on_download_finished(self, model_id: str):
        self.download_status.hide()
        self.download_progress.hide()
        model, verb = get_model(model_id), self.downloads.verb
        current = get_model(self.settings.asr_model)
        # Nothing could be recorded with the chosen model yet: use the one that just arrived, so a
        # first download or an imported model pack works without another click.
        if (
            model_id != current.id
            and not models_ready(self.settings.models, model=current)
            and models_ready(self.settings.model_path(model_id), model=model)
        ):
            switched = replace(self.settings, asr_model=model_id)
            if self.apply_model_settings(switched) and self.model_dialog:
                self.model_dialog.settings = switched
        if model_id == self.settings.asr_model and self.state == "idle":
            self.status.setText("语音模型已就绪")
            self.hint.setText("现在可以开始录音，也可以导入已有录音。")
        else:
            self.stats.setText(f"{model.name} 已{verb}，可在“语音模型”中切换使用。")
        if not self.isVisible() and self.native:
            self.notify("好好说", f"{model.name} 已{verb}完成。")
        self.refresh_controls()

    def on_download_failed(self, model_id: str, message: str):
        self.download_status.hide()
        self.download_progress.hide()
        if message:
            self.set_notice(f"{get_model(model_id).name}：{message}")
        self.refresh_controls()

    def on_error(self, job: int, message: str):
        if self.gate.accepts(job):
            self.finish_ui()
            self.status.setText("本次处理未完成")
            self.hint.setText("原始文字已保留，可以复制或重新整理。")
            self.set_notice(message)
            self.feedback("本次处理未完成", "点击托盘图标查看原因或重试", tone="warn")

    def cancel(self):
        if self.state == "idle":
            return
        self.gate.cancel()
        self.recorder.cancel()
        self.finish_ui()
        self.status.setText("已取消")
        self.hint.setText("本次结果不会输入到其他窗口。")
        self.achieve(lambda tally: tally.add("cancels"))

    def clear(self):
        if self.state != "idle":
            return
        self.gate.begin()
        self.original.clear()
        self.result.clear()
        self.set_notice()
        self.status.setText("准备好，慢慢说")
        self.stats.setText(IDLE_STATS)

    def copy_text(self, result: bool):
        text = single_line_text(self.result.toPlainText() if result else self.original.toPlainText())
        if text:
            QApplication.clipboard().setText(text)
            self.toast.show_text("已复制结果" if result else "已复制原文")
            buttons = (self.copy_button, self.overview.copy_button) if result else (self.copy_original_button,)
            for button in buttons:
                if button.isVisible():
                    button.flash("已复制")

    def remember_overlay_position(self, anchor):
        """The overlay was dragged during dictation: it shows there from now on."""
        self.settings = replace(self.settings, overlay_position=[anchor.x(), anchor.y()])
        try:
            self.settings.save()
        except OSError:
            pass  # Kept for this run; the next drag tries again.

    def open_settings(self, page: str | None = None):
        try:
            current = replace(self.settings, start_on_login=startup_enabled())
        except StartupError as exc:
            self.set_notice(str(exc))
            return
        if page is None:
            # Without a key the settings are most likely opened to give one.
            page = "general" if read_key(api_base_url=current.api_base_url) else "api"
        dialog = SettingsDialog(current, self, page)
        dialog.release_found.connect(lambda release: self.offer_release(release, manual=True, quiet=True))
        dialog.update_requested.connect(self.start_update)
        if self.release is not None and is_newer(self.release.version):
            dialog.show_release(self.release)
            if self.update_downloaded:
                dialog.show_downloaded()
            elif self.updating:
                dialog.show_download(self.update_percent)
        # Typing a new shortcut, or holding right Ctrl in the dialog, must not start a recording
        # or a translation; configure_hotkeys puts them back.
        self.suspend_hotkey()
        if self.selection is not None:
            self.selection.suspend()
        self.settings_dialog = dialog
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self.settings_dialog = None
        known = {item["id"] for item in current.lexicons} | getattr(dialog, "imported_ids", set())
        try:
            self.apply_settings_dialog(dialog, accepted)
        finally:
            # Lexicon files imported or removed in the dialog go unless the saved settings list them.
            delete_lexicons(known - {item["id"] for item in self.settings.lexicons})
            warm(self.settings.lexicons)
            self.configure_hotkeys()

    def apply_settings_dialog(self, dialog, accepted: bool):
        if getattr(dialog, "stats_cleared", False):
            (self.usage or StatsStore()).clear()
            (self.achievements or Achievements()).clear()
            if self.usage is not None:
                self.usage = StatsStore()
                self.achievements.check(self.usage, self.settings)  # Quietly: what still holds.
            self.refresh_overview()
        if accepted:
            new = dialog.updated
            if self.hotkeys and not self.activate_hotkey(new.hotkey):
                self.set_notice("所选快捷键已被占用，设置未修改，请选择其他组合。")
                return  # open_settings puts the saved shortcut back.
            try:
                save_settings_with_startup(new)
                if new.gpu_acceleration != self.settings.gpu_acceleration:
                    self.pipeline.release_recognizer()  # Free the card or the CPU copy; reloaded on next use.
                    self.device = ""
                self.settings = new
                apply_theme(new.appearance)
                self.overlay.apply(new)
                if self.native:
                    self.schedule_update_checks()
                if new.collect_stats != (self.usage is not None):
                    self.usage = StatsStore() if new.collect_stats else None
                    self.achievements = Achievements() if new.collect_stats else None
                self.configure_hotkeys()
                self.refresh_controls()
                self.refresh_overview()
                self.translate_page.refresh()
                self.achieve()  # A longer word list, a lexicon imported.
                self.toast.show_text("设置已保存")
                if self.native:
                    self.update_balance(force=True)
                self.status.setText("设置已保存")
            except StartupError as exc:
                self.configure_hotkeys()
                self.set_notice(str(exc))
            except OSError:
                self.configure_hotkeys()
                self.set_notice("无法写入本地设置，请检查用户目录权限。")

    def reveal(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def open_history(self):
        store = HistoryStore()
        try:
            rows = store.read()
        except OSError:
            self.set_notice("历史记录无法读取，请检查本地目录权限。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("本机历史 · 好好说")
        dialog.resize(680, 500)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(dialog_header("本机历史", "默认不保存。开启后仅保留最近 5 条文字，超过 7 天自动清理。"))
        body = QVBoxLayout()
        body.setContentsMargins(30, 6, 30, 22)
        listing = QListWidget()
        listing.setWordWrap(True)
        for row in rows:
            date = time.strftime("%m-%d %H:%M", time.localtime(row["created"]))
            listing.addItem(f"{date}    {row['text'][:90].replace(chr(10), ' ')}")
        empty = label("还没有历史记录。可以在“设置 → 隐私与启动”中开启。", "muted")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.setVisible(not rows)
        listing.setVisible(bool(rows))
        body.addWidget(listing, 1)
        body.addWidget(empty, 1)
        layout.addLayout(body, 1)
        footer, actions = footer_bar()
        clear_button = make_button("清空全部历史", Glyph.DELETE, "danger", "#B94534")
        clear_button.setEnabled(bool(rows))
        load_button = make_button("载入选中记录", None, "primary")
        load_button.setEnabled(bool(rows))
        actions.addWidget(clear_button)
        actions.addStretch()
        actions.addWidget(load_button)
        layout.addWidget(footer)

        def load():
            index = listing.currentRow()
            if index < 0:
                return
            self.gate.begin()
            self.target = None
            self.original.setPlainText(rows[index]["original"])
            self.result.setPlainText(single_line_text(rows[index]["text"]))
            self.status.setText("已载入历史，请核对后使用")
            self.set_notice("这是一条历史记录，请检查日期、人物和条件是否仍适用。")
            dialog.accept()

        def clear_history():
            try:
                store.clear()
                rows.clear()
                listing.clear()
                load_button.setEnabled(False)
                clear_button.setEnabled(False)
                listing.hide()
                empty.show()
            except OSError:
                QMessageBox.warning(dialog, "无法清空", "请检查本地目录权限。")

        load_button.clicked.connect(load)
        listing.itemDoubleClicked.connect(lambda _: load())
        clear_button.clicked.connect(clear_history)
        dialog.exec()

    def notify(self, title: str, text: str, milliseconds: int = 3000, warning: bool = False):
        """A tray notice with the swallow beside it; a warning keeps Windows' warning sign."""
        if warning:
            self.tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Warning, milliseconds)
        else:
            self.tray.showMessage(title, text, app_icon(), milliseconds)

    def closeEvent(self, event):
        if self.native and not self.quitting and QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()
            self.notify("好好说仍在运行", f"使用 {shortcut_label(self.settings.hotkey)} 录音；右键托盘图标可退出。", 2500)
            event.ignore()
        else:
            self.shutdown()
            event.accept()

    def shutdown(self):
        self.meeting.shutdown()  # Before the model goes: the meeting may be using it.
        self.translate_page.shutdown()
        self.downloads.cancel(wait=2, discard=False)  # The unfinished file is resumed next time.
        self.update_cancel.set()  # Likewise an update's installer.
        self.update_timer.stop()
        self.pipeline.release_recognizer()  # Stops a model engine running in its own process.
        self.gate.cancel()
        self.recorder.cancel()
        self.timer.stop()
        self.overlay.dismiss_timer.stop()
        self.overlay.close()
        self.badge_toast.queue.clear()
        self.badge_toast.close()
        self.tray.hide()
        if self.selection is not None:
            self.selection.shutdown()
        if self.hotkeys:
            self.suspend_hotkey()
            self.hotkeys.close()
            QApplication.instance().removeNativeEventFilter(self.hotkeys)

    def quit_app(self):
        if self.meeting.recording:
            self.reveal()
            self.show_page(2)
            answer = QMessageBox.question(
                self,
                "会议还在记录",
                "退出后会停止记录。已经出现的文字都保存着，还没来得及识别的几句会丢掉。",
                QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.quitting = True
        self.shutdown()
        QApplication.instance().quit()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true", help="启动后自动退出，用于打包检查")
    parser.add_argument("--background", action="store_true", help="配置就绪时仅在托盘运行")
    parser.add_argument("--updated", metavar="VERSION", help="安装更新后由安装程序启动时传入，值为要安装的版本")
    args = parser.parse_args()
    if args.smoke:
        # Downloads, the text API and Qwen3-ASR all open httpx clients; a build whose Python
        # cannot create an HTTPS context must fail here, not on users' machines.
        import httpx

        httpx.Client().close()
        # Imported lexicons are matched by pinyin; the packaged pypinyin data must be there.
        from .vocabulary import TermIndex

        if TermIndex.build(["龚彧宸"]).lookup("龚玉晨") != ["龚彧宸"]:
            raise RuntimeError("Pinyin matching does not work in this build.")
        # The default shortcut, holding right Ctrl, needs the low-level keyboard hook.
        hook = SoloKeyHook(0xA3)
        if not hook.start():
            raise RuntimeError("The keyboard hook cannot be installed in this build.")
        hook.stop()
        # Selection translation: the mouse hook, and a UI Automation client to read selections.
        from .capture import com_thread
        from .selection import Automation, MouseWatcher

        mouse = MouseWatcher()
        if not mouse.start():
            raise RuntimeError("The mouse hook cannot be installed in this build.")
        mouse.stop()
        with com_thread():
            Automation().close()
        # What is new after an update comes from the release notes bundled with the program.
        if not shipped_notes()[0]:
            raise RuntimeError("This version's release notes are missing from this build.")
    if not args.smoke:
        register_identity(ASSETS / "icon.png")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Saywell")
    app.setOrganizationName("Saywell")
    if not load_translations() and args.smoke:
        raise RuntimeError("Qt's Chinese translations are missing from this build.")
    load_fonts()
    install_style(STYLE)  # Written for paper; the dark theme turns its colours.
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(str(data_dir() / "application.lock"))
    lock.setStaleLockTime(0)
    if not args.smoke and not lock.tryLock(100):
        QMessageBox.information(None, "好好说", "程序已在运行，请点击屏幕右下角托盘里的燕子图标。")
        return 0
    if not args.smoke:
        migrate_legacy_entry()
    window = MainWindow(native=not args.smoke)
    warm(window.settings.lexicons)  # Ready before the first dictation needs it.
    try:
        HistoryStore().prune()
    except OSError:
        window.set_notice("旧历史清理失败，请在“历史”中清空或检查本地目录权限。")
    if args.background and QSystemTrayIcon.isSystemTrayAvailable():
        # Started at login: the tray only, never the window. If dictation could not work, a notice
        # says why, and clicking it opens the window.
        problem = window.background_problem()
        if problem:
            # The taskbar may still be starting; a notice sent before it is up is lost.
            QTimer.singleShot(4000, lambda: window.notify("好好说已在托盘运行", problem, 8000))
    else:
        window.show()
    if args.updated:
        window.report_update(args.updated)
    if args.smoke:
        QTimer.singleShot(1500, window.quit_app)
    code = app.exec()
    lock.unlock()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
