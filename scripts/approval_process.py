"""Process an approval after Make has verified the Telegram owner and chat."""
import argparse
import datetime
import json
import os
import re
import shutil
import sys
import urllib.parse
import urllib.request

ROOT = "data/youtube/approvals"

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def state_path(job_id):
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", job_id or ""):
        raise ValueError("Invalid job ID")
    return os.path.join(ROOT, job_id + ".json")

def load_state(job_id):
    path = state_path(job_id)
    if not os.path.isfile(path):
        raise ValueError("No approval record exists for this job")
    with open(path, encoding="utf-8") as handle:
        return path, json.load(handle)

def save(path, state):
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    os.replace(temporary, path)

def verify_run(state, source_run_id):
    if str(state.get("source_run_id")) != str(source_run_id):
        raise ValueError("The source run ID does not match this approval record")

def validate(args):
    _, state = load_state(args.job_id)
    verify_run(state, args.source_run_id)
    if state.get("status") != "pending":
        raise ValueError("Approval is not pending; current status is " + str(state.get("status")))
    print("APPROVAL_VALIDATED: " + args.job_id)


def reject(args):
    path, state = load_state(args.job_id)
    verify_run(state, args.source_run_id)
    if state.get("status") != "pending":
        print("DECISION_IGNORED: this job is already " + str(state.get("status")))
        return
    state.update({"status": "rejected", "decision": "rejected", "rejected_at": now()})
    save(path, state)
    print("VIDEO_REJECTED: " + args.job_id)

def begin(args):
    path, state = load_state(args.job_id)
    verify_run(state, args.source_run_id)
    if state.get("status") != "pending":
        print("DUPLICATE_BLOCKED: job is already " + str(state.get("status")))
        sys.exit(2)
    base = args.artifact_dir
    required = {
        "video": os.path.join(base, "video", "final.mp4"),
        "script": os.path.join(base, "script.json"),
        "quality": os.path.join(base, "quality.json"),
    }
    missing = [name for name, filename in required.items()
               if not os.path.isfile(filename) or os.path.getsize(filename) == 0]
    if missing:
        raise ValueError("The retained artifact is incomplete: " + ", ".join(missing))
    with open(required["quality"], encoding="utf-8") as handle:
        quality = json.load(handle)
    if quality.get("verdict") != "pass":
        raise ValueError("The stored video did not pass its quality gate")
    os.makedirs("output/video", exist_ok=True)
    os.makedirs("output/youtube", exist_ok=True)
    shutil.copy2(required["video"], "output/video/final.mp4")
    shutil.copy2(required["script"], "output/script.json")
    credits = os.path.join(base, "video", "credits.txt")
    if os.path.isfile(credits):
        shutil.copy2(credits, "output/video/credits.txt")
    state.update({"status": "uploading", "decision": "approved",
                  "approved_at": now(), "upload_started_at": now()})
    save(path, state)
    print("APPROVAL_ACCEPTED: " + args.job_id)

def fail(args):
    path, state = load_state(args.job_id)
    verify_run(state, args.source_run_id)
    if state.get("status") not in ("pending", "uploading"):
        print("FAILURE_NOT_APPLIED: job is already " + str(state.get("status")))
        return
    state.update({"status": "failed", "error": args.reason[:500], "failed_at": now()})
    save(path, state)
    print("APPROVAL_FAILED: " + args.job_id)

def finish(args):
    path, state = load_state(args.job_id)
    verify_run(state, args.source_run_id)
    if state.get("status") != "uploading":
        print("FINALIZE_SKIPPED: job is " + str(state.get("status")))
        return
    upload_record = {}
    try:
        with open("output/youtube/latest-upload.json", encoding="utf-8") as handle:
            upload_record = json.load(handle)
    except Exception:
        pass
    if args.result == "success" and upload_record.get("video_id"):
        state.update({"status": "uploaded", "uploaded_at": now(),
                      "youtube_video_id": upload_record["video_id"],
                      "youtube_url": upload_record.get("url"),
                      "privacy_status": upload_record.get("privacy_status", "private")})
        print("VIDEO_UPLOADED: " + str(upload_record["video_id"]))
    else:
        error = ""
        try:
            error = open("output/youtube/upload-status.txt", encoding="utf-8").read().strip()
        except Exception:
            pass
        state.update({"status": "failed", "failed_at": now(),
                      "error": (error or "The YouTube upload did not complete successfully.")[:500]})
        print("VIDEO_UPLOAD_FAILED")
    save(path, state)

def notify(args):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token:
        print("Telegram status notice skipped: bot token is not configured")
        return
    try:
        _, state = load_state(args.job_id)
        verify_run(state, args.source_run_id)
    except Exception:
        message = (
            "⚠️ Approval was not processed. No matching pending approval record "
            "was found for job %s and source run %s. No YouTube upload was attempted."
            % (args.job_id, args.source_run_id)
        )
        payload = urllib.parse.urlencode({"chat_id": chat, "text": message[:3900]}).encode()
        request = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % token, data=payload)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.load(response)
            print("Telegram status notification: " + ("sent" if result.get("ok") else "not sent"))
        except Exception as exc:
            print("Telegram status notification failed: " + type(exc).__name__)
        return
    status = state.get("status", "unknown")
    title = state.get("title", args.job_id)
    if status == "uploaded":
        message = "✅ YouTube upload complete\n%s\nStatus: PRIVATE\n%s" % (title, state.get("youtube_url", ""))
    elif status == "rejected":
        message = "❌ Video rejected. It will not be uploaded.\n%s\nJob: %s" % (title, args.job_id)
    elif status == "failed":
        message = "⚠️ Video approval/upload failed\n%s\nJob: %s\n%s" % (
            title, args.job_id, state.get("error", "No additional error details"))
    elif status == "uploading":
        message = "⏳ Your approval was received. Uploading privately.\n%s\nJob: %s" % (title, args.job_id)
    else:
        message = "ℹ️ Video job %s status: %s" % (args.job_id, status)
    payload = urllib.parse.urlencode({"chat_id": chat, "text": message[:3900]}).encode()
    request = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % token, data=payload)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.load(response)
        print("Telegram status notification: " + ("sent" if result.get("ok") else "not sent"))
    except Exception as exc:
        print("Telegram status notification failed: " + type(exc).__name__)

def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("validate", "reject", "begin", "fail", "finish", "notify"):
        p = sub.add_parser(command)
        p.add_argument("--job-id", required=True)
        p.add_argument("--source-run-id", required=True)
        if command == "begin":
            p.add_argument("--artifact-dir", required=True)
        if command == "fail":
            p.add_argument("--reason", required=True)
        if command == "finish":
            p.add_argument("--result", required=True)
    args = parser.parse_args()
    try:
        {"validate": validate, "reject": reject, "begin": begin, "fail": fail, "finish": finish, "notify": notify}[args.command](args)
    except Exception as exc:
        print("APPROVAL PROCESS ERROR: " + str(exc))
        sys.exit(1)

if __name__ == "__main__":
    main()
