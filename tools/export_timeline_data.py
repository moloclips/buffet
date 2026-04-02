#!/usr/bin/env python3
import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple


RESOLVE_SCRIPT_API = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
RESOLVE_SCRIPT_LIB = "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so"
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR.parent / "data"
DEFAULT_SOURCE_MAP = BASE_DIR / "source_video_names.json"
SHORTS_CSV = DATA_DIR / "shorts.csv"
CHUNKS_CSV = DATA_DIR / "chunks.csv"
SOURCES_CSV = DATA_DIR / "sources.csv"
MERGE_GAP_SECONDS = 30.0
VIDEO_ID_RE = re.compile(r"\(([^()]+)\)(?:\.[^.]+)?$")


def ensure_resolve_import():
    os.environ.setdefault("RESOLVE_SCRIPT_API", RESOLVE_SCRIPT_API)
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", RESOLVE_SCRIPT_LIB)

    pythonpath = os.environ.get("PYTHONPATH", "")
    modules_dir = f"{RESOLVE_SCRIPT_API}/Modules"
    examples_dir = f"{RESOLVE_SCRIPT_API}/Examples"
    extra_parts = [p for p in [modules_dir, examples_dir] if p not in pythonpath.split(":")]
    if extra_parts:
        os.environ["PYTHONPATH"] = ":".join([pythonpath, *extra_parts]).strip(":")
        sys.path[:0] = extra_parts
    else:
        sys.path[:0] = [p for p in [modules_dir, examples_dir] if p not in sys.path]

    try:
        from python_get_resolve import GetResolve  # type: ignore
    except Exception as exc:
        raise SystemExit(f"Failed to import Resolve API helper: {exc}")
    return GetResolve


def find_timeline(project, timeline_name: Optional[str]):
    if not timeline_name:
        timeline = project.GetCurrentTimeline()
        if timeline is None:
            raise SystemExit("No current timeline is open.")
        return timeline

    count = project.GetTimelineCount()
    for idx in range(1, count + 1):
        timeline = project.GetTimelineByIndex(idx)
        if timeline and timeline.GetName() == timeline_name:
            return timeline
    raise SystemExit(f"Timeline not found: {timeline_name}")


def find_timeline_by_key(project, timeline_key: str):
    if not timeline_key:
        raise SystemExit("Timeline key is required.")
    count = project.GetTimelineCount()
    for idx in range(1, count + 1):
        timeline = project.GetTimelineByIndex(idx)
        if timeline and timeline_identity(timeline) == timeline_key:
            return timeline
    raise SystemExit(f"Timeline key not found: {timeline_key}")


def get_sorted_track_items(timeline, track_type: str) -> List:
    items = []
    for track_index in range(1, timeline.GetTrackCount(track_type) + 1):
        items.extend(timeline.GetItemListInTrack(track_type, track_index) or [])
    return sorted(items, key=lambda item: (item.GetStart(), item.GetEnd()))


def normalize_subtitle_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\n", " ")).strip()


def collect_subtitles(timeline) -> List[str]:
    subtitles = []
    for item in get_sorted_track_items(timeline, "subtitle"):
        text = normalize_subtitle_text(item.GetName() or "")
        if text:
            subtitles.append(text)
    return subtitles


def first_text_plus_title(timeline) -> str:
    for item in get_sorted_track_items(timeline, "video"):
        fusion_count = 0
        try:
            fusion_count = int(item.GetFusionCompCount() or 0)
        except Exception:
            fusion_count = 0
        for index in range(1, fusion_count + 1):
            try:
                comp = item.GetFusionCompByIndex(index)
            except Exception:
                comp = None
            if comp is None:
                continue
            try:
                tools = comp.GetToolList() or {}
            except Exception:
                tools = {}
            for _, tool in tools.items():
                try:
                    attrs = tool.GetAttrs() or {}
                except Exception:
                    attrs = {}
                reg_id = str(attrs.get("TOOLS_RegID") or "")
                if reg_id != "TextPlus":
                    continue
                try:
                    value = tool.GetInput("StyledText")
                except Exception:
                    value = None
                if value is None:
                    continue
                text = normalize_subtitle_text(str(value))
                if text:
                    return text
    return ""


def media_item_info(item) -> Optional[Tuple[float, float, str, str]]:
    media_pool_item = item.GetMediaPoolItem()
    if media_pool_item is None:
        return None

    props = media_pool_item.GetClipProperty() or {}
    file_name = props.get("File Name") or media_pool_item.GetName() or item.GetName() or ""
    file_path = props.get("File Path") or ""
    source_start_time = item.GetSourceStartTime()

    if source_start_time is None:
        return None

    try:
        source_start_time = float(source_start_time)
    except (TypeError, ValueError):
        return None

    source_end_time = item.GetSourceEndTime()
    try:
        source_end_time = float(source_end_time)
    except (TypeError, ValueError):
        source_end_time = source_start_time

    return source_start_time, source_end_time, file_name, file_path


def extract_video_id(filename: str) -> str:
    match = VIDEO_ID_RE.search(filename)
    return match.group(1) if match else ""


def load_source_name_map(path: Path) -> Dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Source name map is not valid JSON: {path} ({exc})")
    if not isinstance(data, dict):
        raise SystemExit(f"Source name map must be a JSON object: {path}")
    return {str(key): str(value) for key, value in data.items()}


def resolve_source_label(source_name_map: Dict[str, str], file_path: str, file_name: str) -> str:
    return source_name_map.get(file_name, source_name_map.get(file_path, file_name))


def collect_source_segments(timeline) -> Dict[str, Dict[str, object]]:
    grouped: Dict[str, Dict[str, object]] = {}
    seen_segments = set()

    for track_type in ("video", "audio"):
        for item in get_sorted_track_items(timeline, track_type):
            info = media_item_info(item)
            if not info:
                continue

            source_start_time, source_end_time, file_name, file_path = info
            if not extract_video_id(file_name):
                continue
            if not file_path:
                continue

            key = (file_path, round(source_start_time, 3), round(source_end_time, 3))
            if key in seen_segments:
                continue
            seen_segments.add(key)

            entry = grouped.setdefault(
                file_path,
                {
                    "file_name": file_name,
                    "file_path": file_path,
                    "segments": [],
                },
            )
            entry["segments"].append((source_start_time, source_end_time))

    return grouped


def merge_segments(segments: List[Tuple[float, float]], max_gap: float) -> List[Tuple[float, float]]:
    if not segments:
        return []

    merged = []
    current_start, current_end = sorted(segments)[0]
    for next_start, next_end in sorted(segments)[1:]:
        if next_start - current_end <= max_gap:
            current_end = max(current_end, next_end)
            continue
        merged.append((current_start, current_end))
        current_start, current_end = next_start, next_end
    merged.append((current_start, current_end))
    return merged


def summarize_sources(
    timeline,
    source_name_map: Dict[str, str],
    merge_gap_seconds: float = MERGE_GAP_SECONDS,
) -> List[Dict[str, object]]:
    grouped = collect_source_segments(timeline)
    summaries = []
    for file_path, entry in grouped.items():
        file_name = str(entry["file_name"])
        segments = sorted(entry["segments"])
        merged_segments = merge_segments(segments, merge_gap_seconds)
        video_id = extract_video_id(file_name)
        if not video_id:
            continue

        sorted_chunks = sorted(
            merged_segments,
            key=lambda seg: (seg[1] - seg[0], -seg[0]),
            reverse=True,
        )
        total_runtime = sum(end - start for start, end in merged_segments)
        longest_chunk = sorted_chunks[0]
        summaries.append(
            {
                "display_name": resolve_source_label(source_name_map, file_path, file_name),
                "file_name": file_name,
                "file_path": file_path,
                "video_id": video_id,
                "merged_segments": sorted_chunks,
                "total_runtime": total_runtime,
                "longest_chunk": longest_chunk,
            }
        )

    return sorted(
        summaries,
        key=lambda item: (
            item["total_runtime"],
            item["longest_chunk"][1] - item["longest_chunk"][0],
            item["display_name"],
        ),
        reverse=True,
    )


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


def timeline_identity(timeline) -> str:
    candidate_values: list[str] = []

    for method_name in ("GetUniqueId", "GetUniqueID", "GetId", "GetID"):
        method = getattr(timeline, method_name, None)
        if callable(method):
            try:
                value = method()
            except Exception:
                value = None
            if value not in (None, ""):
                candidate_values.append(str(value))

    get_setting = getattr(timeline, "GetSetting", None)
    if callable(get_setting):
        for key in (
            "timelineUniqueId",
            "timelineUniqueID",
            "timelineId",
            "timelineID",
            "timelineUuid",
            "uuid",
        ):
            try:
                value = get_setting(key)
            except Exception:
                value = None
            if value not in (None, ""):
                candidate_values.append(str(value))

    for value in candidate_values:
        trimmed = value.strip()
        if trimmed:
            return trimmed
    timeline_name = timeline.GetName() or ""
    return f"name:{timeline_name}"


def latest_render_filename_for_timeline(project, timeline_name: str, target_dir: Optional[str] = None) -> str:
    try:
        jobs = project.GetRenderJobList() or []
    except Exception:
        jobs = []

    matching_jobs = []
    normalized_target_dir = str(target_dir or "").strip()
    for index, job in enumerate(jobs):
        if not isinstance(job, dict):
            continue
        if str(job.get("TimelineName") or "") != timeline_name:
            continue
        if normalized_target_dir and str(job.get("TargetDir") or "") != normalized_target_dir:
            continue

        render_job_name = str(job.get("RenderJobName") or "")
        match = re.search(r"(\d+)$", render_job_name)
        job_number = int(match.group(1)) if match else -1
        matching_jobs.append((job_number, index, str(job.get("OutputFilename") or "")))

    if not matching_jobs:
        return ""

    matching_jobs.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return matching_jobs[0][2]


def write_csv_rows(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})


def export_timeline_data(
    timeline_name: Optional[str],
    source_map_path: Path,
    timeline_key: str = "",
) -> dict:
    GetResolve = ensure_resolve_import()
    resolve = GetResolve()
    if resolve is None:
        raise SystemExit(
            "Could not attach to DaVinci Resolve. Make sure Resolve Studio is running and external scripting is enabled."
        )

    project = resolve.GetProjectManager().GetCurrentProject()
    if project is None:
        raise SystemExit("No current Resolve project is open.")

    if timeline_key:
        timeline = find_timeline_by_key(project, timeline_key)
    else:
        timeline = find_timeline(project, timeline_name)
    actual_timeline_key = timeline_identity(timeline)
    timeline_key = actual_timeline_key
    resolved_timeline_name = str(timeline.GetName() or "")
    title = first_text_plus_title(timeline)
    source_name_map = load_source_name_map(source_map_path)
    subtitles = " ".join(collect_subtitles(timeline))
    source_summaries = summarize_sources(
        timeline,
        source_name_map,
        merge_gap_seconds=MERGE_GAP_SECONDS,
    )

    shorts_rows = normalize_shorts_rows(read_csv_rows(SHORTS_CSV))
    chunks_rows = read_csv_rows(CHUNKS_CSV)
    sources_rows = read_csv_rows(SOURCES_CSV)

    source_by_filename = {
        row["filename"]: {
            "youtube_video_id": row["youtube_video_id"],
            "filename": row["filename"],
            "human_name": row.get("human_name", ""),
        }
        for row in sources_rows
        if row.get("filename") and row.get("youtube_video_id")
    }

    enriched_sources: list[dict[str, object]] = []
    missing_filenames = []
    for source in source_summaries:
        filename = source["file_name"]
        source_template = source_by_filename.get(filename)
        if source_template is None or not str(source_template.get("human_name", "")).strip():
            missing_filenames.append(
                {
                    "filename": filename,
                    "youtube_video_id": extract_video_id(filename) or source["video_id"],
                }
            )
            continue

        chunks = [
            {
                "start": round(start, 3),
                "end": round(end, 3),
            }
            for start, end in sorted(source["merged_segments"], key=lambda seg: seg[0])
        ]
        enriched_sources.append(
            {
                "youtube_video_id": source_template["youtube_video_id"] or source["video_id"],
                "filename": source_template["filename"],
                "human_name": source_template["human_name"],
                "chunks": chunks,
                "selected_chunk_start": round(source["longest_chunk"][0], 3),
            }
        )

    if missing_filenames:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "missing_sources",
                    "missing_sources": missing_filenames,
                }
            )
        )
        raise SystemExit(2)

    existing_row = next((row for row in shorts_rows if row.get("timeline_key") == timeline_key), None)
    derived_filename = latest_render_filename_for_timeline(
        project,
        resolved_timeline_name,
        target_dir="/Volumes/Mac-Windows/Moloclips/Shorts",
    )
    if existing_row:
        filename = derived_filename or existing_row.get("filename", "")
        description = existing_row.get("description", "")
        upload_date = existing_row.get("upload_date", "")
        schedule_date = existing_row.get("schedule_date", "")
        updated_shorts_rows = [row for row in shorts_rows if row.get("timeline_key") != timeline_key]
    else:
        filename = derived_filename
        description = ""
        upload_date = ""
        schedule_date = ""
        updated_shorts_rows = list(shorts_rows)
    updated_shorts_rows.append(
        {
            "timeline_key": timeline_key,
            "filename": filename,
            "title": title,
            "subtitles": subtitles,
            "description": description,
            "upload_date": upload_date,
            "schedule_date": schedule_date,
        }
    )

    updated_chunks_rows = [row for row in chunks_rows if row.get("timeline_key") != timeline_key]
    for source in enriched_sources:
        for chunk in source["chunks"]:
            updated_chunks_rows.append(
                {
                    "timeline_key": timeline_key,
                    "youtube_video_id": source["youtube_video_id"],
                    "start": chunk["start"],
                    "end": chunk["end"],
                }
            )

    write_csv_rows(
        SHORTS_CSV,
        ["timeline_key", "filename", "title", "subtitles", "description", "upload_date", "schedule_date"],
        updated_shorts_rows,
    )
    write_csv_rows(CHUNKS_CSV, ["timeline_key", "youtube_video_id", "start", "end"], updated_chunks_rows)

    selected_source_id = enriched_sources[0]["youtube_video_id"] if enriched_sources else None
    selected_chunk_start = (
        enriched_sources[0]["selected_chunk_start"] if enriched_sources else None
    )
    return {
        "timeline_key": timeline_key,
        "actual_timeline_key": actual_timeline_key,
        "filename": filename,
        "title": title,
        "subtitles": subtitles,
        "description": description,
        "sources": enriched_sources,
        "selected_source_id": selected_source_id,
        "selected_chunk_start": selected_chunk_start,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Export Resolve timeline data into Buffet CSVs.")
    parser.add_argument("timeline_name", nargs="?", help="Timeline name. Defaults to current timeline.")
    parser.add_argument("--source-map", default=str(DEFAULT_SOURCE_MAP))
    parser.add_argument("--timeline-key", default="")
    args = parser.parse_args()
    payload = export_timeline_data(args.timeline_name, Path(args.source_map), args.timeline_key)
    print(json.dumps(payload))


if __name__ == "__main__":
    main()
