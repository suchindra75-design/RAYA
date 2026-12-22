"""Put the Home switches on your own Oracle Cloud server, so they work with the Mac off.

    python tools/home_cloud_setup.py --ssh-key
        makes the key this Mac signs in to the server with, and shows the half you give to Oracle
    python tools/home_cloud_setup.py --server 203.0.113.7 --name raya-example.duckdns.org
        installs it, or updates it (afterwards without --server and --name)
    python tools/home_cloud_setup.py --phone          # show the code that connects a phone
    python tools/home_cloud_setup.py --new-phone-key  # disconnect every phone, then connect again
    python tools/home_cloud_setup.py --off            # go back to the ESP32 talking to this Mac

Every step is in docs/home-control.md. Only the switches go online: what is sent can't reach this Mac.
"""
import argparse
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from home.hub import Hub                                   # noqa: E402
from tools.home_board_setup import OUT, this_computer, write      # noqa: E402

CLOUD, STATIC = ROOT / "cloud", ROOT / "dashboard" / "static"
SSH_KEY = Path.home() / ".ssh" / "raya_home_server"
SHARED = ("raya.css", "home.css", "home.js", "national-park-regular.ttf", "national-park-bold.ttf", "national-park-OFL.txt")


def build(out: Path) -> None:
    """The page's files: its own, plus the ones it shares with the app on the Mac."""
    (out / "static" / "app").mkdir(parents=True)
    (out / "static" / "img").mkdir()
    for name in ("index.html", "page.js", "page.css", "manifest.webmanifest"):
        shutil.copy(CLOUD / name, out / name)
    for name in SHARED:
        shutil.copy(STATIC / name, out / "static" / "app" / name)
    for p in (STATIC / "img").glob("*.png"):
        shutil.copy(p, out / "static" / "img" / p.name)


def bundle(url: str, app_key: str, board_secret: str) -> bytes:
    """Everything the server gets, as one archive. The keys are in it, so it only ever goes through SSH."""
    with tempfile.TemporaryDirectory() as t:
        d = Path(t) / "raya-home"
        (d / "home").mkdir(parents=True)
        for name in ("__init__.py", "hub.py", "server.py"):
            shutil.copy(ROOT / "home" / name, d / "home" / name)
        for name in ("install.sh", "raya-home.service", "requirements.txt"):
            shutil.copy(CLOUD / name, d / name)
        build(d / "page")
        keys = d / "keys.json"
        keys.touch(mode=0o600)
        keys.write_text(json.dumps({"url": url, "app_key": app_key, "board_secret": board_secret}), "utf-8")
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            tar.add(d, "raya-home")
        return out.getvalue()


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


def ssh_key() -> None:
    if not SSH_KEY.exists():
        SSH_KEY.parent.mkdir(mode=0o700, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "raya-home", "-f", str(SSH_KEY)], check=True)
    print("When Oracle asks for SSH keys, choose 'Paste public key' and paste this line:\n")
    print(SSH_KEY.with_name(SSH_KEY.name + ".pub").read_text("utf-8").strip())


def install(server: str, name: str, data: bytes) -> None:
    # Unpacked in a folder only this user can open, and removed again whatever happens.
    remote = ('d=$(mktemp -d) && trap \'rm -rf "$d"\' EXIT && tar -xzf - -C "$d" && '
              f'sudo bash "$d/raya-home/install.sh" {name}')
    r = subprocess.run(["ssh", "-i", str(SSH_KEY), "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=accept-new",
                        "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", f"ubuntu@{server}", remote], input=data)
    if r.returncode == 255:
        sys.exit("Couldn't sign in to the server. Check that it's running, that its address is right and that it got "
                 "the key from --ssh-key.")
    if r.returncode:
        sys.exit("The server didn't finish installing; the reason is above.")


def reachable(url: str, secs: int = 120) -> bool:
    """True once the public address answers with a proper certificate and refuses strangers."""
    import requests
    end = time.monotonic() + secs
    while True:
        try:
            if requests.get(url + "/api/state", timeout=8, allow_redirects=False).status_code == 401:
                return True
        except requests.RequestException:
            pass
        if time.monotonic() > end:
            return False
        time.sleep(4)


def points_to(name: str, server: str) -> bool:
    try:
        return server in {a[4][0] for a in socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)}
    except OSError:
        return False


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--ssh-key", action="store_true")
    p.add_argument("--server", default="", help="the server's public IP address")
    p.add_argument("--name", default="", help="the free name that points to it")
    p.add_argument("--phone", action="store_true")
    p.add_argument("--new-phone-key", action="store_true")
    p.add_argument("--off", action="store_true")
    a = p.parse_args()
    if a.ssh_key:
        sys.exit(ssh_key())
    hub = Hub()
    cloud = hub._read().get("cloud") or {}
    if a.off:
        save_cloud(hub, None)
        write(OUT, hub, this_computer(), False)
        print("The ESP32 will talk to this Mac again once you upload its program again and restart Raya.")
        sys.exit("To take the page offline too, terminate the server in Oracle's console.")
    if a.phone:
        if not cloud.get("up"):
            sys.exit("Nothing is online yet. Set up the server first.")
        sys.exit(show_phone_code(cloud))
    server = a.server or cloud.get("server", "")
    name = (a.name or cloud.get("url", "").removeprefix("https://")).lower().removeprefix("https://").strip("/")
    try:
        ipaddress.IPv4Address(server)
    except ValueError:
        sys.exit("Give the server's public IP address with --server, for example --server 203.0.113.7")
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", name):
        sys.exit("Give the name that points to it with --name, for example --name raya-example.duckdns.org")
    if not SSH_KEY.exists():
        sys.exit("Run this with --ssh-key first.")
    if not points_to(name, server):
        sys.exit(f"{name} doesn't point to {server} yet. Set that where you made the name, wait a minute, and run this again.")
    key = cloud.get("key") if cloud.get("key") and not a.new_phone_key else secrets.token_urlsafe(32)
    cloud = {"url": f"https://{name}", "server": server, "key": key, "up": False}
    install(server, name, bundle(cloud["url"], key, hub.ensure_secret()))
    save_cloud(hub, cloud)                                   # the server has this key now, so remember it either way
    print("Waiting for its certificate…")
    if not reachable(cloud["url"]):
        sys.exit("It's installed, but its address doesn't answer. In Oracle's console, open ports 80 and 443 to "
                 "0.0.0.0/0 in the network's security list, then run this again.")
    save_cloud(hub, {**cloud, "up": True})
    write(OUT, hub, name, True)
    print(f"\nHome is online at {cloud['url']}\n")
    show_phone_code(cloud)
    print(f"\nStill to do: check your Wi-Fi name and password in {OUT.relative_to(ROOT)},\n"
          "upload firmware/raya_home/raya_home.ino to the ESP32, and restart Raya.")
