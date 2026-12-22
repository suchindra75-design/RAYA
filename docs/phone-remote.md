# Raya on your phone, from anywhere

The app has two tabs: **Raya**, to talk and approve things, and **Home**, to switch the fan, lights,
switches and charging ports on your ESP32 ([home-control.md](home-control.md)).

## Set it up once

**On the Mac**

1. Install Tailscale from https://tailscale.com/download, open it and sign in.
2. In Raya, open Settings → Remote and turn on **Always available**.
3. If a button says **Allow HTTPS in Tailscale**, press it and allow it on the page that opens.
   Tailscale's certificates are listed publicly, so your Mac's Tailscale name (not its contents)
   becomes visible. Rename the Mac in Tailscale first if its name is personal.
4. Wait for "Ready. Your phone can reach Raya from anywhere."

**On the phone**

1. Install Tailscale from the App Store or Play Store and sign in with the **same account**. Leave it on.
2. On the Mac, press **Show pairing code**.
3. *Android:* scan the QR code, then use Chrome's menu → Add to Home screen.
   *iPhone:* type the address shown on the Mac into Safari, then Share → Add to Home Screen. Open Raya
   from the new icon and type the 6-character code there. (iPhone keeps the icon's sign-in separate
   from Safari's, so pair inside the icon.)
4. Tap **Talk** and allow the microphone.

**Check it:** turn the phone's Wi-Fi off and ask Raya something.

## Using it

- **Talk** starts a conversation. Pause and she answers on the phone; tap again to finish.
- **Voice here / Voice on Mac** picks where answers to the phone are spoken.
- When something needs approval, the card appears on the phone and the Mac. The first answer counts,
  and no answer means no. If the card changes while you're reading, you have to approve it again.

## What it can't do

- **While the Mac's screen is locked**, Raya can't click or type, so WhatsApp, calls, Gmail and on-screen
  tasks are refused. Questions, search, calendar, notes, music and iMessage don't need the screen.
- **With the lid closed, or on battery once the Mac sleeps**, she can't be reached.
- Raya has to be running on the Mac.

## Who can get in

Only devices signed in to your own Tailscale account can open the page, and each phone must also be
paired. Nothing is opened on your router or the public internet. The Mac keeps only a fingerprint of each
phone's sign-in, and a phone unused for 30 days has to pair again.

**Lost a phone?** Press **Forget all phones** in Settings → Remote, and remove the phone from your
Tailscale account.
