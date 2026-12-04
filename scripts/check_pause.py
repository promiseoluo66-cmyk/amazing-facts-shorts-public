"""Read the saved automation pause flag and expose it as a GitHub Actions output."""
import json
import os

paused = False
try:
    with open("data/bot-control.json", encoding="utf-8") as handle:
        paused = bool(json.load(handle).get("paused", False))
except FileNotFoundError:
    pass
except Exception as exc:
    # Fail closed if the control-state file is malformed.
    print("PAUSE_STATE_READ_ERROR: " + type(exc).__name__)
    paused = True

value = "true" if paused else "false"
output = os.environ.get("GITHUB_OUTPUT")
if output:
    with open(output, "a", encoding="utf-8") as handle:
        handle.write("paused=" + value + "\n")
print("AUTOMATION_PAUSED=" + value)
