"""Quality gate: looks at the finished video before it is sent. Writes output/quality.json.
1. technical checks with ffmpeg (length, size, audio level, silence)
2. DeepSeek (text) compares each scene's sentence with the tags of its clip
3. Gemini (vision, free key) looks at one frame per scene plus the opening and rates them
Verdict is "pass" or "review". It never deletes anything: a "review" video is still delivered, with the reasons."""
import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

VIDEO = "output/video/final.mp4"
GONKA_URL = "https://hskyauefqcgbvgvxkluj.supabase.co/functions/v1/gonka/chat/completions"
GONKA_MODEL = "deepseek-ai/DeepSeek-V4-Flash-0731"
GEMINI = "https://generativelanguage.googleapis.com/v1beta"
reasons, notes = [], []


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def http_json(url, payload=None, headers=None, timeout=120):
    data = json.dumps(payload).encode() if payload is not None else None
    h = dict(headers or {})
    if payload is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": type(e).__name__}


def first_json(content, opener):
    obj, _ = json.JSONDecoder().raw_decode(content[content.find(opener):])
    return obj


# ---------- 1. technical checks ----------
def technical():
    out = {}
    info = sh(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
               "-of", "json", VIDEO])
    try:
        j = json.loads(info.stdout)
        dur = float(j["format"]["duration"])
        vs = [s for s in j["streams"] if s["codec_type"] == "video"]
        has_audio = any(s["codec_type"] == "audio" for s in j["streams"])
    except Exception:
        reasons.append("The video file could not be read")
        return {"readable": False}
    out.update({"duration": round(dur, 1), "width": vs[0]["width"] if vs else 0, "height": vs[0]["height"] if vs else 0,
                "has_audio": has_audio})
    if dur > 59.5:
        reasons.append("Video is %.0f seconds, too long for a Short (limit 60)" % dur)
    if dur < 15:
        reasons.append("Video is only %.0f seconds" % dur)
    if (out["width"], out["height"]) != (1080, 1920):
        reasons.append("Video size is %dx%d, not 1080x1920" % (out["width"], out["height"]))
    if not has_audio:
        reasons.append("The video has no audio")
        return out
    v = sh(["ffmpeg", "-hide_banner", "-i", VIDEO, "-af", "volumedetect,silencedetect=noise=-45dB:d=2.5", "-f", "null", "-"]).stderr
    m = re.search(r"mean_volume: (-?[\d.]+) dB", v)
    p = re.search(r"max_volume: (-?[\d.]+) dB", v)
    if m and p:
        out["mean_volume_db"], out["max_volume_db"] = float(m.group(1)), float(p.group(1))
        if out["max_volume_db"] > -0.3:
            reasons.append("Audio peaks at %.1f dB, it may be distorted" % out["max_volume_db"])
        if out["mean_volume_db"] < -27:
            reasons.append("Audio is very quiet (average %.0f dB)" % out["mean_volume_db"])
    silences = re.findall(r"silence_duration: ([\d.]+)", v)
    if silences:
        reasons.append("There is a silent gap of %.1f seconds" % max(float(s) for s in silences))
    return out


# ---------- 2. text check: sentence vs clip tags (DeepSeek) ----------
def tag_check(script, entries):
    key = os.environ.get("GONKA_API_KEY", "")
    scenes = script.get("scenes") or []
    if not key or not scenes or len(scenes) != len(entries):
        notes.append("Clip-tag check skipped")
        return None
    lines = []
    for i, (sc, en) in enumerate(zip(scenes, entries), 1):
        tags = ", ".join((en.get("tags") or "no clip").split(",")[:8])
        lines.append("%d. Sentence: %s | Clip tags: %s" % (i, sc.get("text", ""), tags))
    system = ("You review stock-footage choices for a YouTube Short about: %s. For each numbered scene decide whether the clip, "
              "judging only by its tags, plausibly fits the sentence being spoken and the video's subject. Verdicts: \"fits\", "
              "\"weak\" (loosely related or generic), \"wrong\" (a different subject, for example a wind turbine or a forest in a "
              "storm video). Output only a JSON array of {\"n\": number, \"verdict\": one of the three, \"note\": under 10 words}. "
              "Keep your private reasoning short." % script.get("topic_word", script.get("title", "")))
    for attempt in range(3):
        code, resp = http_json(GONKA_URL, {"model": GONKA_MODEL, "max_tokens": 6000, "messages": [
            {"role": "system", "content": system}, {"role": "user", "content": "\n".join(lines)}]},
            {"Authorization": "Bearer " + key})
        if code == 200:
            try:
                items = first_json(resp["choices"][0]["message"]["content"], "[")
                return {int(i["n"]): i for i in items}
            except Exception:
                break
        time.sleep(15)
    notes.append("Clip-tag check could not run")
    return None


# ---------- 3. frame check (Gemini vision) ----------
def scene_times():
    try:
        text = open("output/video/render-status.txt").read()
    except Exception:
        return []
    return [(int(a), float(b), float(c)) for a, b, c in re.findall(r"scene (\d+): ([\d.]+)s-([\d.]+)s", text)]


def extract_frames(times, dur):
    os.makedirs("work/qc", exist_ok=True)
    frames = []
    points = [(0, 0.8)] + [(i + 1, (a + b) / 2.0) for i, a, b in times]
    for label, t in points:
        path = "work/qc/f%02d.jpg" % len(frames)
        r = sh(["ffmpeg", "-y", "-loglevel", "error", "-ss", "%.2f" % min(t, max(dur - 0.3, 0)), "-i", VIDEO,
                "-frames:v", "1", "-vf", "scale=540:960", "-q:v", "4", path])
        if r.returncode == 0 and os.path.exists(path):
            frames.append((label, t, path))
    return frames


def pick_model(key):
    """Ask Google which models this key can use and return the newest stable Flash models first."""
    code, resp = http_json(GEMINI + "/models?pageSize=200", headers={"x-goog-api-key": key}, timeout=60)
    if code != 200:
        return [], "model list answered HTTP %s" % code
    names = [m["name"].split("/")[-1] for m in resp.get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])]
    return rank_models(names), ""


def rank_models(names):
    def ver(n, tail):
        m = re.fullmatch(r"gemini-(\d+(?:\.\d+)?)-" + tail, n)
        return float(m.group(1)) if m else None
    stable = sorted([n for n in names if ver(n, "flash") is not None], key=lambda n: ver(n, "flash"), reverse=True)
    lite = sorted([n for n in names if ver(n, "flash-lite") is not None], key=lambda n: ver(n, "flash-lite"), reverse=True)
    latest = [n for n in names if n == "gemini-flash-latest"]
    chosen = stable[:3] + latest + lite[:2]
    if not chosen:   # last resort: any Flash model that is not an image, audio or experimental one
        chosen = [n for n in names if "flash" in n and not any(x in n for x in ("image", "tts", "live", "audio", "embedding", "exp"))][:3]
    return chosen


def vision_check(script, frames):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        notes.append("Frame check skipped: no GEMINI_API_KEY")
        return None
    models, err = pick_model(key)
    if not models:
        notes.append("Frame check skipped: %s" % (err or "no usable Gemini model"))
        return None
    scenes = script.get("scenes") or []
    parts = [{"text": (
        "You review frames from one vertical YouTube Short about: %s. The frames come in order; frame 1 is the opening, each "
        "later frame is the middle of one scene, labeled with the sentence spoken then. For each frame judge whether the "
        "picture plausibly illustrates that sentence or the video's subject (matches: yes, partly or no), and how striking "
        "it is (striking: 1 to 5, where dark, dramatic, high-energy footage scores high and calm, generic or pretty footage "
        "scores low). Also judge whether frame 1 would stop a viewer from scrolling (opening_strong) and whether the caption "
        "text on the frames is readable, not cut off and not hidden (captions_readable). Reply with JSON only: "
        "{\"frames\":[{\"n\":1,\"matches\":\"yes|partly|no\",\"striking\":1,\"note\":\"under 12 words\"}],"
        "\"opening_strong\":true,\"captions_readable\":true,\"overall\":\"one short sentence\"}" % script.get("title", ""))}]
    for k, (label, t, path) in enumerate(frames, 1):
        sentence = "the opening" if label == 0 else (scenes[label - 1].get("text", "") if label - 1 < len(scenes) else "")
        parts.append({"text": "Frame %d (%s):" % (k, sentence)})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(open(path, "rb").read()).decode()}})
    body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
    for model in models:
        for attempt in range(2):
            code, resp = http_json("%s/models/%s:generateContent" % (GEMINI, model), body, {"x-goog-api-key": key}, 180)
            if code == 200:
                try:
                    text = resp["candidates"][0]["content"]["parts"][0]["text"]
                    result = first_json(text, "{")
                    result["_model"] = model
                    return result
                except Exception:
                    notes.append("Gemini (%s) gave an unreadable answer" % model)
                    break
            notes.append("Gemini %s answered HTTP %s" % (model, code))
            if code in (429, 500, 503) and attempt == 0:
                time.sleep(20)
                continue
            break
    notes.append("Frame check could not run (models tried: %s)" % ", ".join(models))
    return None


def judge_vision(v):
    items = v.get("frames", [])
    bad = [i for i in items if str(i.get("matches")).lower() == "no"]
    partly = [i for i in items if str(i.get("matches")).lower() == "partly"]
    strikes = [float(i.get("striking", 3)) for i in items if str(i.get("striking", "")).replace(".", "").isdigit()]
    for i in bad:
        reasons.append("Frame %s does not match the story: %s" % (i.get("n"), i.get("note", "")))
    if len(partly) >= 3:
        reasons.append("%d frames only loosely match the story" % len(partly))
    if strikes and sum(strikes) / len(strikes) < 3.0:
        reasons.append("The footage looks calm or generic (average %.1f of 5)" % (sum(strikes) / len(strikes)))
    if v.get("opening_strong") is False:
        reasons.append("The opening frame is weak")
    if v.get("captions_readable") is False:
        reasons.append("Captions may be hard to read")


def judge_tags(res):
    for n, i in sorted(res.items()):
        if str(i.get("verdict")).lower() == "wrong":
            reasons.append("Scene %d clip looks wrong for the sentence: %s" % (n, i.get("note", "")))


def main():
    result = {"verdict": "pass", "reasons": [], "notes": []}
    if not os.path.exists(VIDEO):
        result.update({"verdict": "review", "reasons": ["No video file was made"]})
        json.dump(result, open("output/quality.json", "w"), indent=2)
        return
    try:
        script = json.load(open("output/script.json"))
    except Exception:
        script = {}
    try:
        entries = json.load(open("output/footage/footage.json"))
    except Exception:
        entries = []
    tech = technical()
    tags = tag_check(script, entries)
    if tags is None:
        reasons.append("Required clip-tag review did not complete")
    else:
        judge_tags(tags)
    vision = None
    if tech.get("readable", True):
        frames = extract_frames(scene_times(), tech.get("duration", 40))
        if not frames:
            reasons.append("No review frames could be extracted")
        else:
            vision = vision_check(script, frames)
            if vision:
                judge_vision(vision)
            else:
                reasons.append("Required Gemini visual review did not complete")
    result.update({"technical": tech, "tag_check": tags, "vision": vision, "reasons": reasons, "notes": notes,
                   "verdict": "review" if reasons else "pass"})
    json.dump(result, open("output/quality.json", "w"), indent=2, ensure_ascii=False, default=str)
    print("Verdict:", result["verdict"])
    for r in reasons:
        print(" -", r)
    for n in notes:
        print(" (note)", n)


if __name__ == "__main__":
    main()
