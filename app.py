from __future__ import annotations

import argparse
import csv
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = ROOT.parent
STATIC_DIR = ROOT / "static"
DATA_DIR = ROOT / "data"
OUTBOX_DIR = ROOT / "outbox"
UPLOADS_DIR = ROOT / "uploads"
LOCAL_TZ = datetime.now().astimezone().tzinfo
PLATFORMS = ("youtube", "x", "instagram", "tiktok")
SHORTS_DIR = Path("/Volumes/Mac-Windows/Moloclips/Shorts")
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
DEFAULT_YOUTUBE_CLIENT_SECRETS = WORKSPACE_ROOT / "youtube_client_secret.json"
DEFAULT_YOUTUBE_TOKEN_JSON = WORKSPACE_ROOT / "youtube_oauth_token.json"
YOUTUBE_OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]
DOC_LINKS = {
    "youtube": "https://developers.google.com/youtube/v3/guides/authentication",
    "x": "https://developer.x.com/en/docs/twitter-api",
    "instagram": "https://www.postman.com/meta/instagram/folder/wnu175n/publish-content",
    "tiktok": "https://developers.tiktok.com/doc/content-posting-api-get-started//",
}
TOOLS_DIR = ROOT / "tools"
MASTER_SHORT_SCRIPT = TOOLS_DIR / "master_short_audio.py"
EXPORT_TIMELINE_DATA_SCRIPT = TOOLS_DIR / "export_timeline_data.py"
SHORTS_CSV = DATA_DIR / "shorts.csv"
CHUNKS_CSV = DATA_DIR / "chunks.csv"
SOURCES_CSV = DATA_DIR / "sources.csv"
SOURCE_MAP_PATH = TOOLS_DIR / "source_video_names.json"
CAPTION_PROMPT_TEMPLATE = STATIC_DIR / "captionPrompt.txt"
YOUTUBE_API_KEY = (
    os.environ.get("BUFFET_YOUTUBE_API_KEY")
    or os.environ.get("YOUTUBE_API_KEY")
    or "AIzaSyD5BPcalpCygHYptpQigkLdA6TEkbt1UNI"
)
AUTH_REQUIREMENTS = {
    "youtube": {
        "env": [],
        "summary": "OAuth desktop client JSON plus a user-granted token with youtube.upload. Uploads default to private until you manually publish them.",
    },
    "x": {
        "env": [
            "BUFFET_X_CLIENT_ID",
            "BUFFET_X_CLIENT_SECRET",
            "BUFFET_X_REFRESH_TOKEN",
        ],
        "summary": "X developer app inside a project, write-capable access tier, OAuth user consent, and a stored refresh token.",
    },
    "instagram": {
        "env": [
            "BUFFET_INSTAGRAM_APP_ID",
            "BUFFET_INSTAGRAM_APP_SECRET",
            "BUFFET_INSTAGRAM_ACCESS_TOKEN",
            "BUFFET_INSTAGRAM_ACCOUNT_ID",
        ],
        "summary": "Meta app with Instagram publishing permissions, an Instagram professional account, and a long-lived user token plus account id.",
    },
    "tiktok": {
        "env": [
            "BUFFET_TIKTOK_CLIENT_KEY",
            "BUFFET_TIKTOK_CLIENT_SECRET",
            "BUFFET_TIKTOK_REFRESH_TOKEN",
            "BUFFET_TIKTOK_OPEN_ID",
        ],
        "summary": "TikTok developer app with Login Kit and Content Posting API, approved video.publish scope, and a user token plus open_id.",
    },
}
YOUTUBE_OAUTH_PENDING: dict[str, Any] = {}
MAX_JOB_LOG_CHARS = 50000


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    return datetime.now(tz=LOCAL_TZ).isoformat(timespec="seconds")


def latest_shorts_video() -> Path:
    if not SHORTS_DIR.exists():
        raise ValueError(f"Shorts directory not found: {SHORTS_DIR}")
    candidates = [
        path
        for path in SHORTS_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS and not path.name.startswith("._")
    ]
    if not candidates:
        raise ValueError(f"No video files found in {SHORTS_DIR}")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def save_uploaded_video(filename: str, body: bytes) -> Path:
    if not filename:
        raise ValueError("Missing uploaded filename.")
    safe_name = Path(filename).name
    suffix = Path(safe_name).suffix.lower()
    if suffix not in VIDEO_EXTENSIONS:
        raise ValueError(f"Unsupported video extension: {suffix or '(none)'}")
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    random_part = secrets.token_hex(4)
    target = UPLOADS_DIR / f"{timestamp}-{random_part}-{safe_name}"
    target.write_bytes(body)
    return target


def choose_video_file() -> Path:
    script = """
set chosenFile to choose file with prompt "Choose a short to master" of type {"public.movie"}
POSIX path of chosenFile
""".strip()
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(detail or "File selection canceled.")
    selected = Path(result.stdout.strip()).expanduser()
    if not selected.exists():
        raise ValueError(f"Selected file does not exist: {selected}")
    if selected.suffix.lower() not in VIDEO_EXTENSIONS:
        raise ValueError(f"Unsupported video extension: {selected.suffix or '(none)'}")
    return selected


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def normalize_shorts_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    normalized = []
    for row in rows:
        normalized.append(
            {
                "timeline_key": row.get("timeline_key", ""),
                "filename": row.get("filename", ""),
                "title": row.get("title", ""),
                "subtitles": row.get("subtitles", ""),
                "description": row.get("description", ""),
                "upload_date": row.get("upload_date", ""),
                "schedule_date": row.get("schedule_date", ""),
            }
        )
    return normalized


def read_shorts_rows() -> list[dict[str, str]]:
    return normalize_shorts_rows(read_csv_rows(SHORTS_CSV))


def timeline_key_for_filename(filename: str) -> str:
    normalized = filename.strip()
    if not normalized:
        return ""
    for row in read_shorts_rows():
        if row.get("filename", "").strip() == normalized:
            return row.get("timeline_key", "").strip()
    return ""


def short_row_for_filename(filename: str) -> dict[str, str] | None:
    normalized = filename.strip()
    if not normalized:
        return None
    for row in read_shorts_rows():
        if row.get("filename", "").strip() == normalized:
            return row
    return None


def write_shorts_rows(rows: list[dict[str, str]]) -> None:
    SHORTS_CSV.parent.mkdir(parents=True, exist_ok=True)
    with SHORTS_CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "timeline_key",
                "filename",
                "title",
                "subtitles",
                "description",
                "upload_date",
                "schedule_date",
            ],
        )
        writer.writeheader()
        writer.writerows(normalize_shorts_rows(rows))


def short_bundle_for_timeline(timeline_key: str) -> dict[str, Any] | None:
    shorts_rows = read_shorts_rows()
    current_row = next((row for row in shorts_rows if row.get("timeline_key") == timeline_key), None)
    if not current_row:
        return None

    chunks_rows = [row for row in read_csv_rows(CHUNKS_CSV) if row.get("timeline_key") == timeline_key]
    sources_by_id = {
        row["youtube_video_id"]: row
        for row in read_csv_rows(SOURCES_CSV)
        if row.get("youtube_video_id")
    }
    sources = []
    for youtube_video_id in {row["youtube_video_id"] for row in chunks_rows if row.get("youtube_video_id")}:
        source = sources_by_id.get(youtube_video_id)
        if not source:
            continue
        chunks = sorted(
            (
                {
                    "start": float(row["start"]),
                    "end": float(row["end"]),
                }
                for row in chunks_rows
                if row.get("youtube_video_id") == youtube_video_id
            ),
            key=lambda chunk: (chunk["start"], chunk["end"]),
        )
        total_runtime = sum(chunk["end"] - chunk["start"] for chunk in chunks)
        largest_chunk = max(chunks, key=lambda chunk: (chunk["end"] - chunk["start"], -chunk["start"]))
        sources.append(
            {
                "youtube_video_id": source["youtube_video_id"],
                "filename": source["filename"],
                "human_name": source["human_name"],
                "chunks": chunks,
                "total_runtime": round(total_runtime, 3),
                "largest_chunk_start": largest_chunk["start"],
                "largest_chunk_end": largest_chunk["end"],
            }
        )

    sources.sort(
        key=lambda source: (
            source["total_runtime"],
            source["largest_chunk_end"] - source["largest_chunk_start"],
            source["human_name"],
        ),
        reverse=True,
    )

    selected_source = sources[0] if sources else None
    selected_chunk_start = selected_source["largest_chunk_start"] if selected_source and selected_source["chunks"] else None
    return {
        "timeline_key": timeline_key,
        "filename": current_row.get("filename", ""),
        "title": current_row.get("title", ""),
        "subtitles": current_row.get("subtitles", ""),
        "description": current_row.get("description", ""),
        "upload_date": current_row.get("upload_date", ""),
        "schedule_date": current_row.get("schedule_date", ""),
        "sources": sources,
        "selected_source_id": selected_source["youtube_video_id"] if selected_source else None,
        "selected_chunk_start": selected_chunk_start,
    }


def current_short_bundle() -> dict[str, Any] | None:
    shorts_rows = read_shorts_rows()
    if not shorts_rows:
        return None
    return short_bundle_for_timeline(shorts_rows[-1]["timeline_key"])


def short_needs_export(timeline_key: str) -> bool:
    row = next((item for item in read_shorts_rows() if item.get("timeline_key") == timeline_key), None)
    if not row:
        return False
    if not row.get("subtitles", "").strip():
        return True
    for chunk in read_csv_rows(CHUNKS_CSV):
        if chunk.get("timeline_key") == timeline_key:
            return False
    return True


def short_tool_state() -> dict[str, Any]:
    latest_video: str | None = None
    latest_name: str | None = None
    latest_error: str | None = None
    try:
        latest = latest_shorts_video()
        latest_video = str(latest)
        latest_name = latest.name
    except ValueError as exc:
        latest_error = str(exc)
    return {
        "latest_short_path": latest_video,
        "latest_short_name": latest_name,
        "latest_short_error": latest_error,
        "current_short": current_short_bundle(),
        "shorts": read_shorts_rows(),
        "providers": available_ai_providers(),
    }


def save_short_description(timeline_key: str, description: str) -> None:
    rows = read_shorts_rows()
    found = False
    for row in rows:
        if row.get("timeline_key") == timeline_key:
            row["description"] = description
            found = True
            break
    if not found:
        raise ValueError(f"Timeline key not found: {timeline_key}")
    write_shorts_rows(rows)


def mark_short_uploaded(timeline_key: str) -> None:
    rows = read_shorts_rows()
    for row in rows:
        if row.get("timeline_key") == timeline_key:
            row["upload_date"] = now_iso()
            break
    write_shorts_rows(rows)


def save_short_schedule_date(timeline_key: str, schedule_date: str) -> None:
    rows = read_shorts_rows()
    found = False
    normalized = schedule_date.strip()
    for row in rows:
        if row.get("timeline_key") == timeline_key:
            row["schedule_date"] = normalized
            found = True
            break
    if not found:
        raise ValueError(f"Timeline key not found: {timeline_key}")
    write_shorts_rows(rows)


def add_source_template(filename: str, youtube_video_id: str, base_name: str, published_label: str) -> None:
    rows = read_csv_rows(SOURCES_CSV)
    human_name = f"{base_name.strip()} ({published_label})" if published_label else base_name.strip()
    for row in rows:
        if row.get("youtube_video_id") == youtube_video_id or row.get("filename") == filename:
            if youtube_video_id:
                row["youtube_video_id"] = youtube_video_id
            row["human_name"] = human_name
            with SOURCES_CSV.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=["youtube_video_id", "filename", "human_name"],
                )
                writer.writeheader()
                writer.writerows(rows)
            return
    rows.append(
        {
            "youtube_video_id": youtube_video_id,
            "filename": filename,
            "human_name": human_name,
        }
    )
    with SOURCES_CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["youtube_video_id", "filename", "human_name"])
        writer.writeheader()
        writer.writerows(rows)


def format_publish_date(iso_text: str) -> str:
    parsed = datetime.fromisoformat(iso_text.replace("Z", "+00:00"))
    return f"{parsed.strftime('%b')} {parsed.day}, {parsed.year}"


def fetch_youtube_publish_dates(video_ids: list[str]) -> dict[str, str]:
    if not video_ids:
        return {}
    if not YOUTUBE_API_KEY:
        return {}
    params = urllib.parse.urlencode(
        {
            "part": "snippet",
            "id": ",".join(video_ids),
            "key": YOUTUBE_API_KEY,
            "maxResults": len(video_ids),
        }
    )
    url = f"https://www.googleapis.com/youtube/v3/videos?{params}"
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        return {}
    results = {}
    for item in payload.get("items", []):
        video_id = item.get("id")
        published_at = item.get("snippet", {}).get("publishedAt")
        if video_id and published_at:
            results[video_id] = format_publish_date(published_at)
    return results


def resolve_cli(name: str) -> str | None:
    path = shutil.which(name)
    if path:
        return path
    candidate = Path.home() / ".npm-global" / "bin" / name
    if candidate.exists():
        return str(candidate)
    return None


def available_ai_providers() -> list[dict[str, str]]:
    providers: list[dict[str, str]] = []
    if resolve_cli("codex"):
        providers.append({"name": "codex", "label": "Codex"})
    if resolve_cli("gemini"):
        providers.append({"name": "gemini", "label": "Gemini"})
    if resolve_cli("claude"):
        providers.append({"name": "claude", "label": "Claude"})
    return providers


def build_caption_prompt() -> str:
    short = current_short_bundle()
    if not short:
        raise ValueError("No short data available yet.")
    template = CAPTION_PROMPT_TEMPLATE.read_text(encoding="utf-8")
    sources = "; ".join(source["human_name"] for source in short["sources"])
    return template.format(
        sources=sources,
        subtitles=short.get("subtitles", ""),
        description=short.get("description", ""),
    )


def provider_command(provider: str, prompt: str) -> list[str]:
    cli_path = resolve_cli(provider)
    if not cli_path:
        raise ValueError(f"Provider unavailable: {provider}")
    if provider == "codex":
        return [cli_path, "exec", "--skip-git-repo-check", prompt]
    if provider == "claude":
        return [cli_path, "-p", prompt]
    if provider == "gemini":
        return [cli_path, "-p", prompt]
    raise ValueError(f"Unsupported provider: {provider}")


@dataclass
class AiJob:
    id: str
    provider: str
    command: list[str]
    started_at: str
    status: str = "running"
    log: str = ""
    returncode: int | None = None
    process: subprocess.Popen[str] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def append(self, text: str) -> None:
        if not text:
            return
        with self.lock:
            self.log += text
            if len(self.log) > MAX_JOB_LOG_CHARS:
                self.log = self.log[-MAX_JOB_LOG_CHARS:]

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "id": self.id,
                "provider": self.provider,
                "started_at": self.started_at,
                "status": self.status,
                "log": self.log,
                "returncode": self.returncode,
            }


class AiJobManager:
    def __init__(self) -> None:
        self._jobs: dict[str, AiJob] = {}
        self._lock = threading.Lock()

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self._jobs.values())
        jobs.sort(key=lambda job: job.started_at, reverse=True)
        return [job.snapshot() for job in jobs]

    def start(self, provider: str, prompt: str) -> dict[str, Any]:
        command = provider_command(provider, prompt)
        job = AiJob(
            id=uuid.uuid4().hex[:8],
            provider=provider,
            command=command,
            started_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        proc = subprocess.Popen(
            command,
            cwd=str(WORKSPACE_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        job.process = proc
        with self._lock:
            self._jobs[job.id] = job
        thread = threading.Thread(target=self._watch_job, args=(job,), daemon=True)
        thread.start()
        return job.snapshot()

    def _watch_job(self, job: AiJob) -> None:
        assert job.process is not None
        assert job.process.stdout is not None
        for line in job.process.stdout:
            job.append(line)
        returncode = job.process.wait()
        with job.lock:
            job.returncode = returncode
            job.status = "succeeded" if returncode == 0 else "failed"


AI_JOB_MANAGER = AiJobManager()


def run_external_command(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, cwd=str(cwd), check=False)


def master_short(file_path: str | None = None) -> dict[str, Any]:
    cmd = ["python3", str(MASTER_SHORT_SCRIPT), "--in-place"]
    if file_path:
        cmd.extend(["--file", file_path])
    else:
        cmd.append("--latest")
    result = run_external_command(cmd, TOOLS_DIR)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "Mastering failed.")
    return {
        "cmd": cmd,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


def export_timeline_data(timeline_key: str = "") -> dict[str, Any]:
    cmd = ["python3", str(EXPORT_TIMELINE_DATA_SCRIPT), "--source-map", str(SOURCE_MAP_PATH)]
    if timeline_key:
        cmd.extend(["--timeline-key", timeline_key])
    result = run_external_command(cmd, TOOLS_DIR)
    if result.returncode != 0:
        try:
            payload = json.loads(result.stdout.strip())
        except json.JSONDecodeError:
            payload = None
        if payload and payload.get("error") == "missing_sources":
            raise ValueError(json.dumps(payload))
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "Export failed.")
    payload = json.loads(result.stdout.strip())
    return {
        "cmd": cmd,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "short": payload,
    }


def load_or_refresh_short_for_filename(filename: str, force_refresh: bool = False) -> dict[str, Any]:
    row = short_row_for_filename(filename)
    if not row:
        return {
            "mapped_timeline_key": "",
            "auto_exported": False,
            "short": None,
            "state": short_tool_state(),
        }

    timeline_key = row.get("timeline_key", "").strip()
    if not timeline_key:
        return {
            "mapped_timeline_key": "",
            "auto_exported": False,
            "short": None,
            "state": short_tool_state(),
        }

    if force_refresh or short_needs_export(timeline_key):
        result = export_timeline_data(timeline_key)
        return {
            "mapped_timeline_key": timeline_key,
            "auto_exported": True,
            "short": result["short"],
            "state": short_tool_state(),
        }

    return {
        "mapped_timeline_key": timeline_key,
        "auto_exported": False,
        "short": short_bundle_for_timeline(timeline_key),
        "state": short_tool_state(),
    }


def command_for_platform(platform: str) -> str | None:
    configured = os.environ.get(f"BUFFET_{platform.upper()}_CMD")
    if configured:
        return configured
    if platform == "youtube" and youtube_auth_ready():
        return f"{shlex.quote(sys.executable)} {shlex.quote(str(ROOT / 'providers' / 'youtube_uploader.py'))} upload {{payload}}"
    return None


def youtube_client_secrets_path() -> Path:
    raw = os.environ.get("BUFFET_YOUTUBE_CLIENT_SECRETS")
    return Path(raw).expanduser() if raw else DEFAULT_YOUTUBE_CLIENT_SECRETS


def youtube_token_path() -> Path:
    raw = os.environ.get("BUFFET_YOUTUBE_TOKEN_JSON")
    return Path(raw).expanduser() if raw else DEFAULT_YOUTUBE_TOKEN_JSON


def youtube_google_libs_available() -> bool:
    try:
        from google_auth_oauthlib.flow import Flow  # noqa: F401
        from google.oauth2.credentials import Credentials  # noqa: F401
    except ModuleNotFoundError:
        return False
    return True


def youtube_auth_ready() -> bool:
    return (
        youtube_google_libs_available()
        and youtube_client_secrets_path().exists()
        and youtube_token_path().exists()
    )


def start_youtube_oauth(host: str, port: int) -> str:
    if not youtube_google_libs_available():
        raise RuntimeError(
            "Missing Google auth libraries. Install: python3 -m pip install google-auth-oauthlib google-api-python-client google-auth-httplib2"
        )
    client_secrets = youtube_client_secrets_path()
    if not client_secrets.exists():
        raise RuntimeError(
            f"Missing YouTube OAuth client secret JSON at {client_secrets}"
        )

    from google_auth_oauthlib.flow import Flow

    redirect_uri = f"http://{host}:{port}/oauth/youtube/callback"
    flow = Flow.from_client_secrets_file(str(client_secrets), scopes=YOUTUBE_OAUTH_SCOPES)
    flow.redirect_uri = redirect_uri
    authorization_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    YOUTUBE_OAUTH_PENDING.clear()
    YOUTUBE_OAUTH_PENDING.update(
        {
            "state": state,
            "redirect_uri": redirect_uri,
            "client_secrets": str(client_secrets),
            "code_verifier": flow.code_verifier,
            "created_at": now_iso(),
        }
    )
    return authorization_url


def finish_youtube_oauth(query: dict[str, list[str]]) -> str:
    state = query.get("state", [""])[0]
    code = query.get("code", [""])[0]
    error = query.get("error", [""])[0]
    if error:
        raise RuntimeError(f"YouTube auth failed: {error}")
    if not state or not code:
        raise RuntimeError("Missing OAuth state or code.")
    expected = YOUTUBE_OAUTH_PENDING.get("state")
    if not expected or state != expected:
        raise RuntimeError("OAuth state mismatch. Start the YouTube connect flow again.")

    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_secrets_file(
        YOUTUBE_OAUTH_PENDING["client_secrets"],
        scopes=YOUTUBE_OAUTH_SCOPES,
        state=state,
    )
    flow.redirect_uri = YOUTUBE_OAUTH_PENDING["redirect_uri"]
    flow.code_verifier = YOUTUBE_OAUTH_PENDING["code_verifier"]
    flow.fetch_token(code=code)
    token_path = youtube_token_path()
    token_path.write_text(flow.credentials.to_json(), encoding="utf-8")
    YOUTUBE_OAUTH_PENDING.clear()
    return f"Saved YouTube token to {token_path}"

def auth_state() -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for platform, config in AUTH_REQUIREMENTS.items():
        env_names = config["env"]
        present = [name for name in env_names if os.environ.get(name)]
        payload[platform] = {
            "env": env_names,
            "present": present,
            "ready": len(present) == len(env_names),
            "summary": config["summary"],
            "docs_url": DOC_LINKS[platform],
        }
    youtube_state = payload["youtube"]
    youtube_state.update(
        {
            "client_secret_path": str(youtube_client_secrets_path()),
            "token_path": str(youtube_token_path()),
            "client_secret_present": youtube_client_secrets_path().exists(),
            "token_present": youtube_token_path().exists(),
            "google_libs": youtube_google_libs_available(),
            "ready": youtube_auth_ready(),
            "connect_enabled": youtube_google_libs_available()
            and youtube_client_secrets_path().exists(),
        }
    )
    return payload


def quick_actions_state() -> dict[str, Any]:
    latest_video: str | None = None
    latest_name: str | None = None
    latest_error: str | None = None
    try:
        latest = latest_shorts_video()
        latest_video = str(latest)
        latest_name = latest.name
    except ValueError as exc:
        latest_error = str(exc)
    return {
        "shorts_dir": str(SHORTS_DIR),
        "latest_video_path": latest_video,
        "latest_video_name": latest_name,
        "latest_video_error": latest_error,
    }


@dataclass
class UploadResult:
    platform: str
    status: str
    note: str | None = None
    external_ref: str | None = None
    command_used: str | None = None


def invoke_platform(platform: str, payload: dict[str, Any]) -> UploadResult:
    command_template = command_for_platform(platform)
    if not command_template:
        raise ValueError(f"No upload command configured for {platform}.")

    payload_path = OUTBOX_DIR / f"payload-{platform}-{uuid.uuid4().hex[:8]}.json"
    payload_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    command_string = command_template.format(payload=str(payload_path))
    argv = shlex.split(command_string)
    if "{payload}" not in command_template:
        argv.append(str(payload_path))

    completed = subprocess.run(
        argv,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    stdout = completed.stdout.strip()
    stderr = completed.stderr.strip()

    if completed.returncode != 0:
        detail = stderr or stdout or f"Exit code {completed.returncode}"
        raise RuntimeError(detail)

    if stdout:
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            data = {"note": stdout}
    else:
        data = {}

    status = str(data.get("status", "posted"))
    note = data.get("note")
    external_ref = data.get("external_ref")
    return UploadResult(
        platform=platform,
        status=status,
        note=note,
        external_ref=external_ref,
        command_used=" ".join(argv),
    )


def direct_upload(platform: str, video_path: str, description: str, timeline_key: str = "") -> dict[str, Any]:
    normalized = platform.strip().lower()
    if normalized not in PLATFORMS:
        raise ValueError(f"Unsupported platform: {platform}")

    resolved_path = Path(video_path).expanduser()
    if not resolved_path.exists():
        raise ValueError(f"Video path does not exist: {resolved_path}")
    if not description.strip():
        raise ValueError("Description is required.")

    payload = {
        "delivery": {
            "platform": normalized,
            "requested_at": now_iso(),
        },
        "post": {
            "video_path": str(resolved_path),
            "description": description,
        },
        "meta": {
            "generated_at": now_iso(),
            "workspace_root": str(ROOT),
            "timeline_key": timeline_key,
        },
    }
    result = invoke_platform(normalized, payload)
    if timeline_key and result.status == "posted":
        mark_short_uploaded(timeline_key)
    return {
        "ok": True,
        "platform": normalized,
        "status": result.status,
        "note": result.note,
        "external_ref": result.external_ref,
        "command_used": result.command_used,
    }


def json_response(handler: BaseHTTPRequestHandler, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def text_response(
    handler: BaseHTTPRequestHandler,
    status: int,
    content_type: str,
    body: bytes,
) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class BuffetHandler(BaseHTTPRequestHandler):
    server_version = "Buffet/0.1"

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/":
            body = (STATIC_DIR / "index.html").read_bytes()
            text_response(self, HTTPStatus.OK, "text/html; charset=utf-8", body)
            return
        if parsed.path == "/app.js":
            body = (STATIC_DIR / "app.js").read_bytes()
            text_response(self, HTTPStatus.OK, "application/javascript; charset=utf-8", body)
            return
        if parsed.path == "/styles.css":
            body = (STATIC_DIR / "styles.css").read_bytes()
            text_response(self, HTTPStatus.OK, "text/css; charset=utf-8", body)
            return
        if parsed.path == "/captionPrompt.txt":
            body = CAPTION_PROMPT_TEMPLATE.read_bytes()
            text_response(self, HTTPStatus.OK, "text/plain; charset=utf-8", body)
            return
        if parsed.path == "/api/tool/state":
            json_response(self, HTTPStatus.OK, {"ok": True, **short_tool_state()})
            return
        if parsed.path == "/api/tool/jobs":
            json_response(self, HTTPStatus.OK, {"ok": True, "jobs": AI_JOB_MANAGER.list_jobs()})
            return
        if parsed.path == "/api/tool/pick-file":
            try:
                selected = choose_video_file()
                try:
                    load_result = load_or_refresh_short_for_filename(selected.name, force_refresh=False)
                except ValueError as exc:
                    try:
                        payload = json.loads(str(exc))
                    except json.JSONDecodeError:
                        raise
                    missing_sources = payload.get("missing_sources", [])
                    publish_dates = fetch_youtube_publish_dates(
                        [item.get("youtube_video_id", "") for item in missing_sources if item.get("youtube_video_id")]
                    )
                    enriched = []
                    for item in missing_sources:
                        video_id = item.get("youtube_video_id", "")
                        enriched.append(
                            {
                                **item,
                                "publish_date": publish_dates.get(video_id, ""),
                                "youtube_url": f"https://www.youtube.com/watch?v={video_id}" if video_id else "",
                            }
                        )
                    json_response(
                        self,
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "path": str(selected),
                            "filename": selected.name,
                            "auto_exported": False,
                            "mapped_timeline_key": timeline_key_for_filename(selected.name),
                            "missing_sources": enriched,
                            "state": short_tool_state(),
                        },
                    )
                    return
                json_response(
                    self,
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "path": str(selected),
                        "filename": selected.name,
                        **load_result,
                    },
                )
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/oauth/youtube/callback":
            try:
                message = finish_youtube_oauth(parse_qs(parsed.query))
                body = (
                    "<!DOCTYPE html><html><body style=\"font-family:sans-serif;padding:24px;\">"
                    f"<h1>YouTube connected</h1><p>{message}</p><p>You can close this tab and return to Buffet.</p>"
                    "</body></html>"
                ).encode("utf-8")
                text_response(self, HTTPStatus.OK, "text/html; charset=utf-8", body)
            except Exception as exc:
                body = (
                    "<!DOCTYPE html><html><body style=\"font-family:sans-serif;padding:24px;\">"
                    f"<h1>YouTube connect failed</h1><pre>{exc}</pre>"
                    "</body></html>"
                ).encode("utf-8")
                text_response(self, HTTPStatus.BAD_REQUEST, "text/html; charset=utf-8", body)
            return
        json_response(self, HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/tool/master-latest":
            try:
                result = master_short()
                json_response(self, HTTPStatus.OK, {"ok": True, **result, "state": short_tool_state()})
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/tool/master-file":
            try:
                payload = self.read_json()
                video_path = str(payload.get("video_path", "")).strip()
                if not video_path:
                    raise ValueError("Video path is required.")
                result = master_short(video_path)
                json_response(self, HTTPStatus.OK, {"ok": True, **result, "state": short_tool_state()})
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/tool/export":
            try:
                payload = self.read_json()
                result = export_timeline_data()
                json_response(self, HTTPStatus.OK, {"ok": True, **result, "state": short_tool_state()})
            except ValueError as exc:
                try:
                    payload = json.loads(str(exc))
                except json.JSONDecodeError:
                    json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                missing_sources = payload.get("missing_sources", [])
                publish_dates = fetch_youtube_publish_dates(
                    [item.get("youtube_video_id", "") for item in missing_sources if item.get("youtube_video_id")]
                )
                enriched = []
                for item in missing_sources:
                    video_id = item.get("youtube_video_id", "")
                    enriched.append(
                        {
                            **item,
                            "publish_date": publish_dates.get(video_id, ""),
                            "youtube_url": f"https://www.youtube.com/watch?v={video_id}" if video_id else "",
                        }
                    )
                json_response(
                    self,
                    HTTPStatus.BAD_REQUEST,
                    {"error": "missing_sources", "missing_sources": enriched},
                )
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/tool/load-file":
            request_payload: dict[str, Any] = {}
            try:
                request_payload = self.read_json()
                filename = str(request_payload.get("filename", "")).strip()
                force_refresh = bool(request_payload.get("force_refresh", False))
                if not filename:
                    raise ValueError("Filename is required.")
                result = load_or_refresh_short_for_filename(filename, force_refresh=force_refresh)
                json_response(self, HTTPStatus.OK, {"ok": True, **result})
            except ValueError as exc:
                try:
                    payload = json.loads(str(exc))
                except json.JSONDecodeError:
                    json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                missing_sources = payload.get("missing_sources", [])
                publish_dates = fetch_youtube_publish_dates(
                    [item.get("youtube_video_id", "") for item in missing_sources if item.get("youtube_video_id")]
                )
                enriched = []
                for item in missing_sources:
                    video_id = item.get("youtube_video_id", "")
                    enriched.append(
                        {
                            **item,
                            "publish_date": publish_dates.get(video_id, ""),
                            "youtube_url": f"https://www.youtube.com/watch?v={video_id}" if video_id else "",
                        }
                    )
                json_response(
                    self,
                    HTTPStatus.BAD_REQUEST,
                    {
                        "error": "missing_sources",
                        "missing_sources": enriched,
                        "mapped_timeline_key": timeline_key_for_filename(str(request_payload.get("filename", "")).strip()),
                    },
                )
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/tool/add-source":
            try:
                payload = self.read_json()
                filename = str(payload.get("filename", "")).strip()
                youtube_video_id = str(payload.get("youtube_video_id", "")).strip()
                base_name = str(payload.get("base_name", "")).strip()
                publish_date = str(payload.get("publish_date", "")).strip()
                if not filename or not base_name:
                    raise ValueError("Filename and base name are required.")
                add_source_template(filename, youtube_video_id, base_name, publish_date)
                json_response(self, HTTPStatus.OK, {"ok": True})
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/tool/save-description":
            try:
                payload = self.read_json()
                timeline_key = str(payload.get("timeline_key", "")).strip()
                description = str(payload.get("description", ""))
                if not timeline_key:
                    raise ValueError("Timeline key is required.")
                save_short_description(timeline_key, description)
                json_response(self, HTTPStatus.OK, {"ok": True, "state": short_tool_state()})
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/tool/save-schedule":
            try:
                payload = self.read_json()
                timeline_key = str(payload.get("timeline_key", "")).strip()
                schedule_date = str(payload.get("schedule_date", ""))
                if not timeline_key:
                    raise ValueError("Timeline key is required.")
                save_short_schedule_date(timeline_key, schedule_date)
                json_response(self, HTTPStatus.OK, {"ok": True, "state": short_tool_state()})
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/tool/ai":
            try:
                payload = self.read_json()
                provider = str(payload.get("provider", "")).strip().lower()
                if provider not in {item["name"] for item in available_ai_providers()}:
                    raise ValueError(f"Provider unavailable: {provider}")
                prompt = build_caption_prompt()
                job = AI_JOB_MANAGER.start(provider, prompt)
                json_response(self, HTTPStatus.OK, {"ok": True, "job": job})
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/tool/upload-platform":
            try:
                payload = self.read_json()
                platform = str(payload.get("platform", "")).strip().lower()
                video_path = str(payload.get("video_path", "")).strip()
                description = str(payload.get("description", "")).strip()
                timeline_key = str(payload.get("timeline_key", "")).strip()
                if not video_path:
                    raise ValueError("Video path is required.")
                if not description:
                    raise ValueError("Description is required.")
                result = direct_upload(platform, video_path, description, timeline_key)
                json_response(
                    self,
                    HTTPStatus.OK,
                    {**result, "state": short_tool_state()},
                )
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/files/upload":
            try:
                filename = self.headers.get("X-Filename", "").strip()
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                saved = save_uploaded_video(filename, body)
                json_response(
                    self,
                    HTTPStatus.CREATED,
                    {
                        "ok": True,
                        "path": str(saved),
                        "filename": saved.name,
                        "original_filename": filename,
                    },
                )
            except ValueError as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if parsed.path == "/api/auth/youtube/start":
            try:
                url = start_youtube_oauth(self.server.server_address[0], self.server.server_address[1])
                json_response(self, HTTPStatus.OK, {"ok": True, "url": url})
            except Exception as exc:
                json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        json_response(self, HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def log_message(self, format: str, *args: Any) -> None:
        return

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        return json.loads(body or "{}")


def serve(host: str, port: int) -> None:
    ensure_dirs()
    httpd = ThreadingHTTPServer((host, port), BuffetHandler)
    try:
        print(f"Buffet running on http://{host}:{port}")
        print("Configured platform commands:")
        for platform in PLATFORMS:
            print(f"  {platform}: {command_for_platform(platform) or 'manual_outbox'}")
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Local scheduler for social video uploads.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8781)
    parser.add_argument("--check", action="store_true", help="Initialize storage and exit.")
    args = parser.parse_args()

    ensure_dirs()
    if args.check:
        print(f"Initialized Buffet at {ROOT}")
        return
    serve(args.host, args.port)


if __name__ == "__main__":
    main()
