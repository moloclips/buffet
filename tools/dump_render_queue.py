#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path


RESOLVE_SCRIPT_API = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
RESOLVE_SCRIPT_LIB = "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so"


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

    from python_get_resolve import GetResolve  # type: ignore

    return GetResolve


def timeline_ids(project):
    out = []
    for idx in range(1, project.GetTimelineCount() + 1):
        timeline = project.GetTimelineByIndex(idx)
        if timeline is None:
            continue
        ids = {}
        for method_name in ("GetUniqueId", "GetUniqueID", "GetId", "GetID"):
            method = getattr(timeline, method_name, None)
            if callable(method):
                try:
                    value = method()
                except Exception:
                    value = None
                if value not in (None, ""):
                    ids[method_name] = str(value)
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
                    ids[f"GetSetting:{key}"] = str(value)
        out.append(
            {
                "index": idx,
                "name": timeline.GetName(),
                "ids": ids,
            }
        )
    return out


def main():
    GetResolve = ensure_resolve_import()
    resolve = GetResolve()
    if resolve is None:
        raise SystemExit("GetResolve returned None")

    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject() if pm else None
    if project is None:
        raise SystemExit("No current project")

    payload = {
        "project_name": project.GetName(),
        "current_timeline": project.GetCurrentTimeline().GetName() if project.GetCurrentTimeline() else None,
        "timelines": timeline_ids(project),
        "render_jobs": project.GetRenderJobList(),
    }
    print(json.dumps(payload, indent=2, default=str))


if __name__ == "__main__":
    main()
