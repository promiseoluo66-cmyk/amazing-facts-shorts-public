"""Step 7: voice + footage + captions + music + sound effects -> output/video/final.mp4 (1080x1920, H.264).
- each scene is cut to the time its sentence is spoken, in shots of at most MAX_SHOT seconds with a slow zoom
- white flash and a boom on the first frame, whooshes on scene cuts, booms on big reveals
- music: Kevin MacLeod (Creative Commons Attribution, credited in credits.txt), generated fallback
- captions: sentence case, key words in gold"""
import json
import math
import os
import re
import subprocess
import sys

from footage_policy import validate_footage_entries

W, H, FPS = 1080, 1920, 30
LEAD = 0.08          # a scene's picture starts slightly before its first spoken word
MAX_SHOT = 3.4       # seconds; longer scenes are split into several shots
ZOOM = 0.10          # slow zoom, 10 percent over a shot
MUSIC_VOLUME = 1.0   # raise for louder music, lower for quieter
MUSIC_LUFS = -20
SFX_VOLUME = 0.8
log = []

for d in ("work/clips", "work/scenes", "output/video"):
    os.makedirs(d, exist_ok=True)


def run(cmd, soft=False):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        log.append("COMMAND FAILED: %s\n%s" % (" ".join(cmd[:6]), r.stderr.strip()[-600:]))
        if soft:
            return None
        save_log()
        sys.exit(1)
    return r


def save_log():
    open("output/video/render-status.txt", "w").write("\n".join(log) + "\n")
    print("\n".join(log))


def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path])
    return float(r.stdout.strip())


def probe_soft(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    return float(r.stdout.strip())


entries = json.load(open("output/footage/footage.json"))
try:
    validate_footage_entries(entries)
except ValueError as exc:
    log.append("Refusing to render: %s" % exc)
    save_log()
    sys.exit(1)
all_words = json.load(open("output/voice/words.json"))
script = json.load(open("output/script.json"))
audio = "output/voice/narration.mp3"
if not any(c.get("found") for c in entries):
    log.append("No footage found")
    save_log()
    sys.exit(1)

words = [w for w in all_words if not w.get("cta")]      # the spoken script itself
AUD = probe(audio)
D = AUD + 0.3

# 1. download clips (one per scene that has one)
for i, c in enumerate(entries):
    if not c.get("found"):
        continue
    path = "work/clips/c%d.mp4" % i
    run(["curl", "-sS", "-L", "-m", "300", "-o", path, c["url"]])
    c["path"] = path
    c["real_dur"] = probe(path)
log.append("Downloaded %d clips" % sum(1 for c in entries if c.get("found")))

# 2. scene windows from the narration timing
n = len(entries)
scenes = script.get("scenes")
starts = None
if scenes and len(scenes) == n and words:
    counts = [max(len(s["text"].split()), 1) for s in scenes]
    total, nw = sum(counts), len(words)
    if total != nw:
        log.append("Scene words (%d) differ from timed words (%d); scaling" % (total, nw))
    cum, bounds = 0, []
    for k in range(n):
        bounds.append(min(int(round(cum * nw / float(total))), nw - 1))
        cum += counts[k]
    starts = [0.0] + [max(words[b]["start"] - LEAD, 0.0) for b in bounds[1:]]
if not starts:
    log.append("No scene text; cutting evenly")
    starts = [D * k / float(n) for k in range(n)]
for k in range(1, n):                       # keep every scene at least 1 second and the starts increasing
    starts[k] = max(starts[k], starts[k - 1] + 1.0)
starts = [min(s, D - 0.5 * (n - k)) if k else 0.0 for k, s in enumerate(starts)]
ends = starts[1:] + [D]

# 3. cut each scene into shots of at most MAX_SHOT seconds, each with a slow zoom (in, then out, then in...)
used_count = {}
shot_files = []
shot_no = 0
for s in range(n):
    ci = s
    c = entries[ci]
    sd = max(ends[s] - starts[s], 0.3)
    k = max(1, int(math.ceil(sd / MAX_SHOT)))
    sub = sd / k
    for q in range(k):
        cd = c["real_dur"]
        j = used_count.get(ci, 0)
        used_count[ci] = j + 1
        span = max(cd - sub, 0)
        off = (j * sub * 1.3) % span if span > 0.2 else 0
        loop = ["-stream_loop", "-1"] if cd < sub + 0.1 else []
        if shot_no % 2 == 0:
            wexpr = "trunc(%d*(1+%.3f*t/%.3f)/2)*2" % (W, ZOOM, sub)
        else:
            wexpr = "trunc(%d*(1+%.3f-%.3f*t/%.3f)/2)*2" % (W, ZOOM, ZOOM, sub)
        vf = ("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
              "scale=w='%s':h=-2:eval=frame,crop=%d:%d,fps=%d,setsar=1" % (W, H, W, H, wexpr, W, H, FPS))
        if shot_no == 0:
            vf += ",fade=t=in:st=0:d=0.35:color=white"       # opening flash
        out = "work/scenes/s%03d.mp4" % shot_no
        run(["ffmpeg", "-y", *loop, "-ss", "%.2f" % off, "-i", c["path"], "-t", "%.3f" % sub, "-an",
             "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p", out])
        shot_files.append(out)
        shot_no += 1
    log.append("scene %d: %.1fs-%.1fs  clip %s  %d shot(s)  %s" % (s, starts[s], ends[s], c["id"], k, c.get("term", "")))

with open("work/scenes/list.txt", "w") as f:
    for p in shot_files:
        f.write("file '%s'\n" % os.path.basename(p))
run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "work/scenes/list.txt", "-c", "copy", "work/video.mp4"])
log.append("Cut %d shots (total %.1fs)" % (len(shot_files), D))

# 4. captions: sentence case, 3 words at a time, only key words in gold
KEY = set()
for e in script.get("emphasis", []) or []:
    for tok in re.findall(r"[a-z0-9']+", str(e).lower()):
        if len(tok) > 2:
            KEY.add(tok)


def norm(w):
    return re.sub(r"[^a-z0-9']", "", w.lower())


def is_key(w):
    t = norm(w)
    return t in KEY or any(ch.isdigit() for ch in t)


def ts_fmt(t):
    cs = int(round(t * 100))
    return "%d:%02d:%02d.%02d" % (cs // 360000, (cs // 6000) % 60, (cs // 100) % 60, cs % 100)


groups, cur = [], []
for w in all_words:
    cur.append(w)
    chars = sum(len(x["word"]) + 1 for x in cur)
    if len(cur) == 3 or w["word"][-1] in ".!?,;:" or chars > 22:
        groups.append(cur)
        cur = []
if cur:
    groups.append(cur)

ass = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: %d" % W, "PlayResY: %d" % H, "",
       "[V4+ Styles]",
       "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
       "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
       "MarginR, MarginV, Encoding",
       "Style: Cap,DejaVu Sans,90,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,1,0,1,7,3,2,50,50,640,1",
       "", "[Events]",
       "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
KEYFMT = "{\\c&H00D7FF&\\fscx115\\fscy115\\t(0,150,\\fscx100\\fscy100)}%s{\\c&HFFFFFF&}"
for gi, g in enumerate(groups):
    start = g[0]["start"]
    end = g[-1]["end"] + 0.15
    if gi + 1 < len(groups):
        end = min(end, groups[gi + 1][0]["start"])
    parts = [KEYFMT % x["word"] if is_key(x["word"]) else x["word"] for x in g]
    ass.append("Dialogue: 0,%s,%s,Cap,,0,0,0,,%s" % (ts_fmt(start), ts_fmt(max(end, start + 0.1)), " ".join(parts)))
open("work/captions.ass", "w").write("\n".join(ass) + "\n")
log.append("Captions: %d groups, %d key words" % (len(groups), len(KEY)))

# 5. sound effects: a boom on the first frame, whooshes on scene cuts, booms on big reveals
booms = [0.05]
for w in all_words:
    if w.get("reveal") and not w.get("cta") and all(abs(w["start"] - b) > 2.0 for b in booms) and len(booms) < 4:
        booms.append(max(w["start"] - 0.05, 0.0))
whooshes = [t for t in starts[1:] if all(abs(t - b) > 0.5 for b in booms)]
sfx_ok = False
if run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anoisesrc=d=0.5:c=pink:r=44100:a=0.6",
        "-af", "highpass=f=500,lowpass=f=7000,afade=t=in:d=0.25,afade=t=out:st=0.25:d=0.25,volume=0.5,aformat=channel_layouts=stereo",
        "work/whoosh.wav"], soft=True) and run([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "aevalsrc='0.35*sin(2*PI*70*t)*exp(-3.5*t)+0.28*sin(2*PI*140*t)*exp(-4.5*t)+0.18*sin(2*PI*280*t)*exp(-7*t)':d=1.5:s=44100",
        "-f", "lavfi", "-i", "anoisesrc=d=1.5:c=brown:r=44100:a=0.4",
        "-filter_complex", "[1:a]lowpass=f=1200,afade=t=out:st=0.1:d=1.3[n];[0:a][n]amix=inputs=2:normalize=0,aformat=channel_layouts=stereo[b]",
        "-map", "[b]", "work/boom.wav"], soft=True):
    cmd, fc, labels = ["ffmpeg", "-y"], [], []
    events = [("work/boom.wav", t, 1.0) for t in booms] + [("work/whoosh.wav", t, 0.7) for t in whooshes]
    for k, (path, t, vol) in enumerate(events):
        cmd += ["-i", path]
        ms = int(t * 1000)
        fc.append("[%d:a]adelay=%d|%d,volume=%.2f[e%d]" % (k, ms, ms, vol, k))
        labels.append("[e%d]" % k)
    fc.append("%samix=inputs=%d:normalize=0:dropout_transition=0,atrim=0:%.2f[sfx]" % ("".join(labels), len(events), D))
    if run(cmd + ["-filter_complex", ";".join(fc), "-map", "[sfx]", "-ar", "44100", "-ac", "2", "work/sfx.wav"], soft=True):
        sfx_ok = True
log.append("Sound effects: %s (%d booms, %d whooshes)" % ("made" if sfx_ok else "FAILED, skipped", len(booms), len(whooshes)))

# 6. music: a dark ambient track from Kevin MacLeod (incompetech.com, Creative Commons Attribution, credit is written
# to credits.txt). The first track that downloads is used. If none do, music is generated from scratch instead.
MUSIC_TRACKS = ["Unlight", "Long Note Two", "Nerves", "Spider Eyes"]
MUSIC_HOSTS = ["https://incompetech.com/music/royalty-free/mp3-royaltyfree/",
               "http://aux.incompetech.com/music/royalty-free/mp3-royaltyfree/"]
music_ok, music_credit = False, ""
override = os.environ.get("MUSIC_URL_OVERRIDE")     # only used for testing
candidates = [(override, "Test track")] if override else [
    (host + t.replace(" ", "%20") + ".mp3", t) for t in MUSIC_TRACKS for host in MUSIC_HOSTS]
for url, title in candidates:
    r = subprocess.run(["curl", "-sS", "-L", "-m", "120", "-A", "Mozilla/5.0", "-o", "work/track.mp3",
                        "-w", "%{http_code}", url], capture_output=True, text=True)
    code = r.stdout.strip()
    try:
        ok = (code == "200" or (url.startswith("file://") and r.returncode == 0)) and probe_soft("work/track.mp3") > 20
    except Exception:
        ok = False
    log.append("Music download %s -> %s%s" % (title, code, "" if ok else " (not usable)"))
    if not ok:
        continue
    if run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", "work/track.mp3", "-t", "%.2f" % AUD,
            "-af", "loudnorm=I=%d:TP=-2:LRA=7,afade=t=in:d=2,afade=t=out:st=%.2f:d=2.5" % (MUSIC_LUFS, max(AUD - 2.5, 0)),
            "-ar", "44100", "-ac", "2", "work/music.wav"], soft=True):
        music_ok = True
        music_credit = ('Music: "%s" by Kevin MacLeod (incompetech.com)\n'
                        'Licensed under Creative Commons: By Attribution (https://creativecommons.org/licenses/by/4.0/)\n' % title)
        break

if not music_ok:
    # fallback: dark drone with mid-range tones so phone speakers can play it, plus a slow low pulse
    if run(["ffmpeg", "-y",
            "-f", "lavfi", "-i", "sine=f=110:d=%.2f:sample_rate=44100" % AUD,
            "-f", "lavfi", "-i", "sine=f=164.81:d=%.2f:sample_rate=44100" % AUD,
            "-f", "lavfi", "-i", "sine=f=220:d=%.2f:sample_rate=44100" % AUD,
            "-f", "lavfi", "-i", "sine=f=233.08:d=%.2f:sample_rate=44100" % AUD,
            "-f", "lavfi", "-i", "sine=f=329.63:d=%.2f:sample_rate=44100" % AUD,
            "-f", "lavfi", "-i", "aevalsrc='0.9*sin(2*PI*90*t)*exp(-5*mod(t,1.3))':d=%.2f:s=44100" % AUD,
            "-filter_complex",
            "[0]volume=0.5[a];[1]volume=0.4,tremolo=f=0.15:d=0.5[b];[2]volume=0.5,tremolo=f=0.12:d=0.7[c];"
            "[3]volume=0.35,tremolo=f=0.17:d=0.8[d];[4]volume=0.2,tremolo=f=0.2:d=0.6[e];[5]volume=0.7[p];"
            "[a][b][c][d][e][p]amix=inputs=6:normalize=0,lowpass=f=1500,aecho=0.8:0.6:600|1100:0.3|0.2,"
            "loudnorm=I=%d:TP=-2:LRA=7,afade=t=in:d=2,afade=t=out:st=%.2f:d=2.5[m]" % (MUSIC_LUFS, max(AUD - 2.5, 0)),
            "-map", "[m]", "-ar", "44100", "-ac", "2", "work/music.wav"], soft=True):
        music_ok = True
        music_credit = "Music: generated for this channel (original, no licence needed).\n"
log.append(music_credit.splitlines()[0] if music_ok else "Music: FAILED, voice only")


# 7. final encode: video + captions + voice (+ music that dips under the voice) (+ sound effects)
def encode(crf):
    cmd = ["ffmpeg", "-y", "-i", "work/video.mp4", "-i", audio]
    fc = ["[0:v]subtitles=work/captions.ass[v]"]
    nxt = 2
    if music_ok:
        cmd += ["-i", "work/music.wav"]
        fc.append("[1:a]asplit=2[v1][v2];[%d:a]volume=%.2f[mq];"
                  "[mq][v1]sidechaincompress=threshold=0.04:ratio=2.5:attack=20:release=600[md]" % (nxt, MUSIC_VOLUME))
        mix = ["[v2]", "[md]"]
        nxt += 1
    else:
        mix = ["[1:a]"]
    if sfx_ok:
        cmd += ["-i", "work/sfx.wav"]
        fc.append("[%d:a]volume=%.2f[fx]" % (nxt, SFX_VOLUME))
        mix.append("[fx]")
    if len(mix) > 1:
        fc.append("%samix=inputs=%d:duration=first:normalize=0,alimiter=limit=0.9[a]" % ("".join(mix), len(mix)))
    else:
        fc.append("[1:a]alimiter=limit=0.9[a]")
    run(cmd + ["-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", "output/video/final.mp4"])
    return os.path.getsize("output/video/final.mp4")


size = encode(23)
if size > 48 * 1024 * 1024:   # Telegram bots can send files up to 50 MB
    size = encode(28)
final_dur = probe("output/video/final.mp4")
log.append("Final video: %.1fs, %.1f MB" % (final_dur, size / 1048576.0))

# 8. credits for the description
with open("output/video/credits.txt", "w") as f:
    f.write("%s\n\nFootage from Pixabay:\n" % script.get("title", ""))
    seen = set()
    for c in entries:
        if c.get("found") and c["id"] not in seen:
            seen.add(c["id"])
            f.write("- %s by %s\n" % (c["page_url"], c.get("creator")))
    f.write("\n" + (music_credit or "No music.\n"))
save_log()
