import difflib
import os
import re
import time
import subprocess
import platform
import shutil

try:
    import psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False

_SYSTEM = platform.system()

_APP_ALIASES: dict[str, dict[str, str]] = {

    "chrome":             {"Windows": "chrome",                  "Darwin": "Google Chrome",        "Linux": "google-chrome"},
    "google chrome":      {"Windows": "chrome",                  "Darwin": "Google Chrome",        "Linux": "google-chrome"},
    "firefox":            {"Windows": "firefox",                 "Darwin": "Firefox",              "Linux": "firefox"},
    "edge":               {"Windows": "msedge",                  "Darwin": "Microsoft Edge",       "Linux": "microsoft-edge"},
    "brave":              {"Windows": "brave",                   "Darwin": "Brave Browser",        "Linux": "brave-browser"},
    "safari":             {"Windows": "msedge",                  "Darwin": "Safari",               "Linux": "firefox"},
    "opera":              {"Windows": "opera",                   "Darwin": "Opera",                "Linux": "opera"},
    "whatsapp":           {"Windows": "WhatsApp",                "Darwin": "WhatsApp",             "Linux": "whatsapp"},
    "telegram":           {"Windows": "Telegram",                "Darwin": "Telegram",             "Linux": "telegram"},
    "discord":            {"Windows": "Discord",                 "Darwin": "Discord",              "Linux": "discord"},
    "slack":              {"Windows": "Slack",                   "Darwin": "Slack",                "Linux": "slack"},
    "zoom":               {"Windows": "Zoom",                    "Darwin": "zoom.us",              "Linux": "zoom"},
    "teams":              {"Windows": "msteams",                 "Darwin": "Microsoft Teams",      "Linux": "teams"},
    "skype":              {"Windows": "skype",                   "Darwin": "Skype",                "Linux": "skype"},
    "signal":             {"Windows": "signal",                  "Darwin": "Signal",               "Linux": "signal"},
    "spotify":            {"Windows": "Spotify",                 "Darwin": "Spotify",              "Linux": "spotify"},
    "vlc":                {"Windows": "vlc",                     "Darwin": "VLC",                  "Linux": "vlc"},
    "netflix":            {"Windows": "Netflix",                 "Darwin": "Netflix",              "Linux": "firefox"},
    "vscode":             {"Windows": "code",                    "Darwin": "Visual Studio Code",   "Linux": "code"},
    "visual studio code": {"Windows": "code",                    "Darwin": "Visual Studio Code",   "Linux": "code"},
    "code":               {"Windows": "code",                    "Darwin": "Visual Studio Code",   "Linux": "code"},
    "terminal":           {"Windows": "wt",                      "Darwin": "Terminal",             "Linux": "x-terminal-emulator"},
    "cmd":                {"Windows": "cmd.exe",                 "Darwin": "Terminal",             "Linux": "bash"},
    "powershell":         {"Windows": "powershell.exe",          "Darwin": "Terminal",             "Linux": "bash"},
    "postman":            {"Windows": "Postman",                 "Darwin": "Postman",              "Linux": "postman"},
    "git":                {"Windows": "git-bash",                "Darwin": "Terminal",             "Linux": "bash"},
    "figma":              {"Windows": "Figma",                   "Darwin": "Figma",                "Linux": "figma"},
    "blender":            {"Windows": "blender",                 "Darwin": "Blender",              "Linux": "blender"},
    "word":               {"Windows": "winword",                 "Darwin": "Microsoft Word",       "Linux": "libreoffice --writer"},
    "excel":              {"Windows": "excel",                   "Darwin": "Microsoft Excel",      "Linux": "libreoffice --calc"},
    "powerpoint":         {"Windows": "powerpnt",                "Darwin": "Microsoft PowerPoint", "Linux": "libreoffice --impress"},
    "libreoffice":        {"Windows": "soffice",                 "Darwin": "LibreOffice",          "Linux": "libreoffice"},
    "notepad":            {"Windows": "notepad.exe",             "Darwin": "TextEdit",             "Linux": "gedit"},
    "textedit":           {"Windows": "notepad.exe",             "Darwin": "TextEdit",             "Linux": "gedit"},
    "explorer":           {"Windows": "explorer.exe",            "Darwin": "Finder",               "Linux": "nautilus"},
    "file explorer":      {"Windows": "explorer.exe",            "Darwin": "Finder",               "Linux": "nautilus"},
    "finder":             {"Windows": "explorer.exe",            "Darwin": "Finder",               "Linux": "nautilus"},
    "task manager":       {"Windows": "taskmgr.exe",             "Darwin": "Activity Monitor",     "Linux": "gnome-system-monitor"},
    "settings":           {"Windows": "ms-settings:",            "Darwin": "System Preferences",   "Linux": "gnome-control-center"},
    "calculator":         {"Windows": "calc.exe",                "Darwin": "Calculator",           "Linux": "gnome-calculator"},
    "paint":              {"Windows": "mspaint.exe",             "Darwin": "Preview",              "Linux": "gimp"},
    "instagram":          {"Windows": "Instagram",               "Darwin": "Instagram",            "Linux": "firefox"},
    "tiktok":             {"Windows": "TikTok",                  "Darwin": "TikTok",               "Linux": "firefox"},
    "notion":             {"Windows": "Notion",                  "Darwin": "Notion",               "Linux": "notion"},
    "obsidian":           {"Windows": "Obsidian",                "Darwin": "Obsidian",             "Linux": "obsidian"},
    "capcut":             {"Windows": "CapCut",                  "Darwin": "CapCut",               "Linux": "capcut"},
    "steam":              {"Windows": "steam",                   "Darwin": "Steam",                "Linux": "steam"},
    "epic":               {"Windows": "EpicGamesLauncher",       "Darwin": "Epic Games Launcher",  "Linux": "legendary"},
    "epic games":         {"Windows": "EpicGamesLauncher",       "Darwin": "Epic Games Launcher",  "Linux": "legendary"},
}


def _normalize(raw: str) -> str:
    key = raw.lower().strip()

    if key in _APP_ALIASES:
        return _APP_ALIASES[key].get(_SYSTEM, raw)

    # whole words only: "edge" must not match "knowledge", nor "git" "digital"
    words = set(re.findall(r"[a-z0-9]+", key))
    for alias_key, os_map in _APP_ALIASES.items():
        if set(alias_key.split()) <= words:
            return os_map.get(_SYSTEM, raw)

    return raw


# How speech recognition tends to spell app names (heard → real name). Used
# only when the real app is installed.
_SOUNDS_LIKE = {
    "cloud": "Claude", "claw": "Claude", "clod": "Claude", "clawed": "Claude", "claud": "Claude",
    "cloude": "Claude", "cloth": "Claude", "claude ai": "Claude", "cloud ai": "Claude", "clot": "Claude",
    "whats app": "WhatsApp", "what's app": "WhatsApp", "what sap": "WhatsApp", "watts app": "WhatsApp",
    "whatsapp desktop": "WhatsApp",
    "face time": "FaceTime", "imessage": "Messages", "i message": "Messages", "message": "Messages",
    "settings": "System Settings", "system preferences": "System Settings", "preferences": "System Settings",
    "chrome": "Google Chrome", "google": "Google Chrome",
    "x code": "Xcode", "ex code": "Xcode", "codecs": "Codex", "open code": "OpenCode",
    "voice memos": "VoiceMemos", "find my": "FindMy", "calender": "Calendar", "note": "Notes",
    "photo": "Photos", "music app": "Music", "apple music": "Music", "app store": "App Store",
}

# Things people "open" that are websites when no app of that name is installed.
WEB_APPS = {
    "gmail": "https://mail.google.com", "google mail": "https://mail.google.com",
    "instagram": "https://www.instagram.com", "insta": "https://www.instagram.com",
    "youtube": "https://www.youtube.com", "facebook": "https://www.facebook.com",
    "twitter": "https://x.com", "x": "https://x.com", "linkedin": "https://www.linkedin.com",
    "netflix": "https://www.netflix.com", "chatgpt": "https://chatgpt.com", "chat gpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com", "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com", "google docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com", "google calendar": "https://calendar.google.com",
    "google maps": "https://maps.google.com", "amazon": "https://www.amazon.in", "flipkart": "https://www.flipkart.com",
    "github": "https://github.com", "reddit": "https://www.reddit.com", "telegram": "https://web.telegram.org",
    "discord": "https://discord.com/app", "notion": "https://www.notion.so", "figma": "https://www.figma.com",
    "canva": "https://www.canva.com", "hotstar": "https://www.hotstar.com", "prime video": "https://www.primevideo.com",
    "spotify web": "https://open.spotify.com", "whatsapp web": "https://web.whatsapp.com",
}


def web_app_url(raw: str) -> str | None:
    key = re.sub(r"\s+(app|website|site|web)$", "", raw.lower().strip()).strip()
    return WEB_APPS.get(key)


_MAC_APP_DIRS = ["/Applications", "/System/Applications", "/System/Applications/Utilities",
                 "~/Applications", "/Applications/Utilities"]
_mac_apps_cache: tuple[float, dict[str, str]] = (0.0, {})


def _installed_mac_apps() -> dict[str, str]:
    """lower-case name → real app name, for every .app in the usual folders (cached 60 s)."""
    global _mac_apps_cache
    t, apps = _mac_apps_cache
    if apps and time.monotonic() - t < 60:
        return apps
    apps = {}
    for d in _MAC_APP_DIRS:
        try:
            for name in os.listdir(os.path.expanduser(d)):
                if name.endswith(".app"):
                    apps.setdefault(name[:-4].lower(), name[:-4])
        except OSError:
            pass
    _mac_apps_cache = (time.monotonic(), apps)
    return apps


def resolve_mac_app(raw: str, apps: dict[str, str] | None = None) -> str | None:
    """The installed app the user most likely means, or None.

    Tries the exact name, the alias tables, a name that starts with or contains
    the words heard, then a close spelling ("Calender" → Calendar)."""
    apps = _installed_mac_apps() if apps is None else apps
    key = re.sub(r"\s+", " ", raw.lower().strip().removesuffix(".app")).strip()
    key = re.sub(r"^(the|my)\s+", "", key)
    key = re.sub(r"\s+(app|application)$", "", key) or key
    if not key:
        return None
    if key in apps:
        return apps[key]
    if key in WEB_APPS:
        return None                      # a website (Gmail, Instagram…) unless an app has its exact name
    for cand in (_SOUNDS_LIKE.get(key), _APP_ALIASES.get(key, {}).get("Darwin")):
        if cand and cand.lower() in apps:
            return apps[cand.lower()]
    nospace = key.replace(" ", "")
    for low, real in apps.items():
        if low.replace(" ", "") == nospace:
            return real
    starts = [real for low, real in apps.items() if low.startswith(key + " ") or low.startswith(key)]
    if len(key) >= 3 and starts:
        return min(starts, key=len)
    words = [real for low, real in apps.items() if key in low.split()]
    if words:
        return min(words, key=len)
    close = difflib.get_close_matches(key, list(apps), n=1, cutoff=0.8)
    return apps[close[0]] if close else None

def _launch_windows(app_name: str) -> bool:

    if shutil.which(app_name) or shutil.which(app_name.split(".")[0]):
        try:
            subprocess.Popen(
                app_name,
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(1.5)
            return True
        except Exception as e:
            print(f"[open_app] subprocess failed: {e}")

    if ":" in app_name:
        try:
            subprocess.Popen(f"start {app_name}", shell=True)
            time.sleep(1.0)
            return True
        except Exception:
            pass

    try:
        import pyautogui
        pyautogui.PAUSE = 0.1
        pyautogui.press("win")
        time.sleep(0.7)
        pyautogui.write(app_name, interval=0.05)
        time.sleep(0.9)
        pyautogui.press("enter")
        time.sleep(2.5)
        return True
    except Exception as e:
        print(f"[open_app] Start Menu search failed: {e}")

    return False


def _launch_macos(app_name: str) -> bool:

    try:
        result = subprocess.run(
            ["open", "-a", app_name],
            capture_output=True, timeout=8
        )
        if result.returncode == 0:
            time.sleep(1.0)
            return True
    except Exception:
        pass

    try:
        result = subprocess.run(
            ["open", "-a", f"{app_name}.app"],
            capture_output=True, timeout=8
        )
        if result.returncode == 0:
            time.sleep(1.0)
            return True
    except Exception:
        pass

    binary = shutil.which(app_name) or shutil.which(app_name.lower())
    if binary:
        try:
            subprocess.Popen(
                [binary],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            time.sleep(1.0)
            return True
        except Exception:
            pass

    try:
        import pyautogui
        pyautogui.hotkey("command", "space")
        time.sleep(0.6)
        pyautogui.write(app_name, interval=0.05)
        time.sleep(0.8)
        pyautogui.press("enter")
        time.sleep(1.5)
        return True
    except Exception as e:
        print(f"[open_app] Spotlight failed: {e}")

    return False


_LINUX_TERMINAL_FALLBACKS = [
    "x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal",
    "xterm", "lxterminal", "mate-terminal", "tilix", "alacritty", "kitty",
]

def _launch_linux(app_name: str) -> bool:

    # terminal emulators: try common ones in order
    if app_name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        for term in _LINUX_TERMINAL_FALLBACKS:
            if shutil.which(term):
                try:
                    subprocess.Popen([term], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    time.sleep(1.0)
                    return True
                except Exception:
                    continue

    binary = (
        shutil.which(app_name) or
        shutil.which(app_name.lower()) or
        shutil.which(app_name.lower().replace(" ", "-")) or
        shutil.which(app_name.lower().replace(" ", "_"))
    )
    if binary:
        try:
            subprocess.Popen(
                [binary],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            time.sleep(1.0)
            return True
        except Exception:
            pass

    try:
        subprocess.run(
            ["xdg-open", app_name],
            capture_output=True, timeout=5
        )
        return True
    except Exception:
        pass

    for desktop_name in [
        app_name.lower(),
        app_name.lower().replace(" ", "-"),
        app_name.lower().replace(" ", ""),
    ]:
        try:
            result = subprocess.run(
                ["gtk-launch", desktop_name],
                capture_output=True, timeout=5
            )
            if result.returncode == 0:
                return True
        except Exception:
            pass

    return False


_OS_LAUNCHERS = {
    "Windows": _launch_windows,
    "Darwin":  _launch_macos,
    "Linux":   _launch_linux,
}

def open_app(
    parameters=None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    app_name = (parameters or {}).get("app_name", "").strip()

    if not app_name:
        return "No application name provided."

    launcher = _OS_LAUNCHERS.get(_SYSTEM)
    if launcher is None:
        return f"Unsupported operating system: {_SYSTEM}"

    if _SYSTEM == "Darwin":
        real = resolve_mac_app(app_name)
        url = web_app_url(app_name) if real is None else None
        if url:
            print(f"[open_app] '{app_name}' is a website here → {url}")
            subprocess.run(["open", url], capture_output=True, timeout=8)
            return f"Opened {app_name} in the browser."
        if real is None:
            print(f"[open_app] No installed app matches '{app_name}'")
            return (f"There's no app called '{app_name}' on this Mac. "
                    "Ask the user which app they meant (it may have been misheard).")
        print(f"[open_app] Launching: '{app_name}' → '{real}' (Darwin)")
        if player:
            player.write_log(f"[open_app] {real}")
        r = subprocess.run(["open", "-a", real], capture_output=True, timeout=8)
        if r.returncode == 0:
            return f"Opened {real}."
        return f"Failed to open {real}: {r.stderr.decode(errors='ignore').strip()[:150]}"

    normalized = _normalize(app_name)
    print(f"[open_app] Launching: '{app_name}' → '{normalized}' ({_SYSTEM})")

    if player:
        player.write_log(f"[open_app] {app_name}")

    try:
        if launcher(normalized):
            return f"Opened {app_name}."
        if normalized.lower() != app_name.lower():
            if launcher(app_name):
                return f"Opened {app_name}."
        return (
            f"Could not confirm that {app_name} launched. "
            f"It may still be loading, or it might not be installed."
        )
    except Exception as e:
        print(f"[open_app] Error: {e}")
        return f"Failed to open {app_name}: {e}"