"""Step 5: output/script.json -> output/voice/narration.mp3 + words.json (Piper, deep male voice).
- a longer pause before sentences that hold a big number (the reveals)
- a spoken follow line is added at the very end (words flagged "cta" so the video can treat them separately)"""
import json
import os
import re
import subprocess
import sys

VOICE = os.environ.get("VOICE") or "en_US-joe-medium"
CTA = os.environ.get("CTA_TEXT", "Follow for more weird science facts.").strip()
PY = ".venv/bin/python3"
GAP = 0.18        # normal pause between sentences
PAUSE = 0.55      # pause before a reveal and before the follow line
REVEAL = re.compile(r"\d|\b(thousand|million|billion|trillion|percent|hundred|twice|double|triple|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|three|four|five|six|seven|eight|nine|ten)\b", re.I)
log = []


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def dur(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path])
    return float(r.stdout.strip())


def fail(msg):
    log.append(msg)
    open("output/voice/voice-status.txt", "w").write("\n".join(log) + "\n")
    print("\n".join(log))
    sys.exit(1)


os.makedirs("voices", exist_ok=True)
os.makedirs("work", exist_ok=True)
os.makedirs("output/voice", exist_ok=True)

# slightly lower the pitch (keeps tempo), add low-end weight, level the volume
DEEP = ("asetrate=20727,aresample=44100,atempo=1.0638,"
        "equalizer=f=110:t=h:width=120:g=3,loudnorm=I=-16:TP=-1.5:LRA=11")

data = json.load(open("output/script.json"))
text = data["narration"].strip()
sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
n_script = len(sentences)
if CTA:
    sentences.append(CTA)

r = run([PY, "-m", "piper.download_voices", VOICE, "--data-dir", "voices"])
if r.returncode != 0:
    fail("DOWNLOAD FAILED %s: %s" % (VOICE, r.stderr.strip()[-300:]))

for i, s in enumerate(sentences):
    out = "work/s%02d.wav" % i
    r = run([PY, "-m", "piper", "-m", VOICE, "--data-dir", "voices", "-f", out], input=s)
    if r.returncode != 0 or not os.path.exists(out):
        fail("SPEAK FAILED on sentence %d: %s" % (i, r.stderr.strip()[-300:]))

rate = run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=sample_rate",
            "-of", "csv=p=0", "work/s00.wav"]).stdout.strip()
for name, length in (("gap", GAP), ("pause", PAUSE)):
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=%s:cl=mono" % rate, "-t", str(length), "work/%s.wav" % name])
durations = [dur("work/s%02d.wav" % i) for i in range(len(sentences))]

# the pause that comes before each sentence
is_reveal = [i > 0 and i < n_script and bool(REVEAL.search(sentences[i])) for i in range(len(sentences))]
is_cta = [i >= n_script for i in range(len(sentences))]
gap_before = [0.0] + [PAUSE if (is_reveal[i] or is_cta[i]) else GAP for i in range(1, len(sentences))]

with open("work/list.txt", "w") as f:
    for i in range(len(sentences)):
        if i > 0:
            f.write("file '%s.wav'\n" % ("pause" if gap_before[i] == PAUSE else "gap"))
        f.write("file 's%02d.wav'\n" % i)
run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "work/list.txt", "-c", "copy", "work/raw.wav"])
raw_total = dur("work/raw.wav")
r = run(["ffmpeg", "-y", "-i", "work/raw.wav", "-af", DEEP, "-ar", "44100", "-ac", "1",
         "-codec:a", "libmp3lame", "-b:a", "128k", "output/voice/narration.mp3"])
if r.returncode != 0:
    fail("FILTER FAILED: %s" % r.stderr.strip()[-400:])
final_total = dur("output/voice/narration.mp3")
scale = final_total / raw_total

# word timings: spread each sentence's time over its words by length
words, t = [], 0.0
for i, s in enumerate(sentences):
    t += gap_before[i]
    ws = s.split()
    weights = [len(w) + 1 for w in ws]
    tot = sum(weights)
    start = t
    for k, (w, wt) in enumerate(zip(ws, weights)):
        end = start + durations[i] * wt / tot
        entry = {"word": w, "start": round(start * scale, 3), "end": round(end * scale, 3)}
        if is_cta[i]:
            entry["cta"] = True
        if is_reveal[i] and k == 0:
            entry["reveal"] = True
        words.append(entry)
        start = end
    t += durations[i]
json.dump(words, open("output/voice/words.json", "w"), indent=1)

log.append("Voice: %s, %d sentences (%d reveals, follow line: %s), %d words, %.1f seconds" % (
    VOICE, len(sentences), sum(is_reveal), "yes" if CTA else "no", len(words), final_total))
if final_total > 59:
    log.append("WARNING: longer than 59 seconds, too long for a Short")
open("output/voice/voice-status.txt", "w").write("\n".join(log) + "\n")
print("\n".join(log))
