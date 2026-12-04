"""Fail-closed technical quality gate for Stickman Engine V2 videos.

No AI review is used. A pass requires a valid script-bound scene plan and
technically valid H.264/AAC vertical media.
"""
import argparse
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path

from scripts.stickman.validate import SceneValidationError, validate_scene_files

WIDTH = 1080
HEIGHT = 1920
FPS = 30.0
MIN_DURATION = 15.0
MAX_DURATION = 59.5


def _run(command):
    return subprocess.run(command, capture_output=True, text=True, check=False)


def _probe(video_path):
    if shutil.which("ffprobe") is None or not Path(video_path).is_file():
        return None
    result = _run([
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,duration",
        "-of", "json", str(video_path),
    ])
    if result.returncode:
        return None
    try:
        return json.loads(result.stdout)
    except (ValueError, TypeError):
        return None


def _black_frames(video_path):
    if shutil.which("ffmpeg") is None:
        return [{"error": "ffmpeg_missing"}]
    result = _run([
        "ffmpeg", "-hide_banner", "-i", str(video_path),
        "-vf", "blackdetect=d=0.5:pix_th=0.10", "-an", "-f", "null", "-",
    ])
    if result.returncode:
        return [{"error": "blackdetect_failed"}]
    found = []
    for line in result.stderr.splitlines():
        if "black_start:" not in line:
            continue
        values = {}
        for key in ("black_start", "black_end", "black_duration"):
            match = re.search(r"\b" + key + r":([0-9.]+)", line)
            if match:
                values[key] = float(match.group(1))
        if values:
            found.append(values)
    return found


def _fps(value):
    try:
        numerator, denominator = value.split("/", 1)
        denominator = float(denominator)
        if denominator == 0:
            return None
        result = float(numerator) / denominator
        return result if math.isfinite(result) else None
    except (AttributeError, ValueError, ZeroDivisionError):
        return None


def check_media(video_path, expected_audio_duration=None):
    """Inspect the encoded file; any missing/invalid property fails closed."""
    reasons = []
    data = _probe(video_path)
    if not isinstance(data, dict):
        return {"verdict": "fail", "technical": {}, "reasons": ["ffprobe_failed"]}
    streams = data.get("streams")
    if not isinstance(streams, list):
        streams = []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        duration = float(data["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        duration = None
    if duration is None or not math.isfinite(duration) or not MIN_DURATION <= duration <= MAX_DURATION:
        reasons.append("video_duration_invalid")
    if video is None:
        reasons.append("video_stream_missing")
        width = height = fps = codec = None
    else:
        width, height = video.get("width"), video.get("height")
        fps = _fps(video.get("avg_frame_rate"))
        codec = video.get("codec_name")
        if (width, height) != (WIDTH, HEIGHT):
            reasons.append("video_dimensions_invalid")
        if fps is None or abs(fps - FPS) > 0.01:
            reasons.append("video_frame_rate_invalid")
        if codec != "h264":
            reasons.append("video_codec_invalid")
    audio_codec = audio.get("codec_name") if audio else None
    if audio is None:
        reasons.append("audio_stream_missing")
    elif audio_codec != "aac":
        reasons.append("audio_codec_invalid")
    if audio is not None and duration is not None and audio.get("duration") is not None:
        try:
            audio_duration = float(audio["duration"])
            if not math.isfinite(audio_duration) or abs(duration - audio_duration) > 0.75:
                reasons.append("audio_video_duration_mismatch")
        except (TypeError, ValueError):
            reasons.append("audio_duration_invalid")
    if expected_audio_duration is not None and duration is not None:
        if abs(duration - float(expected_audio_duration)) > 0.75:
            reasons.append("audio_video_duration_mismatch")
    black = _black_frames(video_path)
    if any("error" in item for item in black):
        reasons.append("black_frame_check_failed")
    elif black:
        reasons.append("black_frames_detected")
    technical = {
        "duration_seconds": round(duration, 3) if duration is not None else None,
        "width": width, "height": height, "fps": round(fps, 3) if fps is not None else None,
        "video_codec": codec, "audio_codec": audio_codec,
        "black_segments": black,
    }
    return {"verdict": "pass" if not reasons else "fail",
            "technical": technical, "reasons": reasons}


def run_quality_gate(video_path="output/video/final.mp4",
                     script_path="output/script.json",
                     scene_plan_path="output/stickman/scenes.json",
                     output_path="output/quality.json"):
    """Write a quality report on every exit path; only validated media can pass."""
    result = {"verdict": "fail", "engine": "stickman_v2", "technical": {},
              "scene_validation": None, "reasons": []}
    try:
        result["scene_validation"] = validate_scene_files(scene_plan_path, script_path)
    except (SceneValidationError, OSError, ValueError) as exc:
        result["reasons"].append("scene_plan_validation_failed:" + type(exc).__name__)
    if not result["reasons"]:
        media = check_media(video_path)
        result["technical"] = media["technical"]
        result["reasons"].extend(media["reasons"])
    if not result["reasons"]:
        result["verdict"] = "pass"
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run Stickman Engine V2 technical quality checks.")
    parser.add_argument("--video", default="output/video/final.mp4")
    parser.add_argument("--script", default="output/script.json")
    parser.add_argument("--scene-plan", default="output/stickman/scenes.json")
    parser.add_argument("--output", default="output/quality.json")
    args = parser.parse_args(argv)
    result = run_quality_gate(args.video, args.script, args.scene_plan, args.output)
    print(json.dumps(result, sort_keys=True))
    if result["verdict"] != "pass":
        print("STICKMAN_QUALITY_FAIL", file=sys.stderr)
        return 1
    print("STICKMAN_QUALITY_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
