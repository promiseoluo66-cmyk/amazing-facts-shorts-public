# Amazing Facts Shorts — Public Source Snapshot

This is a **curated public source snapshot** of the private Amazing Facts Shorts project. It uses fresh Git history and is not a full mirror of the private repository.

## Included
- Reviewed Stickman Engine and selected video/fact-processing modules
- Source and unit tests that run without production credentials
- A public CI workflow using GitHub's standard hosted runner

## Intentionally excluded
- Production YouTube upload, Telegram delivery, and scheduled production workflows
- Personal Telegram chat identifiers and private operational settings
- API credentials, local credential files, Make integration backups
- Generated videos, audio, logs, analytics, job records, and private data files
- Tests that require the excluded production workflows

## Run the included tests
```bash
python -m pip install pytest requests pyyaml -r requirements-stickman.txt
PYTHONPATH=scripts python -m pytest -q tests/
```

Production credentials must never be committed. The approval module reads `TELEGRAM_CHAT_ID` from the environment; no personal chat ID is embedded in this public copy.


## Stickman V2 model provider

Stickman V2 uses Wekoya Bridge's OpenAI-compatible Chat Completions API. Configure the GitHub Actions secret `WEKOYA_API_KEY`; never commit the key. The manual-only benchmark evaluates `deepseek-v4.1-flash` and `inkling-2-mini` with one request per model and no retries. Running that workflow makes paid API requests against the Bridge balance; offline CI does not call the provider.
