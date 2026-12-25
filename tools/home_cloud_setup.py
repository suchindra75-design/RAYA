"""Put the Home switches online, so they work with the Mac off. Uses your own free Cloudflare account.

    python tools/home_cloud_setup.py                  # put it online, or update it
    python tools/home_cloud_setup.py --phone          # show the code that connects a phone
    python tools/home_cloud_setup.py --new-phone-key  # disconnect every phone, then connect again
    python tools/home_cloud_setup.py --off            # go back to the ESP32 talking to this Mac

The first run opens Cloudflare in the browser to sign in. Only the switches go online: cloud/ holds
nothing that can reach this Mac. The keys go to Cloudflare as secrets and are never printed.
"""
import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from home.hub import DEFAULT_DEVICES, Hub                                   # noqa: E402
from tools.home_board_setup import OUT, this_computer, write      # noqa: E402

CLOUD, STATIC = ROOT / "cloud", ROOT / "dashboard" / "static"
WRANGLER = "wrangler@4.177.0"                               # the version this was tested with
SHARED = ("raya.css", "home.css", "home.js", "national-park-regular.ttf", "national-park-bold.ttf", "national-park-OFL.txt")


def build(out: Path) -> None:
    """The page's files: its own, plus the ones it shares with the app on the Mac."""
    shutil.rmtree(out, ignore_errors=True)
    (out / "static" / "app").mkdir(parents=True)
    (out / "static" / "img").mkdir()
    for name in ("index.html", "page.js", "page.css", "manifest.webmanifest", "_headers"):
        shutil.copy(CLOUD / name, out / name)
    for name in SHARED:
        shutil.copy(STATIC / name, out / "static" / "app" / name)
    for p in (STATIC / "img").glob("*.png"):
        shutil.copy(p, out / "static" / "img" / p.name)


def address(log: str) -> str:
    """The https address in what Cloudflare's tool wrote down about the upload."""
    found = re.findall(r"https://[a-z0-9-]+\.[a-z0-9-]+\.workers\.dev", log)
    return found[-1] if found else ""


def save_cloud(hub: Hub, cloud: dict | None) -> None:
    d = hub._read()
    d.pop("cloud", None)
    if cloud:
        d["cloud"] = cloud
    tmp = hub._path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, hub._path)


def show_phone_code(cloud: dict) -> None:
    import qrcode
    q = qrcode.QRCode(border=2)
    q.add_data(f"{cloud['url']}/#k={cloud['key']}")
    q.print_ascii(invert=True)
    print("Point your phone's camera at this and open the link in Chrome.")
    print("Anyone who scans it can switch your things, so don't share a picture of it.")


def own_names(hub: Hub) -> dict:
    """What the person renamed on this Mac. The server uses these until something is renamed there."""
    was = {d["id"]: d["name"] for d in DEFAULT_DEVICES}
    return {d["id"]: d["name"] for d in hub.devices if d["name"] != was[d["id"]]}


def wrangler(*args: str, env: dict | None = None, **k) -> subprocess.CompletedProcess:
    return subprocess.run(["npx", "--yes", WRANGLER, *args], cwd=CLOUD,
                          env={**os.environ, "WRANGLER_SEND_METRICS": "false", **(env or {})}, **k)


def sign_in() -> None:
    """Ask only for what this needs. Left to itself, the tool asks for nearly the whole account, billing included."""
    if '"loggedIn":true' in wrangler("whoami", "--json", capture_output=True, text=True).stdout.replace(" ", ""):
        return
    if wrangler("login", "--scopes", "account:read", "user:read", "workers_scripts:write").returncode:
        sys.exit("Not signed in to Cloudflare, so nothing was put online.")


def put_online(hub: Hub, key: str) -> str:
    if not shutil.which("npx"):
        sys.exit("This needs Node.js, from https://nodejs.org.")
    sign_in()
    build(CLOUD / "public")
    with tempfile.TemporaryDirectory() as t:                 # only this user can read it
        keys, log = Path(t) / "secrets.json", Path(t) / "deploy.ndjson"
        keys.write_text(json.dumps({"APP_KEY": key, "BOARD_SECRET": hub.ensure_secret(),
                                    "NAMES": json.dumps(own_names(hub))}), "utf-8")
        if wrangler("deploy", "--secrets-file", str(keys), env={"WRANGLER_OUTPUT_FILE_PATH": str(log)}).returncode:
            sys.exit("Cloudflare didn't accept it; the reason is above. Nothing was changed on this Mac.")
        url = address(log.read_text("utf-8") if log.exists() else "")
    while not re.fullmatch(r"https://[a-z0-9.-]+", url):
        url = input("Paste the https://… address shown above: ").strip().rstrip("/")
    return url


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--phone", action="store_true")
    p.add_argument("--new-phone-key", action="store_true")
    p.add_argument("--off", action="store_true")
    a = p.parse_args()
    hub = Hub()
    cloud = hub._read().get("cloud") or {}
    if a.off:
        save_cloud(hub, None)
        write(OUT, hub, this_computer(), False)
        sys.exit("The ESP32 will talk to this Mac again once you upload its program again and restart Raya.\n"
                 "To take the page offline too, delete raya-home in your Cloudflare dashboard.")
    if a.phone:
        if not cloud:
            sys.exit("Nothing is online yet. Run this without --phone first.")
        show_phone_code(cloud)
        sys.exit()
    key = cloud.get("key") if cloud.get("key") and not a.new_phone_key else secrets.token_urlsafe(32)
    cloud = {"url": put_online(hub, key), "key": key}
    save_cloud(hub, cloud)
    write(OUT, hub, cloud["url"].removeprefix("https://"), True)
    print(f"\nHome is online at {cloud['url']}\n")
    show_phone_code(cloud)
    print("\nStill to do: run tools/home_wifi.py to type your Wi-Fi details,\n"
          "upload firmware/raya_home/raya_home.ino to the ESP32, and restart Raya.\n"
          f"Cloudflare's tool stays signed in on this Mac. To sign it out: npx {WRANGLER} logout")
