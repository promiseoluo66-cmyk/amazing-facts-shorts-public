"""Create a persistent approval record before the Telegram approval message is sent."""
import datetime
import json
import os
import re
import sys

JOB_ID = os.environ.get("JOB_ID", "").strip()
RUN_ID = os.environ.get("GITHUB_RUN_ID", "").strip()
RUN_URL = os.environ.get("RUN_URL", "").strip()

def stop(message):
    print("APPROVAL PREPARE BLOCKED: " + message)
    sys.exit(1)

if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", JOB_ID):
    stop("JOB_ID is missing or contains unsupported characters")
if not RUN_ID.isdigit():
    stop("GITHUB_RUN_ID is missing or invalid")

for path in ("output/video/final.mp4", "output/script.json", "output/quality.json"):
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        stop("required approval file is missing or empty: " + path)

try:
    script = json.load(open("output/script.json", encoding="utf-8"))
    quality = json.load(open("output/quality.json", encoding="utf-8"))
except Exception as exc:
    stop("could not read script or quality result: " + type(exc).__name__)

if quality.get("verdict") != "pass":
    stop("only videos that pass the quality gate may be sent for approval")

now = datetime.datetime.now(datetime.timezone.utc)
artifact_name = "pending-video-" + JOB_ID
record = {
    "job_id": JOB_ID,
    "status": "pending",
    "decision": None,
    "source_run_id": RUN_ID,
    "source_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "1"),
    "artifact_name": artifact_name,
    "created_at": now.isoformat(),
    "expires_at": (now + datetime.timedelta(days=3)).isoformat(),
    "run_url": RUN_URL,
    "title": str(script.get("title") or "Untitled video")[:100],
    "description": str(script.get("description") or ""),
    "narration": str(script.get("narration") or ""),
    "used_sources": script.get("used_sources") or [],
    "claims_to_verify": script.get("claims_to_verify") or [],
    "quality_verdict": quality.get("verdict"),
    "quality_reasons": quality.get("reasons") or [],
    "duration_seconds": (quality.get("technical") or {}).get("duration"),
}

path = "data/youtube/approvals/" + JOB_ID + ".json"
os.makedirs(os.path.dirname(path), exist_ok=True)
if os.path.exists(path):
    try:
        old = json.load(open(path, encoding="utf-8"))
    except Exception:
        stop("an approval record already exists and cannot be read")
    stop("an approval record already exists with status " + str(old.get("status", "unknown")))

temporary = path + ".tmp"
with open(temporary, "w", encoding="utf-8") as handle:
    json.dump(record, handle, indent=2, ensure_ascii=False)
    handle.write("\n")
os.replace(temporary, path)
print("APPROVAL_PENDING: " + JOB_ID)
print("ARTIFACT_NAME: " + artifact_name)
