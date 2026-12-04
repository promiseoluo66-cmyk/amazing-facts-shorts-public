"""Groq Qwen vision judges stock-footage previews and writes improved Pixabay searches.

The checker inspects one still preview image per candidate clip, not the full-motion video.
If Groq is unavailable or cannot clearly approve a candidate, the caller must stop rather
than use unchecked footage.
"""
import base64
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request

GROQ_CHAT = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS = "https://api.groq.com/openai/v1/models"
MODEL_ID = "qwen/qwen3.8-27b"
MAX_GROQ_CALLS = 24
RATE_LIMIT_WAIT_SECONDS = 45
TRANSIENT_WAIT_SECONDS = 20


LAST_HTTP_DIAGNOSTICS = {}
DIAGNOSTIC_HEADER_NAMES = (
    "content-type", "server", "cf-ray", "cf-cache-status", "x-request-id", "request-id", "retry-after",
    "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",
    "x-ratelimit-limit-requests", "x-ratelimit-remaining-requests", "x-ratelimit-reset-requests",
    "x-ratelimit-limit-tokens", "x-ratelimit-remaining-tokens", "x-ratelimit-reset-tokens",
)


def _response_payload(raw):
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except Exception:
        return {"_raw_body": text[:1000]}


def http_json(url, payload=None, headers=None, timeout=120):
    """Make a JSON request and retain safe response diagnostics without logging credentials."""
    data = json.dumps(payload).encode() if payload is not None else None
    h = dict(headers or {})
    if payload is not None:
        h["Content-Type"] = "application/json"
    # Identify this non-browser API client explicitly. Cloudflare Error 1010 can
    # reject generic library signatures before a request reaches the API.
    h.setdefault("User-Agent", "amazing-facts-shorts/1.0 (+https://github.com/promiseoluo66-cmyk/amazing-facts-shorts)")
    h.setdefault("Accept", "application/json")
    req = urllib.request.Request(url, data=data, headers=h)
    LAST_HTTP_DIAGNOSTICS.clear()
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            LAST_HTTP_DIAGNOSTICS.update({
                "status": r.status,
                "latency_ms": round((time.monotonic() - started) * 1000, 1),
                "headers": {k.lower(): str(v)[:160] for k, v in r.headers.items()
                            if k.lower() in DIAGNOSTIC_HEADER_NAMES},
            })
            return r.status, _response_payload(raw)
    except urllib.error.HTTPError as e:
        raw = e.read()
        LAST_HTTP_DIAGNOSTICS.update({
            "status": e.code,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "headers": {k.lower(): str(v)[:160] for k, v in e.headers.items()
                        if k.lower() in DIAGNOSTIC_HEADER_NAMES},
        })
        return e.code, _response_payload(raw)
    except Exception as e:
        LAST_HTTP_DIAGNOSTICS.update({
            "status": 0,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "exception": type(e).__name__,
            "exception_message": str(e)[:300],
        })
        return 0, {"error": {"message": "%s: %s" % (type(e).__name__, str(e)[:300])}}


def http_diagnostic_summary(code, response):
    details = dict(LAST_HTTP_DIAGNOSTICS)
    headers = details.pop("headers", {})
    safe_headers = {k: headers[k] for k in DIAGNOSTIC_HEADER_NAMES if k in headers}
    body = response
    if isinstance(response, dict):
        if "choices" in response:
            body = {"choices": "present", "usage": response.get("usage")}
        elif len(json.dumps(response, ensure_ascii=False)) > 1000:
            body = {"response_preview": json.dumps(response, ensure_ascii=False)[:1000]}
    return "HTTP %s | headers=%s | response=%s | transport=%s" % (
        code, json.dumps(safe_headers, sort_keys=True),
        json.dumps(body, ensure_ascii=False)[:1100],
        json.dumps(details, ensure_ascii=False)[:500],
    )


def first_json(content, opener="{"):
    start = content.find(opener)
    if start < 0:
        raise ValueError("No JSON value in model response")
    obj, _ = json.JSONDecoder().raw_decode(content[start:])
    return obj


def fetch_image(url, path):
    r = subprocess.run(["curl", "-fsSL", "-m", "30", "-o", path, url], capture_output=True, text=True)
    return r.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 2000


class GroqJudge:
    def __init__(self):
        self.key = os.environ.get("GROQ_API_KEY", "").strip()
        self.models = [MODEL_ID] if self.key else []
        self.calls = 0
        self.failures = 0
        self.note = "" if self.key else "no GROQ_API_KEY"
        self.used_model = ""

    @property
    def available(self):
        return bool(self.key) and self.failures < 3 and self.calls < MAX_GROQ_CALLS

    def check_model_access(self):
        """Check key validity and whether this account can access the selected vision model."""
        if not self.key:
            self.note = "GROQ_API_KEY is missing"
            return False
        code, resp = http_json(
            GROQ_MODELS,
            headers={"Authorization": "Bearer " + self.key},
            timeout=45,
        )
        print("Groq model-list diagnostic: " + http_diagnostic_summary(code, resp))
        if code != 200:
            error = resp.get("error", {}) if isinstance(resp, dict) else {}
            if not isinstance(error, dict):
                error = {"message": str(error)}
            parts = []
            if error.get("type"):
                parts.append(str(error["type"]))
            if error.get("code"):
                parts.append(str(error["code"]))
            if error.get("message"):
                parts.append(str(error["message"]))
            detail = " / ".join(parts).strip() or "provider returned no error detail"
            detail = re.sub(r"\s+", " ", detail)[:260]
            self.note = "Groq model-list request answered HTTP %s (%s)" % (code, detail)
            return False
        ids = [item.get("id") for item in resp.get("data", []) if isinstance(item, dict)]
        if MODEL_ID not in ids:
            self.note = "Groq account did not list the required vision model %s" % MODEL_ID
            return False
        self.note = ""
        return True

    def _chat(self, messages, max_tokens=256):
        if not self.available:
            self.note = self.note or "Groq call budget reached or checker unavailable"
            return None
        payload = {
            "model": MODEL_ID,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        last_code = 0
        last_error = ""
        for attempt in range(2):
            if self.calls >= MAX_GROQ_CALLS:
                self.note = "Groq per-video call budget reached"
                return None
            self.calls += 1
            code, resp = http_json(
                GROQ_CHAT, payload,
                {"Authorization": "Bearer " + self.key}, 120
            )
            last_code = code
            print("Groq chat diagnostic: " + http_diagnostic_summary(code, resp))
            if code == 200:
                try:
                    content = resp["choices"][0]["message"]["content"]
                    if not isinstance(content, str) or not content.strip():
                        raise ValueError("empty model response")
                    self.used_model = MODEL_ID
                    self.note = ""
                    print("Groq raw model content (before parsing): " + content[:1000])
                    return content
                except Exception:
                    last_error = "Groq returned an empty or unreadable response"
                    break
            error = resp.get("error", {}) if isinstance(resp, dict) else {}
            if isinstance(error, dict):
                last_error = str(error.get("message") or error.get("type") or "")
            else:
                last_error = str(error)
            last_error = last_error[:180]
            if code == 429 and attempt == 0:
                print("Groq rate limit (HTTP 429); waiting %ss before one retry" % RATE_LIMIT_WAIT_SECONDS)
                time.sleep(RATE_LIMIT_WAIT_SECONDS)
                continue
            if code in (0, 408, 500, 502, 503, 504) and attempt == 0:
                print("Groq returned HTTP %s; retrying once in %ss" % (code, TRANSIENT_WAIT_SECONDS))
                time.sleep(TRANSIENT_WAIT_SECONDS)
                continue
            break
        self.failures += 1
        suffix = (": " + last_error) if last_error else ""
        if last_code == 429:
            self.note = "Groq rate limit persisted after one retry (HTTP 429)" + suffix
        else:
            self.note = "Groq did not complete the request (HTTP %s)%s" % (last_code, suffix)
        return None

    def judge(self, topic, sentence, visual, candidates):
        """Return {'best': 0..N, 'reason': str}; 0 means none fits; None means checker failed."""
        if not self.available or not candidates:
            return None
        if len(candidates) > 3:
            self.note = "Groq vision accepts at most 3 images in one request"
            return None
        prompt = (
            "You choose real stock footage for one scene of a vertical YouTube Short about: %s.\n"
            "Narration sentence: %s\nIntended shot: %s\n"
            "Each candidate below is represented by one still preview frame and its first tags. "
            "Choose the image that best illustrates the sentence and clearly shows the subject as real footage. "
            "Answer best=0 when no image clearly shows the requested subject or scene. Reject different subjects, "
            "cartoons, illustrations, CGI, logos, and misleading food or toy imagery. Judge the image, not only its tags. "
            "Return a JSON object only: {\"best\": 0, \"reason\": \"brief explanation under 15 words\"}. "
            "The best value must be an integer from 0 to %d."
        ) % (topic, sentence, visual, len(candidates))
        content = [{"type": "text", "text": prompt}]
        for index, candidate in enumerate(candidates, 1):
            content.append({"type": "text", "text": "Candidate %d tags: %s" % (index, candidate.get("tags", ""))})
            with open(candidate["image"], "rb") as image_file:
                encoded = base64.b64encode(image_file.read()).decode("ascii")
            content.append({
                "type": "image_url",
                "image_url": {"url": "data:image/jpeg;base64," + encoded},
            })
        output = self._chat([{"role": "user", "content": content}], max_tokens=220)
        if output is None:
            return None
        try:
            result = first_json(output, "{")
            raw_best = result.get("best", 0)
            if isinstance(raw_best, bool):
                raise ValueError("boolean best value")
            best = int(raw_best)
            if best < 0 or best > len(candidates):
                best = 0
            reason = re.sub(r"\s+", " ", str(result.get("reason", ""))).strip()[:180]
            return {"best": best, "reason": reason}
        except Exception:
            self.failures += 1
            self.note = "Groq returned an unreadable clip-check JSON response"
            return None

    def improve_queries(self, topic, sentence, visual, reason, tried):
        """Use Groq's visual rejection reason to create up to 3 new Pixabay search phrases."""
        if not self.available:
            raise RuntimeError("Groq is unavailable for improved searches: %s" % (self.note or "call limit reached"))
        prompt = (
            "You are improving Pixabay STOCK VIDEO search phrases for one scene in a YouTube Short.\n"
            "Topic: %s\nScene narration: %s\nIntended visual: %s\n"
            "The previous candidate images were rejected for this reason: %s\n"
            "Search phrases already tried: %s\n\n"
            "Suggest 3 genuinely different, concrete, filmable Pixabay search phrases, each 1 to 4 words. "
            "Prefer real-world subjects and actions that a stock-video library is likely to contain. "
            "Keep the actual topic or a close visual synonym where useful. Do not repeat a tried phrase. "
            "Do not output hashtags. Return a JSON object only in this form: "
            "{\"queries\": [\"phrase one\", \"phrase two\", \"phrase three\"]}."
        ) % (topic, sentence, visual, reason, ", ".join(tried))
        output = self._chat([{"role": "user", "content": prompt}], max_tokens=180)
        if output is None:
            raise RuntimeError("Groq could not generate improved Pixabay searches: %s" % (self.note or "no response"))
        try:
            response = first_json(output, "{")
            items = response.get("queries", [])
            if not isinstance(items, list):
                raise ValueError("queries is not a list")
            tried_lower = {str(item).strip().casefold() for item in tried}
            out = []
            for item in items:
                phrase = re.sub(r"[^a-zA-Z0-9\s-]", " ", str(item)).strip()
                phrase = re.sub(r"\s+", " ", phrase)
                if not phrase or phrase.casefold() in tried_lower:
                    continue
                if phrase.casefold() in {value.casefold() for value in out}:
                    continue
                words = phrase.split()
                if len(words) > 4:
                    phrase = " ".join(words[:4])
                if phrase:
                    out.append(phrase)
            if not out:
                raise ValueError("no new search phrases")
            self.failures = 0
            self.note = ""
            self.used_model = MODEL_ID
            return out[:3]
        except Exception as exc:
            self.failures += 1
            self.note = "Groq returned unusable improved searches: %s" % type(exc).__name__
            raise RuntimeError(self.note)
