# Home control with an ESP32

The app's **Home** tab and Raya's voice ("turn on Light 2", "switch everything off", "what's on?") switch
nine things: a fan, 3 lights, 3 switches and 2 charging ports. All are on or off; fan speed needs a
different module than a relay.

## Safety first

The relays switch mains electricity, which can kill. Have an electrician do the mains side, keep the
relay board in a closed box, and test everything with nothing connected to the relays first. Use relays and
wiring rated for the load. A fan or a phone charger is fine on a common 10 A relay. Don't put heaters,
geysers, irons or an AC on this.

## Wiring

An ESP32 DevKit and relay boards with 9 channels in all (for example 8 + 1). Relay boards need their own
5 V supply, with its ground joined to the ESP32's.

| Thing | ESP32 pin | | Thing | ESP32 pin |
|---|---|---|---|---|
| Fan | 32 | | Switch 1 | 19 |
| Light 1 | 16 | | Switch 2 | 23 |
| Light 2 | 17 | | Switch 3 | 25 |
| Light 3 | 18 | | Charging 1 | 26 |
| | | | Charging 2 | 27 |

Pins 21 and 22 stay free for a screen or sensor. On a WROVER board 16 and 17 are taken: change those two in
the program.

## Set it up

1. In this folder on the Mac, run `python tools/home_board_setup.py`. It makes
   `firmware/raya_home/secrets.h` with a secret only Raya and your board know.
2. Open that file and type your Wi-Fi name and password (2.4 GHz; the ESP32 can't use 5 GHz). Git ignores the
   file. Don't share it.
3. In Arduino IDE, install the **esp32** boards by Espressif, and the libraries **WebSockets** by Markus
   Sattler and **ArduinoJson** by Benoit Blanchon.
4. Open `firmware/raya_home/raya_home.ino`, pick **ESP32 Dev Module** and your port, and press Upload.
5. Restart Raya. If the Mac asks whether Python may accept incoming connections, allow it.
   The Serial Monitor (115200) says "Connected to Raya" and the Home tab's switches come alive.

If a relay is on when the app says off, change `RELAY_ON_IS_LOW` to `false` and upload again.

## How it behaves

- The app shows what the board reported, not what you tapped. If the board doesn't answer in 3 seconds the
  switch goes back and says so.
- Nothing is kept for later. If the board is offline the tap is refused, so nothing comes on by surprise.
- After a power cut everything starts off. If only the Wi-Fi drops, things stay as they are.
- A normal wall switch wired in front of a relay still cuts the power, and the app can't see that.

## Who can switch things

The board calls Raya; nothing connects in to the board. Both prove they know the secret without sending it.
At home the commands themselves aren't encrypted, so someone already on your Wi-Fi with the right tools could
interfere. On your server the line is encrypted.

## With the laptop off, from anywhere

A small copy of the Home tab runs on your own free Oracle Cloud server. The ESP32 connects to it instead of the
Mac, and the phone opens it over any network. The server holds only the switches: nothing on it can reach the
Mac. Raya's voice and her own Home tab keep working; she asks the server to do the switching.

**1. Oracle account.** Sign up at [oracle.com/cloud/free](https://www.oracle.com/cloud/free/). It asks for a phone
number and a card, which isn't charged unless you upgrade. Pick the **home region** nearest you with care: it
can't be changed, and free servers exist only there.

**2. This Mac's key.** Run `python tools/home_cloud_setup.py --ssh-key` and copy the line it shows.

**3. The server.** In Oracle's console: **Compute > Instances > Create instance**.
- Image: **Canonical Ubuntu 24.04** or newer. Shape: **VM.Standard.E2.1.Micro** (marked Always Free-eligible).
- Networking: let it make a new network, and turn on **Assign a public IPv4 address**.
- SSH keys: **Paste public key**, and paste the line from step 2.
- When it's running, note its **public IP address**.

**4. Let the phone in.** Open the server's **subnet**, then its **security list**, and add two ingress rules: source
`0.0.0.0/0`, protocol TCP, destination port `80`; and the same for `443`.

**5. A name for it.** At [duckdns.org](https://www.duckdns.org) sign in, make a name, and set its address to the
server's public IP. Certificates are listed publicly, so choose a name that says nothing about you.

**6. Install.** With your own address and name:

```bash
python tools/home_cloud_setup.py --server 203.0.113.7 --name raya-example.duckdns.org
```

It installs everything over the encrypted SSH line, checks the address from outside, and shows a code. Point the
phone's camera at it, open the link in Chrome, then Chrome's menu, **Add to Home screen**.

**7. The ESP32.** Check the Wi-Fi name and password in `secrets.h`, upload the program again, and restart Raya.

- **Another phone:** `--phone` shows the code again. Whoever scans it can switch your things.
- **Lost a phone:** `--new-phone-key` disconnects every phone; then scan the new code on yours.
- **Update it:** run the tool with nothing after it. **Back to the Mac:** `--off`, then upload the program again.
- **Oracle may take back an idle free server.** Its rule is under 20% processor and network use over 7 days, and
  this one will always be that idle. Oracle's pages don't say that upgrading the account prevents it. If it
  happens, start the server again in the console, or make a new one, point the same name at it and repeat step 6.
  The ESP32 doesn't need changing; the names you gave the switches do need typing again on a new server.
- The house still needs power and internet. After a power cut everything starts off.
