"""Prepare YouTube's thumbnail A/B test.

The API can't start one, so this opens the video's Studio page and a folder holding only the
thumbnails to test, then records whether the test was started.
"""
import datetime as dt
import os
import shutil
import subprocess
import sys
import tempfile
from typing import List, Optional

from ytu import package as pk

MAX_THUMBS = 3
PENDING, STARTED, SKIPPED = "pending", "started", "skipped"


def pick(thumbnails: List[str], main: int = 1) -> List[str]:
    """Up to three thumbnails, Nth (1-based) first: YouTube keeps the first if nothing wins."""
    first = thumbnails[main - 1:main]
    return (first + [t for t in thumbnails if t not in first])[:MAX_THUMBS]


def new_record(thumbnails: List[str], main: int = 1) -> Optional[dict]:
    """State entry for a fresh upload, or None when there is nothing to compare."""
    chosen = pick(thumbnails, main)
    return {"status": PENDING, "thumbnails": chosen} if len(chosen) > 1 else None


def command_for(folder: str) -> str:
    number = pk.video_number(os.path.basename(folder))
    return f"./upload {number if number is not None else chr(34) + folder + chr(34)} --ab-test"


def _thumbnails(folder: str, entry: dict, main: Optional[int]) -> List[str]:
    saved = entry.get("ab_test", {}).get("thumbnails", [])
    if main is None and len(saved) > 1 and all(os.path.isfile(t) for t in saved):
        return saved
    try:
        available = pk.load(folder).thumbnails
    except FileNotFoundError:
        return []
    if main is not None and not 1 <= main <= len(available):
        sys.exit(f"--thumbnail {main}: only {len(available)} thumbnails.")
    return pick(available, main or 1)


def _why_not(folder: str, video: Optional[dict]) -> Optional[str]:
    """Reason the test can't start yet, or None when it can."""
    if not video:
        return f"not found on the channel (deleted?). To stop tracking it: {command_for(folder)} --ab-mark skipped"
    status = video.get("status", {})
    if status.get("privacyStatus") != "public":
        when = status.get("publishAt")
        if when:
            local = dt.datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone()
            return f"scheduled, goes public {local:%a %b %-d, %-I:%M %p}"
        return f"still {status.get('privacyStatus', 'not public')}. YouTube only tests public videos"
    if status.get("madeForKids"):
        return "made for kids, which YouTube doesn't allow in A/B tests"
    return None


def _too_small(path: str) -> bool:
    out = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", path],
                         capture_output=True, text=True).stdout
    sizes = [int(w) for w in out.split() if w.isdigit()][-2:]
    return len(sizes) == 2 and (sizes[0] < 1280 or sizes[1] < 720)


def _open(video_id: str, thumbnails: List[str]) -> str:
    """Open Studio and a folder with only these files, numbered in test order."""
    staging = tempfile.mkdtemp(prefix=f"ab_test_{video_id}_")
    for i, path in enumerate(thumbnails, 1):
        shutil.copy2(path, os.path.join(staging, f"{i} - {os.path.basename(path)}"))
    subprocess.run(["open", f"https://studio.youtube.com/video/{video_id}/edit"], check=True)
    subprocess.run(["open", staging], check=True)
    return staging


def mark(state: dict, folder: str, status: str, save):
    entry = state[folder].setdefault("ab_test", {})
    entry["status"] = status
    entry["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    save(state)
    print(f"Thumbnail A/B test marked as {status}.")


def run(yt_api, yt, folders: List[str], load, save, main: Optional[int] = None):
    """Open every video in `folders` that is ready; leave the rest pending."""
    state = load()
    videos = yt_api.get_videos(yt, [state[f]["video_id"] for f in folders])
    interactive = sys.stdin.isatty()
    ready = []
    for folder in folders:
        entry = state[folder]
        name = os.path.basename(folder)
        thumbs = _thumbnails(folder, entry, main)
        reason = _why_not(folder, videos.get(entry["video_id"]))
        if len(thumbs) < 2:
            reason = "needs at least 2 thumbnails in the package"
        if reason:
            print(f"\n{name}\n  Not ready: {reason}")
        else:
            ready.append((folder, thumbs))

    # Without a terminal nobody can answer between videos, so open one at a time.
    for folder, thumbs in ready if interactive else ready[:1]:
        video_id = state[folder]["video_id"]
        print(f"\n{os.path.basename(folder)}")
        for i, path in enumerate(thumbs, 1):
            print(f"  {i}. {os.path.basename(path)}" + ("  (main)" if i == 1 else ""))
        small = [os.path.basename(t) for t in thumbs if _too_small(t)]
        if small:
            print(f"  WARNING: under 1280x720, so YouTube shrinks all of them to 480p: {', '.join(small)}")
        _open(video_id, thumbs)
        print("  Opened YouTube Studio and the thumbnail folder. In Studio, under Thumbnail:\n"
              "  A/B Testing > Thumbnail only > drag in the files > check 1 is first > Done.")
        # Re-read: another upload may have saved while the user was in Studio.
        if interactive:
            answer = input("  Did the test start? [y/N/skip] ").strip().lower()
            if answer in ("y", "yes"):
                mark(load(), folder, STARTED, save)
            elif answer in ("s", "skip"):
                mark(load(), folder, SKIPPED, save)
            else:
                print("  Still pending.")
        else:
            print(f"  When it has started: {command_for(folder)} --ab-mark started")
    if not interactive and len(ready) > 1:
        print("\nAlso ready, one at a time:")
        for folder, _ in ready[1:]:
            print(f"  {command_for(folder)}")
