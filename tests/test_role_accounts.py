import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as system
from werkzeug.security import generate_password_hash


class FakeDatabase:
    def commit(self):
        pass

    def rollback(self):
        pass


class FakeCursor:
    def __init__(self, *, account=None, account_count=0, accounts=None):
        self.account = account
        self.account_count = account_count
        self.accounts = accounts or []
        self.statements = []

    def execute(self, statement, params=()):
        self.statements.append((statement, params))

    def fetchone(self):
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
        self.assertEqual(self.client.get("/student/dashboard").status_code, 302)

        for role, path in (
            ("admin", "/admin/dashboard"),
            ("officer", "/officer/dashboard"),
            ("adviser", "/adviser/dashboard"),
        ):
            self.set_role(role)
            self.assertEqual(self.client.get(path).status_code, 200)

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


if __name__ == "__main__":
    unittest.main()
