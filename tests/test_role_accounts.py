import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as system
from werkzeug.security import generate_password_hash


class FakeDatabase:
    def __init__(self):
        self.committed = False

    def commit(self):
        self.committed = True

    def rollback(self):
        pass


class FakeCursor:
    def __init__(self, *, account=None, account_count=0, accounts=None, fetchone_values=None):
        self.account = account
        self.account_count = account_count
        self.accounts = accounts or []
        self.fetchone_values = list(fetchone_values) if fetchone_values is not None else None
        self.statements = []

    def execute(self, statement, params=()):
        self.statements.append((statement, params))

    def fetchone(self):
        if self.fetchone_values is not None:
            return self.fetchone_values.pop(0) if self.fetchone_values else None
        statement = self.statements[-1][0]
        if "COUNT(*) AS n" in statement:
            return {"n": self.account_count}
        return self.account

    def fetchall(self):
        return self.accounts


class RoleAccountTests(unittest.TestCase):
    def setUp(self):
        self.app = system.app
        self.app.testing = True
        self.original_hooks = self.app.before_request_funcs.get(None, [])
        self.app.before_request_funcs[None] = []
        self.client = self.app.test_client()

    def tearDown(self):
        self.app.before_request_funcs[None] = self.original_hooks

    def set_role(self, role):
        with self.client.session_transaction() as state:
            state["user_id"] = 100
            state["username"] = "test-user"
            state["role"] = role

    def test_role_dashboards_require_the_matching_role(self):
        for path in ("/admin/dashboard", "/officer/dashboard", "/adviser/dashboard", "/student/dashboard"):
            self.assertEqual(self.client.get(path).status_code, 302)

        self.set_role("student")
        for path in ("/admin/dashboard", "/officer/dashboard", "/adviser/dashboard"):
            self.assertEqual(self.client.get(path).status_code, 403)
        student_cursor = FakeCursor(account={
            "full_name": "Test Student",
            "course": "BSIT",
            "profile_photo": "uploads/profiles/student.webp",
        })
        with patch.object(system, "get_db", return_value=(FakeDatabase(), student_cursor)):
            response = self.client.get("/student/dashboard")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Welcome, Test Student", response.data)
        self.assertIn(b"/static/uploads/profiles/student.webp", response.data)
        self.assertNotIn(b"Look up", response.data)
        self.assertEqual(self.client.get("/student-lookup").status_code, 302)
        self.assertEqual(self.client.get("/api/lookup/OTHER-STUDENT").status_code, 403)

        for role, path in (
            ("admin", "/admin/dashboard"),
            ("officer", "/officer/dashboard"),
            ("adviser", "/adviser/dashboard"),
        ):
            self.set_role(role)
            dashboard_cursor = FakeCursor(account={
                "course": "BSIT",
                "profile_photo": "uploads/profiles/avatar.webp",
            })
            with patch.object(system, "get_db", return_value=(FakeDatabase(), dashboard_cursor)):
                response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"/static/uploads/profiles/avatar.webp", response.data)
            if role == "admin":
                self.assertIn(b"/static/app.js?v=", response.data)
                self.assertIn(b'id="event-officer"', response.data)
                self.assertIn(b'id="student-import-form"', response.data)
            if role == "officer":
                self.assertIn(b'data-role="officer"', response.data)
                self.assertNotIn(b'id="event-officer"', response.data)
                self.assertNotIn(b'id="student-import-form"', response.data)
                self.assertIn(b"Read-only roster access", response.data)

    def test_student_registration_creates_a_pending_student_account(self):
        cursor = FakeCursor()
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/register",
                data={
                    "student_id": "ST-100",
                    "full_name": "Test Student",
                    "course": "BSIT",
                    "password": "student-password",
                    "role": "admin",
                },
            )

        self.assertEqual(response.status_code, 302)
        insert = next(statement for statement, _ in cursor.statements if "INSERT INTO users" in statement)
        self.assertIn("'student', FALSE", insert)
        self.assertFalse(any("INSERT INTO users" in statement and "admin" in statement for statement, _ in cursor.statements))

    def test_student_registration_rejects_an_existing_id_with_an_error(self):
        cursor = FakeCursor(account={"id": 1})
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/register",
                data={
                    "student_id": "ST-100",
                    "full_name": "Another Student",
                    "course": "BSIT",
                    "password": "student-password",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"That ID number or username is already in use.", response.data)
        self.assertFalse(any("INSERT INTO users" in statement for statement, _ in cursor.statements))

    def test_pending_student_is_not_allowed_to_log_in(self):
        cursor = FakeCursor(
            account={
                "id": 100,
                "username": "ST-100",
                "password_hash": generate_password_hash("student-password"),
                "role": "student",
                "is_active": 0,
            }
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/login",
                data={"username": "ST-100", "password": "student-password"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"waiting for administrator approval", response.data)

    def test_remember_me_sets_a_persistent_session_cookie(self):
        cursor = FakeCursor(
            account={
                "id": 101,
                "username": "OFF-1",
                "password_hash": generate_password_hash("officer-password"),
                "role": "officer",
                "is_active": 1,
            }
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/login",
                data={"username": "OFF-1", "password": "officer-password", "remember_me": "on"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertIn("Expires=", response.headers.get("Set-Cookie", ""))

    def test_account_list_filters_and_paginates(self):
        self.set_role("admin")
        cursor = FakeCursor(
            account_count=11,
            accounts=[{"id": 11, "username": "ST-11", "full_name": "Student 11"}],
        )
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.get("/api/accounts?role=student&q=Student&page=2")

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual((result["page"], result["pages"], result["total"]), (2, 2, 11))
        account_query = cursor.statements[1]
        self.assertIn("LIMIT %s OFFSET %s", account_query[0])
        self.assertEqual(account_query[1][-2:], (10, 10))

    def test_admin_account_creation_rejects_an_existing_id(self):
        self.set_role("admin")
        cursor = FakeCursor(account={"id": 1})
        with patch.object(system, "get_db", return_value=(FakeDatabase(), cursor)):
            response = self.client.post(
                "/api/accounts",
                json={
                    "username": "ST-100",
                    "full_name": "Another Student",
                    "course": "BSIT",
                    "password": "student-password",
                    "role": "student",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("already in use", response.get_json()["error"])
        duplicate_query = cursor.statements[0][0]
        self.assertIn("FROM users", duplicate_query)
        self.assertIn("FROM students", duplicate_query)
        self.assertFalse(any("INSERT INTO users" in statement for statement, _ in cursor.statements))

    def test_account_approval_updates_pending_account(self):
        self.set_role("admin")
        db = FakeDatabase()
        cursor = FakeCursor(account={"id": 101, "role": "student", "is_active": 0})

        with patch.object(system, "get_db", return_value=(db, cursor)):
            response = self.client.post(
                "/api/accounts/101/activation",
                json={"is_active": True},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            ("UPDATE users SET is_active = %s WHERE id = %s", (True, 101)),
            cursor.statements,
        )
        self.assertTrue(db.committed)

    def test_account_edit_and_delete_actions_execute(self):
        self.set_role("admin")
        current_account = {
            "id": 101,
            "username": "OFF-101",
            "role": "officer",
            "is_active": 1,
        }
        edit_db = FakeDatabase()
        edit_cursor = FakeCursor(fetchone_values=[current_account, None])
        with patch.object(system, "get_db", return_value=(edit_db, edit_cursor)):
            edit_response = self.client.patch(
                "/api/accounts/101",
                json={
                    "username": "OFF-101",
                    "full_name": "Officer One",
                    "course": "",
                    "role": "officer",
                },
            )

        self.assertEqual(edit_response.status_code, 200)
        self.assertTrue(any("UPDATE users SET username" in sql for sql, _ in edit_cursor.statements))
        self.assertTrue(edit_db.committed)

        delete_db = FakeDatabase()
        delete_cursor = FakeCursor(account=current_account)
        with patch.object(system, "get_db", return_value=(delete_db, delete_cursor)):
            delete_response = self.client.delete("/api/accounts/101")

        self.assertEqual(delete_response.status_code, 200)
        self.assertTrue(any("DELETE FROM users" in sql for sql, _ in delete_cursor.statements))
        self.assertTrue(delete_db.committed)

    def test_changing_an_officer_role_releases_assigned_events(self):
        self.set_role("admin")
        officer = {
            "id": 101,
            "username": "OFF-101",
            "role": "officer",
            "is_active": 1,
        }
        db = FakeDatabase()
        cursor = FakeCursor(
            accounts=[{"id": 7}],
            fetchone_values=[officer, None],
        )
        with patch.object(system, "get_db", return_value=(db, cursor)):
            response = self.client.patch(
                "/api/accounts/101",
                json={
                    "username": "OFF-101",
                    "full_name": "Officer One",
                    "course": "",
                    "role": "adviser",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            ("UPDATE events SET assigned_officer_id = NULL WHERE assigned_officer_id = %s", (101,)),
            cursor.statements,
        )
        self.assertTrue(db.committed)

    def test_secret_key_is_persistent_when_environment_key_is_not_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(system, "APP_DIR", Path(directory)):
                with patch.dict(system.os.environ, {"SECRET_KEY": ""}):
                    first_key = system.load_secret_key()
                    second_key = system.load_secret_key()

            self.assertEqual(first_key, second_key)
            self.assertEqual(len(first_key), 64)


if __name__ == "__main__":
    unittest.main()
