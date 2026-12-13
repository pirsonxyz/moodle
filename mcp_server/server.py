#!/usr/bin/env python3
"""Pure-stdlib MCP (Model Context Protocol) stdio server for Moodle."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

# Support direct execution: `python3 .../mcp_server/server.py`
if not __package__:
    _pkg_parent = str(Path(__file__).resolve().parent.parent)
    if _pkg_parent not in sys.path:
        sys.path.insert(0, _pkg_parent)
    __package__ = "mcp_server"

from .config import (  # noqa: E402
    ConfigError,
    list_profiles,
    resolve_profile,
    upsert_profile,
)
from .ics_exporter import events_to_csv, events_to_ics, events_to_markdown  # noqa: E402
from .moodle_client import (  # noqa: E402
    MoodleAPIError,
    MoodleClient,
    obtain_token_with_credentials,
    strip_html,
)


SERVER_NAME = "moodle-mcp"
SERVER_VERSION = "1.0.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

KEY_WS_FUNCTIONS = {
    "core": ["core_webservice_get_site_info", "core_enrol_get_users_courses", "core_course_get_contents"],
    "assignments": [
        "mod_assign_get_assignments",
        "mod_assign_get_submission_status",
        "mod_assign_save_submission",
        "mod_assign_submit_for_grading",
    ],
    "calendar": [
        "core_calendar_get_calendar_events",
        "core_calendar_get_action_events_by_timesort",
    ],
    "grades": ["gradereport_overview_get_course_grades", "gradereport_user_get_grade_items"],
    "quizzes": ["mod_quiz_get_quizzes_by_courses", "mod_quiz_get_user_attempts"],
    "forums": [
        "mod_forum_get_forums_by_courses",
        "mod_forum_get_forum_discussions",
        "mod_forum_get_discussion_posts",
        "mod_forum_add_discussion_post",
    ],
    "completion": ["core_completion_get_activities_completion_status"],
    "notifications": ["message_popup_get_popup_notifications", "core_message_get_conversations"],
}


def _ts_iso(ts: int | float | None) -> str | None:
    if not ts:
        return None
    val = int(ts)
    if val <= 0:
        return None
    return datetime.fromtimestamp(val, tz=timezone.utc).isoformat()


def _parse_iso_to_ts(value: str | None) -> int | None:
    if not value:
        return None
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _get_client(args: dict[str, Any]) -> MoodleClient:
    profile = resolve_profile(args.get("profile"))
    return MoodleClient(profile)


def _extract_assign_configs(assign: dict[str, Any]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for cfg in assign.get("configs", []) or []:
        if not isinstance(cfg, dict):
            continue
        plugin = str(cfg.get("plugin", ""))
        name = str(cfg.get("name", ""))
        val = cfg.get("value")
        grouped.setdefault(plugin, {})[name] = val
    return grouped


def _parse_allowed_extensions(filetypes_raw: str | None) -> list[str]:
    if not filetypes_raw:
        return []
    parts = [p.strip().lower() for p in str(filetypes_raw).replace(";", ",").split(",")]
    exts: list[str] = []
    for p in parts:
        if not p or p == "*":
            continue
        if p.startswith("."):
            exts.append(p)
        elif "/" not in p and p.isalnum() and len(p) <= 6:
            # Heuristic: single short extension without dot vs Moodle group name like 'document'
            if p in {"document", "archive", "image", "audio", "video", "web_image", "presentation", "spreadsheet"}:
                continue
            exts.append(f".{p}")
    return exts


def _get_enrolled_courses(client: MoodleClient, classification: str = "all") -> list[dict[str, Any]]:
    userid = client.get_user_id()
    if classification and classification != "all":
        try:
            res = client.call(
                "core_course_get_enrolled_courses_by_timeline_classification",
                {"classification": classification, "limit": 100, "offset": 0},
            )
            if isinstance(res, dict) and isinstance(res.get("courses"), list):
                return res["courses"]
        except MoodleAPIError:
            pass
    courses = client.call("core_enrol_get_users_courses", {"userid": userid})
    return courses if isinstance(courses, list) else []


def _normalize_assignment(assign: dict[str, Any], course_meta: dict[str, Any], status_data: dict[str, Any] | None = None) -> dict[str, Any]:
    configs = _extract_assign_configs(assign)
    file_cfg = configs.get("file", {})
    text_cfg = configs.get("onlinetext", {})
    duedate = int(assign.get("duedate") or 0)
    now_ts = int(time.time())

    sub_status = "unknown"
    grading_status = "unknown"
    submitted_files: list[dict[str, Any]] = []
    submitted_text = ""
    feedback_grade: str | None = None
    feedback_comments = ""
    feedback_files: list[dict[str, Any]] = []

    if isinstance(status_data, dict):
        last_attempt = status_data.get("lastattempt") or {}
        submission = last_attempt.get("submission") or {}
        sub_status = str(submission.get("status") or "new")
        grading_status = str(last_attempt.get("gradingstatus") or "notgraded")

        for plugin in submission.get("plugins", []) or []:
            ptype = plugin.get("type")
            for area in plugin.get("fileareas", []) or []:
                for f in area.get("files", []) or []:
                    submitted_files.append(
                        {
                            "filename": f.get("filename"),
                            "filesize": f.get("filesize"),
                            "fileurl": f.get("fileurl"),
                            "timemodified": _ts_iso(f.get("timemodified")),
                        }
                    )
            if ptype == "onlinetext":
                for ed in plugin.get("editorfields", []) or []:
                    if ed.get("text"):
                        submitted_text = strip_html(ed.get("text"))

        fb = status_data.get("feedback") or {}
        if fb:
            feedback_grade = fb.get("gradefordisplay")
            for plugin in fb.get("plugins", []) or []:
                for ed in plugin.get("editorfields", []) or []:
                    if ed.get("text"):
                        feedback_comments = strip_html(ed.get("text"))
                for area in plugin.get("fileareas", []) or []:
                    for f in area.get("files", []) or []:
                        feedback_files.append(
                            {
                                "filename": f.get("filename"),
                                "fileurl": f.get("fileurl"),
                            }
                        )

    return {
        "assignment_id": assign.get("id"),
        "cmid": assign.get("cmid"),
        "course_id": course_meta.get("id"),
        "course_name": course_meta.get("fullname") or course_meta.get("shortname"),
        "course_shortname": course_meta.get("shortname"),
        "name": assign.get("name"),
        "intro": strip_html(assign.get("intro")),
        "allow_from": _ts_iso(assign.get("allowsubmissionsfromdate")),
        "due_date": _ts_iso(duedate),
        "due_ts": duedate,
        "cutoff_date": _ts_iso(assign.get("cutoffdate")),
        "is_overdue": bool(duedate and duedate < now_ts and sub_status != "submitted"),
        "requires_submit_button": bool(int(assign.get("submissiondrafts") or 0)),
        "max_grade": assign.get("grade"),
        "file_submission_enabled": str(file_cfg.get("enabled", "0")) == "1",
        "max_files": int(file_cfg.get("maxfilesubmissions") or 0),
        "max_bytes": int(file_cfg.get("maxsubmissionsizebytes") or 0),
        "allowed_filetypes_raw": file_cfg.get("filetypeslist") or "",
        "onlinetext_enabled": str(text_cfg.get("enabled", "0")) == "1",
        "intro_attachments": [
            {
                "filename": f.get("filename"),
                "filesize": f.get("filesize"),
                "fileurl": f.get("fileurl"),
            }
            for f in (assign.get("introattachments") or [])
        ],
        "submission_status": sub_status,
        "grading_status": grading_status,
        "submitted_files": submitted_files,
        "submitted_text": submitted_text,
        "feedback_grade": feedback_grade,
        "feedback_comments": feedback_comments,
        "feedback_files": feedback_files,
    }


def _find_assignment_by_id(client: MoodleClient, assignment_id: int, course_id: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    courseids = [int(course_id)] if course_id else [int(c["id"]) for c in _get_enrolled_courses(client) if c.get("id")]
    if not courseids:
        raise MoodleAPIError("No se encontraron cursos matriculados para buscar la tarea.")
    res = client.call("mod_assign_get_assignments", {"courseids": courseids})
    for c in (res or {}).get("courses", []) or []:
        for assign in c.get("assignments", []) or []:
            if int(assign.get("id", -1)) == int(assignment_id):
                return assign, c
    raise MoodleAPIError(f"No se encontró la tarea con assignment_id={assignment_id}.")


def _collect_calendar_events(
    client: MoodleClient,
    start_ts: int,
    end_ts: int,
    course_id: int | None = None,
    include_assignments_fallback: bool = True,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    seen_uids: set[str] = set()

    courses = _get_enrolled_courses(client)
    course_map = {int(c["id"]): c for c in courses if c.get("id")}
    target_course_ids = [int(course_id)] if course_id else list(course_map.keys())

    # 1. Calendar action events by timesort
    try:
        res = client.call(
            "core_calendar_get_action_events_by_timesort",
            {"timesortfrom": start_ts, "timesortto": end_ts, "limitnum": 50},
        )
        for ev in (res or {}).get("events", []) or []:
            cid = ev.get("course", {}).get("id") if isinstance(ev.get("course"), dict) else ev.get("courseid")
            if course_id and cid and int(cid) != int(course_id):
                continue
            ts = int(ev.get("timesort") or ev.get("timestart") or 0)
            uid = f"moodle-action-{ev.get('id')}-{ts}@antigravity.local"
            if uid in seen_uids:
                continue
            seen_uids.add(uid)
            cinfo = course_map.get(int(cid)) if cid else {}
            events.append(
                {
                    "id": ev.get("id"),
                    "uid": uid,
                    "title": ev.get("name") or ev.get("activityname"),
                    "course_id": cid,
                    "course_name": (ev.get("course") or {}).get("fullname")
                    or (cinfo or {}).get("fullname")
                    or "",
                    "kind": ev.get("modulename") or ev.get("eventtype") or "calendar",
                    "start_ts": ts,
                    "start_iso": _ts_iso(ts),
                    "duration_sec": int(ev.get("timeduration") or 1800),
                    "end_ts": ts + max(int(ev.get("timeduration") or 1800), 1800),
                    "description": strip_html(ev.get("description")),
                    "url": ev.get("url") or "",
                    "status": (ev.get("action") or {}).get("name") or "",
                }
            )
    except MoodleAPIError:
        pass

    # 2. General calendar events
    if target_course_ids:
        try:
            res = client.call(
                "core_calendar_get_calendar_events",
                {
                    "events": {"courseids": target_course_ids},
                    "options": {"timestart": start_ts, "timeend": end_ts, "userevents": 1, "siteevents": 1},
                },
            )
            for ev in (res or {}).get("events", []) or []:
                ts = int(ev.get("timestart") or 0)
                if not ts:
                    continue
                cid = ev.get("courseid")
                uid = f"moodle-cal-{ev.get('id')}-{ts}@antigravity.local"
                if uid in seen_uids:
                    continue
                seen_uids.add(uid)
                cinfo = course_map.get(int(cid)) if cid else {}
                events.append(
                    {
                        "id": ev.get("id"),
                        "uid": uid,
                        "title": ev.get("name"),
                        "course_id": cid,
                        "course_name": (cinfo or {}).get("fullname") or "",
                        "kind": ev.get("modulename") or ev.get("eventtype") or "event",
                        "start_ts": ts,
                        "start_iso": _ts_iso(ts),
                        "duration_sec": int(ev.get("timeduration") or 1800),
                        "end_ts": ts + max(int(ev.get("timeduration") or 1800), 1800),
                        "description": strip_html(ev.get("description")),
                        "url": "",
                        "status": "",
                    }
                )
        except MoodleAPIError:
            pass

    # 3. Enrich with assignment & quiz due dates in range if missing
    if include_assignments_fallback and target_course_ids:
        try:
            assign_res = client.call("mod_assign_get_assignments", {"courseids": target_course_ids})
            for c in (assign_res or {}).get("courses", []) or []:
                cname = c.get("fullname") or c.get("shortname") or ""
                for a in c.get("assignments", []) or []:
                    due = int(a.get("duedate") or 0)
                    if not (start_ts <= due <= end_ts):
                        continue
                    uid = f"moodle-assign-{a.get('id')}-{due}@antigravity.local"
                    if any(
                        e.get("course_id") == c.get("id")
                        and e.get("start_ts") == due
                        and str(a.get("name", "")).lower() in str(e.get("title", "")).lower()
                        for e in events
                    ):
                        continue
                    if uid in seen_uids:
                        continue
                    seen_uids.add(uid)
                    events.append(
                        {
                            "id": a.get("id"),
                            "uid": uid,
                            "title": f"Entrega: {a.get('name')}",
                            "course_id": c.get("id"),
                            "course_name": cname,
                            "kind": "assign",
                            "start_ts": due,
                            "start_iso": _ts_iso(due),
                            "duration_sec": 1800,
                            "end_ts": due + 1800,
                            "description": strip_html(a.get("intro"))[:600],
                            "url": f"{client.base_url}/mod/assign/view.php?id={a.get('cmid')}",
                            "status": "due",
                        }
                    )
        except MoodleAPIError:
            pass

    events.sort(key=lambda e: int(e.get("start_ts") or 0))
    return events


# ---------------------------------------------------------------------------
# Tool Implementations
# ---------------------------------------------------------------------------

def tool_configure_profile(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("profile_name") or "default").strip()
    base_url = str(args.get("base_url") or "").strip()
    token = str(args.get("token") or "").strip()
    username = str(args.get("username") or "").strip()
    password = str(args.get("password") or "")
    service = str(args.get("service") or "moodle_mobile_app").strip()
    set_default = bool(args.get("set_default", True))

    if not base_url:
        raise ConfigError("`base_url` es obligatorio (ej. https://campus.miuniversidad.edu).")

    if not token:
        if not (username and password):
            raise ConfigError("Debes proporcionar `token` o bien `username` + `password` para obtener el token.")
        auth_res = obtain_token_with_credentials(base_url, username, password, service=service)
        token = str(auth_res["token"])

    saved_path = upsert_profile(name=name, base_url=base_url, token=token, set_default=set_default)
    profile = resolve_profile(name)
    client = MoodleClient(profile)
    info = client.get_site_info(refresh=True)
    return {
        "saved": True,
        "config_path": str(saved_path),
        "profile": name,
        "base_url": profile.base_url,
        "token_preview": profile.masked_token(),
        "is_default": set_default,
        "site_name": info.get("sitename"),
        "user_fullname": info.get("fullname"),
        "userid": info.get("userid"),
        "moodle_release": info.get("release"),
    }


def tool_list_profiles(args: dict[str, Any]) -> dict[str, Any]:
    return list_profiles()


def tool_test_connection(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    info = client.get_site_info(refresh=True)
    enabled = client.available_functions()
    capabilities = {
        group: {fn: (fn in enabled) for fn in fns}
        for group, fns in KEY_WS_FUNCTIONS.items()
    }
    return {
        "connected": True,
        "profile": client.profile.name,
        "source": client.profile.source,
        "base_url": client.base_url,
        "sitename": info.get("sitename"),
        "userid": info.get("userid"),
        "username": info.get("username"),
        "fullname": info.get("fullname"),
        "moodle_release": info.get("release"),
        "total_enabled_functions": len(enabled),
        "capabilities": capabilities,
    }


def tool_list_courses(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    classification = str(args.get("classification") or "all")
    include_hidden = bool(args.get("include_hidden", False))
    courses = _get_enrolled_courses(client, classification=classification)
    result = []
    for c in courses:
        if not include_hidden and c.get("hidden"):
            continue
        result.append(
            {
                "id": c.get("id"),
                "shortname": c.get("shortname"),
                "fullname": c.get("fullname"),
                "progress": c.get("progress"),
                "completed": c.get("completed"),
                "startdate": _ts_iso(c.get("startdate")),
                "enddate": _ts_iso(c.get("enddate")),
                "hidden": bool(c.get("hidden", False)),
                "summary": strip_html(c.get("summary"))[:300],
            }
        )
    return {"count": len(result), "courses": result}


def tool_get_course_contents(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    course_id = int(args["course_id"])
    sections_raw = client.call("core_course_get_contents", {"courseid": course_id}) or []
    sections = []
    for sec in sections_raw:
        modules_out = []
        for mod in sec.get("modules", []) or []:
            contents_out = []
            for item in mod.get("contents", []) or []:
                contents_out.append(
                    {
                        "type": item.get("type"),
                        "filename": item.get("filename"),
                        "filesize": item.get("filesize"),
                        "fileurl": item.get("fileurl"),
                        "timemodified": _ts_iso(item.get("timemodified")),
                    }
                )
            modules_out.append(
                {
                    "cmid": mod.get("id"),
                    "instance": mod.get("instance"),
                    "modname": mod.get("modname"),
                    "name": mod.get("name"),
                    "url": mod.get("url"),
                    "description": strip_html(mod.get("description")),
                    "contents": contents_out,
                }
            )
        sections.append(
            {
                "section_id": sec.get("id"),
                "section_num": sec.get("section"),
                "name": sec.get("name"),
                "summary": strip_html(sec.get("summary")),
                "modules": modules_out,
            }
        )
    return {"course_id": course_id, "sections_count": len(sections), "sections": sections}


def tool_download_resource(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    dest_dir = str(args.get("destination_dir") or "").strip()
    if not dest_dir:
        raise ValueError("`destination_dir` es obligatorio.")
    overwrite = bool(args.get("overwrite", False))
    file_url = args.get("file_url")

    if file_url:
        res = client.download_file(str(file_url), dest_dir, filename=args.get("filename"), overwrite=overwrite)
        return {"downloaded_count": 1 if res["status"] == "downloaded" else 0, "files": [res]}

    course_id = args.get("course_id")
    if not course_id:
        raise ValueError("Proporciona `file_url` o `course_id` para descargar recursos del curso.")

    cmid_filter = int(args["cmid"]) if args.get("cmid") is not None else None
    section_filter = int(args["section_num"]) if args.get("section_num") is not None else None
    sections_raw = client.call("core_course_get_contents", {"courseid": int(course_id)}) or []

    results: list[dict[str, Any]] = []
    for sec in sections_raw:
        if section_filter is not None and int(sec.get("section", -1)) != section_filter:
            continue
        sec_folder = sec.get("name") or f"section_{sec.get('section', 0)}"
        for mod in sec.get("modules", []) or []:
            if cmid_filter is not None and int(mod.get("id", -1)) != cmid_filter:
                continue
            for item in mod.get("contents", []) or []:
                if item.get("type") == "file" and item.get("fileurl"):
                    target_subdir = Path(dest_dir).expanduser() / sec_folder.replace("/", "_")
                    dl = client.download_file(
                        str(item["fileurl"]),
                        target_subdir,
                        filename=item.get("filename"),
                        overwrite=overwrite,
                    )
                    dl["module"] = mod.get("name")
                    results.append(dl)

    return {
        "course_id": int(course_id),
        "total": len(results),
        "downloaded_count": sum(1 for r in results if r["status"] == "downloaded"),
        "files": results,
    }


def tool_list_assignments(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    course_id = args.get("course_id")
    pending_only = bool(args.get("pending_only", False))
    include_past = bool(args.get("include_past", True))
    include_status = bool(args.get("include_status", True))

    if course_id is not None:
        courseids = [int(course_id)]
    else:
        courseids = [int(c["id"]) for c in _get_enrolled_courses(client) if c.get("id")]

    if not courseids:
        return {"count": 0, "assignments": []}

    userid = client.get_user_id()
    res = client.call("mod_assign_get_assignments", {"courseids": courseids}) or {}
    now_ts = int(time.time())
    assignments_out: list[dict[str, Any]] = []

    for course in res.get("courses", []) or []:
        for assign in course.get("assignments", []) or []:
            duedate = int(assign.get("duedate") or 0)
            if not include_past and duedate and duedate < now_ts:
                continue
            status_data = None
            if include_status:
                try:
                    status_data = client.call(
                        "mod_assign_get_submission_status",
                        {"assignid": int(assign["id"]), "userid": userid},
                    )
                except MoodleAPIError:
                    status_data = None

            item = _normalize_assignment(assign, course, status_data)
            if pending_only and item["submission_status"] == "submitted":
                continue
            assignments_out.append(item)

    assignments_out.sort(key=lambda a: (a["due_ts"] == 0, a["due_ts"]))
    return {"count": len(assignments_out), "assignments": assignments_out}


def tool_get_assignment_details(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    assignment_id = int(args["assignment_id"])
    course_id = int(args["course_id"]) if args.get("course_id") is not None else None
    assign, course = _find_assignment_by_id(client, assignment_id, course_id=course_id)
    userid = client.get_user_id()
    status_data = None
    try:
        status_data = client.call(
            "mod_assign_get_submission_status",
            {"assignid": assignment_id, "userid": userid},
        )
    except MoodleAPIError:
        pass
    return _normalize_assignment(assign, course, status_data)


def tool_upload_draft_file(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    raw_paths = args.get("file_paths") or ([] if not args.get("file_path") else [args["file_path"]])
    if not raw_paths:
        raise ValueError("Debes proporcionar `file_paths` (lista de rutas locales) o `file_path`.")

    itemid = int(args.get("itemid") or 0)
    uploaded: list[dict[str, Any]] = []
    for p in raw_paths:
        res = client.upload_file(p, itemid=itemid)
        itemid = int(res.get("itemid") or itemid)
        uploaded.append(
            {
                "filename": res.get("filename"),
                "itemid": itemid,
                "filepath": res.get("filepath"),
                "url": res.get("url"),
            }
        )
    return {"draft_itemid": itemid, "uploaded_count": len(uploaded), "files": uploaded}


def _validate_submission(assign_norm: dict[str, Any], file_paths: list[str], online_text: str | None) -> list[str]:
    errors: list[str] = []
    if not file_paths and not (online_text and online_text.strip()):
        errors.append("Debes enviar al menos un archivo (`file_paths`) o texto en línea (`online_text`).")
        return errors

    if file_paths:
        if not assign_norm["file_submission_enabled"]:
            errors.append("Esta tarea NO acepta entrega de archivos.")
        max_files = assign_norm["max_files"]
        if max_files > 0 and len(file_paths) > max_files:
            errors.append(f"Se intentan subir {len(file_paths)} archivos, pero el máximo permitido es {max_files}.")
        allowed_exts = _parse_allowed_extensions(assign_norm["allowed_filetypes_raw"])
        max_bytes = assign_norm["max_bytes"]

        for raw_p in file_paths:
            p = Path(raw_p).expanduser().resolve()
            if not p.is_file():
                errors.append(f"Archivo no encontrado: {p}")
                continue
            size = p.stat().st_size
            if max_bytes > 0 and size > max_bytes:
                errors.append(f"'{p.name}' pesa {size} bytes y supera el límite de {max_bytes} bytes.")
            if allowed_exts and p.suffix.lower() not in allowed_exts:
                errors.append(
                    f"Extensión '{p.suffix}' de '{p.name}' no está en los tipos permitidos ({', '.join(allowed_exts)})."
                )

    if online_text and online_text.strip() and not assign_norm["onlinetext_enabled"]:
        errors.append("Esta tarea NO tiene habilitada la entrega de texto en línea (`onlinetext`).")

    return errors


def tool_submit_assignment(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    assignment_id = int(args["assignment_id"])
    course_id = int(args["course_id"]) if args.get("course_id") is not None else None
    file_paths = [str(p) for p in (args.get("file_paths") or [])]
    online_text = args.get("online_text")
    dry_run = bool(args.get("dry_run", False))
    finalize = bool(args.get("finalize", False))
    confirm_submit = bool(args.get("confirm_submit", False))

    assign, course = _find_assignment_by_id(client, assignment_id, course_id=course_id)
    assign_norm = _normalize_assignment(assign, course)
    validation_errors = _validate_submission(assign_norm, file_paths, online_text)

    if dry_run:
        return {
            "dry_run": True,
            "valid": len(validation_errors) == 0,
            "errors": validation_errors,
            "assignment": {
                "assignment_id": assignment_id,
                "name": assign_norm["name"],
                "course_name": assign_norm["course_name"],
                "due_date": assign_norm["due_date"],
                "requires_submit_button": assign_norm["requires_submit_button"],
            },
            "files_checked": [str(Path(p).expanduser().resolve()) for p in file_paths],
            "has_online_text": bool(online_text and online_text.strip()),
        }

    if validation_errors:
        raise ValueError("Validación fallida antes de subir:\n- " + "\n- ".join(validation_errors))

    if finalize and not confirm_submit:
        return {
            "status": "confirmation_required",
            "message": (
                "Confirmación requerida: `finalize=True` bloqueará la entrega para calificación definitiva. "
                "Vuelve a llamar con `confirm_submit=True` después de confirmar con el usuario."
            ),
            "assignment_name": assign_norm["name"],
            "course_name": assign_norm["course_name"],
            "files": [Path(p).name for p in file_paths],
        }

    draft_itemid = 0
    uploaded_files: list[dict[str, Any]] = []
    for p in file_paths:
        up = client.upload_file(p, itemid=draft_itemid)
        draft_itemid = int(up.get("itemid") or draft_itemid)
        uploaded_files.append({"filename": up.get("filename"), "itemid": draft_itemid})

    plugindata: dict[str, Any] = {}
    if draft_itemid:
        plugindata["files_filemanager"] = draft_itemid
    if online_text is not None and assign_norm["onlinetext_enabled"]:
        plugindata["onlinetext_editor"] = {
            "text": online_text,
            "format": 1,
            "itemid": 0,
        }

    save_warnings = client.call(
        "mod_assign_save_submission",
        {"assignmentid": assignment_id, "plugindata": plugindata},
    )

    finalized = False
    submit_warnings: Any = None
    if finalize and confirm_submit:
        submit_warnings = client.call(
            "mod_assign_submit_for_grading",
            {"assignmentid": assignment_id, "acceptsubmissionstatement": 1},
        )
        finalized = True

    return {
        "success": True,
        "assignment_id": assignment_id,
        "assignment_name": assign_norm["name"],
        "course_name": assign_norm["course_name"],
        "draft_itemid": draft_itemid,
        "uploaded_files": uploaded_files,
        "submission_saved": True,
        "finalized_for_grading": finalized,
        "save_warnings": save_warnings,
        "submit_warnings": submit_warnings,
    }


def tool_finalize_submission(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    assignment_id = int(args["assignment_id"])
    confirm_submit = bool(args.get("confirm_submit", False))
    if not confirm_submit:
        return {
            "status": "confirmation_required",
            "message": "Debes confirmar explícitamente (`confirm_submit=True`) para enviar definitivamente la tarea.",
            "assignment_id": assignment_id,
        }
    warnings = client.call(
        "mod_assign_submit_for_grading",
        {"assignmentid": assignment_id, "acceptsubmissionstatement": 1},
    )
    return {
        "success": True,
        "assignment_id": assignment_id,
        "finalized_for_grading": True,
        "warnings": warnings,
    }


def tool_get_calendar_events(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    now_ts = int(time.time())
    days_ahead = int(args.get("days_ahead") or 30)
    start_ts = _parse_iso_to_ts(args.get("start_date")) or (now_ts - 86400)
    end_ts = _parse_iso_to_ts(args.get("end_date")) or (now_ts + days_ahead * 86400)
    course_id = int(args["course_id"]) if args.get("course_id") is not None else None

    events = _collect_calendar_events(client, start_ts, end_ts, course_id=course_id)
    return {"count": len(events), "start_iso": _ts_iso(start_ts), "end_iso": _ts_iso(end_ts), "events": events}


def tool_export_calendar(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    fmt = str(args.get("format") or "ics").lower().strip()
    if fmt not in {"ics", "markdown", "md", "csv", "json"}:
        raise ValueError("Formato inválido. Usa `ics`, `markdown`, `csv` o `json`.")

    now_ts = int(time.time())
    days_ahead = int(args.get("days_ahead") or 60)
    start_ts = _parse_iso_to_ts(args.get("start_date")) or (now_ts - 86400)
    end_ts = _parse_iso_to_ts(args.get("end_date")) or (now_ts + days_ahead * 86400)
    course_id = int(args["course_id"]) if args.get("course_id") is not None else None
    calendar_name = str(args.get("calendar_name") or "Moodle Academic Calendar")
    reminders = args.get("reminders_minutes")

    events = _collect_calendar_events(client, start_ts, end_ts, course_id=course_id)
    if fmt == "ics":
        content = events_to_ics(events, calendar_name=calendar_name, reminders_minutes=reminders)
    elif fmt in {"markdown", "md"}:
        content = events_to_markdown(events, title=calendar_name)
    elif fmt == "csv":
        content = events_to_csv(events)
    else:
        content = json.dumps(events, indent=2, ensure_ascii=False)

    written_path: str | None = None
    output_path = args.get("output_path")
    if output_path:
        target = Path(str(output_path)).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        written_path = str(target)

    return {
        "format": fmt,
        "events_count": len(events),
        "output_path": written_path,
        "content_preview": content[:4000] if not written_path else content[:1200],
    }


def tool_upcoming_deadlines(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    days_ahead = int(args.get("days_ahead") or 14)
    include_submitted = bool(args.get("include_submitted", False))
    now_ts = int(time.time())
    cutoff_ts = now_ts + days_ahead * 86400

    courses = _get_enrolled_courses(client)
    courseids = [int(c["id"]) for c in courses if c.get("id")]
    if not courseids:
        return {"count": 0, "deadlines": []}

    userid = client.get_user_id()
    deadlines: list[dict[str, Any]] = []

    # Assignments
    try:
        ares = client.call("mod_assign_get_assignments", {"courseids": courseids}) or {}
        for c in ares.get("courses", []) or []:
            for a in c.get("assignments", []) or []:
                due = int(a.get("duedate") or 0)
                if not due or due > cutoff_ts:
                    continue
                # Skip very old overdue assignments (> 30 days ago)
                if due < now_ts - 30 * 86400:
                    continue
                status_data = None
                try:
                    status_data = client.call("mod_assign_get_submission_status", {"assignid": int(a["id"]), "userid": userid})
                except MoodleAPIError:
                    pass
                norm = _normalize_assignment(a, c, status_data)
                if not include_submitted and norm["submission_status"] == "submitted":
                    continue
                delta_hours = round((due - now_ts) / 3600.0, 1)
                urgency = (
                    "OVERDUE" if delta_hours < 0
                    else "TODAY" if delta_hours <= 24
                    else "NEXT_3_DAYS" if delta_hours <= 72
                    else "THIS_WEEK" if delta_hours <= 168
                    else "UPCOMING"
                )
                deadlines.append(
                    {
                        "type": "assignment",
                        "id": a.get("id"),
                        "course_name": norm["course_name"],
                        "title": norm["name"],
                        "due_date": norm["due_date"],
                        "hours_remaining": delta_hours,
                        "urgency": urgency,
                        "submission_status": norm["submission_status"],
                    }
                )
    except MoodleAPIError:
        pass

    # Quizzes
    try:
        qres = client.call("mod_quiz_get_quizzes_by_courses", {"courseids": courseids}) or {}
        course_lookup = {int(c["id"]): c.get("fullname") or c.get("shortname") for c in courses if c.get("id")}
        for q in qres.get("quizzes", []) or []:
            close_ts = int(q.get("timeclose") or 0)
            if not close_ts or close_ts > cutoff_ts or close_ts < now_ts - 7 * 86400:
                continue
            delta_hours = round((close_ts - now_ts) / 3600.0, 1)
            urgency = (
                "OVERDUE" if delta_hours < 0
                else "TODAY" if delta_hours <= 24
                else "NEXT_3_DAYS" if delta_hours <= 72
                else "THIS_WEEK" if delta_hours <= 168
                else "UPCOMING"
            )
            deadlines.append(
                {
                    "type": "quiz",
                    "id": q.get("id"),
                    "course_name": course_lookup.get(int(q.get("course") or 0), ""),
                    "title": q.get("name"),
                    "due_date": _ts_iso(close_ts),
                    "hours_remaining": delta_hours,
                    "urgency": urgency,
                    "submission_status": "quiz",
                }
            )
    except MoodleAPIError:
        pass

    deadlines.sort(key=lambda d: d["hours_remaining"])
    return {"days_ahead": days_ahead, "count": len(deadlines), "deadlines": deadlines}


def tool_get_grades(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    userid = client.get_user_id()
    course_id = args.get("course_id")

    if course_id is None:
        res = client.call("gradereport_overview_get_course_grades", {"userid": userid}) or {}
        courses = {int(c["id"]): c for c in _get_enrolled_courses(client) if c.get("id")}
        grades = []
        for g in res.get("grades", []) or []:
            cid = int(g.get("courseid") or 0)
            cmeta = courses.get(cid, {})
            grades.append(
                {
                    "course_id": cid,
                    "course_name": cmeta.get("fullname") or cmeta.get("shortname") or f"Course {cid}",
                    "grade": g.get("grade"),
                    "rawgrade": g.get("rawgrade"),
                    "rank": g.get("rank"),
                }
            )
        return {"scope": "overview", "count": len(grades), "grades": grades}

    res = client.call("gradereport_user_get_grade_items", {"courseid": int(course_id), "userid": userid}) or {}
    tables = res.get("usergrades", []) or []
    items_out = []
    for tbl in tables:
        for gi in tbl.get("gradeitems", []) or []:
            items_out.append(
                {
                    "id": gi.get("id"),
                    "itemname": gi.get("itemname") or gi.get("itemtype"),
                    "itemmodule": gi.get("itemmodule"),
                    "graderaw": gi.get("graderaw"),
                    "gradeformatted": strip_html(gi.get("gradeformatted")),
                    "grademin": gi.get("grademin"),
                    "grademax": gi.get("grademax"),
                    "percentageformatted": strip_html(gi.get("percentageformatted")),
                    "weightformatted": strip_html(gi.get("weightformatted")),
                    "feedback": strip_html(gi.get("feedback")),
                }
            )
    return {"scope": "course", "course_id": int(course_id), "count": len(items_out), "items": items_out}


def tool_simulate_grade(args: dict[str, Any]) -> dict[str, Any]:
    target_pct = float(args.get("target_percentage", 70.0))
    items = args.get("items")

    if items is None:
        if args.get("course_id") is None:
            raise ValueError("Proporciona `items` (lista de {name, weight, score_pct?}) o `course_id` para leer de Moodle.")
        grade_res = tool_get_grades({"profile": args.get("profile"), "course_id": int(args["course_id"])})
        items = []
        for gi in grade_res["items"]:
            if gi.get("itemmodule") is None and gi.get("itemname") == "course":
                continue
            w_raw = str(gi.get("weightformatted") or "").replace("%", "").strip()
            p_raw = str(gi.get("percentageformatted") or "").replace("%", "").strip()
            try:
                weight = float(w_raw) if w_raw and w_raw != "-" else 0.0
            except ValueError:
                weight = 0.0
            score_pct: float | None = None
            try:
                if p_raw and p_raw != "-":
                    score_pct = float(p_raw)
            except ValueError:
                score_pct = None
            if weight > 0:
                items.append({"name": gi.get("itemname"), "weight": weight, "score_pct": score_pct})

    total_weight = sum(float(i["weight"]) for i in items)
    earned_points = 0.0
    completed_weight = 0.0
    remaining_weight = 0.0

    for item in items:
        w = float(item["weight"])
        s = item.get("score_pct")
        if s is not None:
            completed_weight += w
            earned_points += (float(s) / 100.0) * w
        else:
            remaining_weight += w

    current_avg = round((earned_points / completed_weight) * 100.0, 2) if completed_weight > 0 else None
    scale = total_weight if total_weight > 0 else 100.0
    target_points = (target_pct / 100.0) * scale
    needed_points = target_points - earned_points
    needed_avg_on_remaining = round((needed_points / remaining_weight) * 100.0, 2) if remaining_weight > 0 else None

    return {
        "target_percentage": target_pct,
        "total_weight": round(total_weight, 2),
        "completed_weight": round(completed_weight, 2),
        "remaining_weight": round(remaining_weight, 2),
        "earned_weighted_points": round(earned_points, 2),
        "current_average_on_completed": current_avg,
        "required_average_on_remaining": needed_avg_on_remaining,
        "achievable": (needed_avg_on_remaining is None and earned_points >= target_points)
        or (needed_avg_on_remaining is not None and needed_avg_on_remaining <= 100.0),
        "items_analyzed": items,
    }


def tool_list_quizzes(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    course_id = args.get("course_id")
    include_attempts = bool(args.get("include_attempts", True))
    courses = _get_enrolled_courses(client)
    course_lookup = {int(c["id"]): c.get("fullname") or c.get("shortname") for c in courses if c.get("id")}
    courseids = [int(course_id)] if course_id is not None else list(course_lookup.keys())
    if not courseids:
        return {"count": 0, "quizzes": []}

    userid = client.get_user_id()
    res = client.call("mod_quiz_get_quizzes_by_courses", {"courseids": courseids}) or {}
    quizzes_out = []
    for q in res.get("quizzes", []) or []:
        attempts_out = []
        if include_attempts:
            try:
                att = client.call("mod_quiz_get_user_attempts", {"quizid": int(q["id"]), "userid": userid, "status": "all"}) or {}
                for a in att.get("attempts", []) or []:
                    attempts_out.append(
                        {
                            "attempt": a.get("attempt"),
                            "state": a.get("state"),
                            "sumgrades": a.get("sumgrades"),
                            "timestart": _ts_iso(a.get("timestart")),
                            "timefinish": _ts_iso(a.get("timefinish")),
                        }
                    )
            except MoodleAPIError:
                pass
        quizzes_out.append(
            {
                "quiz_id": q.get("id"),
                "cmid": q.get("coursemodule"),
                "course_id": q.get("course"),
                "course_name": course_lookup.get(int(q.get("course") or 0), ""),
                "name": q.get("name"),
                "intro": strip_html(q.get("intro"))[:300],
                "time_open": _ts_iso(q.get("timeopen")),
                "time_close": _ts_iso(q.get("timeclose")),
                "time_limit_minutes": round(int(q.get("timelimit") or 0) / 60.0, 1),
                "max_attempts": q.get("attempts"),
                "max_grade": q.get("grade"),
                "attempts": attempts_out,
            }
        )
    return {"count": len(quizzes_out), "quizzes": quizzes_out}


def tool_get_course_completion(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    course_id = int(args["course_id"])
    userid = client.get_user_id()
    res = client.call(
        "core_completion_get_activities_completion_status",
        {"courseid": course_id, "userid": userid},
    ) or {}
    statuses = res.get("statuses", []) or []
    completed = sum(1 for s in statuses if int(s.get("state") or 0) in {1, 2})
    total = len(statuses)
    pct = round((completed / total) * 100.0, 1) if total else 0.0
    return {
        "course_id": course_id,
        "total_tracked_activities": total,
        "completed_count": completed,
        "completion_percentage": pct,
        "activities": [
            {
                "cmid": s.get("cmid"),
                "modname": s.get("modname"),
                "state": s.get("state"),
                "completed": int(s.get("state") or 0) in {1, 2},
                "timecompleted": _ts_iso(s.get("timecompleted")),
            }
            for s in statuses
        ],
    }


def tool_list_forums_and_announcements(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    course_id = args.get("course_id")
    limit_per_forum = int(args.get("limit_per_forum") or 5)
    courses = _get_enrolled_courses(client)
    course_lookup = {int(c["id"]): c.get("fullname") or c.get("shortname") for c in courses if c.get("id")}
    courseids = [int(course_id)] if course_id is not None else list(course_lookup.keys())
    if not courseids:
        return {"count": 0, "forums": []}

    forums = client.call("mod_forum_get_forums_by_courses", {"courseids": courseids}) or []
    out = []
    for f in forums:
        discussions = []
        try:
            dres = client.call(
                "mod_forum_get_forum_discussions",
                {"forumid": int(f["id"]), "perpage": limit_per_forum, "page": 0},
            ) or {}
            for d in dres.get("discussions", []) or []:
                discussions.append(
                    {
                        "discussion_id": d.get("discussion"),
                        "subject": d.get("subject") or d.get("name"),
                        "author": d.get("userfullname"),
                        "modified": _ts_iso(d.get("timemodified")),
                        "num_replies": d.get("numreplies"),
                        "pinned": d.get("pinned"),
                        "snippet": strip_html(d.get("message"))[:300],
                    }
                )
        except MoodleAPIError:
            pass
        out.append(
            {
                "forum_id": f.get("id"),
                "course_id": f.get("course"),
                "course_name": course_lookup.get(int(f.get("course") or 0), ""),
                "name": f.get("name"),
                "type": f.get("type"),
                "discussions": discussions,
            }
        )
    return {"count": len(out), "forums": out}


def tool_get_forum_discussion(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    discussion_id = int(args["discussion_id"])
    res = client.call("mod_forum_get_discussion_posts", {"discussionid": discussion_id}) or {}
    posts = []
    for p in res.get("posts", []) or []:
        author = (p.get("author") or {}).get("fullname") or p.get("userfullname")
        posts.append(
            {
                "post_id": p.get("id"),
                "parent_id": p.get("parentid"),
                "subject": p.get("subject"),
                "author": author,
                "created": _ts_iso(p.get("timecreated")),
                "message": strip_html(p.get("message")),
            }
        )
    return {"discussion_id": discussion_id, "count": len(posts), "posts": posts}


def tool_post_forum_reply(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    post_id = int(args["post_id"])
    subject = str(args["subject"]).strip()
    message = str(args["message"]).strip()
    confirm_post = bool(args.get("confirm_post", False))

    if not confirm_post:
        return {
            "status": "confirmation_required",
            "message": "Publicar en un foro es visible para el curso. Confirma con el usuario y llama con `confirm_post=True`.",
            "post_id": post_id,
            "subject": subject,
        }
    res = client.call(
        "mod_forum_add_discussion_post",
        {"postid": post_id, "subject": subject, "message": message},
    )
    return {"success": True, "result": res}


def tool_get_notifications_and_messages(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    userid = client.get_user_id()
    limit = int(args.get("limit") or 20)

    notifications: list[dict[str, Any]] = []
    conversations: list[dict[str, Any]] = []

    try:
        nres = client.call(
            "message_popup_get_popup_notifications",
            {"useridto": userid, "limit": limit, "offset": 0},
        ) or {}
        for n in nres.get("notifications", []) or []:
            notifications.append(
                {
                    "id": n.get("id"),
                    "subject": n.get("subject"),
                    "text": strip_html(n.get("text") or n.get("fullmessagehtml") or n.get("smallmessage")),
                    "read": bool(n.get("read")),
                    "created": _ts_iso(n.get("timecreated")),
                    "contexturl": n.get("contexturl"),
                }
            )
    except MoodleAPIError:
        pass

    try:
        cres = client.call(
            "core_message_get_conversations",
            {"userid": userid, "limitnum": limit, "limitfrom": 0},
        ) or {}
        for c in cres.get("conversations", []) or []:
            latest = (c.get("messages") or [{}])[0]
            conversations.append(
                {
                    "conversation_id": c.get("id"),
                    "name": c.get("name"),
                    "unread_count": c.get("unreadcount"),
                    "is_read": c.get("isread"),
                    "last_message": strip_html(latest.get("text"))[:250],
                    "last_message_time": _ts_iso(latest.get("timecreated")),
                }
            )
    except MoodleAPIError:
        pass

    return {
        "notifications_count": len(notifications),
        "notifications": notifications,
        "conversations_count": len(conversations),
        "conversations": conversations,
    }


def tool_search_course_materials(args: dict[str, Any]) -> dict[str, Any]:
    client = _get_client(args)
    query = str(args.get("query") or "").strip().lower()
    if not query:
        raise ValueError("`query` es obligatorio.")
    course_id = args.get("course_id")
    courses = _get_enrolled_courses(client)
    target_courses = [c for c in courses if course_id is None or int(c["id"]) == int(course_id)]

    matches: list[dict[str, Any]] = []
    for c in target_courses:
        cid = int(c["id"])
        cname = c.get("fullname") or c.get("shortname")
        try:
            sections = client.call("core_course_get_contents", {"courseid": cid}) or []
        except MoodleAPIError:
            continue
        for sec in sections:
            for mod in sec.get("modules", []) or []:
                mod_name = str(mod.get("name") or "")
                mod_desc = strip_html(mod.get("description"))
                file_hits = [
                    f.get("filename")
                    for f in (mod.get("contents") or [])
                    if query in str(f.get("filename") or "").lower()
                ]
                if query in mod_name.lower() or query in mod_desc.lower() or file_hits:
                    matches.append(
                        {
                            "course_id": cid,
                            "course_name": cname,
                            "section": sec.get("name"),
                            "cmid": mod.get("id"),
                            "modname": mod.get("modname"),
                            "name": mod_name,
                            "url": mod.get("url"),
                            "matched_files": file_hits,
                        }
                    )
    return {"query": query, "count": len(matches), "matches": matches}


# ---------------------------------------------------------------------------
# Tool Registry (JSON Schemas)
# ---------------------------------------------------------------------------

def _profile_prop() -> dict[str, Any]:
    return {"type": "string", "description": "Nombre del perfil Moodle (opcional; usa el perfil activo por defecto)."}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "moodle_configure_profile",
        "description": "Configura o actualiza un perfil de conexión Moodle (URL + token, o usuario/contraseña para obtener token automáticamente). Guarda el archivo con permisos 0600.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile_name": {"type": "string", "description": "Nombre del perfil (por defecto: 'default')."},
                "base_url": {"type": "string", "description": "URL base de Moodle, ej. https://campus.universidad.edu"},
                "token": {"type": "string", "description": "Token de Web Services de Moodle (si ya lo tienes)."},
                "username": {"type": "string", "description": "Usuario de Moodle (solo si no pasas `token`)."},
                "password": {"type": "string", "description": "Contraseña de Moodle (no se almacena; solo para pedir el token)."},
                "service": {"type": "string", "description": "Servicio WS (por defecto: 'moodle_mobile_app')."},
                "set_default": {"type": "boolean", "description": "Marcar como perfil predeterminado."},
            },
            "required": ["base_url"],
        },
        "handler": tool_configure_profile,
    },
    {
        "name": "moodle_list_profiles",
        "description": "Lista los perfiles de Moodle configurados (URLs y tokens enmascarados) y si hay variables de entorno activas.",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": tool_list_profiles,
    },
    {
        "name": "moodle_test_connection",
        "description": "Prueba la conexión con Moodle y reporta usuario, versión y qué capacidades (tareas, archivos, calendario, notas, cuestionarios, foros) están habilitadas.",
        "inputSchema": {"type": "object", "properties": {"profile": _profile_prop()}},
        "handler": tool_test_connection,
    },
    {
        "name": "moodle_list_courses",
        "description": "Lista los cursos matriculados del usuario, con progreso, fechas y resumen.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "classification": {
                    "type": "string",
                    "enum": ["all", "inprogress", "future", "past", "favourites"],
                    "description": "Filtro temporal de cursos.",
                },
                "include_hidden": {"type": "boolean", "description": "Incluir cursos ocultos."},
            },
        },
        "handler": tool_list_courses,
    },
    {
        "name": "moodle_get_course_contents",
        "description": "Obtiene secciones, recursos, archivos, enlaces y actividades de un curso por su `course_id`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "course_id": {"type": "integer", "description": "ID numérico del curso en Moodle."},
            },
            "required": ["course_id"],
        },
        "handler": tool_get_course_contents,
    },
    {
        "name": "moodle_search_course_materials",
        "description": "Busca apuntes, PDFs, actividades o módulos por palabra clave en todos los cursos o en un curso específico.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "query": {"type": "string", "description": "Texto a buscar en nombres, descripciones o archivos."},
                "course_id": {"type": "integer", "description": "Limitar la búsqueda a un curso (opcional)."},
            },
            "required": ["query"],
        },
        "handler": tool_search_course_materials,
    },
    {
        "name": "moodle_download_resource",
        "description": "Descarga un archivo específico (`file_url`) o todos los recursos de un curso/sección/módulo a una carpeta local.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "destination_dir": {"type": "string", "description": "Directorio local donde guardar los archivos."},
                "file_url": {"type": "string", "description": "URL directa de pluginfile.php a descargar."},
                "filename": {"type": "string", "description": "Nombre de archivo opcional si usas `file_url`."},
                "course_id": {"type": "integer", "description": "ID de curso para descargar materiales en lote."},
                "section_num": {"type": "integer", "description": "Filtrar por número de sección del curso."},
                "cmid": {"type": "integer", "description": "Filtrar por ID de módulo del curso."},
                "overwrite": {"type": "boolean", "description": "Sobrescribir archivos existentes (default: false)."},
            },
            "required": ["destination_dir"],
        },
        "handler": tool_download_resource,
    },
    {
        "name": "moodle_list_assignments",
        "description": "Lista todas las asignaciones/tareas con fechas límite, restricciones de archivo, estado de entrega (new/draft/submitted) y calificación.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "course_id": {"type": "integer", "description": "Filtrar por curso (opcional)."},
                "pending_only": {"type": "boolean", "description": "Mostrar solo tareas sin entrega finalizada."},
                "include_past": {"type": "boolean", "description": "Incluir tareas cuya fecha límite ya pasó."},
                "include_status": {"type": "boolean", "description": "Consultar estado de entrega por tarea (default: true)."},
            },
        },
        "handler": tool_list_assignments,
    },
    {
        "name": "moodle_get_assignment_details",
        "description": "Obtiene el enunciado completo, archivos adjuntos de la consigna, límites y estado detallado/feedback de una tarea.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "assignment_id": {"type": "integer", "description": "ID de la asignación (`assignment_id`)."},
                "course_id": {"type": "integer", "description": "ID del curso (opcional, acelera la búsqueda)."},
            },
            "required": ["assignment_id"],
        },
        "handler": tool_get_assignment_details,
    },
    {
        "name": "moodle_upload_draft_file",
        "description": "Sube uno o varios archivos locales al área de borrador (draft) de Moodle y devuelve el `itemid` reutilizable.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "file_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Rutas locales de los archivos a subir.",
                },
                "file_path": {"type": "string", "description": "Ruta de un único archivo (alternativa a `file_paths`)."},
                "itemid": {"type": "integer", "description": "ID de área draft existente para añadir más archivos (opcional)."},
            },
        },
        "handler": tool_upload_draft_file,
    },
    {
        "name": "moodle_submit_assignment",
        "description": "Valida, sube archivos y/o texto en línea a una tarea de Moodle (`mod_assign_save_submission`), y opcionalmente la envía para calificar. Soporta `dry_run=true` y exige `confirm_submit=true` para finalizar.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "assignment_id": {"type": "integer", "description": "ID de la asignación."},
                "course_id": {"type": "integer", "description": "ID del curso (opcional)."},
                "file_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Rutas locales de archivos a entregar.",
                },
                "online_text": {"type": "string", "description": "Texto o HTML para tareas con entrega en línea."},
                "dry_run": {"type": "boolean", "description": "Solo valida extensiones, tamaño y límites sin subir nada."},
                "finalize": {"type": "boolean", "description": "Si es true, además envía definitivamente para calificar."},
                "confirm_submit": {"type": "boolean", "description": "Debe ser true junto con `finalize=true` tras confirmación explícita del usuario."},
            },
            "required": ["assignment_id"],
        },
        "handler": tool_submit_assignment,
    },
    {
        "name": "moodle_finalize_submission",
        "description": "Envía definitivamente para calificar un borrador previamente guardado en una tarea (`mod_assign_submit_for_grading`). Exige `confirm_submit=true`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "assignment_id": {"type": "integer", "description": "ID de la asignación."},
                "confirm_submit": {"type": "boolean", "description": "Confirmación explícita del usuario."},
            },
            "required": ["assignment_id", "confirm_submit"],
        },
        "handler": tool_finalize_submission,
    },
    {
        "name": "moodle_get_calendar_events",
        "description": "Obtiene eventos del calendario de Moodle y vencimientos en un rango de fechas.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "days_ahead": {"type": "integer", "description": "Días hacia adelante desde hoy (default: 30)."},
                "start_date": {"type": "string", "description": "Fecha inicio ISO-8601 (opcional)."},
                "end_date": {"type": "string", "description": "Fecha fin ISO-8601 (opcional)."},
                "course_id": {"type": "integer", "description": "Filtrar por curso (opcional)."},
            },
        },
        "handler": tool_get_calendar_events,
    },
    {
        "name": "moodle_export_calendar",
        "description": "Exporta eventos, entregas y cuestionarios de Moodle a un archivo `.ics` (RFC 5545 con recordatorios VALARM), `.md`, `.csv` o `.json`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "format": {"type": "string", "enum": ["ics", "markdown", "csv", "json"], "description": "Formato de exportación (default: 'ics')."},
                "output_path": {"type": "string", "description": "Ruta local donde guardar el archivo exportado (opcional)."},
                "days_ahead": {"type": "integer", "description": "Días hacia adelante (default: 60)."},
                "start_date": {"type": "string", "description": "Fecha inicio ISO-8601 (opcional)."},
                "end_date": {"type": "string", "description": "Fecha fin ISO-8601 (opcional)."},
                "course_id": {"type": "integer", "description": "Filtrar por un curso (opcional)."},
                "calendar_name": {"type": "string", "description": "Nombre del calendario exportado."},
                "reminders_minutes": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Minutos antes del evento para alarmas VALARM en .ics (default: [1440, 120]).",
                },
            },
        },
        "handler": tool_export_calendar,
    },
    {
        "name": "moodle_upcoming_deadlines",
        "description": "Radar de vencimientos: agrega tareas pendientes y cuestionarios próximos, clasificándolos por urgencia (OVERDUE, TODAY, NEXT_3_DAYS, THIS_WEEK, UPCOMING).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "days_ahead": {"type": "integer", "description": "Ventana de días hacia adelante (default: 14)."},
                "include_submitted": {"type": "boolean", "description": "Incluir tareas ya entregadas (default: false)."},
            },
        },
        "handler": tool_upcoming_deadlines,
    },
    {
        "name": "moodle_get_grades",
        "description": "Consulta notas globales de todos los cursos o el desglose detallado de ítems, pesos y retroalimentación de un curso específico.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "course_id": {"type": "integer", "description": "Opcional: si se omite devuelve resumen de todos los cursos; si se indica devuelve el libro de calificaciones del curso."},
            },
        },
        "handler": tool_get_grades,
    },
    {
        "name": "moodle_simulate_grade",
        "description": "Calculadora académica: calcula promedio ponderado actual y qué nota necesitas en las evaluaciones restantes para alcanzar un porcentaje objetivo.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "course_id": {"type": "integer", "description": "Leer pesos y notas actuales automáticamente desde un curso de Moodle."},
                "target_percentage": {"type": "number", "description": "Nota objetivo en porcentaje (ej. 85.0)."},
                "items": {
                    "type": "array",
                    "description": "Lista manual alternativa de ítems {name, weight, score_pct?}.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "weight": {"type": "number"},
                            "score_pct": {"type": ["number", "null"]},
                        },
                        "required": ["name", "weight"],
                    },
                },
            },
        },
        "handler": tool_simulate_grade,
    },
    {
        "name": "moodle_list_quizzes",
        "description": "Lista cuestionarios/exámenes de los cursos con fechas de apertura/cierre, tiempo límite, intentos permitidos e historial de intentos.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "course_id": {"type": "integer", "description": "Filtrar por curso (opcional)."},
                "include_attempts": {"type": "boolean", "description": "Incluir intentos realizados (default: true)."},
            },
        },
        "handler": tool_list_quizzes,
    },
    {
        "name": "moodle_get_course_completion",
        "description": "Consulta el porcentaje de avance y el estado de finalización de las actividades rastreadas en un curso.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "course_id": {"type": "integer", "description": "ID numérico del curso."},
            },
            "required": ["course_id"],
        },
        "handler": tool_get_course_completion,
    },
    {
        "name": "moodle_list_forums_and_announcements",
        "description": "Lista foros y anuncios recientes de profesores en tus cursos.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "course_id": {"type": "integer", "description": "Filtrar por curso (opcional)."},
                "limit_per_forum": {"type": "integer", "description": "Máximo de hilos recientes por foro (default: 5)."},
            },
        },
        "handler": tool_list_forums_and_announcements,
    },
    {
        "name": "moodle_get_forum_discussion",
        "description": "Lee todos los mensajes y respuestas de un hilo o anuncio de foro específico.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "discussion_id": {"type": "integer", "description": "ID de la discusión."},
            },
            "required": ["discussion_id"],
        },
        "handler": tool_get_forum_discussion,
    },
    {
        "name": "moodle_post_forum_reply",
        "description": "Publica una respuesta a un mensaje de foro (`mod_forum_add_discussion_post`). Exige confirmación explícita (`confirm_post=true`).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "post_id": {"type": "integer", "description": "ID del post padre al que respondes."},
                "subject": {"type": "string", "description": "Asunto de la respuesta."},
                "message": {"type": "string", "description": "Cuerpo del mensaje (texto o HTML)."},
                "confirm_post": {"type": "boolean", "description": "Confirmación explícita del usuario antes de publicar."},
            },
            "required": ["post_id", "subject", "message", "confirm_post"],
        },
        "handler": tool_post_forum_reply,
    },
    {
        "name": "moodle_get_notifications_and_messages",
        "description": "Consulta notificaciones recientes (notas publicadas, avisos) y conversaciones de mensajería interna en Moodle.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": _profile_prop(),
                "limit": {"type": "integer", "description": "Cantidad máxima a traer (default: 20)."},
            },
        },
        "handler": tool_get_notifications_and_messages,
    },
]

TOOL_MAP: dict[str, Callable[[dict[str, Any]], Any]] = {t["name"]: t["handler"] for t in TOOLS}


# ---------------------------------------------------------------------------
# MCP JSON-RPC 2.0 Stdio Transport
# ---------------------------------------------------------------------------

def _public_tools_schema() -> list[dict[str, Any]]:
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "inputSchema": t["inputSchema"],
        }
        for t in TOOLS
    ]


def handle_jsonrpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 request or notification."""
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications have no id and require no response
    if req_id is None:
        return None

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        requested = str(params.get("protocolVersion") or "")
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
        return ok(
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
        )

    if method == "ping":
        return ok({})

    if method == "tools/list":
        return ok({"tools": _public_tools_schema()})

    if method == "resources/list":
        return ok({"resources": []})

    if method == "prompts/list":
        return ok({"prompts": []})

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        handler = TOOL_MAP.get(str(tool_name))
        if handler is None:
            return ok(
                {
                    "content": [{"type": "text", "text": f"Herramienta desconocida: {tool_name}"}],
                    "isError": True,
                }
            )
        try:
            result = handler(arguments)
            return ok(
                {
                    "content": [{"type": "text", "text": json.dumps(result, indent=2, ensure_ascii=False)}],
                    "isError": False,
                }
            )
        except (ConfigError, MoodleAPIError, FileNotFoundError, ValueError, KeyError) as exc:
            return ok(
                {
                    "content": [{"type": "text", "text": f"Error ({type(exc).__name__}): {exc}"}],
                    "isError": True,
                }
            )
        except Exception as exc:  # pragma: no cover - defensive fallback
            print(f"[moodle-mcp] Unexpected error in {tool_name}: {exc}", file=sys.stderr, flush=True)
            return ok(
                {
                    "content": [{"type": "text", "text": f"Error inesperado ejecutando {tool_name}: {exc}"}],
                    "isError": True,
                }
            )

    return err(-32601, f"Método no soportado: {method}")


def run_stdio_loop() -> None:
    """Read newline-delimited JSON-RPC messages from stdin and write responses to stdout."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        response = handle_jsonrpc_message(msg)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_loop()
