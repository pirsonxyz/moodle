"""RFC 5545 iCalendar (.ics), Markdown, and CSV exporters for Moodle events."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any


def _utc_fmt(ts: int) -> str:
    """Format a Unix timestamp as UTC iCalendar DATETIME."""
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _escape_ics_text(text: str) -> str:
    """Escape special characters according to RFC 5545 section 3.3.11."""
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "")
    )


def _fold_ics_line(line: str) -> str:
    """Fold an iCalendar content line at 75 octets."""
    encoded = line.encode("utf-8")
    if len(encoded) <= 75:
        return line
    chunks: list[str] = []
    current = bytearray()
    limit = 75
    for ch in line:
        ch_bytes = ch.encode("utf-8")
        if len(current) + len(ch_bytes) > limit:
            chunks.append(current.decode("utf-8"))
            current = bytearray(b" ")
            limit = 75
        current.extend(ch_bytes)
    if current:
        chunks.append(current.decode("utf-8"))
    return "\r\n".join(chunks)


def events_to_ics(
    events: list[dict[str, Any]],
    calendar_name: str = "Moodle Academic Calendar",
    reminders_minutes: list[int] | None = None,
) -> str:
    """Generate a valid RFC 5545 .ics string from normalized Moodle calendar events."""
    reminders = [int(m) for m in (reminders_minutes if reminders_minutes is not None else [1440, 120]) if int(m) > 0]
    now_stamp = _utc_fmt(int(datetime.now(tz=timezone.utc).timestamp()))

    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Antigravity//Moodle Plugin 1.0//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape_ics_text(calendar_name)}",
        "X-WR-TIMEZONE:UTC",
    ]

    seen_uids: set[str] = set()
    for idx, ev in enumerate(events):
        start_ts = int(ev.get("start_ts") or ev.get("timestart") or 0)
        if start_ts <= 0:
            continue
        duration_sec = int(ev.get("duration_sec") or ev.get("timeduration") or 0)
        end_ts = int(ev.get("end_ts") or (start_ts + max(duration_sec, 1800)))
        if end_ts <= start_ts:
            end_ts = start_ts + 1800

        uid = str(ev.get("uid") or f"moodle-event-{ev.get('id', idx)}-{start_ts}@antigravity.local")
        if uid in seen_uids:
            continue
        seen_uids.add(uid)

        title = str(ev.get("title") or ev.get("name") or "Evento Moodle").strip()
        course = str(ev.get("course_name") or "").strip()
        summary = f"[{course}] {title}" if course and not title.startswith(f"[{course}]") else title

        desc_parts: list[str] = []
        if ev.get("kind"):
            desc_parts.append(f"Tipo: {ev['kind']}")
        if ev.get("status"):
            desc_parts.append(f"Estado: {ev['status']}")
        if ev.get("description"):
            desc_parts.append(str(ev["description"]).strip())
        if ev.get("url"):
            desc_parts.append(f"Enlace: {ev['url']}")
        description = "\n".join(desc_parts)

        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{_escape_ics_text(uid)}",
                f"DTSTAMP:{now_stamp}",
                f"DTSTART:{_utc_fmt(start_ts)}",
                f"DTEND:{_utc_fmt(end_ts)}",
                f"SUMMARY:{_escape_ics_text(summary)}",
            ]
        )
        if description:
            lines.append(f"DESCRIPTION:{_escape_ics_text(description)}")
        if ev.get("url"):
            lines.append(f"URL:{ev['url']}")
        if ev.get("kind"):
            lines.append(f"CATEGORIES:{_escape_ics_text(str(ev['kind']).upper())}")
        lines.append("STATUS:CONFIRMED")

        for mins in reminders:
            lines.extend(
                [
                    "BEGIN:VALARM",
                    "ACTION:DISPLAY",
                    f"DESCRIPTION:{_escape_ics_text(f'Recordatorio: {summary}')}",
                    f"TRIGGER:-PT{mins}M",
                    "END:VALARM",
                ]
            )
        lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold_ics_line(line) for line in lines) + "\r\n"


def events_to_markdown(events: list[dict[str, Any]], title: str = "Calendario Académico Moodle") -> str:
    """Format normalized Moodle events as a clean Markdown table + checklist."""
    if not events:
        return f"# {title}\n\nNo hay eventos en el rango seleccionado.\n"
    out = [
        f"# {title}",
        "",
        "| Fecha (UTC) | Curso | Tipo | Evento | Estado |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for ev in sorted(events, key=lambda x: int(x.get("start_ts") or 0)):
        ts = int(ev.get("start_ts") or 0)
        date_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else "-"
        course = str(ev.get("course_name") or "-").replace("|", "\\|")
        kind = str(ev.get("kind") or "evento").replace("|", "\\|")
        name = str(ev.get("title") or "Sin título").replace("|", "\\|")
        status = str(ev.get("status") or "-").replace("|", "\\|")
        out.append(f"| {date_str} | {course} | {kind} | {name} | {status} |")
    out.append("")
    return "\n".join(out)


def events_to_csv(events: list[dict[str, Any]]) -> str:
    """Format normalized Moodle events as CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["uid", "start_iso_utc", "end_iso_utc", "course", "kind", "title", "status", "url"])
    for ev in sorted(events, key=lambda x: int(x.get("start_ts") or 0)):
        start_ts = int(ev.get("start_ts") or 0)
        end_ts = int(ev.get("end_ts") or start_ts)
        start_iso = datetime.fromtimestamp(start_ts, tz=timezone.utc).isoformat() if start_ts else ""
        end_iso = datetime.fromtimestamp(end_ts, tz=timezone.utc).isoformat() if end_ts else ""
        writer.writerow(
            [
                ev.get("uid", ""),
                start_iso,
                end_iso,
                ev.get("course_name", ""),
                ev.get("kind", ""),
                ev.get("title", ""),
                ev.get("status", ""),
                ev.get("url", ""),
            ]
        )
    return buf.getvalue()
