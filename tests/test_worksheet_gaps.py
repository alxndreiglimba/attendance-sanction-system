from datetime import datetime, timedelta
from io import BytesIO
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

from openpyxl import Workbook
from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as system


class FakeDatabase:
    def __init__(self):
        self.committed = False
        self.rolled_back = False

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


class ScriptedCursor:
    def __init__(self, fetchone_values=(), fetchall_values=(), lastrowid=900):
        self.fetchone_values = list(fetchone_values)
        self.fetchall_values = list(fetchall_values)
        self.lastrowid = lastrowid
        self.statements = []

    def execute(self, statement, params=()):
        self.statements.append((statement, params))

    def executemany(self, statement, params):
        self.statements.append((statement, params))

    def fetchone(self):
        return self.fetchone_values.pop(0) if self.fetchone_values else None

    def fetchall(self):
        return self.fetchall_values.pop(0) if self.fetchall_values else []


class WorksheetGapTests(unittest.TestCase):
    def setUp(self):
        self.app = system.app
        self.app.testing = True
        self.original_hooks = self.app.before_request_funcs.get(None, [])
        self.app.before_request_funcs[None] = []
        self.client = self.app.test_client()

    def tearDown(self):
        self.app.before_request_funcs[None] = self.original_hooks

    def set_role(self, role, course=""):
        with self.client.session_transaction() as state:
            state["user_id"] = 100
            state["username"] = "test-user"
            state["role"] = role

    def test_import_parser_reads_optional_institute_and_sex_fields(self):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(["Student ID", "Full Name", "Institute", "Sex"])
        worksheet.append(["ST-100", "Sample Student", "Computing", "F"])
        stream = BytesIO()
        workbook.save(stream)
        stream.seek(0)

        self.assertEqual(
            system.parse_student_workbook(stream),
            [("ST-100", "Sample Student", "", "Computing", "female")],
        )

    def test_session_creation_rejects_invalid_time_window_before_database_access(self):
        self.set_role("officer")
        with patch.object(system, "get_db") as get_db:
            response = self.client.post(
                "/api/events/7/sessions",
                json={
                    "session_name": "Morning",
                    "attendance_starts_at": "2026-12-03T10:00",
                    "attendance_cutoff_at": "2026-12-03T09:00",
                    "fine_amount": 50,
                },
            )

        self.assertEqual(response.status_code, 400)
        get_db.assert_not_called()

    def test_event_creation_commits_event_and_session_together(self):
        self.set_role("officer")
        db = FakeDatabase()
        cursor = ScriptedCursor(
            fetchone_values=[{
                "id": 77,
                "title": "Test event",
                "event_date": "2026-12-10",
            }],
            lastrowid=77,
        )
        with patch.object(system, "get_db", return_value=(db, cursor)):
            response = self.client.post(
                "/api/events",
                json={
                    "title": "Test event",
                    "event_date": "2026-12-10",
                    "attendance_starts_at": "2026-12-10T09:00",
                    "attendance_cutoff_at": "2026-12-10T10:00",
                    "session_name": "Morning",
                    "fine_amount": "0",
                },
            )

        self.assertEqual(response.status_code, 201)
        inserts = [sql for sql, _ in cursor.statements if sql.lstrip().startswith("INSERT INTO")]
        self.assertEqual(len(inserts), 2)
        self.assertTrue(db.committed)
        self.assertFalse(db.rolled_back)
        event_insert = next(
            (params for sql, params in cursor.statements if "INSERT INTO events" in sql)
        )
        self.assertEqual(event_insert[-1], 100)

    def test_officer_event_list_includes_only_own_and_unassigned_events(self):
        self.set_role("officer")
        cursor = ScriptedCursor(fetchall_values=[[]])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/events")

        self.assertEqual(response.status_code, 200)
        event_query, params = cursor.statements[0]
        self.assertIn("e.assigned_officer_id = %s OR e.assigned_officer_id IS NULL", event_query)
        self.assertEqual(params, (100,))

    def test_officer_cannot_open_an_event_assigned_to_another_officer(self):
        self.set_role("officer")
        cursor = ScriptedCursor(fetchone_values=[{"id": 7, "assigned_officer_id": 101}])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/events/7/attendance")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(len(cursor.statements), 1)

    def test_officer_cannot_delete_events_or_change_the_student_roster(self):
        self.set_role("officer")
        with patch.object(system, "get_db") as get_db:
            event_response = self.client.delete("/api/events/7")
            student_response = self.client.delete("/api/students/11")
            import_response = self.client.post("/api/students/import")

        self.assertEqual(event_response.status_code, 403)
        self.assertEqual(student_response.status_code, 403)
        self.assertEqual(import_response.status_code, 403)
        get_db.assert_not_called()

    def test_admin_can_reassign_an_event_to_an_active_officer(self):
        self.set_role("admin")
        db = FakeDatabase()
        cursor = ScriptedCursor(
            fetchone_values=[
                {"id": 7, "assigned_officer_id": None},
                {"id": 101},
            ]
        )
        with patch.object(system, "get_db", return_value=(db, cursor)):
            response = self.client.post("/api/events/7/assignment", json={"officer_id": 101})

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            ("UPDATE events SET assigned_officer_id = %s WHERE id = %s", (101, 7)),
            cursor.statements,
        )
        self.assertTrue(any("INSERT INTO audit_log" in sql for sql, _ in cursor.statements))
        self.assertTrue(db.committed)

    def test_finalizing_session_records_absences_and_locks_the_session(self):
        self.set_role("officer")
        db = FakeDatabase()
        cursor = ScriptedCursor(
            fetchone_values=[
                {
                    "id": 21,
                    "attendance_cutoff_at": (datetime.now() - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M"),
                    "fine_amount": 20,
                    "finalized_at": None,
                    "assigned_officer_id": 100,
                },
                None,
            ],
            fetchall_values=[[
                {"student_id": 11, "attendance_id": None, "status": None},
            ]],
        )
        with patch.object(system, "get_db", return_value=(db, cursor)):
            response = self.client.post("/api/events/7/sessions/21/finalize")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["newly_absent"], 1)
        self.assertTrue(any("INSERT INTO attendance" in sql for sql, _ in cursor.statements))
        self.assertTrue(any("INSERT INTO sanctions" in sql for sql, _ in cursor.statements))
        self.assertTrue(any("UPDATE event_sessions SET finalized_at" in sql for sql, _ in cursor.statements))
        self.assertTrue(any("INSERT INTO audit_log" in sql for sql, _ in cursor.statements))
        self.assertTrue(db.committed)

    def test_event_session_failure_rolls_back_event_creation(self):
        self.set_role("officer")
        db = FakeDatabase()

        class FailingSessionCursor(ScriptedCursor):
            def execute(self, statement, params=()):
                super().execute(statement, params)
                if "INSERT INTO event_sessions" in statement:
                    raise system.Error("simulated database failure")

        cursor = FailingSessionCursor(lastrowid=77)
        with patch.object(system, "get_db", return_value=(db, cursor)):
            response = self.client.post(
                "/api/events",
                json={
                    "title": "Test event",
                    "event_date": "2026-12-10",
                    "attendance_starts_at": "2026-12-10T09:00",
                    "attendance_cutoff_at": "2026-12-10T10:00",
                    "session_name": "Morning",
                    "fine_amount": "0",
                },
            )

        self.assertEqual(response.status_code, 500)
        self.assertIn("could not be saved", response.get_json()["error"])
        self.assertTrue(db.rolled_back)
        self.assertFalse(db.committed)

    def test_marking_absent_uses_the_configured_session_fine(self):
        self.set_role("officer")
        cursor = ScriptedCursor([
            {"id": 7, "fine_amount": 0},
            {"id": 11},
            {"id": 21, "fine_amount": 75.5},
            None,
            None,
        ])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/api/events/7/attendance",
                json={"student_pk": 11, "session_id": 21, "status": "absent"},
            )

        self.assertEqual(response.status_code, 200)
        sanction_insert = next(
            (statement, params)
            for statement, params in cursor.statements
            if "INSERT INTO sanctions" in statement
        )
        self.assertEqual(sanction_insert[1][:3], (900, 75.5, "set"))
        self.assertTrue(any("INSERT INTO audit_log" in sql for sql, _ in cursor.statements))

    def test_officer_can_update_a_sanction_for_an_assigned_event(self):
        self.set_role("officer")
        db = FakeDatabase()
        sanction = {
            "id": 5,
            "amount": 20,
            "status": "set",
            "owner_note": "",
            "assigned_officer_id": 100,
        }
        cursor = ScriptedCursor(fetchone_values=[sanction, sanction])
        with patch.object(system, "get_db", return_value=(db, cursor)):
            response = self.client.post(
                "/api/sanctions/5",
                json={"amount": 25, "status": "paid", "owner_note": "Settled"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(any("INSERT INTO audit_log" in sql for sql, _ in cursor.statements))
        self.assertTrue(db.committed)

    def test_adviser_attendance_query_is_limited_to_assigned_program(self):
        self.set_role("adviser", course="BSIT")
        student = {"id": 1, "student_id": "ST-1", "full_name": "Student", "course": "BSIT"}
        cursor = ScriptedCursor(
            fetchone_values=[
                {"id": 7, "title": "Assembly"},
                {"id": 21, "session_name": "Morning"},
                {"course": "BSIT"},
            ],
            fetchall_values=[[student]],
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/events/7/attendance")

        self.assertEqual(response.status_code, 200)
        attendance_query, params = cursor.statements[-1]
        self.assertIn("WHERE s.course = %s", attendance_query)
        self.assertEqual(params, (7, 21, "BSIT"))

    def test_adviser_without_a_program_cannot_fetch_event_attendance(self):
        self.set_role("adviser")
        cursor = ScriptedCursor(
            fetchone_values=[
                {"id": 7, "title": "Assembly"},
                {"id": 21, "session_name": "Morning"},
                {"course": ""},
            ]
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/events/7/attendance")

        self.assertEqual(response.status_code, 403)
        self.assertIn("program is assigned", response.get_json()["error"])
        self.assertFalse(any("FROM students s" in sql for sql, _ in cursor.statements))

    def test_adviser_dashboard_shows_program_scoped_features(self):
        self.set_role("adviser")
        cursor = ScriptedCursor(fetchone_values=[{"profile_photo": None}, {"course": "BSIT"}])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/adviser/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Assigned program", response.data)
        self.assertIn(b"BSIT", response.data)
        self.assertIn(b"Student attendance history", response.data)
        self.assertIn(b"My attendance review requests", response.data)
        self.assertIn(b"adviser.js", response.data)

    def test_adviser_event_list_does_not_expose_other_program_totals_or_fines(self):
        self.set_role("adviser")
        event = {"id": 7, "title": "Assembly", "event_date": "2026-12-10", "location": "Hall"}
        session_row = {
            "id": 21,
            "session_name": "Morning",
            "attendance_starts_at": "2026-12-10T09:00",
            "attendance_cutoff_at": "2026-12-10T10:00",
            "roster_count": 14,
            "recorded_count": 3,
            "present_count": 2,
            "absent_count": 1,
        }
        cursor = ScriptedCursor(
            fetchone_values=[{"course": "BSIT"}],
            fetchall_values=[[event], [session_row]],
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/events")

        self.assertEqual(response.status_code, 200)
        result = response.get_json()[0]
        self.assertNotIn("notes", result)
        self.assertNotIn("fine_amount", result["sessions"][0])
        self.assertIn("s.course = %s", cursor.statements[1][0])
        self.assertEqual(cursor.statements[2][1], ("BSIT", "BSIT", "BSIT", "BSIT", 7))

    def test_adviser_overview_aggregates_only_program_records_for_selected_dates(self):
        self.set_role("adviser")
        cursor = ScriptedCursor(
            fetchone_values=[
                {"course": "BSIT"},
                {"student_count": 14, "event_count": 2, "present_count": 20, "absent_count": 5},
            ]
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get(
                "/api/adviser/overview?start_date=2026-12-01&end_date=2026-12-31"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["attendance_rate"], 80.0)
        query, params = cursor.statements[-1]
        self.assertIn("s.course = %s", query)
        self.assertEqual(params, ("BSIT", "BSIT", "2026-12-01", "2026-12-31"))

    def test_adviser_student_history_is_program_scoped_and_hides_sanction_details(self):
        self.set_role("adviser")
        student = {"id": 11, "student_id": "ST-11", "full_name": "Test Student", "course": "BSIT"}
        history = {
            "event_title": "Assembly",
            "event_date": "2026-12-10",
            "session_name": "Morning",
            "attendance_status": "absent",
            "marked_at": "2026-12-10 10:00",
            "check_in_at": None,
            "check_out_at": None,
        }
        cursor = ScriptedCursor(fetchone_values=[{"course": "BSIT"}, student], fetchall_values=[[history]])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/adviser/students/11/attendance")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["student"]["student_id"], "ST-11")
        record = response.get_json()["records"][0]
        self.assertNotIn("sanction_status", record)
        self.assertNotIn("owner_note", record)
        self.assertNotIn("sanction_status", record)
        self.assertIn("WHERE a.student_id = %s AND s.course = %s", cursor.statements[-1][0])
        self.assertEqual(cursor.statements[-1][1], (11, "BSIT"))

    def test_adviser_report_index_lists_only_events_with_program_attendance(self):
        self.set_role("adviser")
        cursor = ScriptedCursor(
            fetchone_values=[{"course": "BSIT"}],
            fetchall_values=[[{"id": 7, "title": "Assembly", "event_date": "2026-12-10", "location": "Hall"}]],
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/reports")

        self.assertEqual(response.status_code, 200)
        query, params = cursor.statements[-1]
        self.assertIn("s.course = %s", query)
        self.assertEqual(params, ("BSIT",))

    def test_adviser_event_report_omits_financial_and_sensitive_student_fields(self):
        self.set_role("adviser")
        record = {
            "student_id": "ST-1",
            "full_name": "Student One",
            "session_name": "Morning",
            "status": "present",
            "marked_at": "2026-12-10 09:00",
            "check_in_at": "2026-12-10 09:00",
            "check_out_at": None,
        }
        cursor = ScriptedCursor(
            fetchone_values=[
                {"id": 7, "title": "Assembly", "event_date": "2026-12-10", "location": "Hall"},
                {"course": "BSIT"},
                {"exists": 1},
                {"student_count": 1, "present_count": 1, "absent_count": 0},
            ],
            fetchall_values=[[record], [{"session_name": "Morning", "attendance_starts_at": "2026-12-10T09:00", "attendance_cutoff_at": "2026-12-10T10:00"}]],
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/reports/events/7")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"Fine total", response.data)
        self.assertNotIn(b"fine_status", response.data)
        self.assertNotIn(b"Institute", response.data)
        self.assertNotIn(b"Sex", response.data)

    def test_adviser_correction_request_is_logged_without_changing_attendance(self):
        self.set_role("adviser")
        db = FakeDatabase()
        cursor = ScriptedCursor(
            fetchone_values=[
                {"course": "BSIT"},
                {"id": 7},
                {"id": 21},
                {"id": 11},
                {"status": "absent"},
                None,
            ],
            lastrowid=901,
        )
        with patch.object(system, "get_db", return_value=(db, cursor)):
            response = self.client.post(
                "/api/adviser/correction-requests",
                json={
                    "event_id": 7,
                    "session_id": 21,
                    "student_pk": 11,
                    "requested_status": "present",
                    "reason": "The student has a verified check-in record.",
                },
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["id"], 901)
        self.assertTrue(any("INSERT INTO attendance_correction_requests" in sql for sql, _ in cursor.statements))
        self.assertTrue(any("INSERT INTO audit_log" in sql for sql, _ in cursor.statements))
        self.assertFalse(any("UPDATE attendance" in sql for sql, _ in cursor.statements))
        self.assertTrue(db.committed)

    def test_adviser_can_only_view_their_own_review_requests(self):
        self.set_role("adviser")
        cursor = ScriptedCursor(
            fetchone_values=[{"course": "BSIT"}],
            fetchall_values=[[
                {
                    "id": 3,
                    "current_status": "absent",
                    "requested_status": "present",
                    "reason": "Verified check-in sheet.",
                    "status": "pending",
                    "reviewer_note": "",
                    "created_at": "2026-12-10 10:00",
                    "reviewed_at": None,
                    "event_title": "Assembly",
                    "event_date": "2026-12-10",
                    "session_name": "Morning",
                    "student_name": "Student One",
                }
            ]],
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/adviser/correction-requests/mine")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.get_json()), 1)
        self.assertIn("acr.requester_id = %s AND s.course = %s", cursor.statements[-1][0])
        self.assertEqual(cursor.statements[-1][1], (100, "BSIT"))

    def test_adviser_cannot_request_review_for_a_student_outside_their_program(self):
        self.set_role("adviser")
        cursor = ScriptedCursor(fetchone_values=[{"course": "BSIT"}, {"id": 7}, {"id": 21}, None])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/api/adviser/correction-requests",
                json={
                    "event_id": 7,
                    "session_id": 21,
                    "student_pk": 99,
                    "requested_status": "present",
                    "reason": "Please verify the attendance record.",
                },
            )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(any("INSERT INTO attendance_correction_requests" in sql for sql, _ in cursor.statements))

    def test_officer_review_queue_is_limited_to_assigned_and_shared_events(self):
        self.set_role("officer")
        cursor = ScriptedCursor()
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/adviser/correction-requests")

        self.assertEqual(response.status_code, 200)
        query, params = cursor.statements[-1]
        self.assertIn("(e.assigned_officer_id = %s OR e.assigned_officer_id IS NULL)", query)
        self.assertEqual(params, (100, "pending"))

    def test_adviser_cannot_access_sanction_management_endpoint(self):
        self.set_role("adviser")
        with patch.object(system, "get_db") as get_db:
            response = self.client.get("/api/sanctions")

        self.assertEqual(response.status_code, 403)
        get_db.assert_not_called()

    def test_officer_can_record_a_review_outcome_for_an_accessible_request(self):
        self.set_role("officer")
        db = FakeDatabase()
        cursor = ScriptedCursor(
            fetchone_values=[{"id": 5, "status": "pending", "event_id": 7, "assigned_officer_id": 100}]
        )
        with patch.object(system, "get_db", return_value=(db, cursor)):
            response = self.client.post(
                "/api/adviser/correction-requests/5/review",
                json={"status": "reviewed", "reviewer_note": "Checked the sign-in sheet."},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(any("UPDATE attendance_correction_requests" in sql for sql, _ in cursor.statements))
        self.assertTrue(any("INSERT INTO audit_log" in sql for sql, _ in cursor.statements))
        self.assertTrue(db.committed)

    def test_student_dashboard_displays_upcoming_announced_events(self):
        self.set_role("student")
        student = {
            "full_name": "Test Student",
            "course": "BSIT",
            "profile_photo": None,
        }
        event = {
            "id": 7,
            "title": "Campus Assembly",
            "event_date": "2099-12-10",
            "location": "Main Hall",
        }
        event_session = {
            "session_name": "Morning session",
            "attendance_starts_at": "2099-12-10T09:00",
            "attendance_cutoff_at": "2099-12-10T10:00",
        }
        cursor = ScriptedCursor(
            fetchone_values=[student],
            fetchall_values=[[event], [event_session]],
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/student/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Upcoming announced events", response.data)
        self.assertIn(b"Campus Assembly", response.data)
        self.assertIn(b"Main Hall", response.data)
        self.assertIn(b"Morning session", response.data)
        self.assertTrue(any("FROM events" in sql for sql, _ in cursor.statements))
        self.assertTrue(any("FROM event_sessions" in sql for sql, _ in cursor.statements))

    def test_student_attendance_api_uses_session_identity_and_hides_internal_notes(self):
        self.set_role("student")
        student = {"id": 11, "student_id": "test-user", "full_name": "Test Student", "course": "BSIT"}
        record = {
            "title": "Assembly",
            "event_date": "2026-12-10",
            "session_name": "Morning",
            "attendance_status": "absent",
            "check_in_at": None,
            "check_out_at": None,
            "amount": 25,
            "sanction_status": "set",
        }
        cursor = ScriptedCursor(fetchone_values=[student], fetchall_values=[[record]])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/me/attendance?student_id=OTHER-STUDENT")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["student"]["student_id"], "test-user")
        self.assertNotIn("owner_note", response.get_json()["records"][0])
        self.assertEqual(cursor.statements[0][1], ("test-user",))
        self.assertNotIn("owner_note", cursor.statements[1][0])
        self.assertEqual(cursor.statements[1][1], (11,))

    def test_personal_attendance_api_is_not_available_to_other_roles(self):
        self.set_role("admin")
        with patch.object(system, "get_db") as get_db:
            response = self.client.get("/api/me/attendance")

        self.assertEqual(response.status_code, 403)
        get_db.assert_not_called()

    def test_checkout_is_recorded_only_after_a_matching_session_checkin(self):
        self.set_role("student")
        cursor = ScriptedCursor(
            fetchone_values=[
                {"id": 21},
                {"id": 11, "full_name": "Sample Student"},
                {"id": 500, "status": "present", "check_in_at": "2026-12-03 08:00", "check_out_at": None},
            ]
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/api/events/7/check-out",
                json={"session_id": 21, "student_id": "ST-1", "full_name": "Sample Student"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(any("UPDATE attendance SET check_out_at" in sql for sql, _ in cursor.statements))

    def test_checkin_uses_the_selected_session_and_records_checkin_time(self):
        self.set_role("student")
        now = datetime.now()
        cursor = ScriptedCursor(
            fetchone_values=[
                {
                    "id": 7,
                    "attendance_starts_at": (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M"),
                    "attendance_cutoff_at": (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M"),
                    "fine_amount": 20,
                },
                {
                    "id": 21,
                    "attendance_starts_at": (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M"),
                    "attendance_cutoff_at": (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M"),
                    "fine_amount": 20,
                },
                {"id": 11, "student_id": "ST-1", "full_name": "Sample Student"},
                None,
                None,
            ]
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/api/events/7/check-in",
                json={"session_id": 21, "student_id": "ST-1", "full_name": "Sample Student"},
            )

        self.assertEqual(response.status_code, 200)
        insert_sql, insert_params = next(
            (sql, params)
            for sql, params in cursor.statements
            if "INSERT INTO attendance" in sql
        )
        self.assertIn("session_id", insert_sql)
        self.assertEqual(insert_params[:3], (7, 21, 11))

    def test_checkin_rejects_repeated_checkin_for_the_same_session(self):
        self.set_role("student")
        now = datetime.now()
        schedule = {
            "id": 21,
            "attendance_starts_at": (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M"),
            "attendance_cutoff_at": (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M"),
            "fine_amount": 20,
        }
        cursor = ScriptedCursor(
            fetchone_values=[
                {**schedule, "id": 7},
                schedule,
                {"id": 11, "student_id": "ST-1", "full_name": "Sample Student"},
                {"id": 500, "status": "present", "check_in_at": "2026-12-03 08:00", "check_out_at": None},
            ]
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/api/events/7/check-in",
                json={"session_id": 21, "student_id": "ST-1", "full_name": "Sample Student"},
            )

        self.assertEqual(response.status_code, 409)

    def test_finalizing_session_before_cutoff_is_rejected(self):
        self.set_role("officer")
        cursor = ScriptedCursor(fetchone_values=[{
            "id": 21,
            "attendance_cutoff_at": (datetime.now() + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
            "fine_amount": 20,
        }])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post("/api/events/7/sessions/21/finalize")

        self.assertEqual(response.status_code, 409)

    def test_finalizing_an_already_finalized_session_is_rejected(self):
        self.set_role("officer")
        cursor = ScriptedCursor(fetchone_values=[{
            "id": 21,
            "attendance_cutoff_at": (datetime.now() - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M"),
            "fine_amount": 20,
            "finalized_at": "2026-12-07 22:00",
            "assigned_officer_id": 100,
        }])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post("/api/events/7/sessions/21/finalize")

        self.assertEqual(response.status_code, 409)
        self.assertIn("already been finalized", response.get_json()["error"])
        self.assertEqual(len(cursor.statements), 1)

    def test_finalized_event_cannot_receive_an_additional_session(self):
        self.set_role("officer")
        cursor = ScriptedCursor(
            fetchone_values=[
                {"id": 7, "assigned_officer_id": 100},
                {"total": 2, "unfinished": 0},
            ]
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/api/events/7/sessions",
                json={
                    "session_name": "Extra",
                    "attendance_starts_at": "2026-12-10T09:00",
                    "attendance_cutoff_at": "2026-12-10T10:00",
                    "fine_amount": 20,
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertFalse(any("INSERT INTO event_sessions" in sql for sql, _ in cursor.statements))

    def test_finalized_session_rejects_manual_attendance_changes(self):
        self.set_role("officer")
        cursor = ScriptedCursor(
            fetchone_values=[
                {"id": 7, "fine_amount": 20, "assigned_officer_id": 100},
                {"id": 11},
                {"id": 21, "fine_amount": 20, "attendance_starts_at": "2026-12-07T08:00", "finalized_at": "2026-12-07 22:00"},
            ]
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/api/events/7/attendance",
                json={"student_pk": 11, "session_id": 21, "status": "present"},
            )

        self.assertEqual(response.status_code, 409)
        self.assertFalse(any("UPDATE attendance" in sql for sql, _ in cursor.statements))

    def test_announcement_creation_requires_content(self):
        self.set_role("admin")
        with patch.object(system, "get_db") as get_db:
            response = self.client.post("/api/announcements", json={"title": "", "body": ""})

        self.assertEqual(response.status_code, 400)
        get_db.assert_not_called()

    def test_weather_endpoint_uses_weather_provider_and_returns_data(self):
        self.set_role("admin")
        payload = {"location": "Test City", "temperature": 25, "humidity": 70}
        with patch.object(system, "fetch_weather", return_value=payload):
            response = self.client.get("/api/weather")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), payload)

    def test_student_information_page_is_public_and_shows_announcements_and_events(self):
        cursor = ScriptedCursor(
            fetchall_values=[
                [{"title": "Welcome", "body": "See you soon.", "created_at": "2026-12-15 09:00"}],
                [{"id": 7, "title": "Assembly", "event_date": "2026-12-20", "location": "Main Hall"}],
                [{"session_name": "Morning", "attendance_starts_at": "2026-12-20T09:00", "attendance_cutoff_at": "2026-12-20T10:00"}],
            ]
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/student-information")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Welcome", response.data)
        self.assertIn(b"Assembly", response.data)
        self.assertIn(b"Morning", response.data)
        self.assertIn(b"Sign in to view my records", response.data)
        self.assertNotIn(b"student_id", response.data)

    def test_only_officers_can_generate_shared_student_information_qr(self):
        self.set_role("officer")
        encoded_values = []
        qr_code_class = system.qrcode.QRCode

        class CapturingQRCode(qr_code_class):
            def add_data(self, data, *args, **kwargs):
                encoded_values.append(data)
                return super().add_data(data, *args, **kwargs)

        with patch.object(system.qrcode, "QRCode", CapturingQRCode), \
                patch.dict(system.app.config, {"STUDENT_RECORD_BASE_URL": "https://records.example"}):
            response = self.client.get("/officer/student-information-qr.svg")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/svg+xml")
        self.assertIn(b"<svg", response.data)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(encoded_values, ["https://records.example/student-information"])

        self.set_role("admin")
        with patch.object(system, "get_db") as get_db:
            response = self.client.get("/officer/student-information-qr.svg")

        self.assertEqual(response.status_code, 403)
        get_db.assert_not_called()

    def test_login_redirect_target_rejects_external_urls(self):
        self.assertEqual(system.safe_local_redirect("https://example.com/"), None)
        self.assertEqual(system.safe_local_redirect("//example.com/"), None)
        self.assertEqual(system.safe_local_redirect("///example.com/"), None)
        self.assertEqual(system.safe_local_redirect("/\\example.com/"), None)
        self.assertEqual(system.safe_local_redirect("/profile"), "/profile")

    def test_successful_student_login_returns_to_requested_local_page(self):
        cursor = ScriptedCursor(fetchone_values=[{
            "id": 101,
            "username": "ST-1",
            "password_hash": generate_password_hash("student-password"),
            "role": "student",
            "is_active": 1,
        }])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/login",
                data={
                    "username": "ST-1",
                    "password": "student-password",
                    "next": "/student/dashboard",
                },
            )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/student/dashboard"))

    def test_adviser_cannot_change_assigned_program_from_profile(self):
        self.set_role("adviser")
        user = {
            "id": 100,
            "username": "adviser-user",
            "full_name": "Adviser User",
            "course": "BSIT",
            "password_hash": generate_password_hash("password123"),
            "profile_photo": None,
        }
        cursor = ScriptedCursor(fetchone_values=[user, user])
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/profile",
                data={"full_name": "Adviser User", "course": "CRIMINOLOGY"},
            )

        self.assertEqual(response.status_code, 200)
        profile_update = next(
            params for sql, params in cursor.statements if "UPDATE users SET full_name" in sql
        )
        self.assertEqual(profile_update[1], "BSIT")

    def test_profile_photo_upload_stores_supported_image(self):
        self.set_role("officer")
        user = {
            "id": 100,
            "username": "officer-user",
            "full_name": "Officer User",
            "course": "",
            "password_hash": generate_password_hash("password123"),
            "profile_photo": None,
        }
        cursor = ScriptedCursor(fetchone_values=[user, user])
        photo_path = None
        try:
            with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
                response = self.client.post(
                    "/profile",
                    data={
                        "full_name": "Officer User",
                        "course": "",
                        "profile_photo": (BytesIO(b"\x89PNG\r\n\x1a\nimage-data"), "avatar.png"),
                    },
                    content_type="multipart/form-data",
                )

            self.assertEqual(response.status_code, 200)
            update_params = next(
                params for sql, params in cursor.statements if "UPDATE users SET full_name" in sql
            )
            photo_path = Path(system.app.static_folder) / update_params[3]
            self.assertTrue(photo_path.is_file())
        finally:
            if photo_path and photo_path.exists():
                photo_path.unlink()


if __name__ == "__main__":
    unittest.main()
