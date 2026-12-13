"""Unit and integration tests for the Antigravity Moodle plugin MCP server."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from mcp_server.config import ConfigError, list_profiles, resolve_profile, upsert_profile  # noqa: E402
from mcp_server.ics_exporter import events_to_csv, events_to_ics, events_to_markdown  # noqa: E402
from mcp_server.moodle_client import flatten_params, sanitize_filename, strip_html  # noqa: E402


class _MockMoodleState:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, list[str]]]] = []
        self.uploaded_files: list[str] = []
        self.saved_draft_itemid: int | None = None
        self.finalized: bool = False


def _make_mock_handler(state: _MockMoodleState):
    future_due = int(time.time()) + 3 * 86400

    class MockMoodleHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, payload: object, status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path.startswith("/pluginfile.php/"):
                content = b"%PDF-1.4 mock syllabus content"
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return
            self._send_json({"error": "not_found"}, status=404)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)

            if self.path == "/login/token.php":
                params = urllib.parse.parse_qs(body.decode("utf-8"))
                if params.get("username") == ["student"] and params.get("password") == ["secret"]:
                    self._send_json({"token": "tok_mock_1234567890"})
                else:
                    self._send_json({"error": "Invalid login", "errorcode": "invalidlogin"})
                return

            if self.path == "/webservice/upload.php":
                text = body.decode("utf-8", errors="ignore")
                filename = "uploaded.pdf"
                if 'filename="' in text:
                    filename = text.split('filename="', 1)[1].split('"', 1)[0]
                state.uploaded_files.append(filename)
                self._send_json(
                    [
                        {
                            "component": "user",
                            "contextid": 5,
                            "userid": 42,
                            "filearea": "draft",
                            "filename": filename,
                            "filepath": "/",
                            "itemid": 987654,
                            "url": f"http://{self.server.server_address[0]}:{self.server.server_address[1]}/draft/{filename}",
                        }
                    ]
                )
                return

            if self.path == "/webservice/rest/server.php":
                params = urllib.parse.parse_qs(body.decode("utf-8"))
                fn = params.get("wsfunction", [""])[0]
                state.calls.append((fn, params))

                if fn == "core_webservice_get_site_info":
                    self._send_json(
                        {
                            "sitename": "Campus Demo",
                            "userid": 42,
                            "username": "student",
                            "fullname": "Ana Estudiante",
                            "release": "4.4+",
                            "functions": [
                                {"name": "core_webservice_get_site_info"},
                                {"name": "core_enrol_get_users_courses"},
                                {"name": "mod_assign_get_assignments"},
                                {"name": "mod_assign_save_submission"},
                                {"name": "mod_assign_submit_for_grading"},
                            ],
                        }
                    )
                    return
                if fn == "core_enrol_get_users_courses":
                    self._send_json(
                        [
                            {
                                "id": 101,
                                "shortname": "ALG-101",
                                "fullname": "Algoritmos y Estructuras",
                                "progress": 65.0,
                                "completed": False,
                                "hidden": False,
                                "summary": "<p>Curso de <b>algoritmos</b></p>",
                            }
                        ]
                    )
                    return
                if fn == "core_course_get_contents":
                    port = self.server.server_address[1]
                    self._send_json(
                        [
                            {
                                "id": 1,
                                "section": 0,
                                "name": "General",
                                "summary": "",
                                "modules": [
                                    {
                                        "id": 10,
                                        "instance": 1,
                                        "modname": "resource",
                                        "name": "Silabo del curso",
                                        "url": f"http://127.0.0.1:{port}/mod/resource/view.php?id=10",
                                        "description": "<p>Programa oficial</p>",
                                        "contents": [
                                            {
                                                "type": "file",
                                                "filename": "silabo.pdf",
                                                "filesize": 30,
                                                "fileurl": f"http://127.0.0.1:{port}/pluginfile.php/10/mod_resource/content/1/silabo.pdf",
                                                "timemodified": future_due - 86400,
                                            }
                                        ],
                                    }
                                ],
                            }
                        ]
                    )
                    return
                if fn == "mod_assign_get_assignments":
                    self._send_json(
                        {
                            "courses": [
                                {
                                    "id": 101,
                                    "shortname": "ALG-101",
                                    "fullname": "Algoritmos y Estructuras",
                                    "assignments": [
                                        {
                                            "id": 500,
                                            "cmid": 55,
                                            "name": "Laboratorio 1: Grafos",
                                            "intro": "<p>Entregar informe en <b>PDF</b>.</p>",
                                            "allowsubmissionsfromdate": future_due - 10 * 86400,
                                            "duedate": future_due,
                                            "cutoffdate": future_due + 86400,
                                            "submissiondrafts": 1,
                                            "grade": 100,
                                            "configs": [
                                                {"plugin": "file", "name": "enabled", "value": "1"},
                                                {"plugin": "file", "name": "maxfilesubmissions", "value": "2"},
                                                {"plugin": "file", "name": "maxsubmissionsizebytes", "value": "5242880"},
                                                {"plugin": "file", "name": "filetypeslist", "value": ".pdf,.zip"},
                                                {"plugin": "onlinetext", "name": "enabled", "value": "1"},
                                            ],
                                            "introattachments": [],
                                        }
                                    ],
                                }
                            ]
                        }
                    )
                    return
                if fn == "mod_assign_get_submission_status":
                    self._send_json(
                        {
                            "lastattempt": {
                                "submission": {
                                    "status": "submitted" if state.finalized else "new",
                                    "plugins": [],
                                },
                                "gradingstatus": "notgraded",
                            }
                        }
                    )
                    return
                if fn == "mod_assign_save_submission":
                    state.saved_draft_itemid = int(params.get("plugindata[files_filemanager]", ["0"])[0])
                    self._send_json([])
                    return
                if fn == "mod_assign_submit_for_grading":
                    state.finalized = True
                    self._send_json([])
                    return
                if fn == "core_calendar_get_action_events_by_timesort":
                    self._send_json({"events": []})
                    return
                if fn == "core_calendar_get_calendar_events":
                    self._send_json({"events": []})
                    return
                if fn == "mod_quiz_get_quizzes_by_courses":
                    self._send_json({"quizzes": []})
                    return
                self._send_json({"exception": "dml_missing_record_exception", "errorcode": "unknown_fn", "message": fn})

    return MockMoodleHandler


class MoodlePluginUnitTests(unittest.TestCase):
    def test_flatten_params_nested(self) -> None:
        pairs = flatten_params(
            {
                "courseids": [10, 20],
                "plugindata": {"files_filemanager": 99, "onlinetext_editor": {"text": "hola", "format": 1}},
                "flag": True,
            }
        )
        as_dict = dict(pairs)
        self.assertEqual(as_dict["courseids[0]"], "10")
        self.assertEqual(as_dict["courseids[1]"], "20")
        self.assertEqual(as_dict["plugindata[files_filemanager]"], "99")
        self.assertEqual(as_dict["plugindata[onlinetext_editor][text]"], "hola")
        self.assertEqual(as_dict["flag"], "1")

    def test_strip_html_and_sanitize_filename(self) -> None:
        text = strip_html("<p>Hola <b>mundo</b></p><ul><li>Uno</li><li><a href='https://x.test'>Link</a></li></ul>")
        self.assertIn("Hola mundo", text)
        self.assertIn("- Uno", text)
        self.assertIn("Link (https://x.test)", text)
        self.assertEqual(sanitize_filename("../../etc/passwd"), "passwd")

    def test_config_permissions_and_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            upsert_profile("uni", "campus.edu", "secret_token_abcdef", set_default=True, config_path=cfg)
            mode = stat.S_IMODE(cfg.stat().st_mode)
            self.assertEqual(mode, 0o600)
            listed = list_profiles(cfg)
            self.assertEqual(listed["profiles"][0]["token_preview"], "secr...cdef")
            resolved = resolve_profile("uni", cfg)
            self.assertEqual(resolved.base_url, "https://campus.edu")
            self.assertEqual(resolved.token, "secret_token_abcdef")
            with self.assertRaises(ConfigError):
                resolve_profile("missing", cfg)

    def test_ics_markdown_csv_exporters(self) -> None:
        events = [
            {
                "uid": "ev-1@test",
                "title": "Entrega; Lab, 1",
                "course_name": "ALG-101",
                "kind": "assign",
                "start_ts": 1797200000,
                "end_ts": 1797201800,
                "description": "Subir PDF\nCon portada",
                "url": "https://campus.edu/mod/assign/view.php?id=55",
                "status": "due",
            }
        ]
        ics = events_to_ics(events, reminders_minutes=[1440, 60])
        self.assertIn("BEGIN:VCALENDAR", ics)
        self.assertIn("SUMMARY:[ALG-101] Entrega\\; Lab\\, 1", ics)
        self.assertIn("TRIGGER:-PT1440M", ics)
        self.assertIn("TRIGGER:-PT60M", ics)
        self.assertIn("END:VCALENDAR", ics)

        md = events_to_markdown(events)
        self.assertIn("| Fecha (UTC) |", md)
        self.assertIn("Entrega; Lab, 1", md)

        csv_out = events_to_csv(events)
        self.assertIn("ev-1@test", csv_out)
        self.assertIn("ALG-101", csv_out)


class MoodleMcpIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = _MockMoodleState()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _make_mock_handler(self.state))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmpdir.name) / "config.json"

        env = os.environ.copy()
        env["MOODLE_CONFIG_PATH"] = str(self.cfg_path)
        env.pop("MOODLE_URL", None)
        env.pop("MOODLE_TOKEN", None)

        self.proc = subprocess.Popen(
            [sys.executable, str(PLUGIN_ROOT / "mcp_server" / "server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self._req_id = 0

    def tearDown(self) -> None:
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        if self.proc.stdout and not self.proc.stdout.closed:
            self.proc.stdout.close()
        if self.proc.stderr and not self.proc.stderr.closed:
            self.proc.stderr.close()
        self.proc.wait(timeout=5)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmpdir.cleanup()

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        self._req_id += 1
        req = {"jsonrpc": "2.0", "id": self._req_id, "method": method}
        if params is not None:
            req["params"] = params
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        self.assertTrue(line, "MCP server closed stdout unexpectedly")
        return json.loads(line)

    def _call_tool(self, name: str, arguments: dict) -> tuple[bool, object]:
        resp = self._rpc("tools/call", {"name": name, "arguments": arguments})
        result = resp["result"]
        text = result["content"][0]["text"]
        is_err = bool(result.get("isError"))
        if is_err:
            return True, text
        return False, json.loads(text)

    def test_full_mcp_lifecycle_and_workflows(self) -> None:
        # 1. Initialize & tools/list
        init = self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        assert self.proc.stdin
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()

        tools_resp = self._rpc("tools/list")
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        self.assertEqual(len(tool_names), 23)
        self.assertIn("moodle_submit_assignment", tool_names)
        self.assertIn("moodle_export_calendar", tool_names)

        # 2. Configure profile via username/password against mock /login/token.php
        err, cfg_res = self._call_tool(
            "moodle_configure_profile",
            {
                "profile_name": "campus",
                "base_url": f"http://127.0.0.1:{self.port}",
                "username": "student",
                "password": "secret",
            },
        )
        self.assertFalse(err, cfg_res)
        self.assertEqual(cfg_res["site_name"], "Campus Demo")

        # 3. Test connection capabilities
        err, conn = self._call_tool("moodle_test_connection", {})
        self.assertFalse(err)
        self.assertTrue(conn["capabilities"]["assignments"]["mod_assign_save_submission"])

        # 4. List assignments & upcoming deadlines
        err, assigns = self._call_tool("moodle_list_assignments", {"pending_only": True})
        self.assertFalse(err)
        self.assertEqual(assigns["count"], 1)
        self.assertEqual(assigns["assignments"][0]["name"], "Laboratorio 1: Grafos")

        err, radar = self._call_tool("moodle_upcoming_deadlines", {"days_ahead": 7})
        self.assertFalse(err)
        self.assertEqual(radar["count"], 1)
        self.assertEqual(radar["deadlines"][0]["urgency"], "NEXT_3_DAYS")

        # 5. Validate dry_run (invalid extension rejected, valid PDF accepted)
        bad_file = Path(self.tmpdir.name) / "script.exe"
        bad_file.write_bytes(b"MZ")
        err, dry_bad = self._call_tool(
            "moodle_submit_assignment",
            {"assignment_id": 500, "file_paths": [str(bad_file)], "dry_run": True},
        )
        self.assertFalse(err)
        self.assertFalse(dry_bad["valid"])
        self.assertTrue(any(".exe" in e for e in dry_bad["errors"]))

        good_file = Path(self.tmpdir.name) / "informe_grafos.pdf"
        good_file.write_bytes(b"%PDF-1.4 informe")
        err, dry_ok = self._call_tool(
            "moodle_submit_assignment",
            {"assignment_id": 500, "file_paths": [str(good_file)], "dry_run": True},
        )
        self.assertFalse(err)
        self.assertTrue(dry_ok["valid"])

        # 6. Confirmation guardrail when finalize=True without confirm_submit
        err, guard = self._call_tool(
            "moodle_submit_assignment",
            {"assignment_id": 500, "file_paths": [str(good_file)], "finalize": True},
        )
        self.assertFalse(err)
        self.assertEqual(guard["status"], "confirmation_required")
        self.assertFalse(self.state.finalized)

        # 7. Actual upload + save + finalize with confirm_submit=True
        err, submitted = self._call_tool(
            "moodle_submit_assignment",
            {
                "assignment_id": 500,
                "file_paths": [str(good_file)],
                "online_text": "<p>Adjunto informe.</p>",
                "finalize": True,
                "confirm_submit": True,
            },
        )
        self.assertFalse(err, submitted)
        self.assertTrue(submitted["finalized_for_grading"])
        self.assertEqual(self.state.saved_draft_itemid, 987654)
        self.assertEqual(self.state.uploaded_files, ["informe_grafos.pdf"])
        self.assertTrue(self.state.finalized)

        # 8. Export calendar to .ics
        ics_path = Path(self.tmpdir.name) / "moodle.ics"
        err, cal = self._call_tool(
            "moodle_export_calendar",
            {"format": "ics", "output_path": str(ics_path), "days_ahead": 14},
        )
        self.assertFalse(err, cal)
        self.assertEqual(cal["events_count"], 1)
        ics_text = ics_path.read_text(encoding="utf-8")
        self.assertIn("Laboratorio 1: Grafos", ics_text)
        self.assertIn("BEGIN:VALARM", ics_text)

        # 9. Download course resource
        dl_dir = Path(self.tmpdir.name) / "downloads"
        err, dl_res = self._call_tool(
            "moodle_download_resource",
            {"course_id": 101, "destination_dir": str(dl_dir)},
        )
        self.assertFalse(err, dl_res)
        self.assertEqual(dl_res["downloaded_count"], 1)
        self.assertTrue((dl_dir / "General" / "silabo.pdf").is_file())

        # 10. Grade simulator
        err, sim = self._call_tool(
            "moodle_simulate_grade",
            {
                "target_percentage": 85,
                "items": [
                    {"name": "Parcial 1", "weight": 40, "score_pct": 80},
                    {"name": "Final", "weight": 60, "score_pct": None},
                ],
            },
        )
        self.assertFalse(err)
        self.assertEqual(sim["required_average_on_remaining"], 88.33)
        self.assertTrue(sim["achievable"])


if __name__ == "__main__":
    unittest.main()
