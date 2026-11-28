"""The clip editor: video, transport, live per-track mixer, timeline and trim.

Edits are saved to the library as they are made (debounced) and the clip file
is never touched — except by an explicit trim, which writes a new file.
"""

from __future__ import annotations

import os
import time

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from vertex import fmt
from vertex.config import PLAYBACK_VOLUME_RANGE
from vertex.core import clips as clips_mod
from vertex.logs import CLIPS as log
from vertex.media import mixing, probe, trim, waveform
from vertex.media import tracks as track_labels
from vertex.media.export import apply_edit, copy_estimate
from vertex.media.ffmpeg import MediaError
from vertex.ui import theme, workers
from vertex.ui.dialogs.export import ExportDialog
from vertex.ui.dialogs.tags import TagDialog
from vertex.ui.editor.mixer import PANEL_W, TrackRow
from vertex.ui.editor.timeline import LANE_GAP, LANE_H, RULER_H, Timeline
from vertex.ui.widgets import (
    ChoiceDialog,
    EditableLabel,
    ElidedLabel,
    IconButton,
    button,
    label,
)

SEEK_STEP = 5.0
SAVE_DELAY_MS = 800
SEEK_TIMEOUT = 2.0    # s; a seek mpv never reports done stops holding the next
SCALE_MAX = 1.5      # as the top bar: the controls grow up to this on a big window


def editor_scale(width: int, height: int) -> float:
    """How much the controls grow in an editor this big: not at all up to about
    1400 × 800, fully from about 2400 × 1300, in steps of 0.05."""
    def ramp(value: float, low: float, high: float) -> float:
        return max(0.0, min(1.0, (value - low) / (high - low)))
    grow = min(ramp(width, 1400, 2400), ramp(height, 800, 1300))
    return round((1 + (SCALE_MAX - 1) * grow) * 20) / 20


class EditorView(QWidget):
    back = Signal()
    step = Signal(int)                           # -1 the clip before, 1 the one after
    delete_requested = Signal(object)            # clip
    trimmed = Signal(object, str, str)           # clip, mode ("copy"|"replace"), path

    def __init__(self, context, state, clip, parent=None):
        super().__init__(parent)
        self.context = context
        self.state = state
        self.clip = clip
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        try:
            self.info = probe.probe(clip.path)
        except MediaError:
            self.info = probe.MediaInfo()
        self.tracks = track_labels.label_tracks(self.info.tracks)
        self.duration = self.info.duration
        self.trim_start, self.trim_end = 0.0, self.duration
        self.position = 0.0
        self._suppress_until = 0.0
        self._seek_to = None             # where to seek once mpv is done seeking
        self._seek_sent = None           # when the seek mpv is busy with was sent
        self._resume_after_scrub = False
        self._decoder_logged = False
        self._closing = False
        self._waves_cancel = workers.Cancel()
        self._waves_started = False
        self._waves_pool = None
        self._trim_job = None
        self._mix_written = None         # the mix filter mpv was given last
        self._restore()

        self._save_timer = QTimer(self, singleShot=True, interval=SAVE_DELAY_MS)
        self._save_timer.timeout.connect(self._save)
        self._poll_timer = QTimer(self, interval=50)
        self._poll_timer.timeout.connect(self._poll)

        self.player_widget = None        # created by _build
        self.scale = 1.0
        self._build()
        QTimer.singleShot(0, self._start_player)
        QTimer.singleShot(150, self._start_waves)

    # --- Saved state ---------------------------------------------------------

    def _restore(self) -> None:
        library = self.context.library
        if library is None:
            return
        self.trim_start, self.trim_end = apply_edit(library.get_edit(self.clip.name),
                                                    self.duration, self.tracks)

    def _mark_dirty(self) -> None:
        self._save_timer.start()

    def _save(self) -> None:
        library = self.context.library
        if library is None or not self.duration:
            return
        trimmed = self.trim_start > 0.05 or self.trim_end < self.duration - 0.05
        library.set_trim(self.clip.name, self.trim_start if trimmed else None,
                         self.trim_end if trimmed else None)
        library.set_volumes(self.clip.name, {
            track.name: {"volume": round(track.volume, 3), "muted": track.muted}
            for track in self.tracks})

    # --- Layout ----------------------------------------------------------------

    def _build(self) -> None:
        from vertex.ui.editor.mpv_widget import MpvWidget

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.CONTENT_MARGIN - 8, 14, theme.CONTENT_MARGIN - 8, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(10)
        self.back_button = back = button("Back", "ghost", "back", self.back.emit, "Back (Esc)")
        header.addWidget(back)
        self.previous_button = IconButton("chevron-left", "Previous clip (Page Up)", 20)
        self.previous_button.clicked.connect(lambda: self.step.emit(-1))
        self.next_button = IconButton("chevron-right", "Next clip (Page Down)", 20)
        self.next_button.clicked.connect(lambda: self.step.emit(1))
        for neighbour in (self.previous_button, self.next_button):
            neighbour.setEnabled(False)
            header.addWidget(neighbour)
        self.title = EditableLabel(self.state.title_of(self.clip), self.clip.name)
        self.title.display.setObjectName("Subheading")
        self.title.committed.connect(self._rename)
        self.title.setMaximumWidth(520)
        header.addWidget(self.title, 1)
        self.meta = meta = label(self._meta(), "Muted")
        header.addWidget(meta)
        self.tags_button = QPushButton(self._tag_text())
        self.tags_button.setObjectName("Chip")
        theme.style(self.tags_button, self._tags_style)
        self.tags_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tags_button.clicked.connect(self._edit_tags)
        header.addWidget(self.tags_button)
        header.addStretch(0)
        self.delete_button = delete = button("Delete", "danger", "trash",
                        lambda: self.delete_requested.emit(self.clip))
        header.addWidget(delete)
        layout.addLayout(header)

        self.player_widget = MpvWidget()
        self.player_widget.restarted.connect(self._seek_done, Qt.ConnectionType.QueuedConnection)
        self.player_widget.clicked.connect(self.toggle_play)
        self.player_widget.double_clicked.connect(self._toggle_fullscreen)
        layout.addWidget(self.player_widget, 1)

        transport = QHBoxLayout()
        transport.setSpacing(6)
        self.in_button = IconButton("mark-in", "Set start (I)", 20)
        self.in_button.clicked.connect(self.set_in)
        transport.addWidget(self.in_button)
        self.play_button = IconButton("pause", "Play / pause (Space)", 22, "ON_ACCENT",
                                      kind="")
        theme.style(self.play_button, self._play_style)
        self.play_button.clicked.connect(self.toggle_play)
        transport.addWidget(self.play_button)
        self.out_button = IconButton("mark-out", "Set end (O)", 20)
        self.out_button.clicked.connect(self.set_out)
        transport.addWidget(self.out_button)
        self.reset_button = reset = IconButton("reset", "Select all", 18)
        reset.clicked.connect(self.reset_trim)
        transport.addSpacing(6)
        transport.addWidget(reset)
        self.time_label = label("0:00 / 0:00")
        self.time_label.setMinimumWidth(110)
        transport.addSpacing(10)
        transport.addWidget(self.time_label)
        transport.addSpacing(8)
        self._build_playback_volume(transport)
        # The room left over; on a narrow window the line is cut from its end.
        self.status = ElidedLabel()
        self.status.setObjectName("Muted")
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        transport.addWidget(self.status, 1)
        transport.addSpacing(8)
        self.trim_button = button("Trim", icon="scissors", on_click=self.confirm_trim,
                                  tooltip="Trim to selection")
        transport.addWidget(self.trim_button)
        self.export_button = button("Export", icon="folder", on_click=self.start_export,
                                    tooltip="Export the selection to your Exports folder")
        transport.addWidget(self.export_button)
        self.share_button = button("Share", "primary", "export", self.start_share,
                                   "Copy the selection, ready to paste into a chat")
        transport.addWidget(self.share_button)
        for widget in (self.trim_button, self.export_button, self.share_button):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addLayout(transport)

        editor = QGridLayout()
        editor.setHorizontalSpacing(8)
        editor.setVerticalSpacing(0)
        self.mixer = mixer = QWidget()
        mixer.setFixedWidth(PANEL_W)
        self.mixer_column = column = QVBoxLayout(mixer)
        # Each row sits beside its lane: lanes start LANE_GAP below the ruler.
        column.setContentsMargins(0, RULER_H + LANE_GAP, 0, 0)
        column.setSpacing(LANE_GAP)
        self.video_row = QWidget()
        self.video_row.setFixedHeight(LANE_H)
        video = QHBoxLayout(self.video_row)
        video.setContentsMargins(12, 0, 0, 0)
        self.video_labels = [label("Video", "Dim")]
        if not self.tracks:
            # On the Video row's line, so it never lands on top of it.
            self.video_labels.append(label("This clip has no audio.", "Dim"))
        for text in self.video_labels:
            video.addWidget(text)
            video.addSpacing(18)
        video.addStretch(1)
        column.addWidget(self.video_row)
        self.rows = []
        for position, track in enumerate(self.tracks):
            row = TrackRow(track, theme.channel_colour(track.channel, position))
            row.changed.connect(self._mix_changed)
            column.addWidget(row)
            self.rows.append(row)
        column.addStretch(1)
        self.timeline = Timeline()
        self.timeline.set_lanes(self._lanes())
        self.timeline.set_duration(self.duration)
        self.timeline.set_trim(self.trim_start, self.trim_end)
        self.timeline.seek_requested.connect(self.seek)
        self.timeline.scrub_started.connect(self._scrub_started)
        self.timeline.scrub_finished.connect(self._scrub_finished)
        self.timeline.trim_changed.connect(self._trim_dragged)
        self.timeline.trim_committed.connect(self._trim_committed)
        mixer.setFixedHeight(self.timeline.height())
        editor.addWidget(mixer, 0, 0, Qt.AlignmentFlag.AlignTop)
        editor.addWidget(self.timeline, 0, 1, Qt.AlignmentFlag.AlignTop)
        editor.setColumnStretch(1, 1)
        layout.addLayout(editor)
        self._update_estimate()

    def _build_playback_volume(self, transport: QHBoxLayout) -> None:
        """How loud the clip plays here; the clip, its mix and exports stay as
        they are. Kept for the next clip."""
        self._unmuted = self.context.config.playback_volume or 100
        self.volume_button = IconButton("volume", "Mute playback", 18, "TEXT_MUTED")
        self.volume_button.clicked.connect(self._toggle_playback_mute)
        transport.addWidget(self.volume_button)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(*PLAYBACK_VOLUME_RANGE)
        self.volume.setValue(self.context.config.playback_volume)
        self.volume.setFixedWidth(120)
        self.volume.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.volume.setToolTip("Preview volume, doesn't change the clip. Double-click: 100%")
        self.volume.mouseDoubleClickEvent = lambda _e: self.volume.setValue(100)
        # Not the accent: that never sits on an audio control.
        theme.style(self.volume, lambda: f"QSlider::sub-page:horizontal {{ background: "
                                         f"{theme.TEXT_MUTED}; border-radius: 2px; }}")
        self.volume.valueChanged.connect(self._playback_volume_changed)
        transport.addWidget(self.volume)
        self.volume_readout = label("", "Muted")
        self.volume_readout.setFixedWidth(44)
        self.volume_readout.setAlignment(Qt.AlignmentFlag.AlignRight |
                                         Qt.AlignmentFlag.AlignVCenter)
        transport.addWidget(self.volume_readout)
        self._show_playback_volume()

    def _toggle_playback_mute(self) -> None:
        if self.volume.value():
            self._unmuted = self.volume.value()
            self.volume.setValue(0)
        else:
            self.volume.setValue(self._unmuted)

    def _playback_volume_changed(self, value: int) -> None:
        self.context.config.playback_volume = value
        self.context.save_config_later()
        self._show_playback_volume()
        self._apply_playback_volume()

    def _show_playback_volume(self) -> None:
        value = self.volume.value()
        self.volume_readout.setText(f"{value}%")
        self.volume_button.set_icon("mute" if value == 0 else "volume", "TEXT_MUTED")
        self.volume_button.setToolTip("Unmute playback" if value == 0 else "Mute playback")

    def _apply_playback_volume(self) -> None:
        player = self.player_widget.player if self.player_widget else None
        if player is None:
            return
        try:
            player["volume"] = self.volume.value()
        except Exception:            # plays on at the volume it had
            pass

    # --- Size ------------------------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        scale = editor_scale(self.width(), self.height())
        if scale != self.scale:
            self.set_scale(scale)

    def set_scale(self, scale: float) -> None:
        """Grow the transport, the mixer and the timeline with the window, the
        way the top bar grows its tabs."""
        self.scale = scale
        for widget, size in ((self.in_button, 20), (self.out_button, 20),
                             (self.play_button, 22), (self.reset_button, 18),
                             (self.previous_button, 20), (self.next_button, 20)):
            widget.set_size(round(size * scale))
        theme.style(self.play_button, self._play_style)
        text = f"font-size: {10 * scale:.1f}pt;"
        self.title.display.setStyleSheet(f"font-size: {12 * scale:.1f}pt;")
        self.title.setMaximumWidth(round(520 * scale))
        self.meta.setStyleSheet(text)
        theme.style(self.tags_button, self._tags_style)
        for widget in (self.back_button, self.delete_button, self.trim_button,
                       self.export_button, self.share_button):
            widget.setStyleSheet(f"QPushButton {{ {text} padding: {round(7 * scale)}px "
                                 f"{round(14 * scale)}px; }}")
            widget.setIconSize(QSize(round(16 * scale), round(16 * scale)))
        self.time_label.setStyleSheet(text)
        self.time_label.setMinimumWidth(round(110 * scale))
        self.volume_button.set_size(round(18 * scale))
        self.volume.setFixedWidth(round(120 * scale))
        self.volume_readout.setStyleSheet(text)
        self.volume_readout.setFixedWidth(round(44 * scale))
        self._update_estimate()
        for widget in self.video_labels:
            widget.setStyleSheet(text)
        self.timeline.set_scale(scale)
        self.mixer.setFixedWidth(round(PANEL_W * scale))
        self.mixer_column.setContentsMargins(0, self.timeline.ruler_h + LANE_GAP, 0, 0)
        self.video_row.setFixedHeight(self.timeline.lane_h)
        for row in self.rows:
            row.set_scale(scale)
        self.mixer.setFixedHeight(self.timeline.height())

    def _tags_style(self) -> str:
        return (f"QPushButton {{ background: {theme.CARD_BG}; border-radius: 8px; "
                f"padding: {round(5 * self.scale)}px {round(12 * self.scale)}px; "
                f"font-size: {10 * self.scale:.1f}pt; color: {theme.TEXT_MUTED}; }} "
                f"QPushButton:hover {{ color: {theme.TEXT}; }}")

    def _play_style(self) -> str:
        return (f"QToolButton {{ background: {theme.ACCENT_FILL}; border-radius: "
                f"{round(10 * self.scale)}px; padding: {round(7 * self.scale)}px; "
                f"border: 1px solid {theme.ACCENT_FILL_EDGE}; }}"
                f"QToolButton:hover {{ background: {theme.ACCENT_HOVER}; }}")

    def _lanes(self) -> list[tuple[str, bool]]:
        return [(theme.channel_colour(track.channel, position), track.muted)
                for position, track in enumerate(self.tracks)]

    def _meta(self) -> str:
        parts = []
        if self.info.width and self.info.height:
            parts.append(f"{self.info.width}×{self.info.height} @ {round(self.info.fps)} fps")
        if self.clip.date:
            parts.append(fmt.date(self.clip.date))
        return "   ·   ".join(parts)

    def _tag_text(self) -> str:
        game, people = self.state.tags_of(self.clip)
        return "  ·  ".join(part for part in (game, ", ".join(people)) if part) or "Add tags"

    # --- Player ---------------------------------------------------------------

    def _start_player(self) -> None:
        if self._closing or self.player_widget is None:
            return
        player = self.player_widget.player
        self._apply_mix()
        self._apply_playback_volume()
        if self.trim_start > 0:
            try:
                player["start"] = f"{self.trim_start:.3f}"
            except Exception:        # playback just starts at 0
                pass
            self.position = self.trim_start
        player.play(self.clip.path)
        self._poll_timer.start()
        self._update_time()

    def _apply_mix(self) -> None:
        """Set up the mix before playback starts."""
        if self.player_widget is None or self.player_widget.player is None:
            return
        graph = mixing.mpv_graph(self.tracks)
        if graph is None:
            return
        try:
            self.player_widget.player["lavfi-complex"] = graph
            self._write_mix(self.player_widget.player)
        except Exception:            # playback goes on without the mix
            pass

    def _write_mix(self, player) -> None:
        """Give mpv the mix filter at the mixer's gains, unless it has it.

        mpv builds the filter again from this text on every seek, so the
        text must hold the gains that are set; commands sent to the running
        filter go with it.
        """
        mix = mixing.mpv_mix_filter(self.tracks)
        if mix != self._mix_written:
            player["af"] = mix
            self._mix_written = mix

    def _apply_gains(self) -> None:
        """Hand the mixer's gains to the mix, without interrupting playback.

        Writing the filter while playing makes mpv seek, which stalls the
        clip, so a playing mix takes the gains as commands to its volumes and
        the text catches up before the next seek. A paused clip is written at
        once and sought on the spot, which drops the sound mpv mixed ahead
        at the old gains.
        """
        player = self.player_widget.player if self.player_widget else None
        if player is None or not self.tracks:
            return
        try:
            if self.player_widget.paused:
                self._write_mix(player)
                self.seek(self.position)
                return
            for position, track in enumerate(self.tracks):
                player.command("af-command", mixing.MPV_MIX_LABEL, "volume",
                               str(track.gain), mixing.mpv_volume_target(position))
        except Exception:
            # The filter isn't running (mpv is still seeking), or this mpv
            # can't aim a command inside it: writing it costs a short stall.
            try:
                self._write_mix(player)
            except Exception:
                pass

    def _poll(self) -> None:
        if self._closing or self.player_widget is None or self.player_widget.player is None:
            return
        widget = self.player_widget
        position, duration, paused = widget.time_pos, widget.duration, widget.paused
        if not self._resume_after_scrub:
            self.play_button.set_icon("play" if paused else "pause", "ON_ACCENT")
        if duration and not self.duration:
            # ffprobe could not say how long the clip is; mpv can.
            self.duration = duration
            self.trim_end = duration
            self.timeline.set_duration(duration)
            self.timeline.set_trim(self.trim_start, self.trim_end)
            self._start_waves()
        if not self._decoder_logged:
            self._log_decoder()
        if self._seek_sent is not None and time.monotonic() - self._seek_sent > SEEK_TIMEOUT:
            self._seek_done()                # mpv never said; don't wait forever
        busy = self._seek_sent is not None or self._seek_to is not None
        if position is not None and not busy and time.monotonic() > self._suppress_until:
            self.position = position
            self.timeline.set_position(position)
            self._update_time()

    def _log_decoder(self) -> None:
        decoder = self.player_widget.decoder()
        if decoder is None:
            return
        self._decoder_logged = True
        codec, hwdec = decoder
        log.info("Playing %s: %s, %s", os.path.basename(self.clip.path), codec,
                 f"hardware decoding ({hwdec})" if hwdec else "decoded on the CPU")

    def _update_time(self) -> None:
        self.time_label.setText(f"{fmt.duration(self.position)} / {fmt.duration(self.duration)}")

    def toggle_play(self) -> None:
        player = self.player_widget.player if self.player_widget else None
        if player is None:
            return
        paused = self.player_widget.paused
        # Starting from outside the selection is almost never what is wanted.
        if paused and not (self.trim_start <= self.position <= self.trim_end - 0.05):
            self.seek(self.trim_start)
        try:
            self.player_widget.set_paused(not paused)
        except Exception:
            return
        self.play_button.set_icon("pause" if paused else "play", "ON_ACCENT")

    def seek(self, seconds: float) -> None:
        player = self.player_widget.player if self.player_widget else None
        if player is None or not self.duration:
            return
        seconds = max(0.0, min(self.duration, seconds))
        self.position = seconds
        self._suppress_until = time.monotonic() + 0.3
        self.timeline.set_position(seconds)
        self._update_time()
        self._seek_to = seconds
        if self._seek_sent is None:
            self._send_seek()

    def _send_seek(self) -> None:
        """Send mpv the latest seek, without waiting for it.

        mpv starts an exact seek over each time it gets another, and answers
        nothing while it decodes up to the frame: so mpv has one seek at a
        time, and the next goes to wherever the playhead is by then.
        """
        player = self.player_widget.player if self.player_widget else None
        target, self._seek_to = self._seek_to, None
        if player is None or target is None:
            return
        try:
            self._write_mix(player)          # the seek rebuilds the mix from it
            player.command_async("seek", target, "absolute", "exact")
            self._seek_sent = time.monotonic()
        except Exception:
            self._seek_sent = None

    def _seek_done(self) -> None:
        """mpv shows the frame it sought to: send the next seek, if any."""
        self._seek_sent = None
        if self._seek_to is not None and not self._closing:
            self._send_seek()

    def _scrub_started(self) -> None:
        """Hold a playing clip while the playhead is dragged; it plays on from
        wherever the playhead is let go."""
        player = self.player_widget.player if self.player_widget else None
        if player is None or self.player_widget.paused:
            return
        self._resume_after_scrub = True
        self.player_widget.set_paused(True)

    def _scrub_finished(self) -> None:
        resume, self._resume_after_scrub = self._resume_after_scrub, False
        player = self.player_widget.player if self.player_widget else None
        if resume and player is not None and not self._closing:
            self.player_widget.set_paused(False)

    def _frame_step(self, forward: bool) -> None:
        player = self.player_widget.player if self.player_widget else None
        if player is not None:
            try:
                if not forward:
                    self._write_mix(player)      # stepping back is a seek
                player.command("frame-step" if forward else "frame-back-step")
            except Exception:
                pass

    def _toggle_fullscreen(self) -> None:
        window = self.window()
        if window.isFullScreen():
            window.showNormal()
        else:
            window.showFullScreen()

    # --- Mixer and trim ---------------------------------------------------------

    def _mix_changed(self) -> None:
        self._apply_gains()
        self.timeline.set_lanes(self._lanes())
        self._mark_dirty()

    def set_in(self) -> None:
        self.trim_start = min(self.position, self.trim_end - 0.1)
        self._trim_committed()

    def set_out(self) -> None:
        self.trim_end = max(self.position, self.trim_start + 0.1)
        self._trim_committed()

    def reset_trim(self) -> None:
        self.trim_start, self.trim_end = 0.0, self.duration
        self._trim_committed()

    def _trim_dragged(self, start: float, end: float) -> None:
        self.trim_start, self.trim_end = start, end
        self._update_estimate()

    def _trim_committed(self) -> None:
        self.timeline.set_trim(self.trim_start, self.trim_end)
        self._update_estimate()
        self._mark_dirty()

    @property
    def selection(self) -> float:
        return max(0.0, self.trim_end - self.trim_start)

    def _has_trim(self) -> bool:
        return bool(self.duration) and self.selection >= 0.05 and (
            self.trim_start > 0.05 or self.trim_end < self.duration - 0.05)

    def _update_estimate(self) -> None:
        if self.selection < 0.05:
            self.status.setText("The selection is empty.")
            return
        parts = [fmt.duration(self.selection)]
        estimate = copy_estimate(self.info, self.selection)
        if estimate:
            parts.append(f"≈{fmt.size(estimate, 0)}")
        if self.info.summary:
            parts.append(self.info.summary)
        theme.style(self.status, lambda: f"color: {theme.TEXT_MUTED}; "
                                         f"font-size: {10 * self.scale:.1f}pt;")
        self.status.setText("  ·  ".join(parts))

    # --- Waveforms -------------------------------------------------------------

    def _start_waves(self) -> None:
        if self._closing or not self.tracks or not self.duration or self._waves_started:
            return
        self._waves_started = True
        cancel, path, duration = self._waves_cancel, self.clip.path, self.duration
        for lane, track in enumerate(self.tracks):
            workers.run(lambda index=track.index: waveform.peaks(path, index, duration,
                                                                 cancel=cancel),
                        lambda levels, lane=lane: self._wave_ready(lane, levels),
                        lambda _exc: None, executor=self._wave_executor())

    def _wave_executor(self):
        # One at a time: they all read the same file, and the first lane
        # appearing sooner is worth more than all of them together.
        if self._waves_pool is None:
            self._waves_pool = workers.serial_executor("waveforms")
        return self._waves_pool

    def _wave_ready(self, lane: int, levels) -> None:
        if not self._closing and levels:
            self.timeline.set_wave(lane, levels)

    # --- Header actions --------------------------------------------------------

    def _rename(self, text: str) -> None:
        shown = self.state.set_title(self.clip, text)
        self.title.set_text(shown)

    def _edit_tags(self) -> None:
        library = self.context.library
        if library is None:
            return
        game, people = self.state.tags_of(self.clip)
        result = TagDialog.ask(self, self.state.title_of(self.clip), game, people,
                               library.known_games(), library.known_people())
        if result is not None:
            self.state.set_tags(self.clip, *result)
            self.tags_button.setText(self._tag_text())

    # --- Export -----------------------------------------------------------------

    def start_share(self) -> None:
        self.start_export(share=True)

    def start_export(self, share: bool = False) -> None:
        if self.selection < 0.05:
            self.status.setText("The selection is empty.")
            return
        if self.player_widget and self.player_widget.player and \
                not self.player_widget.paused:
            self.toggle_play()
        dialog = ExportDialog(self, self.context, self.clip, self.trim_start, self.trim_end,
                              [*self.tracks], self.info, share)
        dialog.exec()

    # --- Trim to disk -----------------------------------------------------------

    def confirm_trim(self) -> None:
        if self._trim_job is not None:
            return
        if not self._has_trim():
            self.status.setText("Set a start and end first.")
            return
        span = f"{fmt.duration(self.trim_start)}–{fmt.duration(self.trim_end)}"
        choice = ChoiceDialog.ask(
            self, "Trim clip", f"Trim to {span}?",
            "Full quality, every audio track kept. Replace Original moves the old file "
            "to the Trash.",
            [("Save as Copy", "copy", ""), ("Replace Original", "replace", "primary")])
        if choice is not None:
            self._start_trim(choice)

    def _start_trim(self, mode: str) -> None:
        if mode == "copy":
            target = clips_mod.trimmed_copy_path(self.clip.path)
        else:
            target = clips_mod.staging_path(self.clip.path, "vertex-trim")
        self.trim_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.share_button.setEnabled(False)
        self.status.setText("Trimming…")
        start, end, source = self.trim_start, self.trim_end, self.clip.path
        log.info("Trimming %s to %s–%s (%s)", source,
                 f"{start:.1f} s" if start is not None else "start",
                 f"{end:.1f} s" if end is not None else "end",
                 "as a copy" if mode == "copy" else "replacing it")
        self._trim_job = (mode, target)
        workers.run(lambda: trim.trim(source, target, start, end),
                    lambda size: self._trim_done(mode, target, size),
                    self._trim_failed)

    def _trim_done(self, mode: str, target: str, size: int) -> None:
        self._trim_job = None
        if self._closing:
            if mode == "replace":
                _remove(target)       # the swap is never going to happen now
            return
        self.trim_button.setEnabled(True)
        self.export_button.setEnabled(True)
        self.share_button.setEnabled(True)
        if mode == "copy":
            log.info("Saved the trim as %s", target)
        if mode == "copy" and self.context.library is not None:
            self.context.library.copy_edits(self.clip.name, os.path.basename(target),
                                            title_suffix=" (trimmed)")
            self.status.setText(f"Saved {os.path.basename(target)} · {fmt.size(size)}")
            theme.style(self.status, lambda: f"color: {theme.OK};")
        self.trimmed.emit(self.clip, mode, target)

    def _trim_failed(self, exc: BaseException) -> None:
        _mode, target = self._trim_job or ("", "")
        self._trim_job = None
        log.error("Couldn't trim %s: %s", self.clip.path, exc)
        _remove(target)
        if self._closing:
            return
        self.trim_button.setEnabled(True)
        self.export_button.setEnabled(True)
        self.share_button.setEnabled(True)
        self.status.setText(str(exc))
        theme.style(self.status, lambda: f"color: {theme.DANGER};")

    # --- Keyboard -----------------------------------------------------------------

    def keyPressEvent(self, event):
        key = event.key()
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if key == Qt.Key.Key_Space:
            self.toggle_play()
        elif key == Qt.Key.Key_Left:
            self.seek(self.position - (1.0 if shift else SEEK_STEP))
        elif key == Qt.Key.Key_Right:
            self.seek(self.position + (1.0 if shift else SEEK_STEP))
        elif key == Qt.Key.Key_Comma:
            self._frame_step(False)
        elif key == Qt.Key.Key_Period:
            self._frame_step(True)
        elif key == Qt.Key.Key_I:
            self.set_in()
        elif key == Qt.Key.Key_O:
            self.set_out()
        elif key == Qt.Key.Key_PageUp:
            if self.previous_button.isEnabled():
                self.step.emit(-1)
        elif key == Qt.Key.Key_PageDown:
            if self.next_button.isEnabled():
                self.step.emit(1)
        elif key == Qt.Key.Key_Home:
            self.seek(self.trim_start)
        elif key == Qt.Key.Key_End:
            self.seek(self.trim_end)
        elif key == Qt.Key.Key_Escape:
            if self.window().isFullScreen():
                self.window().showNormal()
            else:
                self.back.emit()
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def set_neighbours(self, previous: bool, following: bool) -> None:
        """Whether there is a clip before and after this one to step to."""
        self.previous_button.setEnabled(previous)
        self.next_button.setEnabled(following)

    # --- Teardown ---------------------------------------------------------------

    def close_editor(self) -> None:
        """Stop playback and background work. Must run before deletion."""
        if self._closing:
            return
        self._closing = True
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._save()
        self._poll_timer.stop()
        self._waves_cancel.set()
        if self._waves_pool is not None:
            self._waves_pool.shutdown(wait=False, cancel_futures=True)
        if self.player_widget is not None:
            self.player_widget.shutdown()


def _remove(path: str) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass
