"""Compare every sentence of the script with the source text (output/facts.txt) using DeepSeek.
Writes output/factcheck.json. Never stops the pipeline: if the check cannot run, it says so in the file."""
import json
import os
import re
import subprocess
import time

URL = "https://hskyauefqcgbvgvxkluj.supabase.co/functions/v1/gonka/chat/completions"
MODEL = "deepseek-ai/DeepSeek-V4-Flash-0731"
key = os.environ.get("GONKA_API_KEY", "")


def save(obj):
    json.dump(obj, open("output/factcheck.json", "w"), indent=2, ensure_ascii=False)
    print(json.dumps(obj, indent=2, ensure_ascii=False)[:1500])


def sentences_of(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]


def parse_items(content):
    start = content.find("[")
    obj, _ = json.JSONDecoder().raw_decode(content[start:])   # first complete array only
    return obj


def main():
    try:
        script = json.load(open("output/script.json"))
    except Exception:
        save({"ran": False, "reason": "No script found"})
        return
    sents = sentences_of(script.get("narration", ""))
    facts = open("output/facts.txt").read().strip() if os.path.exists("output/facts.txt") else ""
    if not facts:
        save({"ran": False, "reason": "No source text was given for this video, so nothing could be checked. Treat every claim as unverified."})
        return
    if not key:
        save({"ran": False, "reason": "GONKA_API_KEY missing, fact-check skipped"})
        return
    numbered = "\n".join("%d. %s" % (i + 1, s) for i, s in enumerate(sents))
    system = ("You are a strict fact-checker. You get SOURCE TEXT and numbered SENTENCES from a video script. "
              "For each sentence decide whether the source text supports it. Judge only against the source text, "
              "not your own knowledge. Verdicts: \"supported\" (the sources clearly say it, with the same strength), "
              "\"partly\" (the sources say something weaker, narrower or different, for example 'reduces' vs 'prevents', "
              "or a number or date that differs), \"unsupported\" (the sources do not say it), \"no_claim\" (a sentence with "
              "no factual claim, such as a transition or a joke). Be strict about wording: if a sentence says more, or says "
              "it in a looser or more dramatic way, than the sources do (for example calling something 'the real' thing, or "
              "using 'always', 'never', 'only' or 'proves'), mark it \"partly\" even when the related facts are true, and say "
              "in the note what the sources actually say. Output only a JSON array, one object per sentence, in "
              "order: {\"n\": number, \"verdict\": one of the four, \"note\": under 15 words saying what is off, or empty "
              "when supported}. Keep your private reasoning short.")
    user = "SOURCE TEXT:\n%s\n\nSENTENCES:\n%s" % (facts[:12000], numbered)
    open("fc-body.json", "w").write(json.dumps({"model": MODEL, "max_tokens": 8000, "messages": [
        {"role": "system", "content": system}, {"role": "user", "content": user}]}))
    code = "none"
    for attempt in range(5):
        r = subprocess.run(["curl", "-sS", "-m", "180", "-o", "fc-resp.json", "-w", "%{http_code}", "-X", "POST", URL,
                            "-H", "Authorization: Bearer " + key, "-H", "Content-Type: application/json",
                            "-d", "@fc-body.json"], capture_output=True, text=True)
        code = r.stdout.strip()
        if code == "200":
            break
        time.sleep(20)
    if code != "200":
        save({"ran": False, "reason": "Fact-check service answered HTTP %s, skipped" % code})
        return
    try:
        content = json.load(open("fc-resp.json"))["choices"][0]["message"]["content"]
        items = parse_items(content)
        by_n = {int(i["n"]): i for i in items}
        out = []
        for n, s in enumerate(sents, 1):
            it = by_n.get(n, {})
            out.append({"n": n, "sentence": s, "verdict": it.get("verdict", "unchecked"), "note": it.get("note", "")})
        flagged = [o for o in out if o["verdict"] not in ("supported", "no_claim")]
        ok = sum(1 for o in out if o["verdict"] == "supported")
        save({"ran": True, "supported": ok, "total": len(out), "flagged": len(flagged), "items": out})
        if flagged:
            print("FACT-CHECK REVIEW REQUIRED: %d sentence(s) are not fully supported." % len(flagged))
    except Exception as e:
        save({"ran": False, "reason": "Could not read the fact-check answer (%s)" % type(e).__name__})


main()
