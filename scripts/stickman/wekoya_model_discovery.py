"""Safe, single-request Wekoya model discovery using Python standard library only."""
import json
import os
import sys
import urllib.error
import urllib.request

BASE_URL = "https://wekoya-api.wekoya.tech/v1"
MAX_BYTES = 256 * 1024


def main():
    key = os.environ.get("WEKOYA_API_KEY", "").strip()
    if not key:
        print(json.dumps({"ok": False, "error": "missing_secret", "secret_name": "WEKOYA_API_KEY"}))
        return 2

    request = urllib.request.Request(
        BASE_URL + "/models",
        headers={
            "Authorization": "Bearer " + key,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status = response.status
            raw = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        # Never print provider response bodies; they can contain sensitive data.
        print(json.dumps({"ok": False, "http_status": exc.code, "error": "provider_http_error"}))
        return 1
    except (urllib.error.URLError, TimeoutError):
        print(json.dumps({"ok": False, "error": "network_or_timeout"}))
        return 1

    if len(raw) > MAX_BYTES:
        print(json.dumps({"ok": False, "http_status": status, "error": "response_too_large"}))
        return 1
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        print(json.dumps({"ok": False, "http_status": status, "error": "invalid_json"}))
        return 1

    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        print(json.dumps({"ok": False, "http_status": status, "error": "unexpected_models_response"}))
        return 1

    ids = sorted({
        item.get("id") for item in items
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and 0 < len(item["id"]) <= 160
    })
    print(json.dumps({
        "ok": 200 <= status < 300,
        "http_status": status,
        "request_count": 1,
        "endpoint": BASE_URL + "/models",
        "models_count": len(ids),
        "model_ids": ids,
    }, indent=2, sort_keys=True))
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    raise SystemExit(main())
