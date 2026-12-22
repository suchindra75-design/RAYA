# Raya on your phone and in the cloud

Status: stage 1 is built and worked on a real phone over a cable (22 Dec 2026). It still needs a try over mobile data; setup is in
[phone-remote.md](../phone-remote.md). Stage 2 isn't started. Oracle facts checked 22 Dec 2026.

## The short version

- **Oracle's servers run Linux, so a cloud Raya can't click around your Mac.** WhatsApp, Calendar,
  opening apps and on-screen tasks only work on the Mac itself.
- **The model isn't what gets deployed.** Gemini and NVIDIA already run in their own clouds. What
  would move to Oracle is Raya's program: the part that listens, picks tools and remembers.
- **Do it in two stages.** Stage 1: reach the Raya on your Mac from anywhere. Stage 2: add a small
  always-on Raya on Oracle that answers when the Mac is off and passes Mac jobs on when it's awake.

| | Mac + private link (stage 1) | Oracle only | Both (stage 2) |
|---|---|---|---|
| WhatsApp, e-mail, calls, apps, screen tasks | Yes | No | Yes, when the Mac is awake |
| Search, weather, flights, questions, memory | Yes | Yes | Yes, always |
| Works with the Mac off or asleep | No | Yes | Partly |
| Cost | Free | Free within limits | Free within limits |

## What the phone remote did before stage 1

The phone page (`dashboard/`) already had QR pairing, HTTPS, typed commands, the phone's microphone
and file sharing. What stopped it working away from home:

1. It uses the Mac's home-network address, so it only works on the same Wi-Fi.
2. You have to press Remote Control on the Mac first, and it switches off after 15 minutes unused.
3. Paired phones are forgotten when it stops.
4. Raya's voice plays on the Mac, not on the phone. The phone only shows the text.
5. Approval cards (send, call, delete) show only on the Mac. A "yes" typed on the phone goes to
   Gemini instead of answering the card.
6. The Mac sleeps after a minute idle, and a sleeping Mac can't be reached.

## Stage 1: control the Mac from anywhere

**Link:** Tailscale, a private network between your own devices. Its Personal plan is free for
non-commercial use. Raya never becomes reachable from the public internet, and `tailscale serve`
gives a proper HTTPS address, which phone browsers need before they allow the microphone.
Opening a port on the home router is ruled out: this page can control the whole Mac.

**Changes in Raya:**

1. An "Always available" switch in Settings. The server listens only on the Mac itself, behind
   Tailscale, and doesn't stop after 15 minutes. Off by default.
2. Paired phones survive a restart. Only a hash of each phone's token is stored. Settings can forget
   any phone.
3. Approval cards on the phone, with the full recipient and message, plus Approve and Decline.
   Nothing gets sent without that tap.
4. Raya's voice on the phone while the phone is the one talking.
5. An add-to-home-screen icon, so it opens like an app.
6. Keep the Mac awake while the switch is on and it's plugged in. Closing the lid still sleeps it.

**Done when:** on mobile data with Wi-Fi off, you can speak, hear the answer, approve a test card,
and a phone that isn't paired is refused.

**You need to:** install Tailscale on the Mac and the phone and sign in to both with one account.

## Stage 2: an always-on Raya on Oracle

**First thing on the server: Home control (asked for 22 Dec 2026).** The lights must work with the
laptop off and the phone on any network. This part is small and needs none of the core split below:

1. Run the phone app and `home/hub.py` on the server. Neither needs a window, sound or the Mac.
2. The phone reaches it through Tailscale Serve, as it reaches the Mac now.
3. The ESP32 can't join Tailscale, so it needs one public address. Tailscale Funnel can publish only the
   board's door (`/board`, nothing else exists on that port) with a real certificate and no open ports.
   To check on the day: that Funnel carries the board's connection steadily for days.
4. Move `config/home.json` to the server and run `python tools/home_board_setup.py --host <address> --tls`,
   add the certificate authority to `secrets.h`, and upload the board's program again.
5. The Mac's Raya then has to ask the server to switch things, because the board has one line at a time.

**Done when:** with the Mac shut and the phone on mobile data, Light 1 turns on and the app shows it.

**What Oracle gives free** (its own documentation):

- Ampere A1 (Arm): 2 processors and 12 GB of memory in total. Guides that say 4 and 24 GB are out
  of date; it was halved in June 2026.
- 200 GB of disk and 10 TB of outgoing data a month.

**Catches:**

- Oracle may take back a free server that stays under 20% on processor, network and memory for
  7 days. A personal assistant is mostly idle, so this is a real risk. Everything important must be
  backed up and the server quick to rebuild.
- "Out of host capacity" is common for the free Arm servers. The fix is another availability domain,
  waiting, or a pay-as-you-go account. That account still gets the free allowance but bills
  anything above it, so set a budget alert first.
- Free servers exist only in the home region picked at sign-up.

**Changes in Raya:**

1. Split the core from the window. Today `main.py` can't start without the PyQt window, a sound card
   and the Mac. A server version needs none of them.
2. A cloud tool list: search, news, weather, flights, video lookups, memory, reminders to the phone.
   Leave out the code-running and file tools until they're boxed in.
3. A Mac link: the cloud Raya sends Mac jobs to the Mac over Tailscale. If the Mac is asleep it says
   so. Approvals still happen on the phone.
4. Package it to start by itself and restart after a crash. No ports open to the internet.
5. Its own Gemini key, separate from the Mac's, so either can be cancelled alone.
6. One memory: the server holds the main copy and the Mac syncs to it.

**Done when:** with the Mac shut, the phone can ask for the weather and a web search and hear the
answer; with the Mac awake, "open Calculator" sent from the phone opens it on the Mac.

**You need to:** create the Oracle account yourself, pick the nearest home region, and put the keys
on the server yourself.

## Order

1. Stage 1, items 1–3: reach it, stay paired, approve safely.
2. Stage 1, items 4–6: voice on the phone, home-screen icon, stay awake.
3. Use it for a week, then decide how much "Mac is off" matters.
4. Stage 2, item 1, then the rest.

## Sources

- [Oracle: Always Free Resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
- [InfoQ: Oracle halves the free Ampere A1 limits](https://www.infoq.com/news/2026/07/oracle-cloud-free-tier-limits/)
- [Tailscale pricing](https://tailscale.com/pricing/) and [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)
