"""Persist the result of each exact script-generator run for the downstream video workflow."""
import datetime
import json
import os
import sys

run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
outcome = os.environ.get("GENERATION_OUTCOME", "").strip().lower()
paused = os.environ.get("PAUSED", "false").strip().lower() == "true"

if not run_id.isdigit():
    raise SystemExit("GITHUB_RUN_ID is missing or invalid")

status_file = "output/script-status.txt"
script_file = "output/script.json"
status_text = ""
if os.path.isfile(status_file):
    status_text = open(status_file, encoding="utf-8").read().strip()

if paused:
    state = "paused"
    if not status_text:
        status_text = "PAUSED\nAutomation pause flag is enabled."
elif outcome == "success" and os.path.isfile(script_file) and status_text.startswith("SUCCESS"):
    state = "success"
else:
    state = "failed"
    if not status_text:
        status_text = "FAILED\nScript generation did not produce a verified script."

os.makedirs("data/pipeline/script-runs", exist_ok=True)
record = {
    "run_id": run_id,
    "status": state,
    "generation_step_outcome": outcome,
    "recorded_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "detail": status_text[-1500:],
}
path = "data/pipeline/script-runs/" + run_id + ".json"
temporary = path + ".tmp"
with open(temporary, "w", encoding="utf-8") as handle:
    json.dump(record, handle, indent=2, ensure_ascii=False)
    handle.write("\n")
os.replace(temporary, path)

print("SCRIPT_RUN_STATE: %s (run %s)" % (state, run_id))
with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
    handle.write("state=" + state + "\n")
