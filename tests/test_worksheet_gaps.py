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
    def commit(self):
        pass

    def rollback(self):
        pass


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
