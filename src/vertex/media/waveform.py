"""Peak levels of one audio stream, for the waveform drawn in each editor lane."""

from __future__ import annotations

import math
import subprocess
import threading

from vertex.media.ffmpeg import BASE
from vertex.platform import NO_WINDOW

PEAK_BUCKETS = 2000
# ffmpeg cuts the audio into frames a quarter of a bucket long (at 48 kHz) and
# reports each one's peak; the frames are then put into buckets by their time.
# The number of frames stays the same however long the clip is.
FRAMES_PER_BUCKET = 4
FRAME_RATE_GUESS = 48000
_KEY = b"lavfi.astats.Overall.Peak_level="


def command(clip_path: str, index: int, frame_samples: int) -> list[str]:
    # The peak is taken at the stream's own rate and over all its channels:
    # resampling cuts off the highs and a mono downmix halves what is panned
    # to one side, and both left loud music drawn as a thin line.
    graph = (f"asetnsamples=n={frame_samples}:p=0,"
             "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=Peak_level,"
             "ametadata=mode=print:key=lavfi.astats.Overall.Peak_level:file=pipe\\\\:1")
    return [*BASE, "-v", "error", "-i", clip_path, "-map", f"0:a:{index}", "-vn", "-sn", "-dn",
            "-af", graph, "-f", "null", "-"]


def peaks(clip_path: str, index: int, duration: float, buckets: int = PEAK_BUCKETS,
          cancel: threading.Event | None = None) -> list[float]:
    """Peak level per time slice of audio stream `index`, as floats 0-1:
    `buckets` of them, each `duration / buckets` long.

    Empty when the stream will not decode or on cancellation: a waveform is
    decoration, and a caller that cannot have one draws a plain lane.

    ffmpeg does the measuring; what comes back is a few lines of text per
    bucket. Blocking; call from a worker thread.
    """
    if duration <= 0 or buckets <= 0:
        return []
    frame_samples = max(1, int(duration * FRAME_RATE_GUESS / buckets / FRAMES_PER_BUCKET))
    try:
        proc = subprocess.Popen(command(clip_path, index, frame_samples),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **NO_WINDOW)
    except OSError:
        return []

    levels: list[float] = []
    bucket = 0
    try:
        for line in proc.stdout:
            if cancel is not None and cancel.is_set():
                return []
            if line.startswith(b"frame:"):
                bucket = _bucket(line, duration, buckets, bucket)
            elif line.startswith(_KEY):
                level = _level(line[len(_KEY):])
                if bucket >= len(levels):
                    # A frame longer than a bucket (a low sample rate) covered
                    # the ones it skipped; before the first frame is silence.
                    fill = levels[-1] if levels else 0.0
                    levels.extend([fill] * (bucket - len(levels)) + [0.0])
                levels[bucket] = max(levels[bucket], level)
        proc.wait(timeout=10)
    except (subprocess.SubprocessError, OSError, ValueError):
        return []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    if proc.returncode != 0 or not levels:
        return []        # no such stream, or a codec this build cannot decode
    # Audio that ends before the clip does is silent for the rest of it.
    return levels + [0.0] * (buckets - len(levels))


def _bucket(line: bytes, duration: float, buckets: int, previous: int) -> int:
    """The bucket a `frame:N pts:P pts_time:T` line's frame starts in."""
    for field in line.split():
        if field.startswith(b"pts_time:"):
            try:
                seconds = float(field[9:])
            except ValueError:
                return previous
            return max(0, min(buckets - 1, int(seconds / duration * buckets)))
    return previous


def _level(value: bytes) -> float:
    """astats' peak in dBFS ("-inf" for silence) as a level 0-1."""
    try:
        db = float(value)
    except ValueError:
        return 0.0
    if math.isnan(db):
        return 0.0
    return min(1.0, 10 ** (db / 20)) if db > -200 else 0.0
