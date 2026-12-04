"""Offline orchestration for Stickman Engine V2 rendering and QC.

This pipeline consumes an already-approved script, validated scene plan and
Piper audio. It never calls an AI model, Telegram, or YouTube.
"""
import argparse
import json
import sys
from pathlib import Path

from scripts.stickman.qc import run_quality_gate
from scripts.stickman.render import RenderError, render_video
from scripts.stickman.validate import SceneValidationError, validate_scene_files


def _write_failure(path, reason):
    report = {"verdict": "fail", "engine": "stickman_v2",
              "technical": {}, "scene_validation": None, "reasons": [reason]}
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)
    return report


def run_pipeline(script_path="output/script.json",
                 scene_plan_path="output/stickman/scenes.json",
                 words_path="output/voice/words.json",
                 audio_path="output/voice/narration.mp3",
                 video_path="output/video/final.mp4",
                 quality_path="output/quality.json"):
    """Validate -> render -> inspect. A failure always writes verdict=fail."""
    try:
        validate_scene_files(scene_plan_path, script_path)
        render_video(
            script_path=script_path,
            scene_plan_path=scene_plan_path,
            words_path=words_path,
            audio_path=audio_path,
            output_path=video_path,
        )
        return run_quality_gate(video_path, script_path, scene_plan_path, quality_path)
    except SceneValidationError as exc:
        return _write_failure(quality_path, "scene_validation_failed:" + type(exc).__name__)
    except RenderError as exc:
        return _write_failure(quality_path, "render_failed:" + type(exc).__name__)
    except (OSError, ValueError) as exc:
        return _write_failure(quality_path, "pipeline_failed:" + type(exc).__name__)
    except Exception as exc:
        # Unexpected faults are still recorded as a failure, without leaking details.
        return _write_failure(quality_path, "pipeline_failed:" + type(exc).__name__)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run Stickman Engine V2 render and quality pipeline.")
    parser.add_argument("--script", default="output/script.json")
    parser.add_argument("--scene-plan", default="output/stickman/scenes.json")
    parser.add_argument("--words", default="output/voice/words.json")
    parser.add_argument("--audio", default="output/voice/narration.mp3")
    parser.add_argument("--video", default="output/video/final.mp4")
    parser.add_argument("--quality", default="output/quality.json")
    args = parser.parse_args(argv)
    result = run_pipeline(args.script, args.scene_plan, args.words, args.audio,
                          args.video, args.quality)
    print(json.dumps(result, sort_keys=True))
    if result.get("verdict") != "pass":
        print("STICKMAN_PIPELINE_FAIL", file=sys.stderr)
        return 1
    print("STICKMAN_PIPELINE_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
