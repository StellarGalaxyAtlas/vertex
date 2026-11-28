"""The user's game names: a game tagged one way is tagged another, on the
clips there are and on new ones. Added here or by renaming a game in the
library, each with a way to stop using it."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from vertex.core.naming import clean_tag
from vertex.ui import theme
from vertex.ui.dialogs.tags import _completer
from vertex.ui.widgets import IconButton, button, label


class GameNames(QWidget):
    """One row per name: the tag Vertex reads → the tag it writes, Change
    and ✕; under them, a row to add one, or change the one picked. `added`
    carries (from, to), `changed` (the from it had, from, to), `removed`
    the name read, once its row is gone."""

    added = Signal(str, str)
    changed = Signal(str, str, str)
    removed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(6)
        layout.addLayout(self.rows)
        self._rows: list[QFrame] = []
        self._games: list[str] = []
        self._editing = ""                  # the from of the name being changed

        adding = QHBoxLayout()
        adding.setContentsMargins(0, 6, 0, 0)
        adding.setSpacing(10)
        self.old = QLineEdit()
        self.old.setPlaceholderText("Tag now, e.g. Heroes of the Storm (Retail)")
        self.new = QLineEdit()
        self.new.setPlaceholderText("New tag, e.g. Heroes of the Storm")
        arrow = label("→", "Muted")
        self.add_button = button("Add", "primary", on_click=self._add)
        self.cancel = button("Cancel", on_click=self._stop_editing)
        self.cancel.hide()
        for field in (self.old, self.new):
            field.textChanged.connect(self._typed)
            field.returnPressed.connect(self._add)
        adding.addWidget(self.old, 1)
        adding.addWidget(arrow)
        adding.addWidget(self.new, 1)
        adding.addWidget(self.cancel)
        adding.addWidget(self.add_button)
        layout.addLayout(adding)
        self._typed()

    def set_games(self, games: list[str]) -> None:
        """The games in the library, offered as either name is typed."""
        self._games = list(games)
        for field in (self.old, self.new):
            field.setCompleter(_completer(self._games, field))

    def set_names(self, names: dict[str, str]) -> None:
        for row in self._rows:
            row.deleteLater()
        self._rows = []
        for old, new in sorted(names.items(), key=lambda item: item[0].casefold()):
            row = QFrame()
            row.setObjectName("GameNameRow")
            theme.style(row, lambda: (
                f"#GameNameRow {{ background: {theme.CARD_BG}; "
                f"border-radius: {theme.RADIUS_SMALL}px; }}"))
            line = QHBoxLayout(row)
            line.setContentsMargins(12, 6, 6, 6)
            line.setSpacing(10)
            for text, kind in ((old, ""), ("→", "Muted"), (new, "")):
                part = label(text, kind)
                if not kind:
                    part.setStyleSheet("font-weight: 600;")
                line.addWidget(part)
            line.addStretch(1)
            line.addWidget(button("Change", "ghost",
                                  on_click=lambda _c=False, o=old, n=new: self._edit(o, n)))
            remove = IconButton("close", f"Stop tagging {old} as {new}", 12, "TEXT_MUTED")
            remove.clicked.connect(lambda _c=False, name=old: self.removed.emit(name))
            line.addWidget(remove)
            self.rows.addWidget(row)
            self._rows.append(row)

    def _edit(self, old: str, new: str) -> None:
        """Put a name in the fields, to change it."""
        self._editing = old
        self.old.setText(old)
        self.new.setText(new)
        self.add_button.setText("Save")
        self.cancel.show()
        self.new.setFocus()
        self.new.selectAll()

    def _stop_editing(self) -> None:
        self._editing = ""
        self.old.clear()
        self.new.clear()
        self.add_button.setText("Add")
        self.cancel.hide()

    def _typed(self, _text: str = "") -> None:
        old, new = clean_tag(self.old.text()), clean_tag(self.new.text())
        self.add_button.setEnabled(bool(old and new) and old != new)

    def _add(self) -> None:
        old, new = clean_tag(self.old.text()), clean_tag(self.new.text())
        if not old or not new or old == new:
            return
        editing = self._editing
        self._stop_editing()
        if editing:
            self.changed.emit(editing, old, new)
        else:
            self.added.emit(old, new)
