"""Fail-closed script/source gate. No video proceeds unless every factual sentence is supported."""
import json
import os
import re
import sys

def stop(reason):
    print("BLOCKED: " + reason)
    sys.exit(1)

for path in ("output/script.json", "output/facts.txt", "output/factcheck.json"):
    if not os.path.isfile(path):
        stop("required file missing: " + path)

try:
    script=json.load(open("output/script.json", encoding="utf-8"))
    check=json.load(open("output/factcheck.json", encoding="utf-8"))
except Exception as exc:
    stop("could not read script or fact-check result: " + type(exc).__name__)

facts=open("output/facts.txt", encoding="utf-8").read().strip()
if len(facts) < 300 or len(re.findall(r"https?://", facts)) < 2:
    stop("source material is missing or fewer than two source links were provided")
if not check.get("ran"):
    stop("automatic fact-check did not complete: " + str(check.get("reason", "unknown reason")))
narration=str(script.get("narration", "")).strip()
items=check.get("items")
if not narration or not isinstance(items, list) or not items:
    stop("script narration or sentence-level fact-check results are empty")
sentences=[s.strip() for s in re.split(r"(?<=[.!?])\s+", narration) if s.strip()]
if len(items) != len(sentences):
    stop("fact-check did not return a verdict for every narration sentence")
bad=[x for x in items if x.get("verdict") not in ("supported", "no_claim")]
if bad:
    stop("%d sentence(s) need correction or human review: %s" % (
        len(bad), "; ".join("sentence %s: %s" % (x.get("n"), x.get("verdict")) for x in bad[:5])))
scenes=script.get("scenes")
if not isinstance(scenes, list) or not 7 <= len(scenes) <= 9:
    stop("script must contain 7 to 9 scenes")
if " ".join(str(x.get("text","")).strip() for x in scenes).strip() != narration:
    stop("scene narration does not exactly match the voiceover narration")
if not str(script.get("topic_word","")).strip() or not all(x.get("visual") for x in scenes):
    stop("topic word or scene visuals are missing")
print("FACT_CHECK_GATE_PASS: %d sentences supported or non-factual." % len(items))
