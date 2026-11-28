# To-Do

One item at a time, top to bottom unless we decide otherwise. New requests
and bugs get the next free number: 94.

---

## Open

### Next

**92.**
**Game names in Settings**
Settings › Import and setup › Game names said renamed games are tagged the
new way, but it only listed renames done in the library and had no way to
add one. Now "A → B" can be added there, for the clips there are and new
ones (a Sonar app name like "Heroes of the Storm (Retail)" onto "Heroes of
the Storm"). Built on the branch; John to try it.

**93.**
**Tag by file name one app at a time**
Setup asks for the app that recorded most clips, then for another one for
the clips left, one screen each, then shows the games to check. Settings
lists them numbered, Vertex first (its own names and the clips it tagged
recording them), then the apps in that order. Each only tags the clips the
ones above it left without a game, own names included. Built on the same
branch; John to try it.

**87.**
**Wait for OBS when it isn't ready**
Right after OBS starts, or after it was closed and Vertex starts it again, OBS
answers "not ready" (GetProfileList) and Vertex leaves the replay buffer off.
It should wait for OBS and try again.

### To try on Windows

Built on Linux against stand-ins; only a Windows PC proves them.

**66.**
**Record with OBS**
That the replay buffer starts (also right after setup, and with "Start the
replay buffer with Vertex"), saves clips, cuts "save the last 30 seconds",
and records each track at its volume (77–79). Switching recording off closes
an OBS that Vertex started, and only that one.

**69, 72.**
**Folders and the taskbar on the Microsoft Store's Python**
That Cache, State and logs are where OBS and ffmpeg see them (`vertex doctor`
says where each one is), and that the Start menu shortcut and the taskbar
show Vertex's icon, not Python's.

**67, 81, 88.**
**Hotkeys and the full-screen game tag**
Hotkeys come from a low-level keyboard hook now, and the Stream Deck's F24
saves in League in full screen. Left to try: that Win+… and Alt+… hotkeys
don't open Start or a menu when let go and don't reach the game; that a clip
saved in a game, in exclusive and borderless full screen, is tagged with it.

### To try on Linux

**86.**
**The game tag without Sonar**
With Sonar off, a clip saved in a Steam game is tagged with its store name;
one saved in another full-screen game (Lutris, Heroic, native) with its
window title; one saved on the desktop Desktop. Untried: that the desktop
clears XWayland's active window when a Wayland window is in front, and
that Steam names the game in its `reaper` process.

### Importing clips

**75.**
**Check the file-name presets against real clips**
Medal, Moments, ShadowPlay and GPU Screen Recorder are proven; OBS (its
default naming), Game Bar and AMD Adrenalin follow written descriptions of
their names. Game Bar's older names (`Minecraft 5_18_2024 8_32_45 PM.mp4`)
aren't read. Steam and Outplayed have no preset yet. Needs real file names
from those apps, and which app wrote `THE-FINALS2025-02-2816-49-17.mp4`.

## Decided

- One package for Linux and Windows. Sonar and the Stream Deck plugin are
  Linux only; hotkeys in Settings are Windows only. The game tag works
  without Sonar on both.
- Windows' toast over games is a topmost window: it shows over windowed and
  borderless games, not over exclusive full screen (League's "Full Screen"),
  where the sound is the sign. Drawing inside the game, as Discord and GG
  do, is left out: anti-cheat could flag it.
- Imported clips' audio tracks stay as Vertex reads them; no setting to say
  which track is which.
