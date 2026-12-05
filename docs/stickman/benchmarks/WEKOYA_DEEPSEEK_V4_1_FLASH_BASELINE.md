# Wekoya DeepSeek V4.1 Flash 1017 — Verified Baseline

**Repository:** `promiseoluo66-cmyk/amazing-facts-shorts-public`  
**Benchmark code branch:** `fix/stickman-v2-benchmark`  
**Workflow dispatcher:** `.github/workflows/wekoya-deepseek-v4-flash-single-test.yml` on `main`  
**Workflow run:** [#47509445628](https://github.com/promiseoluo66-cmyk/amazing-facts-shorts-public/actions/runs/47509445628)  
**Run date:** 2026-12-05  
**Workflow result:** success

## Verified result

| Check | Result |
|---|---|
| Requested model | `deepseek-v4.1-flash` |
| Served model | `deepseek-v4.1-flash` |
| Exact model match | pass |
| HTTP status | 200 |
| API request count | 1 |
| Retry count | 0 |
| Scene count | 7 |
| Schema validation | pass |
| Finish reason | stop |
| Latency | 2,706 ms |
| Prompt tokens | 815 |
| Completion tokens | 407 |
| Total tokens | 1,222 |

## Sanitized run evidence

```json
{
  "test": "wekoya_deepseek_v4_1_flash_1017",
  "model": "deepseek-v4.1-flash",
  "served_model": "deepseek-v4.1-flash",
  "model_match": true,
  "request_count": 1,
  "http_status": 200,
  "latency_ms": 2706,
  "finish_reason": "stop",
  "usage": {
    "prompt_tokens": 815,
    "completion_tokens": 407,
    "total_tokens": 1222
  },
  "scene_count": 7,
  "schema_validation": "pass",
  "error": null,
  "failure_stage": null,
  "decision_diagnostic": null
}
```

## Safety and scope

- Exactly one live completion request was made for this approved test.
- No automatic retry or second model request was made.
- No API key, authorization header, or other secret is recorded here.
- This is a successful single-scene-plan generation/schema baseline, not proof of full Stickman video rendering or production readiness.
- Future comparisons should preserve this run as the known-good reference. Any additional live API request requires separate explicit approval.
