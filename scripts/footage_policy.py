"""Checks for scene footage before rendering."""
import os


def validate_footage_entries(entries):
    """Require visual approval unless the one-video trial flag explicitly permits tag-only selection."""
    if not isinstance(entries, list) or not entries:
        raise ValueError("footage list is empty or invalid")
    for index, item in enumerate(entries):
        if not isinstance(item, dict):
            raise ValueError("scene %d has an invalid footage record" % index)
        if item.get("found") is not True:
            raise ValueError("scene %d has no matching clip" % index)
        status = item.get("judge_status")
        if status == "picked":
            continue
        trial_skip = os.environ.get("SKIP_GROQ_CLIP_CHECK", "").strip() == "1"
        if status == "skipped_trial" and trial_skip:
            continue
        raise ValueError("scene %d was not approved by the visual checker" % index)
    return True
