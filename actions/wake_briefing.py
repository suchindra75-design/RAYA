"""
actions/wake_briefing.py — what Raya says when woken with just "okay Raya" /
"hey buddy": a short spoken update on the user's projects and what's going on
on the computer.

Everything is read locally and quickly (each source has a short time limit and
is skipped on error). The result is a compact text note for Gemini to turn into
three or four spoken sentences; nothing is stored.
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

_PROJECT_ROOTS = ["~/Downloads", "~/Documents", "~/Projects", "~/Developer", "~/code", "~/src", "~/Desktop"]
_SKIP_DIRS = {"node_modules", ".venv", "venv", "Library", ".Trash", "__pycache__", ".git"}


def _run(cmd: list[str], timeout: float = 2.0, cwd: str | None = None) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def _git_repos(limit_s: float = 1.5) -> list[Path]:
    """Git repos up to two levels under the usual project folders."""
    t0, found = time.monotonic(), []
    for root in _PROJECT_ROOTS:
        base = Path(os.path.expanduser(root))
        if not base.is_dir():
            continue
        try:
            level1 = [p for p in base.iterdir() if p.is_dir() and p.name not in _SKIP_DIRS and not p.name.startswith(".")]
        except OSError:
            continue
        for p in level1:
            if time.monotonic() - t0 > limit_s:
                return found
            if (p / ".git").exists():
                found.append(p)
                continue
            try:
                for q in p.iterdir():
                    if q.is_dir() and (q / ".git").exists():
                        found.append(q)
            except OSError:
                pass
    return found


def projects(n: int = 3) -> list[str]:
    """The most recently worked-on repos: name, branch, uncommitted changes, last commit."""
    rows = []
    for repo in _git_repos():
        ts = _run(["git", "log", "-1", "--format=%ct|%s"], cwd=str(repo))
        if not ts or "|" not in ts:
            continue
        t, subject = ts.split("|", 1)
        try:
            mtime = max(int(t), int((repo / ".git" / "index").stat().st_mtime))
        except (OSError, ValueError):
            mtime = int(t) if t.isdigit() else 0
        rows.append((mtime, repo, subject))
    rows.sort(key=lambda r: -r[0])
    out = []
    for mtime, repo, subject in rows[:n]:
        branch = _run(["git", "branch", "--show-current"], cwd=str(repo)) or "detached"
        dirty = len([line for line in _run(["git", "status", "--porcelain"], cwd=str(repo)).splitlines() if line])
        ago = _ago(time.time() - mtime)
        out.append(f"{repo.name} (branch {branch}; {dirty} uncommitted change{'s' if dirty != 1 else ''}; "
                   f"last commit “{subject[:60]}”; active {ago})")
    return out


def _ago(sec: float) -> str:
    if sec < 3600:
        return f"{int(sec // 60)} min ago"
    if sec < 86400:
        return f"{int(sec // 3600)} h ago"
    return f"{int(sec // 86400)} days ago"


def running_apps() -> tuple[str, list[str]]:
    if platform.system() != "Darwin":
        return "", []
    try:
        import AppKit
        ws = AppKit.NSWorkspace.sharedWorkspace()
        front = ws.frontmostApplication()
        names = sorted({str(a.localizedName() or "").replace("‎", "")
                        for a in ws.runningApplications() if a.activationPolicy() == 0} - {"", "Python", "Finder"})
        return (str(front.localizedName() or "").replace("‎", "") if front else ""), names
    except Exception:
        return "", []


def claude_sessions(window_s: int = 3600) -> int:
    """How many Claude Code sessions wrote to their transcript in the last hour."""
    base = Path.home() / ".claude" / "projects"
    if not base.is_dir():
        return 0
    now, n = time.time(), 0
    try:
        for proj in base.iterdir():
            for f in proj.glob("*.jsonl"):
                try:
                    if now - f.stat().st_mtime < window_s:
                        n += 1
                except OSError:
                    pass
    except OSError:
        return 0
    return n


def reminders() -> list[str]:
    """Raya's own scheduled reminders (macOS LaunchAgents named …Reminder_YYYYMMDD_HHMMSS)."""
    d = Path.home() / "Library" / "LaunchAgents"
    out = []
    now = datetime.now()
    for p in d.glob("com.raya.reminder.*.plist") if d.is_dir() else []:
        m = re.search(r"_(\d{8})_(\d{4})", p.name)
        if not m:
            continue
        try:
            when = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M")
        except ValueError:
            continue
        if when >= now and (when - now).days < 2:
            out.append(when.strftime("%a %H:%M"))
    return sorted(out)[:3]


_TODAY = """
on run argv
    set startD to current date
    set time of startD to 0
    set endD to startD + 1 * days
    set out to ""
    tell application "Calendar"
        repeat with c in calendars
            try
                repeat with e in (every event of c whose start date ≥ startD and start date < endD)
                    set out to out & (summary of e) & " at " & time string of (start date of e) & linefeed
                end repeat
            end try
        end repeat
    end tell
    return out
end run
"""


def calendar_today() -> list[str]:
    if platform.system() != "Darwin":
        return []
    try:
        from actions.mac.ax import find_running
        if find_running("com.apple.iCal") is None:
            return []          # don't launch Calendar just for a briefing
        from actions.mac.apps import run_applescript
        ok, out = run_applescript(_TODAY, timeout=3)
    except Exception:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()][:4] if ok else []


def build(user_name: str = "", limit_s: float = 2.0) -> str:
    """The note Gemini turns into the spoken wake briefing. The sources are read
    in parallel; any not done within `limit_s` is left out (Calendar can take 3 s)."""
    from concurrent.futures import ThreadPoolExecutor, wait
    now = datetime.now()
    pool = ThreadPoolExecutor(max_workers=5)
    jobs = {name: pool.submit(fn) for name, fn in (("apps", running_apps), ("projects", projects),
                                                   ("claude", claude_sessions), ("calendar", calendar_today),
                                                   ("reminders", reminders))}
    wait(list(jobs.values()), timeout=limit_s)
    pool.shutdown(wait=False, cancel_futures=True)

    def got(name, default):
        f = jobs[name]
        return f.result() if f.done() and not f.exception() else default

    front, apps = got("apps", ("", []))
    lines = [f"Time: {now:%A %d %B, %I:%M %p}."]
    if front:
        lines.append(f"In front: {front}. Open apps: {', '.join(apps[:10])}.")
    prj = got("projects", [])
    if prj:
        lines.append("Recent projects: " + "; ".join(prj) + ".")
    n = got("claude", 0)
    if n:
        lines.append(f"Claude Code sessions active in the last hour: {n}.")
    cal = got("calendar", [])
    if cal:
        lines.append("Today's calendar: " + "; ".join(cal) + ".")
    rem = got("reminders", [])
    if rem:
        lines.append("Upcoming Raya reminders: " + ", ".join(rem) + ".")
    who = f" ({user_name})" if user_name else ""
    return ("[WAKE_BRIEFING] The user just woke you with a wake phrase and nothing else. Greet them"
            f"{who} in one short line, then give a spoken update in two or three short sentences from "
            "these facts: which projects they're in the middle of (name the top one or two and anything "
            "uncommitted), what's open on the computer, and anything coming up today. No lists, no numbers "
            "read out digit by digit. End by asking what they'd like to do. Don't call tools.\n"
            + "\n".join(lines))
