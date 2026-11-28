"""Settings: folders and app behaviour, recording, notifications, shortcuts, import
and setup, reset."""

from __future__ import annotations

import copy
import os

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFontDatabase
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from vertex import APP_NAME, backup, desktop, fmt, logs, paths, platform, setting_groups
from vertex.config import (
    AUDIO_CODECS,
    BITRATE_MODES,
    COLOR_RANGES,
    CONTAINERS,
    ENCODERS,
    FRAMERATE_MODES,
    REPLAY_STORAGES,
    VIDEO_CODECS,
    Config,
    default_config,
)
from vertex.core import importing, naming, storage
from vertex.core.clips import is_clip
from vertex.media import roles
from vertex.recorder import backend, gsr, obs
from vertex.ui import theme, workers
from vertex.ui.dialogs.importing import CopyClipsDialog
from vertex.ui.name_teacher import ORDER_NOTE, NameSources
from vertex.ui.settings.backup import BackupPage, RestoreDialog
from vertex.ui.settings.clip_choices import RECORDING_HINT, ClipChoices, ClipSize
from vertex.ui.settings.game_names import GameNames
from vertex.ui.settings.notifications import NotificationsPage
from vertex.ui.settings.reread import RereadDialog, RereadLine
from vertex.ui.settings.reset import ResetPage
from vertex.ui.settings.schemes import SchemePicker
from vertex.ui.settings.shortcuts import ShortcutsPage
from vertex.ui.settings.tracks import NOTE as TRACKS_NOTE
from vertex.ui.settings.tracks import TrackTable
from vertex.ui.widgets import (
    Banner,
    ChoiceDialog,
    Columns,
    Disclosure,
    PathField,
    Section,
    SideNav,
    StorageGauge,
    Toggle,
    button,
    label,
    setting_row,
)

# What applies as soon as it changes. The rest of the recorder's settings
# restart the replay buffer, so they wait for Apply.
APPLY_AT_ONCE = ("clip_path", "export_path", "data_path", "state_path", "cache_path",
                 "keep_logs", "log_path", "close_to_tray", "colour_scheme", "notifications",
                 "notify_over_games", "sounds", "sound_files", "sound_volume",
                 "daily_backup")
RECORDER_AT_ONCE = ("enabled", "autostart", "tag_with_game")

LABELS = {
    "very_high": "Very high", "qp": "Constant quality (QP)", "vbr": "Variable bitrate",
    "cbr": "Constant bitrate", "vfr": "Variable", "cfr": "Constant",
    "content": "Match content", "ram": "Memory", "disk": "Disk", "gpu": "GPU", "cpu": "CPU",
    "auto": "Automatic", "aac": "AAC", "opus": "Opus", "mp4": "MP4", "mkv": "MKV",
    "hevc": "HEVC", "av1": "AV1", "h264": "H.264", "vp8": "VP8", "vp9": "VP9",
    "hevc_10bit": "HEVC 10-bit", "av1_10bit": "AV1 10-bit", "hevc_hdr": "HEVC HDR",
    "av1_hdr": "AV1 HDR", "limited": "Limited", "full": "Full",
}


def combo(values, current: str, editable: bool = False) -> QComboBox:
    widget = QComboBox()
    widget.setEditable(editable)
    for value in values:
        widget.addItem(LABELS.get(value, value.replace("_", " ").capitalize()), value)
    index = widget.findData(current)
    if index < 0 and current:
        widget.addItem(current, current)
        index = widget.count() - 1
    widget.setCurrentIndex(max(0, index))
    return widget


def scroll_page(*sections) -> QScrollArea:
    """A page of sections, one under the other. A tuple of sections goes side
    by side once the page is wide enough."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 12, 24)
    layout.setSpacing(16)
    for section in sections:
        layout.addWidget(Columns(*section) if isinstance(section, tuple) else section)
    layout.addStretch(1)
    scroll = QScrollArea()
    scroll.setWidget(page)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    return scroll


class SettingsView(QWidget):
    saved = Signal(bool)             # folders changed
    imported = Signal()
    setup_requested = Signal()       # run first-run setup again
    reset_requested = Signal(str)    # settings | library | cache, confirmed
    test_requested = Signal()        # a sample notification over games
    restore_requested = Signal(str, list)   # a backup's path, and what to put back

    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context = context
        outer = QHBoxLayout(self)
        outer.setContentsMargins(theme.CONTENT_MARGIN, 18, theme.CONTENT_MARGIN - 12, 12)
        outer.setSpacing(28)
        # The pages, in a column on the left.
        nav = QVBoxLayout()
        nav.setSpacing(14)
        title = label("Settings", "Heading")
        title.setContentsMargins(14, 0, 0, 0)
        nav.addWidget(title)
        self.tabs = SideNav([("general", "General", "settings"),
                             ("recording", "Recording", "record"),
                             ("notifications", "Notifications", "bell"),
                             ("shortcuts", "Shortcuts", "keyboard"),
                             ("import", "Import and setup", "folder"),
                             ("backup", "Backup", "storage"),
                             ("reset", "Reset and delete", "trash")], "general")
        self.tabs.setFixedWidth(240)
        self.tabs.changed.connect(lambda key, _d: self.show_page(key))
        nav.addWidget(self.tabs, 1)
        outer.addLayout(nav)
        layout = QVBoxLayout()
        layout.setSpacing(14)
        outer.addLayout(layout, 1)
        header = QHBoxLayout()
        header.addStretch(1)
        # Only for recording changes, which restart the replay buffer; the
        # rest applies as it changes.
        self.pending = label("Recording changes restart the replay buffer", "Muted")
        self.revert_button = button("Revert", "ghost", on_click=self.load)
        self.apply_button = button("Apply", "primary", on_click=self.apply_recording)
        header.addWidget(self.pending)
        header.addSpacing(6)
        header.addWidget(self.revert_button)
        header.addWidget(self.apply_button)
        header.setContentsMargins(0, 0, 12, 0)
        layout.addLayout(header)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.banner = Banner(self)
        self.pages = {}
        self._loading = False
        # The disk the clips go to, once measured.
        self._storage: storage.StorageStats | None = None
        # The audio devices GSR said it can record: (name, description).
        self._audio_devices: list[tuple[str, str]] = []
        self._build_general()
        self._build_recording()
        self.notifications = NotificationsPage(self.test_requested.emit, context.sounds.play,
                                               lambda: self.apply_now())
        # The pop-ups across, then the sounds beside the clips' notifications.
        first, *kinds = self.notifications.sections
        self.pages["notifications"] = scroll_page(first, *_pairs(kinds))
        self.stack.addWidget(self.pages["notifications"])
        self.shortcuts = ShortcutsPage(context)
        top, *groups = self.shortcuts.sections
        self.pages["shortcuts"] = scroll_page(top, *_pairs(groups))
        self.stack.addWidget(self.pages["shortcuts"])
        self._build_import()
        self._build_backup()
        resets = ResetPage(self)
        resets.reset_requested.connect(self.reset_requested)
        self.pages["reset"] = scroll_page(tuple(resets.sections))
        self.stack.addWidget(self.pages["reset"])
        self._apply_on_change()
        self.load()

    def _apply_on_change(self) -> None:
        for field in (self.clip_path, self.export_path, self.data_path, self.state_path,
                      self.cache_path, self.log_path):
            field.committed.connect(lambda _v: self.apply_now())
        for switch in (self.keep_logs, self.close_to_tray, self.autostart,
                       self.notifications.over_games, *self.notifications.switches.values(),
                       *self.notifications.sound_switches.values(),
                       self.recording, self.rec_autostart, self.tag_with_game,
                       self.backups.daily):
            switch.toggled.connect(lambda _on: self.apply_now())
        self.schemes.picked.connect(lambda _s: self.apply_now())
        self.output_dir.changed.connect(lambda _v: self._show_pending())

    def show_page(self, key: str) -> None:
        self.tabs.set_current(key)
        self.stack.setCurrentWidget(self.pages[key])
        if key == "recording" and self.recording.isChecked():
            self._refresh_recorder()
            self._refresh_storage()
        elif key == "backup":
            self.show_backups()

    # --- Pages ----------------------------------------------------------------

    def _build_general(self) -> None:
        appearance = Section("Appearance")
        self.schemes = SchemePicker()
        self.schemes.picked.connect(theme.use)
        appearance.add(self.schemes)

        folders = Section("Folders")
        # The defaults for this account and system: Videos is wherever, and
        # whatever, Windows or the desktop calls it.
        defaults = default_config()
        self.clip_path = PathField(placeholder=paths.tilde(defaults.clip_path))
        self.export_path = PathField(placeholder=paths.tilde(defaults.export_path))
        folders.add_row("Clips", self.clip_path)
        folders.add_row("Exports", self.export_path)
        self.data_path = PathField(placeholder=str(paths.default_data_dir()))
        self.state_path = PathField(placeholder=str(paths.default_state_dir()))
        self.cache_path = PathField(placeholder=str(paths.default_cache_dir()))
        self.keep_logs = Toggle()
        self.log_path = PathField(placeholder=str(paths.default_log_dir()))
        self.keep_logs.toggled.connect(self.log_path.setEnabled)
        # Vertex's own folders: set up once, and best left alone.
        self.folders_advanced = Disclosure("Advanced", "Where Vertex keeps its own data")
        self.folders_advanced.body_layout.setSpacing(12)
        for title, field, hint in (
                ("Library", self.data_path, "Tags, titles, trims and mixes"),
                ("State", self.state_path, "What Vertex remembers between runs"),
                ("Cache", self.cache_path, "Thumbnails")):
            self.folders_advanced.add(setting_row(title, field, hint))
        self.folders_advanced.add(setting_row(
            "Keep logs", self.keep_logs, "What Vertex did, for when something goes wrong"))
        self.folders_advanced.add(setting_row("Logs", self.log_path, ""))
        folders.add(self.folders_advanced)
        for field in (self.clip_path, self.export_path, self.data_path, self.state_path,
                      self.cache_path, self.log_path):
            field.setMinimumWidth(420)

        behaviour = Section("Behavior")
        self.close_to_tray = Toggle()
        behaviour.add_row("Close to tray", self.close_to_tray,
                          "Sonar and the replay buffer keep running" if platform.SONAR
                          else "The replay buffer keeps running")
        self.autostart = Toggle()
        behaviour.add_row("Start with your computer", self.autostart,
                          "Starts minimized to the tray")
        self.pages["general"] = scroll_page(appearance, (folders, behaviour))
        self.stack.addWidget(self.pages["general"])

    def _build_recording(self) -> None:
        switch = Section()
        self.recording = Toggle()
        switch.add_row("Record clips with Vertex", self.recording, RECORDING_HINT)
        status = Section(backend.name())
        self.gsr_status = label("", "Muted", wrap=True)
        status.add(self.gsr_status)
        # Shown while the recorder is missing, too old or doesn't start.
        self.gsr_help = QWidget()
        help_row = QHBoxLayout(self.gsr_help)
        help_row.setContentsMargins(0, 0, 0, 0)
        help_row.setSpacing(10)
        self.install_button = button("How to install it", "primary",
                                     on_click=lambda: QDesktopServices.openUrl(
                                         QUrl(backend.install_url())))
        self.command_button = button("Set where OBS is" if backend.is_obs()
                                     else "Set the command", on_click=self._go_to_command)
        recheck = button("Check again", on_click=self._refresh_recorder)
        for widget in (self.install_button, self.command_button, recheck):
            help_row.addWidget(widget)
        help_row.addStretch(1)
        self.gsr_help.hide()
        status.add(self.gsr_help)
        self.rec_autostart = Toggle()
        status.add_row("Start replay buffer with Vertex", self.rec_autostart)

        clips = Section("Recording")
        # The monitor and the drop-downs under it, shared with first-run setup.
        self.choices = ClipChoices(self)
        self.choices.add_to(clips)
        self.capture_note, self.monitor_map = self.choices.capture_note, self.choices.monitor_map
        self.duration, self.video_quality = self.choices.duration, self.choices.video_quality
        self.resolution, self.fps = self.choices.resolution, self.choices.fps
        self.cursor = Toggle()
        clips.add_row("Record the cursor", self.cursor)
        self.tag_with_game = Toggle()
        sources = ("the Game channel, " if self.context.sonar is not None else "") + \
            platform.GAME_FROM
        clips.add_row("Tag clips with the game you're playing", self.tag_with_game,
                      f"From {sources}, or Desktop")
        self.tracks = TrackTable()
        devices = self.tracks.devices
        self.game_audio, self.chat_audio = devices[roles.GAME.id], devices[roles.CHAT.id]
        self.media_audio, self.mic_audio = devices[roles.MEDIA.id], devices[roles.MIC.id]
        clips.add(self.tracks)
        clips.add(label(TRACKS_NOTE, "Dim", wrap=True))
        clips.add(self._build_estimate())

        # OBS takes fewer of these than GSR: its rows for the rest are hidden.
        gsr_only = []
        self.recording_advanced = advanced = Disclosure(
            "Advanced", "Codecs, audio and more" if backend.is_obs()
            else "Bitrate, codecs, audio and more")
        video = Section("Video")
        self.bitrate_mode = combo(BITRATE_MODES, "cbr")
        gsr_only.append(video.add_row("Bitrate mode", self.bitrate_mode))
        self.bitrate = QSpinBox()
        self.bitrate.setRange(0, 500000)
        self.bitrate.setSingleStep(1000)
        self.bitrate.setSuffix(" kbps")
        self.bitrate.setSpecialValueText("From video quality")
        gsr_only.append(video.add_row("Bitrate", self.bitrate, "Constant bitrate only"))
        self.video_codec = combo(obs.CODECS if backend.is_obs() else VIDEO_CODECS, "auto")
        video.add_row("Codec", self.video_codec, "H.264 is the most compatible")
        self.framerate_mode = combo(FRAMERATE_MODES, "vfr")
        gsr_only.append(video.add_row("Frame rate mode", self.framerate_mode))
        self.container = combo(CONTAINERS, "mp4")
        video.add_row("Container", self.container)
        self.color_range = combo(COLOR_RANGES, "limited")
        gsr_only.append(video.add_row("Color range", self.color_range))
        self.encoder = combo(ENCODERS, "gpu")
        video.add_row("Encoder", self.encoder)
        self.keyint = QDoubleSpinBox()
        self.keyint.setRange(0.5, 10)
        self.keyint.setSingleStep(0.5)
        self.keyint.setSuffix(" s")
        gsr_only.append(video.add_row("Keyframe interval", self.keyint,
                                      "Shorter means more precise trims"))

        replay = Section("Replay buffer")
        self.replay_storage = combo(REPLAY_STORAGES, "ram")
        gsr_only.append(replay.add_row("Buffer location", self.replay_storage,
                                       "Disk uses less memory"))
        self.output_dir = PathField(placeholder="The clips folder")
        self.output_dir.setMinimumWidth(380)
        replay.add_row("Save clips to", self.output_dir, "Leave blank for the clips folder")
        self.clip_path.changed.connect(self._show_clips_folder)

        audio = Section("Audio")
        self.audio_codec = combo(AUDIO_CODECS, "aac")
        audio.add_row("Codec", self.audio_codec)
        self.audio_bitrate = QSpinBox()
        self.audio_bitrate.setRange(0, 512)
        self.audio_bitrate.setSpecialValueText("Automatic")
        self.audio_bitrate.setSuffix(" kbps")
        audio.add_row("Bitrate", self.audio_bitrate)

        recorder = Section("Recorder")
        self.command = QLineEdit()
        self.command.setMinimumWidth(380)
        if backend.is_obs():
            self.command.setPlaceholderText("Where OBS is installed")
            recorder.add_row("OBS", self.command, "obs64.exe, if OBS is somewhere else")
        else:
            self.command.setPlaceholderText("gpu-screen-recorder")
            recorder.add_row("Command", self.command, "For the Flatpak: flatpak run "
                             "--command=gpu-screen-recorder com.dec05eba.gpu_screen_recorder")
        self.extra_args = QLineEdit()
        self.extra_args.setPlaceholderText("-tune quality -low-power yes")
        self.extra_args.setMinimumWidth(380)
        gsr_only.append(recorder.add_row("Extra arguments", self.extra_args))
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.preview.setFixedHeight(120 if backend.is_obs() else 96)
        recorder.add(label("What Vertex sets up in OBS" if backend.is_obs()
                           else "Command preview", "Dim"))
        recorder.add(self.preview)
        for row in gsr_only:
            row.setVisible(not backend.is_obs())
        advanced.add(Columns(video, replay))
        advanced.add(Columns(audio, recorder))

        # The clip settings change what each other offers (sizes up to the
        # monitor's, bitrates for the size and frame rate) and the estimate.
        self.choices.changed.connect(self._clip_settings_changed)
        self.choices.quality_picked.connect(self._pick_quality)
        self.choices.monitors_changed.connect(self._monitors_changed)
        for widget in (self.bitrate_mode, self.replay_storage, self.audio_codec):
            widget.currentIndexChanged.connect(self._clip_settings_changed)
        for widget in (self.bitrate, self.audio_bitrate):
            widget.valueChanged.connect(self._clip_settings_changed)
        self.tracks.changed.connect(self._clip_settings_changed)
        for widget in (self.command, self.extra_args):
            widget.textChanged.connect(self._update_preview)
        self.keyint.valueChanged.connect(self._update_preview)
        for widget in (self.framerate_mode, self.video_codec, self.container, self.color_range,
                       self.encoder):
            widget.currentIndexChanged.connect(self._update_preview)
        self.cursor.toggled.connect(self._update_preview)

        self.pages["recording"] = scroll_page(switch, status, clips, advanced)
        # Recording off: only the switch.
        self.recording_sections = (status, clips, advanced)
        self.recording.toggled.connect(self._show_recording)
        self.stack.addWidget(self.pages["recording"])

    def _build_estimate(self) -> QWidget:
        """How big a clip gets with these settings, and how many fit on the disk."""
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 6, 0, 0)
        row.setSpacing(24)
        # The clip size is shared with first-run setup.
        self.clip_estimate = ClipSize()
        self.clip_size = self.clip_estimate.figure
        row.addWidget(self.clip_estimate, 1)
        right = QVBoxLayout()
        right.setSpacing(6)
        right.addWidget(label("DISK SPACE", "Group"))
        self.disk_room = label()
        self.disk_room.setStyleSheet("font-size: 13pt; font-weight: 600;")
        right.addWidget(self.disk_room)
        self.disk_gauge = StorageGauge()
        right.addWidget(self.disk_gauge)
        right.addStretch(1)
        divider = QFrame()
        divider.setFixedWidth(1)
        theme.style(divider, lambda: f"background: {theme.LINE};")
        row.addWidget(divider)
        row.addLayout(right, 1)
        return box

    def _build_import(self) -> None:
        copy_section = Section("Import clips", "From Moments, Medal or another folder")
        copy_section.add(button("Import clips…", on_click=self._copy_clips))
        setup = Section("Run setup again", "Starts with your current settings")
        setup.add(button("Run setup again…", on_click=self.setup_requested.emit))
        names = Section("Clip file names", "Games and dates are read from clip names. " +
                                           ORDER_NOTE)
        self.sources = NameSources()
        self.sources.changed.connect(self._save_names)
        self.sources.added.connect(self._app_added)
        names.add(self.sources)
        self.reread = RereadLine()
        self.reread.review.connect(self._review_reread)
        names.add(self.reread)
        self._clip_names: list[str] = []
        self._reread_token = 0
        self._asking: int | None = None    # the app just added, asked about next
        renames = Section("Game names", "Change a game's tag on the clips you have and on new "
                                        "ones. Renaming a game in the library adds it here too.")
        self.game_names = GameNames()
        self.game_names.added.connect(self._add_game_name)
        self.game_names.changed.connect(self._change_game_name)
        self.game_names.removed.connect(self._forget_game_name)
        renames.add(self.game_names)
        self.pages["import"] = scroll_page((copy_section, setup), (names, renames))
        self.stack.addWidget(self.pages["import"])

    def _build_backup(self) -> None:
        self.backups = BackupPage(self)
        self.backups.export_requested.connect(self._export_backup)
        self.backups.open_requested.connect(self._open_backup)
        self.backups.restore_requested.connect(self._ask_restore)
        self.pages["backup"] = scroll_page(*self.backups.sections)
        self.stack.addWidget(self.pages["backup"])

    def show_backups(self) -> None:
        """Say again where the clips are, and list the automatic backups."""
        self.backups.set_clips_folder(self.context.config.resolved_clip_dir())
        config = copy.deepcopy(self.context.config)
        workers.run(lambda: backup.automatic(config), self.backups.set_backups,
                    lambda exc: logs.APP.warning("Couldn't list the backups: %s", exc))

    def _backup_folder(self) -> str:
        return self.context.config.resolved_export_dir() or os.path.expanduser("~")

    def _export_backup(self) -> None:
        target, _filter = QFileDialog.getSaveFileName(
            self, "Export a backup", os.path.join(self._backup_folder(), backup.default_name()),
            f"{APP_NAME} backups (*{backup.SUFFIX})")
        if not target:
            return
        if not target.endswith(backup.SUFFIX):
            target += backup.SUFFIX
        config = copy.deepcopy(self.context.config)

        def done(contents) -> None:
            self.banner.show_message(f"Saved your settings and library to "
                                     f"{paths.tilde(target)}. Clips are NOT included.", "ok")

        def failed(exc) -> None:
            self.banner.show_message(f"Couldn't save the backup: {exc}", "error", 10000)

        workers.run(lambda: backup.export(target, config), done, failed)

    def _open_backup(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, "Restore a backup", self._backup_folder(),
            f"{APP_NAME} backups (*{backup.SUFFIX})")
        if path:
            self._ask_restore(path)

    def _ask_restore(self, path: str) -> None:
        """Read the backup, then ask what to put back."""

        def load():
            contents = backup.read(path)
            settings = backup.load_settings(path) if "settings" in contents.parts else None
            return contents, settings

        def loaded(result) -> None:
            contents, settings = result
            offered = backup.choices(contents, settings, self.context.config)
            left = setting_groups.left_here(settings) if settings is not None else []
            dialog = RestoreDialog(self, contents, offered, left)
            if dialog.exec():
                self.restore_requested.emit(path, dialog.picked())
            dialog.deleteLater()

        def failed(exc) -> None:
            self.banner.show_message(str(exc), "error", 10000)

        workers.run(load, loaded, failed)

    def _add_game_name(self, old: str, new: str) -> None:
        """Tag `old` as `new` from now on, and retag the clips tagged `old`.
        A new name that is a game in the library takes its spelling."""
        library = self.context.library
        games = library.known_games() if library is not None else []
        new = next((game for game in games if naming.game_key(game) == naming.game_key(new)),
                   new)
        changed = self.context.rename_game(old, new)
        self.game_names.set_names(self.context.config.game_names)
        self._show_games()
        if changed:
            self.imported.emit()
        self.banner.show_message(f"Retagged {fmt.plural(changed, 'clip')} as {new}, and new "
                                 f"ones will be too." if changed else
                                 f"New clips tagged {old} get {new}.", "ok")
        self._reread()

    def _change_game_name(self, was: str, old: str, new: str) -> None:
        """Change the name that tagged `was` as something else: the clips it
        tagged, and any other name leading there, follow the new tag."""
        names = dict(self.context.config.game_names)
        before = names.pop(was, "")
        library = self.context.library
        games = library.known_games() if library is not None else []
        new = next((game for game in games if naming.game_key(game) == naming.game_key(new)),
                   new)
        changed = 0
        if before and naming.game_key(before) != naming.game_key(new):
            if library is not None:
                changed = library.rename_game(before, new)
            names = {name: (new if naming.game_key(to) == naming.game_key(before) else to)
                     for name, to in names.items()}
        self.context.set_game_names(names)
        changed += self.context.rename_game(old, new)
        self.game_names.set_names(self.context.config.game_names)
        self._show_games()
        if changed:
            self.imported.emit()
        self.banner.show_message(f"Saved. Retagged {fmt.plural(changed, 'clip')} as {new}."
                                 if changed else "Saved.", "ok")
        self._reread()

    def _show_games(self) -> None:
        library = self.context.library
        self.game_names.set_games(library.known_games() if library is not None else [])

    def _forget_game_name(self, name: str) -> None:
        names = {old: new for old, new in self.context.config.game_names.items() if old != name}
        self.context.set_game_names(names)
        self.game_names.set_names(names)
        self._reread()

    # --- Load / collect / save -------------------------------------------------

    def load(self) -> None:
        self._loading = True
        try:
            self._load()
        finally:
            self._loading = False
        self._show_pending()

    def _load(self) -> None:
        config = self.context.config
        self.sources.set_patterns(config.patterns())
        self._show_names()
        self.game_names.set_names(config.game_names)
        self._show_games()
        self.clip_path.set_value(config.clip_path)
        self.export_path.set_value(config.export_path)
        self.data_path.set_value(config.data_path)
        self.state_path.set_value(config.state_path)
        self.cache_path.set_value(config.cache_path)
        self.keep_logs.setChecked(config.keep_logs)
        self.log_path.setEnabled(config.keep_logs)
        self.log_path.set_value(config.log_path)
        self.log_path.edit.setPlaceholderText(paths.tilde(
            os.path.join(config.resolved_state_dir(), "logs")))
        self.close_to_tray.setChecked(config.close_to_tray)
        self.backups.daily.setChecked(config.daily_backup)
        self.schemes.set_value(config.colour_scheme)
        if self.schemes.value() != theme.scheme:      # back from a scheme picked, not saved
            theme.use(self.schemes.value())
        self.autostart.setChecked(desktop.autostart_enabled())
        self.notifications.load(config.notifications, config.notify_over_games)
        self.notifications.load_sounds(config.sounds, config.sound_files, config.sound_volume)

        rec = config.recorder
        self.command.setText(rec.command)
        self.recording.setChecked(rec.enabled)
        self._show_recording(rec.enabled)
        self.rec_autostart.setChecked(rec.autostart)
        self.tag_with_game.setChecked(rec.tag_with_game)
        self.choices.capture = rec.capture
        self.choices.show_capture()
        _set_combo(self.framerate_mode, rec.framerate_mode)
        _set_combo(self.video_codec, rec.video_codec)
        _set_combo(self.bitrate_mode, rec.bitrate_mode)
        self.bitrate.setValue(rec.bitrate_kbps)
        _set_combo(self.container, rec.container)
        _set_combo(self.color_range, rec.color_range)
        _set_combo(self.encoder, rec.encoder)
        self.keyint.setValue(rec.keyframe_interval)
        self.cursor.setChecked(rec.cursor)
        _set_combo(self.replay_storage, rec.replay_storage)
        self.output_dir.set_value(rec.output_dir)
        self._show_clips_folder(config.resolved_clip_dir())
        _set_combo(self.audio_codec, rec.audio_codec)
        self.audio_bitrate.setValue(rec.audio_bitrate)
        self.extra_args.setText(rec.extra_args)
        self._show_clip_choices(rec)
        self.tracks.load(rec)
        self._update_preview()
        self._show_estimate()

    def collect(self) -> Config:
        config = copy.deepcopy(self.context.config)
        config.clip_path = self.clip_path.value()
        config.export_path = self.export_path.value()
        config.data_path = self.data_path.value()
        config.state_path = self.state_path.value()
        config.cache_path = self.cache_path.value()
        config.keep_logs = self.keep_logs.isChecked()
        config.log_path = self.log_path.value()
        config.daily_backup = self.backups.daily.isChecked()
        config.close_to_tray = self.close_to_tray.isChecked()
        config.colour_scheme = self.schemes.value()
        config.notifications = self.notifications.choices()
        config.notify_over_games = self.notifications.over_games_choice()
        config.sounds = self.notifications.sound_choices()
        config.sound_files = dict(self.notifications.sound_files)
        config.sound_volume = self.notifications.volume.value()
        rec = config.recorder
        rec.command = self._command()
        rec.enabled = self.recording.isChecked()
        rec.autostart = self.rec_autostart.isChecked()
        rec.tag_with_game = self.tag_with_game.isChecked()
        self.choices.apply(rec)
        rec.framerate_mode = self.framerate_mode.currentData()
        rec.video_codec = self.video_codec.currentData()
        rec.bitrate_mode = self.bitrate_mode.currentData()
        rec.bitrate_kbps = self.bitrate.value()
        rec.container = self.container.currentData()
        rec.color_range = self.color_range.currentData()
        rec.encoder = self.encoder.currentData()
        rec.keyframe_interval = self.keyint.value()
        rec.cursor = self.cursor.isChecked()
        rec.replay_storage = self.replay_storage.currentData()
        rec.output_dir = self.output_dir.value()
        rec.audio_codec = self.audio_codec.currentData()
        rec.audio_bitrate = self.audio_bitrate.value()
        self.tracks.apply(rec)
        rec.extra_args = self.extra_args.text().strip()
        return config

    def is_dirty(self) -> bool:
        return self.collect().to_dict() != self.context.config.to_dict() or \
            self.autostart.isChecked() != desktop.autostart_enabled()

    def pending_recording(self) -> bool:
        """Recording changes waiting for Apply."""
        new, old = self.collect().recorder, self.context.config.recorder
        for key in RECORDER_AT_ONCE:
            setattr(new, key, getattr(old, key))
        return new != old

    def _show_pending(self) -> None:
        pending = not self._loading and self.pending_recording()
        for widget in (self.pending, self.revert_button, self.apply_button):
            widget.setVisible(pending)

    def save(self) -> bool:
        """Apply everything: what applies at once, then the recording changes."""
        return self.apply_now() and self.apply_recording()

    def apply_now(self) -> bool:
        """Apply and save what doesn't wait for Apply: folders, switches, the
        scheme, notifications."""
        if self._loading:
            return True
        new, old = self.collect(), self.context.config
        autostart = self.autostart.isChecked()
        applied = copy.deepcopy(old)
        for key in APPLY_AT_ONCE:
            setattr(applied, key, getattr(new, key))
        for key in RECORDER_AT_ONCE:
            setattr(applied.recorder, key, getattr(new.recorder, key))
        if applied.to_dict() == old.to_dict() and autostart == desktop.autostart_enabled():
            return True
        if not applied.is_complete():
            self.banner.show_message("A folder is missing. Leave a field blank to use the "
                                     "default.", "error", 10000)
            self.folders_advanced.set_expanded(True)
            return False
        folders_changed = any(getattr(applied, key) != getattr(old, key) for key in
                              ("clip_path", "data_path", "cache_path", "state_path"))
        _log_changes(old, applied)
        for key in APPLY_AT_ONCE:
            setattr(old, key, getattr(applied, key))
        for key in RECORDER_AT_ONCE:
            setattr(old.recorder, key, getattr(applied.recorder, key))
        old.ensure_dirs()
        self.context.save_config()
        if autostart != desktop.autostart_enabled():
            logs.APP.info("Start with your computer: %s", "on" if autostart else "off")
            desktop.set_autostart(autostart)
        if old.keep_logs and logs.folder() != os.path.abspath(old.resolved_log_dir()):
            self.banner.show_message(f"Logs can't be written to "
                                     f"{paths.tilde(old.resolved_log_dir())}.", "warn", 10000)
        if folders_changed:
            self._refresh_storage()
        self.saved.emit(folders_changed)
        self._show_pending()
        return True

    def apply_recording(self) -> bool:
        """Apply the recording changes, restarting a running replay buffer."""
        if not self.pending_recording():
            return True
        new = self.collect()
        problems = backend.validate(self._as_recorded(new.recorder))
        if problems:
            self.banner.show_message("Recording: " + problems[0], "error", 10000)
            self.show_page("recording")
            return False
        old = self.context.config
        for key in RECORDER_AT_ONCE:
            setattr(new.recorder, key, getattr(old.recorder, key))
        applied = copy.deepcopy(old)
        applied.recorder = new.recorder
        _log_changes(old, applied)
        old.recorder = new.recorder
        self.context.save_config()
        restarting = self.context.recorder.running
        self.context.recorder.detect()
        self.context.recorder.restart_if_running()
        self.banner.show_message("Applied. Replay buffer restarting." if restarting
                                 else "Applied.", "ok", 5000)
        self._refresh_storage()
        self._show_pending()
        return True

    # --- Recorder helpers ---------------------------------------------------------

    def _command(self) -> str:
        """The recorder's command as typed; for OBS a path, which may be pasted
        in quotes or with forward slashes."""
        text = self.command.text().strip()
        if backend.is_obs():
            text = paths.normalize(text.strip('"'))
        return text or backend.default_command()

    def _show_recording(self, on: bool) -> None:
        for section in self.recording_sections:
            section.setVisible(on)
        if on and not self._loading and self.stack.currentWidget() is self.pages["recording"]:
            self._refresh_recorder()

    def _refresh_recorder(self) -> None:
        command = self._command()

        def probe():
            info = backend.detect(command)
            if not info.available:
                return info, [], []
            return (info, backend.list_capture_options(command),
                    backend.list_audio_devices(command))

        workers.run(probe, self._show_recorder, lambda _exc: None)

    def _show_recorder(self, result) -> None:
        info, captures, devices = result
        working = info.available and not info.too_old
        if working:
            note = "" if info.supports_track_names or backend.is_obs() else \
                " — update to 5.15+ so clip tracks are named Game, Chat and Mic"
            self.gsr_status.setText(f"Found {info.titled(backend.name())}{note}.")
            theme.style(self.gsr_status, lambda: f"color: {theme.OK if not note else theme.WARN};")
        else:
            # Its own wording here: the recorder's says "set its command in
            # Settings", and this is Settings.
            if info.too_old:
                minimum = ".".join(map(str, backend.min_version()))
                text = (f"{backend.name()} {info.version_text} is too old: Vertex needs "
                        f"{minimum} or newer.")
            elif info.missing and backend.is_obs():
                text = (f"{backend.name()} is not installed. Install it, or set where it is "
                        f"if it's somewhere else.")
            elif info.missing:
                text = ("GPU Screen Recorder is not installed. Install it, or set the "
                        "command that runs it if it's a Flatpak.")
            else:
                text = info.error
            self.gsr_status.setText(text)
            theme.style(self.gsr_status, lambda: f"color: {theme.WARN};")
            self.install_button.setText("How to update it" if info.too_old
                                        else "How to install it")
        self.gsr_help.setVisible(not working)
        self._audio_devices = devices
        self.choices.set_capture_options(captures)
        self._clip_settings_changed()

    def _go_to_command(self) -> None:
        """Open Advanced and put the cursor in the recorder's command."""
        self.recording_advanced.set_expanded(True)
        page = self.pages["recording"]
        page.widget().layout().activate()
        page.ensureWidgetVisible(self.command, 0, 120)
        self.command.setFocus()
        self.command.selectAll()

    # --- Capture --------------------------------------------------------------------

    def _as_recorded(self, rec):
        """The settings as the recorder will get them, for the monitor that is recorded."""
        return self.choices.recorded(rec)

    def _monitors_changed(self) -> None:
        self._clip_settings_changed()
        if self.stack.currentWidget() is self.pages.get("recording"):
            self._refresh_recorder()     # the recorder's list changes with the monitors

    # --- Clip settings ---------------------------------------------------------------

    def _clip_settings_changed(self, *_args) -> None:
        self._show_clip_choices(self.collect().recorder)
        self._update_preview()
        self._show_estimate()

    def _pick_quality(self) -> None:
        # Picking a level drops a bitrate set by hand in Advanced.
        if self.video_quality.currentData() != "custom":
            self.bitrate.blockSignals(True)
            self.bitrate.setValue(0)
            self.bitrate.blockSignals(False)
        self._clip_settings_changed()

    def _show_clip_choices(self, rec) -> None:
        self.choices.show(rec)
        self._show_audio_choices(rec)

    def _show_audio_choices(self, rec) -> None:
        self.tracks.show_devices(self._audio_devices, rec)

    def _show_estimate(self) -> None:
        size = self.clip_estimate.estimate(self.collect(), self._as_recorded)
        if self._storage is None:
            self.disk_room.setText("Measuring…")
        else:
            room = self._storage.disk_free // size if size else 0
            self.disk_room.setText(f"Room for about {room:,} more clips")

    def _refresh_storage(self) -> None:
        folder = self.collect().resolved_recording_dir()
        workers.run(lambda: storage.storage_stats(folder), self._got_storage,
                    lambda _exc: None)

    def _got_storage(self, stats) -> None:
        self._storage = stats
        self.disk_gauge.set_stats(stats)
        self._show_estimate()

    def _show_clips_folder(self, folder: str) -> None:
        self.output_dir.edit.setPlaceholderText(paths.tilde(folder) if folder
                                                else "The clips folder")

    def _update_preview(self) -> None:
        try:
            config = self.collect()
            # What will record, with stand-ins for devices that are missing now.
            tracks, _stood_in = gsr.available_tracks(
                gsr.audio_tracks(config), [name for name, _d in self._audio_devices])
            plan = backend.launch_plan(config, self.choices.monitor_map.monitors, tracks,
                                       self.context.recorder.info)
            self.preview.setPlainText(backend.describe(plan))
        except ValueError as exc:
            self.preview.setPlainText(f"(not valid yet: {exc})")
        self._show_pending()

    # --- Actions -----------------------------------------------------------------

    def _copy_clips(self) -> None:
        target = self.context.config.resolved_clip_dir()
        dialog = CopyClipsDialog(self, target)
        if dialog.exec() and dialog.copied:
            self.imported.emit()
            self.banner.show_message(f"Copied {len(dialog.copied)} clips. Review their tags "
                                     "next.", "ok")

    def _show_names(self) -> None:
        """The clips folder's names, to count what each app reads."""
        folder = self.context.config.resolved_clip_dir()

        def names():
            return [name for name in os.listdir(folder) if is_clip(name)]

        def found(clips: list[str]) -> None:
            self._clip_names = clips
            library = self.context.library
            tagged = [name for name, (game, _people) in library.tags().items() if game] \
                if library is not None else []
            self.sources.set_names(clips, folder, tagged)
            self._reread()

        workers.run(names, found, lambda _exc: None)

    def _save_names(self) -> None:
        self.context.config.name_patterns = [p.to_dict() for p in self.sources.patterns()]
        self.context.save_config()
        self._reread()

    def _reread(self) -> None:
        """Work out again what reading the names would change."""
        library = self.context.library
        self._reread_token += 1
        token = self._reread_token
        if library is None or not self._clip_names:
            self._asking = None
            self.reread.set_groups([])
            return
        # The library is read here, on the thread that opened it.
        tags = {name: game for name, (game, _people) in library.tags().items()}
        dates = library.recorded_dates()
        names, patterns = list(self._clip_names), self.context.config.patterns()
        game_names = dict(self.context.config.game_names)
        kept = [tuple(pair) for pair in self.context.config.kept_tags]

        def done(groups) -> None:
            if token == self._reread_token:
                self.reread.set_groups(groups)
                self._ask_to_tag(groups, patterns)

        workers.run(lambda: importing.plan_reread(names, tags, dates, patterns, game_names,
                                                  kept),
                    done, lambda exc: logs.APP.error("Couldn't read the names again: %s", exc))

    def _app_added(self) -> None:
        self.banner.show_message("Saved.", "ok")
        self._asking = len(self.context.config.patterns()) - 1
        self._reread()

    def _ask_to_tag(self, groups, patterns) -> None:
        """Right after an app joins the list: offer to tag the clips with no
        game that it reads one from."""
        index, self._asking = self._asking, None
        if index is None or not 0 <= index < len(patterns):
            return
        changes = [change for group in groups if group.game and not group.game_was
                   for change in group.changes
                   if naming.tagger_of(change.filename, patterns) == index]
        if not changes:
            return
        counts: dict[str, int] = {}
        for change in changes:
            counts[change.game] = counts.get(change.game, 0) + 1
        games = [f"{game} ({count})" if len(counts) > 1 else game
                 for game, count in sorted(counts.items(), key=lambda kv: -kv[1])]
        if len(games) > 4:
            games = [*games[:3], f"{len(games) - 3} more games"]
        one = len(changes) == 1
        answer = ChoiceDialog.ask(
            self, "Tag clips",
            f"Tag {fmt.plural(len(changes), 'clip')} with the game in "
            f"{'its name' if one else 'their names'}?",
            f"{patterns[index].app} reads {'it' if one else 'them'}: {fmt.oxford(games)}. "
            f"{'It has' if one else 'They have'} no game yet.",
            [("Review…", "review", ""), ("Tag them" if not one else "Tag it", "tag", "primary")],
            cancel="Not now")
        if answer == "tag":
            self._apply_reread({change.filename: change.game for change in changes},
                               {change.filename: change.when for change in changes
                                if change.when})
            self._reread()
        elif answer == "review":
            self._review_reread()

    def _review_reread(self) -> None:
        dialog = RereadDialog(self, self.reread.groups)
        dialog.use.connect(self._apply_reread)
        dialog.keep.connect(self._keep_tags)
        dialog.exec()
        dialog.deleteLater()
        self._reread()

    def _apply_reread(self, games: dict, dates: dict) -> None:
        if self.context.library is None:
            return
        self.context.library.apply_reread(games, dates)
        self.imported.emit()
        self.banner.show_message(
            f"Retagged {fmt.plural(len(set(games) | set(dates)), 'clip')}.", "ok")

    def _keep_tags(self, group) -> None:
        pair = [group.game_was, group.game]
        if pair not in self.context.config.kept_tags:
            self.context.config.kept_tags.append(pair)
            self.context.save_config()


def _pairs(sections: list) -> list:
    """Sections two by two, to sit side by side on a wide page; an odd one out
    gets the width to itself."""
    return [tuple(sections[i:i + 2]) if i + 1 < len(sections) else sections[i]
            for i in range(0, len(sections), 2)]


def _log_changes(old: Config, new: Config) -> None:
    """One line per setting saved with a new value, as the config file names it."""
    before, after = _flat(old.to_dict()), _flat(new.to_dict())
    for key, value in after.items():
        if key.startswith("sonar.") or before.get(key) == value:
            continue      # Sonar's settings are its page's, and log there
        logs.APP.info("Setting %s: %s → %s", key, _shown(before.get(key)), _shown(value))


def _flat(data: dict, prefix: str = "") -> dict:
    flat = {}
    for key, value in data.items():
        if isinstance(value, dict) and key not in ("notifications", "sounds", "sound_files"):
            flat.update(_flat(value, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = value
    return flat


def _shown(value) -> str:
    return '""' if value == "" else str(value)


def _set_combo(widget: QComboBox, value: str) -> None:
    index = widget.findData(value)
    if index < 0:
        widget.addItem(LABELS.get(value, value), value)
        index = widget.count() - 1
    widget.setCurrentIndex(index)

