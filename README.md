# Buffet

Local short workflow tool for plain video uploads with descriptions.

This stores timeline and source data in local CSVs and can upload directly per
platform. It does **not** bypass platform auth, API, or compliance limits. Each
platform can either:

- run a real hook command that you configure
- use the built-in YouTube uploader

## What it does

- exports Resolve timeline data into local CSVs
- supports YouTube, X, Instagram, and TikTok as delivery targets
- stores short state in `data/shorts.csv`, `data/chunks.csv`, and `data/sources.csv`
- uploads directly instead of queueing through SQLite

## Run

```bash
python3 Buffet/app.py
```

Then open:

```text
http://127.0.0.1:8781
```

## Hook commands

Set one environment variable per platform if you have a real uploader:

```bash
export BUFFET_YOUTUBE_CMD="python3 Buffet/providers/mock_success.py {payload}"
export BUFFET_X_CMD="python3 Buffet/providers/mock_success.py {payload}"
export BUFFET_INSTAGRAM_CMD="python3 Buffet/providers/mock_success.py {payload}"
export BUFFET_TIKTOK_CMD="python3 Buffet/providers/mock_success.py {payload}"
```

YouTube has a built-in provider. If these files exist and the Google libraries are
installed, Buffet will use the built-in YouTube uploader automatically even without
`BUFFET_YOUTUBE_CMD`:

```text
/Users/diego/Desktop/Alignment/Moloclips/youtube_client_secret.json
/Users/diego/Desktop/Alignment/Moloclips/youtube_oauth_token.json
```

Install the required libraries once:

```bash
uv venv .venv
.venv/bin/pip install -r Buffet/requirements.txt
```

Then in Buffet:

1. Copy your downloaded Google OAuth client JSON to `youtube_client_secret.json`
2. Open Buffet
3. Run Buffet with `.venv/bin/python Buffet/app.py`
4. Click `Connect YouTube`
5. Approve access in the browser

YouTube uploads are sent as `private` by default.

Rules:

- `{payload}` is replaced with the path to a JSON file containing the delivery payload.
- if `{payload}` is omitted, Buffet appends the payload path as the final argument
- command exit code `0` means success
- command stdout may optionally be JSON like:

```json
{
  "status": "posted",
  "external_ref": "abc123",
  "note": "Uploaded successfully."
}
```

Allowed statuses from a hook:

- `posted`
- `needs_action`
- `failed`

If no command is configured for a platform, Buffet returns an error for that upload.

## Payload shape

```json
{
  "delivery": {
    "id": 4,
    "platform": "youtube",
    "attempts": 1,
    "scheduled_for": "2026-04-01T10:30:00-07:00"
  },
  "post": {
    "id": 3,
    "video_path": "/Users/diego/Desktop/video.mp4",
    "description": "Caption or description here",
    "scheduled_for": "2026-04-01T10:30:00-07:00"
  },
  "meta": {
    "generated_at": "2026-04-01T10:25:00-07:00",
    "workspace_root": "/Users/diego/Desktop/Alignment/Moloclips/Buffet"
  }
}
```

## Current boundary

This ships the CSV export and direct upload layer, not turnkey OAuth/API clients.

That is deliberate:

- YouTube, X, Instagram, and TikTok each require separate app credentials
- some platforms require audits or restricted access for direct posting
- keeping the integration boundary as hook commands lets you wire real uploaders
  without changing the Buffet UI

Current status by platform:

- YouTube: real OAuth connect flow plus private upload and manual publish
- X: placeholder hook boundary only
- Instagram: placeholder hook boundary only
- TikTok: placeholder hook boundary only

The included `providers/mock_success.py` is still useful for testing non-YouTube hooks.
