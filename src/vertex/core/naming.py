"""What a clip's file name says: the game it holds and when it was recorded.

Recorders write both into the name, and reading them back is what lets a
library of hundreds of clips sort and group itself without anybody tagging it.
Anything that does not match a known convention comes back empty rather than
guessed at — a wrong tag is worse than no tag.
"""

from __future__ import annotations

import datetime
import os
import re

from vertex.core.name_patterns import NamePattern, Reading

# SteelSeries Moments names a recording "<Game>__<date>__<time>.mp4", writing
# the spaces in a game's name as dashes. The date and time are matched strictly
# so another recorder's naming can never be read as a game. A trim keeps the
# name and adds a suffix — "_trim" from Moments, " (trimmed)" from Vertex.
MOMENTS_FILENAME = re.compile(
    r"^(?P<game>.+?)__\d{4}-\d{2}-\d{2}__\d{2}-\d{2}-\d{2}"
    r"(?:_\w+|[ ]\(trimmed(?:[ ]\d+)?\))?$"
)

# What a capture that isn't a game gets tagged as.
DESKTOP_TAG = "Desktop"

# Recorder names for a capture that is not a game.
CAPTURE_NAMES = {"desktopcapture": DESKTOP_TAG}

# Recorders take the game's registered title, symbols and all ("Overwatch®"),
# which nobody types when tagging by hand.
TRADEMARKS = str.maketrans("", "", "®™©")

# Both recorders stamp the name with when they started recording, differing
# only in how many underscores separate the date from the time:
# GPU Screen Recorder's "Replay_2026-03-28_05-28-25" and Moments'
# "THE-FINALS__2024-06-16__19-45-23".
CLIP_TIMESTAMP = re.compile(r"(\d{4})-(\d{2})-(\d{2})_{1,2}(\d{2})-(\d{2})-(\d{2})")


# What a file name can't hold on one system or another.
_UNSAFE_IN_NAMES = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def moments_name(filename: str, game: str) -> str:
    """`filename` named after `game` the way Moments names clips, keeping the
    date stamp: "Replay_2026-10-20_21-00-00.mp4" and "Heroes of the Storm"
    give "Heroes-of-the-Storm__2026-10-20__21-00-00.mp4", which
    game_from_filename reads back. "" when the name has no stamp to keep."""
    stem, extension = os.path.splitext(filename)
    stamp = CLIP_TIMESTAMP.search(stem)
    word = "-".join(_UNSAFE_IN_NAMES.sub(" ", game).split()).strip(".-")
    if stamp is None or not word:
        return ""
    year, month, day, hour, minute, second = stamp.groups()
    return f"{word}__{year}-{month}-{day}__{hour}-{minute}-{second}{extension}"


def clean_tag(text: object) -> str:
    """Collapse runs of whitespace and trim the ends. Casing is the user's."""
    return " ".join(str(text).split())


def clean_tags(tags) -> list[str]:
    """Clean a list of tags, dropping blanks and case-insensitive duplicates.

    The first spelling wins, so 'Anna' typed before 'anna' keeps the capital.
    """
    seen: set[str] = set()
    cleaned: list[str] = []
    for tag in tags:
        tag = clean_tag(tag)
        if tag and tag.casefold() not in seen:
            seen.add(tag.casefold())
            cleaned.append(tag)
    return cleaned


def game_key(game: str) -> str:
    """Key on which two spellings of one game count as the same tag.

    Case and punctuation are dropped, so a recorder's "R.E.P.O." lands on a
    hand-typed "R.E.P.O" and "THE FINALS" on "The Finals". Words still have to
    match: "Overwatch 2" stays distinct from "Overwatch".
    """
    return re.sub(r"[^a-z0-9]+", "", game.casefold())


# The patterns the user taught Vertex (Settings › Import and setup), tried
# before the conventions above. Set from the settings by the app.
_taught: list[NamePattern] = []


def use_patterns(patterns) -> None:
    _taught[:] = list(patterns)


def taught_patterns() -> list[NamePattern]:
    return list(_taught)


def _read(name: str, patterns, part: str) -> Reading | None:
    """The reading of the first of `patterns` that reads `part` ("game" or
    "when") from `name`: an app only fills in what the ones before it left."""
    for pattern in _taught if patterns is None else patterns:
        reading = pattern.read(name)
        if reading is not None and getattr(reading, part):
            return reading
    return None


# tagger_of: the game in a name Vertex wrote itself.
BUILT_IN = -1

# The names Vertex gives the clips it records: the recorder's
# "Replay_2026-03-28_05-28-25", or once the game is known
# "Heroes-of-the-Storm__2026-03-28__05-28-25" (as Moments names them).
_REPLAY_NAME = re.compile(r"^Replay_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}"
                          r"(?:_\w+|[ ]\(trimmed(?:[ ]\d+)?\))?$")


def own_name(name: str) -> bool:
    """Whether `name` is written the way Vertex (or Moments) names clips:
    read that way before any app's names."""
    stem = os.path.splitext(name)[0]
    return bool(MOMENTS_FILENAME.match(stem) or _REPLAY_NAME.match(stem))


def tagger_of(name: str, patterns) -> int | None:
    """What tags `name` with a game: BUILT_IN when it is a name Vertex wrote
    with the game in it, else the first of `patterns` that reads one (its
    index), or None when nothing does."""
    if MOMENTS_FILENAME.match(os.path.splitext(name)[0]):
        return BUILT_IN
    if own_name(name):
        return None
    for index, pattern in enumerate(patterns):
        reading = pattern.read(name)
        if reading is not None and reading.game:
            return index
    return None


def _tag(game: str) -> str:
    return CAPTURE_NAMES.get(game_key(game)) or clean_tag(game.translate(TRADEMARKS))


def game_from_filename(name: str, patterns=None) -> str:
    """The game a clip's file name says it holds, or "" if the name doesn't say.

    Vertex's own names come first: "THE-FINALS__2024-06-16__19-45-23.mp4" →
    "THE FINALS", and "Replay_…" carries no game at all, so those clips are
    left for the library (the game playing as it was saved) to tag. Other
    names are read with `patterns` (by default the ones taught).
    """
    stem = os.path.splitext(name)[0]
    match = MOMENTS_FILENAME.match(stem)
    if match:
        return _tag(match.group("game").replace("-", " "))
    if own_name(name):
        return ""
    reading = _read(name, patterns, "game")
    return _tag(reading.game) if reading is not None else ""


def recorded_at(name: str, patterns=None) -> float:
    """When a clip's file name says it was recorded, or 0.0 if it doesn't say.

    Read as local time, the clock the recorder wrote it by. The parts go
    through `datetime`, so an impossible date can't come back as a timestamp.
    """
    reading = None if own_name(name) else _read(name, patterns, "when")
    if reading is not None:
        return reading.when
    match = CLIP_TIMESTAMP.search(os.path.splitext(name)[0])
    if not match:
        return 0.0
    try:
        return datetime.datetime(*(int(part) for part in match.groups())).timestamp()
    except ValueError:
        return 0.0   # the right shape, but no real moment — e.g. month 13


# Wine and Proton report a game's process as its .exe; native games and SDL
# sometimes report a binary name with separators instead of spaces.
_APP_SUFFIXES = re.compile(r"\.(exe|x86_64|x86|bin|sh|appimage)$", re.IGNORECASE)

# Processes that play audio on behalf of a game rather than being one.
_NOT_GAMES = frozenset({
    "steam", "steamwebhelper", "wine", "wine64", "wine-preloader", "wine64-preloader",
    "wineserver", "pressure-vessel-wrap", "reaper", "proton", "gamescope",
    "firefox", "chromium", "chrome", "discord", "spotify", "vesktop", "obs",
    "pipewire", "wireplumber", "pulseaudio", "paplay", "pw-play", "mpv",
    "msedge", "brave", "opera", "vlc", "explorer", "vertex",
})


def game_from_app(name: str) -> str:
    """A tag-worthy game name from an audio stream's application name.

    "Overwatch.exe" → "Overwatch", "Deep_Rock_Galactic" → "Deep Rock Galactic".
    Launchers, runtimes and media apps come back "" — they are what is playing
    the sound, not what was played.
    """
    text = clean_tag(_APP_SUFFIXES.sub("", name.strip()))
    if not text or text.casefold() in _NOT_GAMES:
        return ""
    if " " not in text and ("_" in text or "-" in text):
        text = clean_tag(text.replace("_", " ").replace("-", " "))
    return text.translate(TRADEMARKS).strip()


def game_from_window(title: str, program: str) -> str:
    """A tag-worthy game name from a fullscreen window: its title, or its
    program's name when it has none ("HeroesOfTheStorm_x64.exe" → as is).
    A browser, chat or media app filling the screen comes back "": that's
    no game being played."""
    program = re.split(r"[\\/]", program)[-1]      # a Windows path, read anywhere
    if program and not game_from_app(program):
        return ""
    return clean_tag(title.translate(TRADEMARKS)) or game_from_app(program)


def fixed_name(game: str, names: dict[str, str]) -> str:
    """`game` as the user's game names say it should be tagged ("Heroes of
    the Storm(Retail)" → "Heroes of the Storm"), matched as `game_key` does;
    unchanged when no name says otherwise."""
    if not names or not game:
        return game
    return {game_key(old): new for old, new in names.items()}.get(game_key(game), game)


def add_game_name(names: dict[str, str], old: str, new: str) -> dict[str, str]:
    """`names` with `old` tagged as `new` from now on. A name that led to
    `old` leads to `new` instead, and one leading away from `new` is
    dropped, so following a name never goes round in a circle."""
    old, new = clean_tag(old), clean_tag(new)
    if not old or not new or game_key(old) == game_key(new):
        return dict(names)
    kept = {name: (new if game_key(to) == game_key(old) else to)
            for name, to in names.items()
            if game_key(name) not in (game_key(old), game_key(new))}
    kept[old] = new
    return kept
