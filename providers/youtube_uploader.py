from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = ROOT.parent
SHORTS_CSV = ROOT / "data" / "shorts.csv"
DEFAULT_CLIENT_SECRETS = WORKSPACE_ROOT / "youtube_client_secret.json"
DEFAULT_TOKEN_JSON = WORKSPACE_ROOT / "youtube_oauth_token.json"
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]


def client_secrets_path() -> Path:
    raw = os.environ.get("BUFFET_YOUTUBE_CLIENT_SECRETS")
    return Path(raw).expanduser() if raw else DEFAULT_CLIENT_SECRETS


def token_path() -> Path:
    raw = os.environ.get("BUFFET_YOUTUBE_TOKEN_JSON")
    return Path(raw).expanduser() if raw else DEFAULT_TOKEN_JSON


def load_credentials() -> Credentials:
    path = token_path()
    if not path.exists():
        raise SystemExit(f"Missing YouTube token JSON at {path}. Connect YouTube in Buffet first.")

    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    if creds.valid:
        return creds
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        path.write_text(creds.to_json(), encoding="utf-8")
        return creds
    raise SystemExit("YouTube token is invalid and could not be refreshed. Reconnect YouTube in Buffet.")


def build_service():
    return build("youtube", "v3", credentials=load_credentials())


def derive_title(video_path: Path) -> str:
    title = video_path.stem.replace("_", " ").replace("-", " ").strip()
    return title[:100] or "Untitled upload"


def title_for_timeline_key(timeline_key: str) -> str:
    if not timeline_key or not SHORTS_CSV.exists():
        return ""
    with SHORTS_CSV.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if str(row.get("timeline_key", "")).strip() == timeline_key:
                return str(row.get("title", "")).strip()
    return ""


def upload_from_payload(payload_path: Path) -> dict[str, str]:
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    video_path = Path(payload["post"]["video_path"]).expanduser()
    description = str(payload["post"]["description"])
    timeline_key = str(payload.get("meta", {}).get("timeline_key", "")).strip()
    if not video_path.exists():
        raise SystemExit(f"Video file not found: {video_path}")

    youtube = build_service()
    title = title_for_timeline_key(timeline_key) or derive_title(video_path)
    body = {
        "snippet": {
            "title": title,
            "description": description,
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
        },
    }

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=MediaFileUpload(str(video_path), resumable=True),
    )
    response = None
    while response is None:
        _, response = request.next_chunk()

    video_id = response["id"]
    return {
        "status": "posted",
        "external_ref": video_id,
        "note": "Uploaded to YouTube as private. Review, then publish from Buffet.",
    }


def publish_video(video_id: str) -> dict[str, str]:
    youtube = build_service()
    current = youtube.videos().list(part="snippet,status", id=video_id).execute()
    items = current.get("items", [])
    if not items:
        raise SystemExit(f"YouTube video not found: {video_id}")

    item = items[0]
    item["status"]["privacyStatus"] = "public"
    youtube.videos().update(part="snippet,status", body=item).execute()
    return {
        "status": "posted",
        "external_ref": video_id,
        "note": f"YouTube video {video_id} is now public.",
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Buffet YouTube uploader.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    upload_parser = subparsers.add_parser("upload", help="Upload a Buffet payload as a private video.")
    upload_parser.add_argument("payload", type=Path)

    publish_parser = subparsers.add_parser("publish", help="Flip a YouTube video to public.")
    publish_parser.add_argument("--video-id", required=True)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.command == "upload":
        result = upload_from_payload(args.payload)
    else:
        result = publish_video(args.video_id)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
