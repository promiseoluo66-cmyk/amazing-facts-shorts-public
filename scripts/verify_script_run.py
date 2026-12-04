"""Allow Make video to proceed only for the exact successful script-generator run."""
import json
import os

source_run_id = os.environ.get("UPSTREAM_RUN_ID", "").strip()
source_event = os.environ.get("GITHUB_EVENT_NAME", "").strip()

# A direct, deliberate workflow_dispatch of Make video does not depend on Script generator.
if source_event == "workflow_dispatch" or not source_run_id:
    status_text = ""
    try:
        status_text = open("output/script-status.txt", encoding="utf-8").read()
    except Exception:
        pass
    ready = (status_text.startswith("SUCCESS") and
             os.path.isfile("output/script.json") and
             os.path.isfile("output/facts.txt"))
    reason = ("Manual dispatch: a verified script and source facts are present" if ready
              else "Manual dispatch blocked: no successful fresh script/source-facts result is present")
else:
    path = "data/pipeline/script-runs/" + source_run_id + ".json"
    try:
        with open(path, encoding="utf-8") as handle:
            state = json.load(handle)
        ready = (str(state.get("run_id")) == source_run_id and
                 state.get("status") == "success" and
                 os.path.isfile("output/script.json") and
                 os.path.isfile("output/facts.txt"))
        reason = state.get("detail", "Script generator state checked")
        if state.get("status") != "success":
            reason = "Upstream script run was " + str(state.get("status", "unknown"))
    except Exception:
        ready = False
        reason = "No successful script result exists for upstream run " + source_run_id

print("UPSTREAM_SCRIPT_READY=%s" % str(ready).lower())
print(reason)
with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
    handle.write("ready=" + ("true" if ready else "false") + "\n")
