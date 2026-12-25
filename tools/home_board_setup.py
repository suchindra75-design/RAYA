"""Prepare the ESP32's secrets.h. Raya and the board share a random secret; it is never printed.

    python tools/home_board_setup.py                     # Raya on this Mac
    python tools/home_board_setup.py --host raya.example.com --tls

Then type your Wi-Fi name and password into the file, and restart Raya.
"""
import argparse
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from home.hub import BOARD_PORT, Hub      # noqa: E402

OUT = ROOT / "firmware" / "raya_home" / "secrets.h"


def this_computer() -> str:
    """The name other devices on the Wi-Fi can find this computer by."""
    try:
        name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5).stdout.strip()
    except OSError:
        name = ""
    return (name or socket.gethostname().split(".")[0]) + ".local"


def write(out: Path, hub: Hub, host: str, tls: bool) -> bool:
    """Fill in the lines this tool owns; everything typed by hand stays. True if the file is new."""
    new = not out.exists()
    text = (out.with_name("secrets.example.h") if new else out).read_text("utf-8")
    if new:
        text = text.split("\n", 1)[1]                  # the note about it being the example
        text = "// Made by tools/home_board_setup.py. Git ignores this file; don't share it.\n" + text
    for name, value in (("RAYA_SECRET", f'"{hub.ensure_secret()}"'), ("RAYA_HOST", f'"{host}"'),
                        ("RAYA_PORT", 443 if tls else BOARD_PORT), ("RAYA_TLS", int(tls))):
        text, n = re.subn(rf"^(#define {name}\s+).*$", lambda m: f"{m[1]}{value}", text, count=1, flags=re.M)
        if not n:
            text += f"\n#define {name} {value}\n"
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return new


def where(hub: Hub, host: str, tls: bool) -> tuple[str, bool]:
    """Where the board should connect: what was asked for, else the server if Home is online, else this Mac."""
    cloud = hub._read().get("cloud")
    if not host and isinstance(cloud, dict) and str(cloud.get("url", "")).startswith("https://"):
        return cloud["url"].removeprefix("https://"), True
    return host or this_computer(), tls


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--host", default="")
    a.add_argument("--tls", action="store_true")
    a = a.parse_args()
    hub = Hub()
    host, tls = where(hub, a.host, a.tls)
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        sys.exit("That address has characters an address can't have.")
    new = write(OUT, hub, host, tls)
    print(f"{'Made' if new else 'Updated'} {OUT.relative_to(ROOT)}, pointing at {host}.")
    if tls and not a.host:
        print("Home is online, so the ESP32 connects there. To bring it back to this Mac: tools/home_cloud_setup.py --off")
    print("Next: tools/home_wifi.py for your Wi-Fi details, then upload firmware/raya_home/raya_home.ino.")
