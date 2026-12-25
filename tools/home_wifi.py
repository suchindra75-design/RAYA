"""Ask for the Wi-Fi name and password and put them in the ESP32's secrets.h.

    python tools/home_wifi.py

The password stays hidden while you type and goes nowhere but that file, which Git ignores.
"""
import getpass
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.home_board_setup import OUT      # noqa: E402


def problem(name: str, password: str) -> str:
    """Why the ESP32 couldn't use these, or nothing. An empty password means an open Wi-Fi."""
    if not 1 <= len(name.encode()) <= 32:
        return "A Wi-Fi name has 1 to 32 characters."
    if password and not 8 <= len(password.encode()) <= 63:
        return "A Wi-Fi password has 8 to 63 characters."
    if any(ord(c) < 32 or ord(c) == 127 for c in name + password):
        return "There's a character in there that can't be typed, maybe from an arrow key."
    return ""


def save(out: Path, name: str, password: str) -> None:
    text = out.read_text("utf-8")
    for key, value in (("WIFI_NAME", name), ("WIFI_PASSWORD", password)):
        quoted = '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("?", "\\?") + '"'
        text, n = re.subn(rf"^(#define {key}\s+).*$", lambda m: m[1] + quoted, text, count=1, flags=re.M)
        if not n:
            text += f"\n#define {key} {quoted}\n"
    tmp = out.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, out)


if __name__ == "__main__":
    if not OUT.exists():
        sys.exit("Run tools/home_cloud_setup.py or tools/home_board_setup.py first.")
    try:
        while True:
            name = input("Wi-Fi name (2.4 GHz, capitals matter): ").strip()
            password = getpass.getpass("Wi-Fi password (nothing shows while you type): ")
            why = problem(name, password)
            if not why and password != getpass.getpass("The same password again: "):
                why = "Those two passwords weren't the same."
            if not why:
                break
            print(why + " Try again.\n")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nNothing was changed.")
    save(OUT, name, password)
    print("Saved. Now plug in the ESP32.")
