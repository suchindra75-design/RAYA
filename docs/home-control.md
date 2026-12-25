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
2. Run `python tools/home_wifi.py` and type your Wi-Fi name and password (2.4 GHz; the ESP32 can't use
   5 GHz). They go into that file, which Git ignores. Don't share it.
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
interfere. In the cloud the line is encrypted.

## With the laptop off, from anywhere

A small copy of the Home tab runs on Cloudflare (`cloud/`), on your own free account. The ESP32 connects to it
instead of the Mac, and the phone opens it over any network. It holds only the switches: nothing there can
reach the Mac. Raya's voice and her own Home tab keep working; she asks the cloud to do the switching.

1. Make a free account at [cloudflare.com](https://dash.cloudflare.com/sign-up). Install
   [Node.js](https://nodejs.org) if the Mac doesn't have it.
2. Run `python tools/home_cloud_setup.py`. It downloads Cloudflare's own tool, opens the browser for you to sign
   in, puts the page online, and changes the address in `secrets.h`. The first time, Cloudflare asks you to
   pick a name for your address.
3. Point the phone's camera at the code it shows and open the link in Chrome. Then use Chrome's menu,
   **Add to Home screen**.
4. Run `python tools/home_wifi.py` if you haven't yet, upload the ESP32's program again, and restart Raya.

- **Another phone:** `python tools/home_cloud_setup.py --phone` shows the code again. Whoever scans it can switch
  your things.
- **Lost a phone:** `--new-phone-key` disconnects every phone; then scan the new code on yours.
- **Back to the Mac:** `--off`, then upload the program again.
- **Limits:** the free plan allows 100,000 requests a day, far more than this uses. Past a limit it stops
  answering until the next day; the wall switches don't care.
- The house still needs power and internet. After a power cut everything starts off.
