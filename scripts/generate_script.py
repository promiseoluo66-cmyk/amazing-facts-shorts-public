"""Fail-closed DeepSeek script generation for Amazing Facts Shorts."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

API_URL = "https://hskyauefqcgbvgvxkluj.supabase.co/functions/v1/gonka/chat/completions"
MODEL = "deepseek-ai/DeepSeek-V4-Flash-0731"

SYSTEM_PROMPT = """You write scripts for YouTube Shorts on Amazing Facts Explained. Output exactly one JSON object. Required keys: title, hook, narration, topic_word, emphasis, scenes, hashtags, claims_to_verify, used_sources. Narration should preferably be 95–115 words, plain spoken English, and include the hook as its first sentence. Scenes must contain 7–9 objects in spoken order, each with text and visual. Scene texts joined with spaces are the complete narration. topic_word must be one lowercase word; a single hyphenated compound is allowed (for example, deep-sea), but never include spaces. Each visual must start with topic_word and add one or two useful search terms. Emphasis is 4–6 short phrases copied exactly from narration. Hashtags is an array of 4 starting with #. claims_to_verify is a list of factual claims. used_sources is a list of short paraphrases of the supplied source facts. Every factual claim in the narration must be supported by the supplied source facts. Do not guess or generalize beyond them. Match the strength of sources. If source facts are too thin for 95 words, write a shorter script rather than adding unsupported claims. Prefer dramatic footage and close-ups. Avoid ambiguous topic words when a clearer one exists. Use comparisons carefully: when sources say two things share a pigment class or category (for example, carotenoids occur in both leaves and carrots), say "the same type of pigment" or "the same pigment group"; do not imply the exact chemical compounds are identical unless a source explicitly confirms that. Tone: sharp, curious friend; conversational and playful; no grand or poetic phrasing. Open a curiosity loop in the first two lines. The hook must be exactly true and not exaggerated. Never start with Did you know, Have you ever wondered or Here is why. Use short sentences and concrete details. Put the biggest surprising number or fact in its own short sentence. Avoid filler transitions and the words fascinating, amazing, incredible and wonder. End with a concrete fact or callback, never a question. Do not add like, follow or subscribe lines. Output JSON only."""

def write_status(message):
    os.makedirs("output", exist_ok=True)
    with open("output/script-status.txt", "w", encoding="utf-8") as handle:
        handle.write(message.rstrip() + "\n")

def fail(message):
    write_status("FAILED\n" + message)
    print("SCRIPT_GENERATION_FAILED: " + message)
    raise SystemExit(1)

def first_json(text):
    if not isinstance(text, str):
        raise ValueError("Model response content was not text")
    cleaned = text.strip()
    fence = chr(96) * 3
    if cleaned.startswith(fence):
        cleaned = cleaned.split("\n", 1)[-1]
    if cleaned.endswith(fence):
        cleaned = cleaned[:-3].strip()
    start = cleaned.find("{")
    if start < 0:
        raise ValueError("Model response did not contain a JSON object")
    obj, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    if not isinstance(obj, dict):
        raise ValueError("Model response JSON was not an object")
    return obj

def validate_script(obj):
    required = ["title", "hook", "narration", "topic_word", "emphasis",
                "scenes", "hashtags", "claims_to_verify", "used_sources"]
    missing = [key for key in required if key not in obj]
    if missing:
        raise ValueError("Script is missing required fields: " + ", ".join(missing))
    for key in ("title", "hook", "narration", "topic_word"):
        if not isinstance(obj.get(key), str) or not obj[key].strip():
            raise ValueError("Script field is empty or invalid: " + key)

    # Models sometimes return a phrase such as "deep-sea fish". Keep its first
    # complete word (including a legitimate hyphenated compound) as the search anchor.
    # This keeps the field machine-friendly without throwing away the scene search phrases.
    topic_match = re.search(r"[a-z0-9]+(?:-[a-z0-9]+)*", obj["topic_word"].strip().lower())
    if not topic_match:
        raise ValueError("topic_word must contain at least one lowercase word")
    topic = topic_match.group(0)
    scenes = obj.get("scenes")
    if not isinstance(scenes, list) or not 7 <= len(scenes) <= 9:
        raise ValueError("Script must contain 7 to 9 scenes")
    scene_texts = []
    for number, scene in enumerate(scenes, 1):
        if not isinstance(scene, dict) or not scene.get("text") or not scene.get("visual"):
            raise ValueError("Scene %d is missing text or visual" % number)
        if not str(scene["visual"]).strip().lower().startswith(topic):
            raise ValueError("Scene %d visual must start with topic_word '%s'" % (number, topic))
        scene_texts.append(str(scene["text"]).strip())

    obj["narration"] = " ".join(scene_texts)
    word_count = len(obj["narration"].split())
    if not 85 <= word_count <= 125:
        raise ValueError("Narration has %d words; expected 85–125 after scene assembly" % word_count)
    if not isinstance(obj.get("emphasis"), list) or len(obj["emphasis"]) < 4:
        raise ValueError("At least four emphasis phrases are required")
    if not isinstance(obj.get("hashtags"), list) or len(obj["hashtags"]) < 3:
        raise ValueError("At least three hashtags are required")
    obj["hashtags"] = [
        str(tag).strip() if str(tag).strip().startswith("#") else "#" + str(tag).strip()
        for tag in obj["hashtags"] if str(tag).strip()
    ][:4]
    if not isinstance(obj.get("claims_to_verify"), list):
        raise ValueError("claims_to_verify must be a list")
    if not isinstance(obj.get("used_sources"), list) or not obj["used_sources"]:
        raise ValueError("used_sources must contain paraphrases of supplied facts")
    obj["topic_word"] = topic
    obj["visual_terms"] = [str(scene["visual"]).strip() for scene in scenes]
    return obj

def get_content(data):
    choices = data.get("choices") or []
    if not choices:
        error = data.get("error") or data
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise ValueError("Model response had no choices: " + str(message)[:300])
    content = (choices[0].get("message") or {}).get("content")
    if isinstance(content, list):
        content = "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return content

def call_model(messages, key, max_attempts=6):
    payload = json.dumps({"model": MODEL, "messages": messages, "max_tokens": 8000},
                         ensure_ascii=False).encode("utf-8")
    retryable = {408, 409, 425, 429, 500, 502, 503, 504}
    last_error = "unknown provider error"
    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(API_URL, data=payload, headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
        }, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=180) as response:
                result = json.load(response)
                if not isinstance(result, dict):
                    raise ValueError("Provider returned invalid JSON")
                with open("output/raw-response.json", "w", encoding="utf-8") as handle:
                    json.dump(result, handle, indent=2, ensure_ascii=False)
                return get_content(result), attempt
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(body)
                details = (parsed.get("error") or {}).get("message", body)
            except Exception:
                details = body
            last_error = "HTTP %s: %s" % (exc.code, str(details)[:300])
            if exc.code not in retryable:
                break
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = "Network error: " + type(exc).__name__
        except Exception as exc:
            last_error = type(exc).__name__ + ": " + str(exc)[:250]
            break
        if attempt < max_attempts:
            delay = min(60, 10 * attempt)
            print("Model attempt %d/%d failed (%s); retrying in %ds" %
                  (attempt, max_attempts, last_error, delay), flush=True)
            time.sleep(delay)
    raise RuntimeError("Model provider failed after %d attempts: %s" % (attempt, last_error))

def main():
    os.makedirs("output", exist_ok=True)
    key = os.environ.get("GONKA_API_KEY", "").strip()
    topic = os.environ.get("TOPIC", "").strip()
    facts = os.environ.get("FACTS", "").strip()
    with open("output/facts.txt", "w", encoding="utf-8") as handle:
        handle.write(facts + "\n")
    if not key:
        fail("GONKA_API_KEY secret is missing")
    if not topic:
        fail("TOPIC input is empty")
    if len(facts) < 300:
        fail("Source facts are missing or shorter than 300 characters")
    url_count = len(re.findall(r"https?://", facts))
    if url_count < 2:
        fail("Source facts contain %d URL(s); at least two source URLs are required" % url_count)

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "Topic: " + topic + "\n\nVerified source facts:\n" + facts},
    ]
    try:
        content, attempts = call_model(messages, key)
        try:
            obj = first_json(content)
        except (ValueError, json.JSONDecodeError) as parse_error:
            print("Model returned malformed JSON (%s); requesting one strict JSON repair" % type(parse_error).__name__, flush=True)
            messages.extend([
                {"role": "assistant", "content": content[:18000]},
                {"role": "user", "content":
                    "Your previous response was not valid JSON. Return the same script as one complete, valid JSON object. "
                    "Use double quotes for keys and strings, escape any double quotes inside strings, do not include comments, "
                    "do not include markdown fences, and do not truncate the output. Keep every required field and obey the "
                    "original source constraints. Output JSON only."},
            ])
            repaired, used = call_model(messages, key, max_attempts=3)
            attempts += used
            obj = first_json(repaired)
        words = len(str(obj.get("narration", "")).split())
        for _ in range(2):
            if 85 <= words <= 125:
                break
            messages.extend([
                {"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)},
                {"role": "user", "content":
                    "Rewrite the JSON so the assembled narration has 85–125 words, preferably 95–115. "
                    "Do not add unsupported claims. Keep 7–9 scenes and exact scene narration. Output JSON only."},
            ])
            content, used = call_model(messages, key)
            attempts += used
            obj = first_json(content)
            words = len(str(obj.get("narration", "")).split())

        obj = validate_script(obj)
        temporary = "output/script.json.tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(obj, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, "output/script.json")
        status = "SUCCESS\nAttempts: %d\nTopic: %s\nNarration words: %d\nScenes: %d\nSource URLs supplied: %d" % (
            attempts, topic, len(obj["narration"].split()), len(obj["scenes"]), url_count)
        write_status(status)
        print(status)
    except SystemExit:
        raise
    except Exception as exc:
        fail(str(exc))

if __name__ == "__main__":
    main()
