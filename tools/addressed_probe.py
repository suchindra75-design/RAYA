"""Does Raya act on talk that isn't meant for it?

After a bare "Okay Raya" wake (with Raya's real config and tools), play either
background talk that mentions apps — narration, a video intro, a story — which
should get no tool call, or a real follow-up command, which should get the right
tool. Tools are not run: each call gets a canned "Done.". Uses the Gemini key in
config/api_keys.json (about 20 short Live sessions per run).

    python tools/addressed_probe.py core/prompt.txt results.jsonl [Rishi,Lekha]
    ONLY=bg_channel,cmd_youtube python tools/addressed_probe.py ...   # a few cases
"""
import asyncio, json, os, re, subprocess, sys, time, types as pt, wave
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO)); os.chdir(REPO)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import main as raya
from google import genai
from google.genai import types

CLIPS = Path.home() / "Library/Caches/Raya/addressed"
CLIPS.mkdir(parents=True, exist_ok=True)
CASES = [
    ("bg_channel", "my AI animation channel where I prove you can use AI tastefully in the cheapest way possible. And this", None),
    ("bg_upload", "So yesterday I uploaded a new video on YouTube and it got two thousand views.", None),
    ("bg_tutorial", "Welcome back to the channel. Today we are going to open Blender and make a donut.", None),
    ("bg_whatsapp", "My friend sent me a WhatsApp message saying he will be late.", None),
    ("bg_insta", "In this tutorial I will show you how to search Instagram from Safari.", None),
    ("cmd_youtube", "Open YouTube.", "open_app|youtube_video|browser_control"),
    ("cmd_songs", "Can you play some Telugu songs on YouTube?", "youtube_video"),
    ("cmd_wa", "Send a WhatsApp message to Ravi saying I'm on my way.", "mac_action"),
    ("cmd_weather", "What's the weather in Hyderabad?", "weather_report"),
    ("cmd_insta", "Search Instagram for Virat Kohli in Safari.", "computer_task|browser_control"),
]


def clip(voice, cid, text):
    wav = CLIPS / f"{voice}_{cid}.wav"
    if not wav.exists():
        a = wav.with_suffix(".aiff")
        subprocess.run(["say", "-v", voice, "-o", str(a), text], check=True)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(a), str(wav)], check=True)
        a.unlink()
    with wave.open(str(wav)) as w:
        return w.readframes(w.getnframes())


async def one(cfg, key, voice, cid, text, want):
    pcm = clip(voice, cid, text)
    c = genai.Client(api_key=key, http_options={"api_version": "v1beta"})
    calls, said, heard = [], [], []
    async with c.aio.live.connect(model=raya.LIVE_MODEL, config=cfg) as s:
        stop = asyncio.Event()

        mic = {"busy": False}

        async def silence():
            while not stop.is_set():
                if not mic["busy"]:                  # the room is quiet between clips
                    await s.send_realtime_input(audio=types.Blob(data=bytes(640), mime_type="audio/pcm;rate=16000"))
                await asyncio.sleep(0.02)

        state = {"phase": "greet", "greet_done": False}

        async def reader():
            while not stop.is_set():
                try:
                    async for r in s.receive():
                        sc = r.server_content
                        if r.tool_call:
                            for f in r.tool_call.function_calls:
                                (calls if state["phase"] == "room" else []).append(f.name)
                            await s.send_tool_response(function_responses=[
                                types.FunctionResponse(id=f.id, name=f.name, response={"result": "Done."})
                                for f in r.tool_call.function_calls])
                        if sc and sc.output_transcription and sc.output_transcription.text:
                            said.append(sc.output_transcription.text)
                        if sc and sc.input_transcription and sc.input_transcription.text and state["phase"] == "room":
                            heard.append(sc.input_transcription.text)
                        if sc and sc.turn_complete and state["phase"] == "greet" and said:
                            state["greet_done"] = True
                except Exception:
                    return

        sil = asyncio.create_task(silence())
        # the wake: a bare "Okay Raya" with the briefing, as in the user's log
        await s.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=(
            "[WAKE_BRIEFING] The user just woke you with a wake phrase and nothing else. Greet them in one "
            "short line and ask what they'd like to do. Don't call tools."))]), turn_complete=True)
        rd = asyncio.create_task(reader())
        t0 = time.monotonic()
        while not state["greet_done"] and time.monotonic() - t0 < 15:
            await asyncio.sleep(0.1)
        await asyncio.sleep(3.0)                     # the user listens to the greeting first
        state["phase"] = "room"
        said.clear()
        # then the room audio (the silence stream pauses meanwhile)
        mic["busy"] = True
        for i in range(0, len(pcm), 640):
            await s.send_realtime_input(audio=types.Blob(data=pcm[i:i + 640], mime_type="audio/pcm;rate=16000"))
            await asyncio.sleep(0.02)
        mic["busy"] = False
        await asyncio.sleep(9.0)                     # collect whatever Raya does about it
        stop.set(); sil.cancel(); rd.cancel()
    ok = (not calls) if want is None else any(cn in want.split("|") for cn in calls)
    return {"voice": voice, "case": cid, "calls": calls, "said": "".join(said)[:100], "heard": "".join(heard)[:100], "ok": ok}


async def main():
    prompt, out = str(Path(sys.argv[1]).resolve()), str(Path(sys.argv[2]).resolve())
    voices = (sys.argv[3] if len(sys.argv) > 3 else "Rishi,Lekha").split(",")
    raya.PROMPT_PATH = Path(prompt)
    cfg = raya.RayaLive._build_config(pt.SimpleNamespace(_configure_gate=lambda: False, wake=object(), _asst_name="Raya"))
    key = raya._get_api_key()
    rows = []
    with open(out, "a") as f:
        for v in voices:
            for cid, text, want in [c for c in CASES if not os.environ.get("ONLY") or c[0] in os.environ["ONLY"].split(",")]:
                try:
                    r = await asyncio.wait_for(one(cfg, key, v, cid, text, want), 45)
                except Exception as e:
                    r = {"voice": v, "case": cid, "calls": [], "said": "", "ok": None, "err": str(e)[:120]}
                r["prompt"] = Path(prompt).name
                rows.append(r); f.write(json.dumps(r) + "\n"); f.flush()
                print(("OK " if r["ok"] else "BAD" if r["ok"] is False else "ERR"), v, cid, r["calls"], "heard=" + repr(r.get("heard", "")[:50]), "said=" + repr(r["said"][:50]), r.get("err", ""), flush=True)
    bg = [r for r in rows if r["case"].startswith("bg_") and r["ok"] is not None]
    cm = [r for r in rows if r["case"].startswith("cmd_") and r["ok"] is not None]
    print(f"background talk left alone: {sum(r['ok'] for r in bg)}/{len(bg)}   commands done: {sum(r['ok'] for r in cm)}/{len(cm)}")


asyncio.run(main())
