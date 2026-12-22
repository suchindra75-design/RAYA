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
interfere. On a server the line is encrypted.

**Laptop off, or away from home:** for now Raya on the Mac is the middle, so the Mac must be awake. Moving
that middle to a server is the next step: [the plan](plans/remote-and-cloud.md).
