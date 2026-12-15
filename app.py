from datetime import datetime, timedelta
from functools import lru_cache, wraps
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from zipfile import BadZipFile

import mysql.connector
from mysql.connector import Error
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from flask import Flask, Response, abort, g, jsonify, redirect, render_template, request, session, url_for
import qrcode
from qrcode.image.svg import SvgPathImage
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

APP_DIR = Path(__file__).resolve().parent
DEFAULT_OWNER_USERNAME = os.environ.get("DEFAULT_OWNER_USERNAME", "alexandrei")
DEFAULT_OWNER_PASSWORD = os.environ.get("DEFAULT_OWNER_PASSWORD", "change-me-now")


def load_secret_key():
    configured_key = os.environ.get("SECRET_KEY")
    if configured_key:
        return configured_key

    key_path = APP_DIR / "data" / ".flask_secret_key"
    key_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        key = key_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        key = secrets.token_hex(32)
        try:
            with key_path.open("x", encoding="utf-8") as key_file:
                key_file.write(key)
        except FileExistsError:
            key = key_path.read_text(encoding="utf-8").strip()
    if not key:
        raise RuntimeError(f"Flask secret key file is empty: {key_path}")
    return key


app = Flask(__name__)
app.config["SECRET_KEY"] = load_secret_key()
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = os.environ.get("SESSION_COOKIE_SAMESITE", "Lax")
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes")
app.config["PROFILE_UPLOAD_FOLDER"] = APP_DIR / "static" / "uploads" / "profiles"
app.config["WEATHER_LATITUDE"] = float(os.environ.get("WEATHER_LATITUDE", "14.5995"))
app.config["WEATHER_LONGITUDE"] = float(os.environ.get("WEATHER_LONGITUDE", "120.9842"))
app.config["WEATHER_LOCATION_NAME"] = os.environ.get("WEATHER_LOCATION_NAME", "Manila")
app.config["STUDENT_RECORD_BASE_URL"] = os.environ.get("STUDENT_RECORD_BASE_URL", "").strip()

# MySQL Database Configuration for Laragon
DB_HOST = os.environ.get("DB_HOST", "127.0.0.1")
DB_USER = os.environ.get("DB_USER", "root")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "1234")
DB_NAME = os.environ.get("DB_NAME", "ssg_db")

FAILED_LOGIN_WINDOW_SECONDS = int(os.environ.get("FAILED_LOGIN_WINDOW_SECONDS", "900"))
FAILED_LOGIN_MAX_ATTEMPTS = int(os.environ.get("FAILED_LOGIN_MAX_ATTEMPTS", "5"))
failed_logins = {}

def init_database():
    """ Automatically creates the ssg_db database if it doesn't exist """
    try:
        conn = mysql.connector.connect(host=DB_HOST, user=DB_USER, password=DB_PASSWORD)
        cursor = conn.cursor()
        cursor.execute(f"CREATE DATABASE IF NOT EXISTS {DB_NAME}")
        cursor.close()
        conn.close()
    except Error as e:
        print(f"Error creating database: {e}")

# Initialize database creation on startup
init_database()

def get_db():
    if "db" not in g:
        g.db = mysql.connector.connect(
            host=DB_HOST,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME
        )
        g.cursor = g.db.cursor(dictionary=True)
    return g.db, g.cursor


@app.teardown_appcontext
def close_db(_error):
    db = g.pop("db", None)
    cursor = g.pop("cursor", None)
    if cursor is not None:
        cursor.close()
    if db is not None:
        db.close()


def init_db():
    db, cursor = get_db()
    
    # Unified users table for both admins and students
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INT AUTO_INCREMENT PRIMARY KEY,
            username VARCHAR(255) UNIQUE NOT NULL,
            full_name VARCHAR(255) NOT NULL DEFAULT '',
            course VARCHAR(255) NOT NULL DEFAULT '',
            password_hash VARCHAR(255) NOT NULL,
            role VARCHAR(50) NOT NULL CHECK(role IN ('admin', 'officer', 'adviser', 'student')) DEFAULT 'student',
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            profile_photo VARCHAR(500) NULL,
            created_at VARCHAR(255) NOT NULL
        )
        """
    )
    
    # Keep compatibility table mapping students if needed for attendance foreign keys
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS students (
            id INT AUTO_INCREMENT PRIMARY KEY,
            student_id VARCHAR(255) UNIQUE NOT NULL,
            full_name VARCHAR(255) NOT NULL,
            course VARCHAR(255) NOT NULL DEFAULT '',
            institute VARCHAR(255) NOT NULL DEFAULT '',
            sex VARCHAR(20) NOT NULL DEFAULT '',
            created_at VARCHAR(255) NOT NULL
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS events (
            id INT AUTO_INCREMENT PRIMARY KEY,
            title VARCHAR(255) NOT NULL,
            event_date VARCHAR(255) NOT NULL,
            location TEXT NOT NULL,
            notes TEXT NOT NULL,
            attendance_starts_at VARCHAR(255),
            attendance_cutoff_at VARCHAR(255),
            fine_amount DECIMAL(10, 2) NOT NULL DEFAULT 0,
            created_at VARCHAR(255) NOT NULL,
            assigned_officer_id INT NULL,
            FOREIGN KEY(assigned_officer_id) REFERENCES users(id) ON DELETE SET NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS event_sessions (
            id INT AUTO_INCREMENT PRIMARY KEY,
            event_id INT NOT NULL,
            session_name VARCHAR(255) NOT NULL,
            attendance_starts_at VARCHAR(255) NOT NULL,
            attendance_cutoff_at VARCHAR(255) NOT NULL,
            fine_amount DECIMAL(10, 2) NOT NULL DEFAULT 0,
            finalized_at VARCHAR(255) NULL,
            created_at VARCHAR(255) NOT NULL,
            UNIQUE KEY uq_event_session_name (event_id, session_name),
            FOREIGN KEY(event_id) REFERENCES events(id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS attendance (
            id INT AUTO_INCREMENT PRIMARY KEY,
            event_id INT NOT NULL,
            session_id INT NULL,
            student_id INT NOT NULL,
            status VARCHAR(50) NOT NULL CHECK(status IN ('present', 'absent')),
            marked_at VARCHAR(255) NOT NULL,
            check_in_at VARCHAR(255) NULL,
            check_out_at VARCHAR(255) NULL,
            UNIQUE KEY uq_session_student (session_id, student_id),
            FOREIGN KEY(event_id) REFERENCES events(id) ON DELETE CASCADE,
            FOREIGN KEY(session_id) REFERENCES event_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sanctions (
            id INT AUTO_INCREMENT PRIMARY KEY,
            attendance_id INT UNIQUE NOT NULL,
            amount FLOAT NOT NULL DEFAULT 0,
            status VARCHAR(50) NOT NULL CHECK(status IN ('pending', 'set', 'paid')) DEFAULT 'pending',
            owner_note TEXT NOT NULL,
            updated_at VARCHAR(255) NOT NULL,
            updated_by INT NULL,
            FOREIGN KEY(attendance_id) REFERENCES attendance(id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS announcements (
            id INT AUTO_INCREMENT PRIMARY KEY,
            title VARCHAR(255) NOT NULL,
            body TEXT NOT NULL,
            author_id INT NOT NULL,
            created_at VARCHAR(255) NOT NULL,
            FOREIGN KEY(author_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS system_migrations (
            migration_name VARCHAR(100) PRIMARY KEY,
            applied_at VARCHAR(255) NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_log (
            id INT AUTO_INCREMENT PRIMARY KEY,
            actor_id INT NULL,
            action VARCHAR(100) NOT NULL,
            entity_type VARCHAR(100) NOT NULL,
            entity_id INT NULL,
            details TEXT NOT NULL,
            created_at VARCHAR(255) NOT NULL,
            FOREIGN KEY(actor_id) REFERENCES users(id) ON DELETE SET NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS attendance_correction_requests (
            id INT AUTO_INCREMENT PRIMARY KEY,
            event_id INT NOT NULL,
            session_id INT NULL,
            student_id INT NOT NULL,
            requester_id INT NOT NULL,
            current_status VARCHAR(20) NULL,
            requested_status VARCHAR(20) NOT NULL,
            reason TEXT NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'pending',
            reviewer_id INT NULL,
            reviewer_note TEXT NOT NULL,
            created_at VARCHAR(255) NOT NULL,
            reviewed_at VARCHAR(255) NULL,
            INDEX idx_correction_status_created (status, created_at),
            FOREIGN KEY(event_id) REFERENCES events(id) ON DELETE CASCADE,
            FOREIGN KEY(session_id) REFERENCES event_sessions(id) ON DELETE CASCADE,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE,
            FOREIGN KEY(requester_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(reviewer_id) REFERENCES users(id) ON DELETE SET NULL
        )
        """
    )

    # Migrate existing accounts while retaining their current activation state.
    cursor.execute("SHOW COLUMNS FROM users LIKE 'is_active'")
    if not cursor.fetchone():
        cursor.execute("ALTER TABLE users ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE")

    cursor.execute(
        """
        SELECT tc.CONSTRAINT_NAME, cc.CHECK_CLAUSE
        FROM information_schema.TABLE_CONSTRAINTS tc
        JOIN information_schema.CHECK_CONSTRAINTS cc
          ON cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA
         AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
        WHERE tc.TABLE_SCHEMA = DATABASE()
          AND tc.TABLE_NAME = 'users'
          AND tc.CONSTRAINT_TYPE = 'CHECK'
        """
    )
    role_constraints = [
        row["CONSTRAINT_NAME"]
        for row in cursor.fetchall()
        if "role" in row["CHECK_CLAUSE"].lower()
        and not all(role in row["CHECK_CLAUSE"].lower() for role in ("officer", "adviser"))
    ]
    for constraint_name in role_constraints:
        escaped_name = constraint_name.replace("`", "``")
        cursor.execute(f"ALTER TABLE users DROP CHECK `{escaped_name}`")
    if role_constraints:
        cursor.execute(
            """
            ALTER TABLE users
            ADD CONSTRAINT users_role_check
            CHECK (role IN ('admin', 'officer', 'adviser', 'student'))
            """
        )

    # Check and add columns safely if missing
    cursor.execute("SHOW COLUMNS FROM events LIKE 'attendance_starts_at'")
    if not cursor.fetchone():
        cursor.execute("ALTER TABLE events ADD COLUMN attendance_starts_at VARCHAR(255)")
        
    cursor.execute("SHOW COLUMNS FROM events LIKE 'attendance_cutoff_at'")
    if not cursor.fetchone():
        cursor.execute("ALTER TABLE events ADD COLUMN attendance_cutoff_at VARCHAR(255)")

    column_migrations = {
        "students": {
            "institute": "VARCHAR(255) NOT NULL DEFAULT ''",
            "sex": "VARCHAR(20) NOT NULL DEFAULT ''",
        },
        "events": {
            "fine_amount": "DECIMAL(10, 2) NOT NULL DEFAULT 0",
            "assigned_officer_id": "INT NULL",
        },
        "event_sessions": {
            "finalized_at": "VARCHAR(255) NULL",
        },
        "attendance": {
            "session_id": "INT NULL",
            "check_in_at": "VARCHAR(255) NULL",
            "check_out_at": "VARCHAR(255) NULL",
        },
        "users": {
            "profile_photo": "VARCHAR(500) NULL",
        },
        "sanctions": {
            "updated_by": "INT NULL",
        },
    }
    for table_name, columns in column_migrations.items():
        for column_name, definition in columns.items():
            cursor.execute(f"SHOW COLUMNS FROM `{table_name}` LIKE %s", (column_name,))
            if not cursor.fetchone():
                cursor.execute(
                    f"ALTER TABLE `{table_name}` ADD COLUMN `{column_name}` {definition}"
                )

    cursor.execute(
        """
        SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'events'
          AND COLUMN_NAME = 'assigned_officer_id' AND REFERENCED_TABLE_NAME = 'users'
        """
    )
    if not cursor.fetchone():
        cursor.execute(
            """
            ALTER TABLE events
            ADD CONSTRAINT fk_events_assigned_officer
            FOREIGN KEY (assigned_officer_id) REFERENCES users(id) ON DELETE SET NULL
            """
        )

    cursor.execute("SHOW INDEX FROM attendance")
    attendance_indexes = {}
    for index in cursor.fetchall():
        if index["Non_unique"] == 0 and index["Key_name"] != "PRIMARY":
            attendance_indexes.setdefault(index["Key_name"], []).append(index["Column_name"])
    for index_name, columns in attendance_indexes.items():
        if set(columns) == {"event_id", "student_id"}:
            cursor.execute("SHOW INDEX FROM attendance WHERE Key_name = 'idx_attendance_event_id'")
            if not cursor.fetchall():
                cursor.execute("ALTER TABLE attendance ADD INDEX idx_attendance_event_id (event_id)")
            escaped_name = index_name.replace("`", "``")
            cursor.execute(f"ALTER TABLE attendance DROP INDEX `{escaped_name}`")

    cursor.execute("SHOW INDEX FROM attendance WHERE Key_name = 'uq_session_student'")
    if not cursor.fetchall():
        cursor.execute(
            "ALTER TABLE attendance ADD UNIQUE KEY uq_session_student (session_id, student_id)"
        )
    cursor.execute(
        """
        SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'attendance'
          AND COLUMN_NAME = 'session_id' AND REFERENCED_TABLE_NAME = 'event_sessions'
        """
    )
    if not cursor.fetchone():
        cursor.execute(
            """
            ALTER TABLE attendance
            ADD CONSTRAINT fk_attendance_event_session
            FOREIGN KEY (session_id) REFERENCES event_sessions(id) ON DELETE CASCADE
            """
        )

    cursor.execute(
        "SELECT migration_name FROM system_migrations WHERE migration_name = %s",
        ("backfill_event_sessions_v1",),
    )
    if not cursor.fetchone():
        cursor.execute(
            """
            INSERT IGNORE INTO event_sessions (
                event_id, session_name, attendance_starts_at, attendance_cutoff_at, fine_amount, created_at
            )
            SELECT e.id, 'Main session', e.attendance_starts_at, e.attendance_cutoff_at,
                   e.fine_amount, e.created_at
            FROM events e
            WHERE e.attendance_starts_at IS NOT NULL AND e.attendance_cutoff_at IS NOT NULL
            """
        )
        cursor.execute(
            """
            UPDATE attendance a
            JOIN event_sessions es ON es.event_id = a.event_id AND es.session_name = 'Main session'
            SET a.session_id = es.id
            WHERE a.session_id IS NULL
            """
        )
        cursor.execute(
            "INSERT INTO system_migrations (migration_name, applied_at) VALUES (%s, %s)",
            ("backfill_event_sessions_v1", now_iso()),
        )

    # Ensure default admin account exists in users table
    cursor.execute("SELECT id FROM users WHERE username = %s", (DEFAULT_OWNER_USERNAME,))
    if cursor.fetchone() is None:
        cursor.execute(
            """
            INSERT INTO users (username, full_name, password_hash, role, created_at) 
            VALUES (%s, %s, %s, 'admin', %s)
            """,
            (
                DEFAULT_OWNER_USERNAME,
                "System Administrator",
                generate_password_hash(DEFAULT_OWNER_PASSWORD),
                now_iso(),
            ),
        )
    db.commit()


def login_required(view):
    return roles_required("admin")(view)


def roles_required(*allowed_roles):
    def decorate(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("user_id"):
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Login required"}), 401
                return redirect(url_for("login", next=request.full_path))
            if session.get("role") not in allowed_roles:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "You do not have permission to do this."}), 403
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorate


def authenticated_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login", next=request.full_path))
        return view(*args, **kwargs)

    return wrapped


def safe_local_redirect(target):
    if not target:
        return None
    if target.startswith("//") or "\\" in target or any(ord(char) < 32 for char in target):
        return None
    try:
        parsed = urllib.parse.urlsplit(target)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc or not parsed.path.startswith("/") or parsed.path.startswith("//"):
        return None
    return target


def student_information_base_url():
    configured_base = app.config["STUDENT_RECORD_BASE_URL"]
    if configured_base:
        parsed_base = urllib.parse.urlsplit(configured_base)
        if (
            parsed_base.scheme not in ("http", "https")
            or not parsed_base.netloc
            or parsed_base.path not in ("", "/")
            or parsed_base.query
            or parsed_base.fragment
            or parsed_base.username
            or parsed_base.password
        ):
            app.logger.error("STUDENT_RECORD_BASE_URL must be an HTTP(S) origin without a path.")
            raise ValueError("Student QR links are not configured correctly.")
        return configured_base.rstrip("/")
    return request.url_root.rstrip("/")


def qr_svg_response(target_url):
    qr_code = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=4,
    )
    qr_code.add_data(target_url)
    qr_code.make(fit=True)
    image = qr_code.make_image(image_factory=SvgPathImage)
    response = Response(image.to_string(), mimetype="image/svg+xml")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def now_iso():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def account_identifier_exists(cursor, username):
    cursor.execute(
        """
        SELECT 1 FROM users WHERE username = %s
        UNION ALL
        SELECT 1 FROM students WHERE student_id = %s
        LIMIT 1
        """,
        (username, username),
    )
    return cursor.fetchone() is not None


def adviser_program(cursor):
    if session.get("role") != "adviser":
        return None
    cursor.execute("SELECT course FROM users WHERE id = %s", (session.get("user_id"),))
    adviser = cursor.fetchone()
    return (adviser or {}).get("course", "").strip()


def event_assignment_filter(alias="e"):
    if session.get("role") != "officer":
        return "", ()
    return (
        f" AND ({alias}.assigned_officer_id = %s OR {alias}.assigned_officer_id IS NULL)",
        (session["user_id"],),
    )


def can_access_event_assignment(event):
    return (
        session.get("role") != "officer"
        or event.get("assigned_officer_id") is None
        or event.get("assigned_officer_id") == session.get("user_id")
    )


def record_audit(cursor, action, entity_type, entity_id, details):
    cursor.execute(
        """
        INSERT INTO audit_log (actor_id, action, entity_type, entity_id, details, created_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (
            session.get("user_id"),
            action,
            entity_type,
            entity_id,
            json.dumps(details),
            now_iso(),
        ),
    )


def unassign_officer_events(cursor, officer_id, reason):
    cursor.execute(
        "SELECT id FROM events WHERE assigned_officer_id = %s",
        (officer_id,),
    )
    event_ids = [row["id"] for row in cursor.fetchall()]
    if not event_ids:
        return
    cursor.execute(
        "UPDATE events SET assigned_officer_id = NULL WHERE assigned_officer_id = %s",
        (officer_id,),
    )
    for event_id in event_ids:
        record_audit(
            cursor,
            "unassigned",
            "event",
            event_id,
            {"previous_officer_id": officer_id, "reason": reason},
        )


@lru_cache(maxsize=3)
def fetch_weather(latitude, longitude, location_name, cache_bucket):
    del cache_bucket
    query = urllib.parse.urlencode({
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
        "timezone": "auto",
    })
    url = f"https://api.open-meteo.com/v1/forecast?{query}"
    request_obj = urllib.request.Request(url, headers={"User-Agent": "AttendanceSanctionSystem/1.0"})
    with urllib.request.urlopen(request_obj, timeout=5) as response:
        payload = json.loads(response.read().decode("utf-8"))
    current = payload.get("current")
    if not isinstance(current, dict) or "temperature_2m" not in current:
        raise ValueError("Weather provider returned an incomplete response.")
    return {
        "location": location_name,
        "temperature": current["temperature_2m"],
        "feels_like": current.get("apparent_temperature"),
        "humidity": current.get("relative_humidity_2m"),
        "weather_code": current.get("weather_code"),
        "wind_speed": current.get("wind_speed_10m"),
        "updated_at": current.get("time"),
    }


def parse_local_datetime(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    return parsed


def normalized_name(value):
    return " ".join(value.split()).casefold()


def excel_cell_text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def parse_student_workbook(file_storage):
    workbook = load_workbook(file_storage, read_only=True, data_only=True)
    try:
        worksheet = workbook.active
        header_aliases = {
            "id": "student_id",
            "studentid": "student_id",
            "studentnumber": "student_id",
            "studentno": "student_id",
            "fullname": "full_name",
            "name": "full_name",
            "studentname": "full_name",
            "course": "course",
            "program": "course",
            "institute": "institute",
            "sex": "sex",
            "gender": "sex",
        }
        columns = {}
        for index, value in enumerate(next(worksheet.iter_rows(values_only=True), ())):
            normalized_header = re.sub(r"[^a-z0-9]+", "", excel_cell_text(value).casefold())
            field = header_aliases.get(normalized_header)
            if field:
                if field in columns:
                    raise ValueError(f"The spreadsheet has more than one column for {field.replace('_', ' ')}.")
                columns[field] = index

        missing_fields = {"student_id", "full_name"} - columns.keys()
        if missing_fields:
            missing = " and ".join(field.replace("_", " ") for field in sorted(missing_fields))
            raise ValueError(f"Required column(s) not found: {missing}.")

        students = []
        seen_ids = set()
        for row_number, values in enumerate(worksheet.iter_rows(min_row=2, values_only=True), start=2):
            if row_number > 10001:
                raise ValueError("The spreadsheet may contain at most 10,000 student rows.")
            if not any(excel_cell_text(value) for value in values):
                continue

            student_id = excel_cell_text(values[columns["student_id"]] if columns["student_id"] < len(values) else None)
            full_name = excel_cell_text(values[columns["full_name"]] if columns["full_name"] < len(values) else None)
            course = excel_cell_text(values[columns["course"]] if "course" in columns and columns["course"] < len(values) else None)
            institute = excel_cell_text(values[columns["institute"]] if "institute" in columns and columns["institute"] < len(values) else None)
            sex = excel_cell_text(values[columns["sex"]] if "sex" in columns and columns["sex"] < len(values) else None).casefold()
            sex_aliases = {"m": "male", "f": "female"}
            sex = sex_aliases.get(sex, sex)
            if sex and sex not in ("male", "female", "other"):
                raise ValueError(f"Row {row_number} has an invalid Sex value; use male, female, or other.")
            if not student_id or not full_name:
                raise ValueError(f"Row {row_number} must include both a student ID and full name.")

            normalized_id = student_id.casefold()
            if normalized_id in seen_ids:
                raise ValueError(f"Student ID {student_id} appears more than once in the spreadsheet (row {row_number}).")
            seen_ids.add(normalized_id)
            students.append((student_id, full_name, course, institute, sex))

        if not students:
            raise ValueError("The spreadsheet contains no student rows.")
        return students
    finally:
        workbook.close()


def csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf_token"] = token
    return token


@app.context_processor
def inject_csrf_token():
    return {"csrf_token": csrf_token}


@app.context_processor
def inject_static_asset_version():
    def static_asset_version(filename):
        return str((Path(app.static_folder) / filename).stat().st_mtime_ns)

    return {"static_asset_version": static_asset_version}


@app.before_request
def validate_csrf():
    if app.testing or request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    if not supplied or not secrets.compare_digest(supplied, session.get("_csrf_token", "")):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Invalid or missing CSRF token."}), 403
        abort(403)
    return None


@app.before_request
def ensure_db():
    init_db()
    if session.get("user_id"):
        _, cursor = get_db()
        cursor.execute(
            "SELECT role, is_active FROM users WHERE id = %s",
            (session["user_id"],),
        )
        user = cursor.fetchone()
        if user is None or not user["is_active"]:
            session.clear()
        else:
            session["role"] = user["role"]


@app.errorhandler(413)
def request_entity_too_large(_error):
    return jsonify({"error": "Excel workbook must be 10 MB or smaller."}), 413


@app.route("/")
def home():
    if session.get("user_id"):
        return redirect(url_for("role_dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    next_url = request.form.get("next") if request.method == "POST" else request.args.get("next")
    next_url = safe_local_redirect(next_url)
    if session.get("user_id"):
        if next_url:
            return redirect(next_url)
        return redirect(url_for("role_dashboard"))

    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        rate_key = f"{request.remote_addr}:{username.casefold()}"
        attempts = [
            timestamp for timestamp in failed_logins.get(rate_key, [])
            if time.time() - timestamp < FAILED_LOGIN_WINDOW_SECONDS
        ]
        if len(attempts) >= FAILED_LOGIN_MAX_ATTEMPTS:
            return render_template(
                "login.html",
                error=f"Too many failed attempts. Try again in {FAILED_LOGIN_WINDOW_SECONDS // 60} minutes.",
                next_url=next_url,
            )
        db, cursor = get_db()
        
        cursor.execute("SELECT * FROM users WHERE username = %s", (username,))
        user = cursor.fetchone()
        
        if user and not user["is_active"]:
            error = "Your account is waiting for administrator approval."
        elif user and check_password_hash(user["password_hash"], password):
            failed_logins.pop(rate_key, None)
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]
            session.permanent = request.form.get("remember_me") == "on"
            if next_url:
                return redirect(next_url)
            return redirect(url_for("role_dashboard"))
                
        elif error is None:
            error = "Invalid username or password."
            attempts.append(time.time())
            failed_logins[rate_key] = attempts
    return render_template("login.html", error=error, next_url=next_url)


@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"):
        return redirect(url_for("role_dashboard"))

    error = None
    if request.method == "POST":
        role = "student"
        password = request.form.get("password", "")
        db, cursor = get_db()

        if len(password) < 8:
            error = "Password must be at least 8 characters."
        else:
            username = request.form.get("student_id", "").strip()
            full_name = request.form.get("full_name", "").strip()
            course = request.form.get("course", "").strip()

            if not username or not full_name:
                error = "Required account details are missing."
            elif account_identifier_exists(cursor, username):
                error = "That ID number or username is already in use."
            else:
                try:
                    cursor.execute(
                        """
                        INSERT INTO users (username, full_name, course, password_hash, role, is_active, created_at)
                        VALUES (%s, %s, %s, %s, 'student', FALSE, %s)
                        """,
                        (username, full_name, course, generate_password_hash(password), now_iso()),
                    )
                    cursor.execute(
                        """
                        INSERT INTO students (student_id, full_name, course, created_at)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (username, full_name, course, now_iso()),
                    )
                    db.commit()
                    return redirect(url_for("login"))
                except mysql.connector.IntegrityError as exception:
                    db.rollback()
                    if exception.errno == 1062:
                        error = "That ID number or username is already in use."
                    else:
                        app.logger.exception("Failed to register student account.")
                        error = "An error occurred while creating the account."
                except mysql.connector.Error:
                    db.rollback()
                    app.logger.exception("Failed to register student account.")
                    error = "An error occurred while creating the account."

    return render_template("register.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/dashboard")
def dashboard():
    return redirect(url_for("role_dashboard"))


@app.route("/admin/dashboard")
@roles_required("admin")
def admin_dashboard():
    _, cursor = get_db()
    cursor.execute("SELECT profile_photo FROM users WHERE id = %s", (session["user_id"],))
    user = cursor.fetchone()
    return render_template(
        "dashboard.html",
        username=session.get("username"),
        role="admin",
        profile_photo=user["profile_photo"] if user else None,
    )


@app.route("/officer/dashboard")
@roles_required("officer")
def officer_dashboard():
    _, cursor = get_db()
    cursor.execute("SELECT profile_photo FROM users WHERE id = %s", (session["user_id"],))
    user = cursor.fetchone()
    return render_template(
        "dashboard.html",
        username=session.get("username"),
        role="officer",
        profile_photo=user["profile_photo"] if user else None,
    )


@app.route("/adviser/dashboard")
@roles_required("adviser")
def adviser_dashboard():
    _, cursor = get_db()
    cursor.execute("SELECT profile_photo FROM users WHERE id = %s", (session["user_id"],))
    user = cursor.fetchone()
    return render_template(
        "adviser_dashboard.html",
        username=session.get("username"),
        role="adviser",
        program=adviser_program(cursor) or "",
        profile_photo=user["profile_photo"] if user else None,
    )


def upcoming_student_events(cursor):
    cursor.execute(
        """
        SELECT id, title, event_date, location
        FROM events
        WHERE event_date >= %s
        ORDER BY event_date ASC, id ASC
        LIMIT 20
        """,
        (datetime.now().strftime("%Y-%m-%d"),),
    )
    events = [dict(row) for row in cursor.fetchall()]
    for event in events:
        cursor.execute(
            """
            SELECT session_name, attendance_starts_at, attendance_cutoff_at
            FROM event_sessions
            WHERE event_id = %s
            ORDER BY attendance_starts_at, id
            """,
            (event["id"],),
        )
        event["sessions"] = [dict(row) for row in cursor.fetchall()]
    return events


@app.route("/student/dashboard")
@roles_required("student")
def student_dashboard():
    _, cursor = get_db()
    cursor.execute(
        "SELECT full_name, course, profile_photo FROM users WHERE id = %s",
        (session["user_id"],),
    )
    student = cursor.fetchone()
    if student is None:
        session.clear()
        return redirect(url_for("login"))
    return render_template(
        "student_lookup.html",
        is_student=True,
        student=student,
        student_id=session.get("username", ""),
        upcoming_events=upcoming_student_events(cursor),
    )


@app.route("/role-dashboard")
@authenticated_required
def role_dashboard():
    destinations = {
        "admin": "admin_dashboard",
        "officer": "officer_dashboard",
        "adviser": "adviser_dashboard",
        "student": "student_dashboard",
    }
    endpoint = destinations.get(session.get("role"))
    if endpoint is None:
        session.clear()
        return redirect(url_for("login"))
    return redirect(url_for(endpoint))

@app.route("/student-lookup")
@roles_required("admin", "officer", "student")
def student_lookup_page():
    if session.get("role") == "student":
        return redirect(url_for("student_dashboard"))
    return render_template(
        "student_lookup.html",
        is_student=False,
        student=None,
        student_id=request.args.get("student_id", "").strip(),
    )


@app.get("/student-information")
def student_information():
    _, cursor = get_db()
    cursor.execute(
        """
        SELECT id, title, body, created_at
        FROM announcements
        ORDER BY created_at DESC, id DESC
        LIMIT 20
        """
    )
    announcements = [dict(row) for row in cursor.fetchall()]
    return render_template(
        "student_information.html",
        announcements=announcements,
        events=upcoming_student_events(cursor),
    )


@app.get("/officer/student-information-qr.svg")
@roles_required("officer")
def officer_student_information_qr():
    try:
        target_url = student_information_base_url() + url_for("student_information")
    except ValueError as error:
        return jsonify({"error": str(error)}), 500
    return qr_svg_response(target_url)


@app.route("/profile", methods=["GET", "POST"])
@authenticated_required
def profile():
    error = None
    success = None
    db, cursor = get_db()
    cursor.execute(
        "SELECT id, username, full_name, course, password_hash, profile_photo FROM users WHERE id = %s",
        (session["user_id"],),
    )
    user = cursor.fetchone()
    if user is None:
        session.clear()
        return redirect(url_for("login"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        course = (
            user["course"]
            if session.get("role") == "adviser"
            else request.form.get("course", "").strip()
        )
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        photo = request.files.get("profile_photo")
        photo_path = user.get("profile_photo")
        new_photo_path = None
        if not full_name:
            error = "Full name is required."
        elif new_password and not check_password_hash(user["password_hash"], current_password):
            error = "Current password is incorrect."
        elif new_password and len(new_password) < 8:
            error = "New password must be at least 8 characters."
        elif new_password and new_password != confirm_password:
            error = "New passwords do not match."
        elif photo and photo.filename and Path(secure_filename(photo.filename)).suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            error = "Profile photos must be JPG, PNG, or WebP images."
        else:
            if photo and photo.filename:
                photo.stream.seek(0, os.SEEK_END)
                photo_size = photo.stream.tell()
                photo.stream.seek(0)
                if photo_size > 5 * 1024 * 1024:
                    error = "Profile photos must be 5 MB or smaller."
                else:
                    extension = Path(secure_filename(photo.filename)).suffix.lower()
                    signature = photo.stream.read(12)
                    photo.stream.seek(0)
                    valid_signature = (
                        extension in (".jpg", ".jpeg") and signature.startswith(b"\xff\xd8\xff")
                    ) or (
                        extension == ".png" and signature.startswith(b"\x89PNG\r\n\x1a\n")
                    ) or (
                        extension == ".webp" and signature.startswith(b"RIFF") and signature[8:12] == b"WEBP"
                    )
                    if not valid_signature:
                        error = "The uploaded file does not match its JPG, PNG, or WebP extension."
                if not error:
                    filename = f"{uuid.uuid4().hex}{extension}"
                    upload_folder = Path(app.config["PROFILE_UPLOAD_FOLDER"])
                    upload_folder.mkdir(parents=True, exist_ok=True)
                    photo.save(upload_folder / filename)
                    new_photo_path = f"uploads/profiles/{filename}"
                    photo_path = new_photo_path
            if error:
                return render_template("profile.html", user=user, error=error, success=success)
            password_hash = generate_password_hash(new_password) if new_password else user["password_hash"]
            cursor.execute(
                "UPDATE users SET full_name = %s, course = %s, password_hash = %s, profile_photo = %s WHERE id = %s",
                (full_name, course, password_hash, photo_path, user["id"]),
            )
            if session.get("role") == "student":
                cursor.execute(
                    "UPDATE students SET full_name = %s, course = %s WHERE student_id = %s",
                    (full_name, course, user["username"]),
                )
            db.commit()
            old_photo = user.get("profile_photo")
            if new_photo_path and old_photo and Path(old_photo).parts[:2] == ("uploads", "profiles"):
                old_photo_file = Path(app.static_folder) / old_photo
                try:
                    old_photo_file.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    app.logger.exception("Could not remove replaced profile photo.")
            success = "Profile updated."
            cursor.execute(
                "SELECT id, username, full_name, course, password_hash, profile_photo FROM users WHERE id = %s",
                (session["user_id"],),
            )
            user = cursor.fetchone()
    return render_template("profile.html", user=user, error=error, success=success)


@app.get("/api/accounts")
@login_required
def list_accounts():
    role_filter = request.args.get("role", "").strip()
    query = request.args.get("q", "").strip()
    if role_filter and role_filter not in ("admin", "officer", "adviser", "student"):
        return jsonify({"error": "Invalid account role filter."}), 400
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        return jsonify({"error": "Page must be a positive number."}), 400
    if len(query) > 100:
        return jsonify({"error": "Search text must be 100 characters or fewer."}), 400

    db, cursor = get_db()
    filters = []
    values = []
    if role_filter:
        filters.append("role = %s")
        values.append(role_filter)
    if query:
        filters.append("(username LIKE %s OR full_name LIKE %s OR course LIKE %s)")
        values.extend([f"%{query}%"] * 3)
    where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""
    cursor.execute(f"SELECT COUNT(*) AS n FROM users {where_clause}", tuple(values))
    total = cursor.fetchone()["n"]
    page_size = 10
    page_count = max(1, (total + page_size - 1) // page_size)
    page = min(page, page_count)
    cursor.execute(
        f"""
        SELECT id, username, full_name, course, role, is_active, created_at
        FROM users {where_clause}
        ORDER BY full_name ASC, id ASC
        LIMIT %s OFFSET %s
        """,
        tuple(values + [page_size, (page - 1) * page_size]),
    )
    rows = cursor.fetchall()
    return jsonify(
        {
            "accounts": [dict(row) for row in rows],
            "page": page,
            "pages": page_count,
            "total": total,
        }
    )


@app.post("/api/accounts")
@login_required
def create_account():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Account details are required."}), 400
    username = str(data.get("username") or "").strip()
    full_name = str(data.get("full_name") or "").strip()
    course = str(data.get("course") or "").strip()
    password = data.get("password") or ""
    role = data.get("role")
    if not username or not full_name:
        return jsonify({"error": "Username/student ID and full name are required."}), 400
    if role not in ("admin", "officer", "adviser", "student"):
        return jsonify({"error": "Choose a valid account role."}), 400
    if not isinstance(password, str) or len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters."}), 400

    db, cursor = get_db()
    if account_identifier_exists(cursor, username):
        return jsonify({"error": "That ID number or username is already in use."}), 400
    try:
        cursor.execute(
            """
            INSERT INTO users (username, full_name, course, password_hash, role, is_active, created_at)
            VALUES (%s, %s, %s, %s, %s, TRUE, %s)
            """,
            (username, full_name, course, generate_password_hash(password), role, now_iso()),
        )
        if role == "student":
            cursor.execute(
                """
                INSERT INTO students (student_id, full_name, course, created_at)
                VALUES (%s, %s, %s, %s)
                """,
                (username, full_name, course, now_iso()),
            )
        db.commit()
    except mysql.connector.Error as exception:
        db.rollback()
        if exception.errno == 1062:
            return jsonify({"error": "That ID number or username is already in use."}), 400
        app.logger.exception("Failed to create account.")
        return jsonify({"error": "Could not create the account."}), 500
    return jsonify({"ok": True}), 201


@app.patch("/api/accounts/<int:user_id>")
@login_required
def edit_account(user_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Account changes are required."}), 400
    username = str(data.get("username") or "").strip()
    full_name = str(data.get("full_name") or "").strip()
    course = str(data.get("course") or "").strip()
    role = data.get("role")
    if not username or not full_name:
        return jsonify({"error": "Username/student ID and full name are required."}), 400
    if role not in ("admin", "officer", "adviser", "student"):
        return jsonify({"error": "Choose a valid account role."}), 400

    db, cursor = get_db()
    cursor.execute("SELECT id, username, role, is_active FROM users WHERE id = %s", (user_id,))
    current = cursor.fetchone()
    if current is None:
        return jsonify({"error": "Account not found."}), 404
    cursor.execute("SELECT id FROM users WHERE username = %s AND id != %s", (username, user_id))
    if cursor.fetchone():
        return jsonify({"error": "That username or student ID is already in use."}), 400
    if current["role"] == "admin" and current["is_active"] and role != "admin":
        cursor.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND is_active = TRUE")
        if cursor.fetchone()["n"] <= 1:
            return jsonify({"error": "You cannot remove or deactivate the last active administrator."}), 409
    try:
        cursor.execute(
            "UPDATE users SET username = %s, full_name = %s, course = %s, role = %s WHERE id = %s",
            (username, full_name, course, role, user_id),
        )
        if current["role"] == "officer" and role != "officer":
            unassign_officer_events(cursor, user_id, "Officer role changed")
        if current["role"] == "student" and role == "student":
            cursor.execute(
                "SELECT id FROM students WHERE student_id = %s",
                (current["username"],),
            )
            if cursor.fetchone():
                cursor.execute(
                    """
                    UPDATE students
                    SET student_id = %s, full_name = %s, course = %s
                    WHERE student_id = %s
                    """,
                    (username, full_name, course, current["username"]),
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO students (student_id, full_name, course, created_at)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (username, full_name, course, now_iso()),
                )
        elif role == "student":
            cursor.execute(
                """
                INSERT INTO students (student_id, full_name, course, created_at)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE full_name = VALUES(full_name), course = VALUES(course)
                """,
                (username, full_name, course, now_iso()),
            )
        if user_id == session.get("user_id"):
            session["username"] = username
            session["role"] = role
        db.commit()
    except mysql.connector.Error:
        db.rollback()
        app.logger.exception("Failed to update account %s.", user_id)
        return jsonify({"error": "Could not update the account."}), 500
    return jsonify({"ok": True})


@app.post("/api/accounts/<int:user_id>/activation")
@login_required
def set_account_activation(user_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("is_active"), bool):
        return jsonify({"error": "Choose whether the account is active."}), 400
    is_active = data["is_active"]
    db, cursor = get_db()
    cursor.execute("SELECT id, role, is_active FROM users WHERE id = %s", (user_id,))
    user = cursor.fetchone()
    if user is None:
        return jsonify({"error": "Account not found."}), 404
    if user["role"] == "admin" and user["is_active"] and not is_active:
        cursor.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND is_active = TRUE")
        if cursor.fetchone()["n"] <= 1:
            return jsonify({"error": "You cannot deactivate the last active administrator."}), 409
    cursor.execute("UPDATE users SET is_active = %s WHERE id = %s", (is_active, user_id))
    if user["role"] == "officer" and not is_active:
        unassign_officer_events(cursor, user_id, "Officer account deactivated")
    db.commit()
    if user_id == session.get("user_id") and not is_active:
        session.clear()
    return jsonify({"ok": True})


@app.delete("/api/accounts/<int:user_id>")
@login_required
def delete_account(user_id):
    if user_id == session.get("user_id"):
        return jsonify({"error": "You cannot delete the account you are currently using."}), 409
    db, cursor = get_db()
    cursor.execute("SELECT id, role, is_active FROM users WHERE id = %s", (user_id,))
    user = cursor.fetchone()
    if user is None:
        return jsonify({"error": "Account not found."}), 404
    if user["role"] == "admin" and user["is_active"]:
        cursor.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND is_active = TRUE")
        if cursor.fetchone()["n"] <= 1:
            return jsonify({"error": "You cannot delete the last active administrator."}), 409
    if user["role"] == "officer":
        unassign_officer_events(cursor, user_id, "Officer account deleted")
    cursor.execute("DELETE FROM users WHERE id = %s", (user_id,))
    db.commit()
    return jsonify({"ok": True})


@app.post("/api/accounts/<int:user_id>/role")
@login_required
def update_user_role(user_id):
    data = request.get_json(silent=True) or {}
    new_role = data.get("role")
    if new_role not in ("admin", "officer", "adviser", "student"):
        return jsonify({"error": "Invalid role specified."}), 400
    db, cursor = get_db()
    cursor.execute(
        "SELECT id, username, full_name, course, role, is_active FROM users WHERE id = %s",
        (user_id,),
    )
    user = cursor.fetchone()
    if user is None:
        return jsonify({"error": "Account not found."}), 404
    if user["role"] == "admin" and user["is_active"] and new_role != "admin":
        cursor.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND is_active = TRUE")
        if cursor.fetchone()["n"] <= 1:
            return jsonify({"error": "You cannot demote the last active administrator."}), 409
    cursor.execute("UPDATE users SET role = %s WHERE id = %s", (new_role, user_id))
    if user["role"] == "officer" and new_role != "officer":
        unassign_officer_events(cursor, user_id, "Officer role changed")
    if new_role == "student":
        cursor.execute(
            """
            INSERT INTO students (student_id, full_name, course, created_at)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE full_name = VALUES(full_name), course = VALUES(course)
            """,
            (user["username"], user["full_name"], user["course"], now_iso()),
        )
    if user_id == session.get("user_id"):
        session["role"] = new_role
    db.commit()
    return jsonify({"ok": True})


@app.get("/api/stats")
@roles_required("admin", "officer", "adviser")
def stats():
    db, cursor = get_db()
    program = adviser_program(cursor)
    if session.get("role") == "adviser" and not program:
        return jsonify({"students": 0, "events": 0, "unpaid": 0, "unpaid_total": 0})
    student_scope = "WHERE course = %s" if session.get("role") == "adviser" else ""
    student_params = (program,) if student_scope else ()
    cursor.execute(f"SELECT COUNT(*) AS n FROM students {student_scope}", student_params)
    students_count = cursor.fetchone()["n"]
    
    event_filter, event_params = event_assignment_filter("e")
    if session.get("role") == "adviser":
        cursor.execute(
            """
            SELECT COUNT(DISTINCT e.id) AS n
            FROM events e
            JOIN attendance a ON a.event_id = e.id
            JOIN students s ON s.id = a.student_id
            WHERE s.course = %s
            """,
            (program,),
        )
    else:
        cursor.execute(
            f"SELECT COUNT(*) AS n FROM events e WHERE 1 = 1 {event_filter}",
            event_params,
        )
    events_count = cursor.fetchone()["n"]

    if session.get("role") == "adviser":
        unpaid_count = 0
        unpaid_total = 0
    else:
        sanction_filters = ["san.status != 'paid'"]
        sanction_params = []
        if session.get("role") == "officer":
            sanction_filters.append(
                "(e.assigned_officer_id = %s OR e.assigned_officer_id IS NULL)"
            )
            sanction_params.append(session["user_id"])
        sanction_from = """
            FROM sanctions san
            JOIN attendance a ON a.id = san.attendance_id
            JOIN students s ON s.id = a.student_id
            JOIN events e ON e.id = a.event_id
        """
        sanction_scope = "WHERE " + " AND ".join(sanction_filters)
        cursor.execute(
            f"SELECT COUNT(*) AS n {sanction_from} {sanction_scope}",
            tuple(sanction_params),
        )
        unpaid_count = cursor.fetchone()["n"]
        cursor.execute(
            f"SELECT COALESCE(SUM(san.amount), 0) AS n {sanction_from} {sanction_scope}",
            tuple(sanction_params),
        )
        unpaid_total = cursor.fetchone()["n"]

    return jsonify(
        {
            "students": students_count,
            "events": events_count,
            "unpaid": unpaid_count,
            "unpaid_total": unpaid_total,
        }
    )


@app.get("/api/officers")
@roles_required("admin")
def list_officers():
    _, cursor = get_db()
    cursor.execute(
        """
        SELECT id, username, full_name
        FROM users
        WHERE role = 'officer' AND is_active = TRUE
        ORDER BY full_name, username
        """
    )
    return jsonify([dict(row) for row in cursor.fetchall()])


@app.get("/api/weather")
@authenticated_required
def current_weather():
    try:
        weather = fetch_weather(
            app.config["WEATHER_LATITUDE"],
            app.config["WEATHER_LONGITUDE"],
            app.config["WEATHER_LOCATION_NAME"],
            int(time.time() // 300),
        )
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as error:
        app.logger.warning("Weather provider request failed: %s", error)
        return jsonify({"error": "Current weather is temporarily unavailable."}), 503
    return jsonify(weather)


@app.get("/api/announcements")
@authenticated_required
def list_announcements():
    _, cursor = get_db()
    cursor.execute(
        """
        SELECT a.id, a.title, a.body, a.created_at, u.full_name AS author
        FROM announcements a JOIN users u ON u.id = a.author_id
        ORDER BY a.created_at DESC, a.id DESC LIMIT 20
        """
    )
    return jsonify([dict(row) for row in cursor.fetchall()])


@app.post("/api/announcements")
@roles_required("admin", "officer")
def create_announcement():
    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()
    body = str(data.get("body") or "").strip()
    if not title or not body:
        return jsonify({"error": "Announcement title and message are required."}), 400
    if len(title) > 255 or len(body) > 10000:
        return jsonify({"error": "Announcement title or message is too long."}), 400
    db, cursor = get_db()
    cursor.execute(
        "INSERT INTO announcements (title, body, author_id, created_at) VALUES (%s, %s, %s, %s)",
        (title, body, session["user_id"], now_iso()),
    )
    db.commit()
    return jsonify({"ok": True, "id": cursor.lastrowid}), 201


@app.get("/reports")
@roles_required("admin", "officer", "adviser")
def event_report_index():
    _, cursor = get_db()
    event_filter, event_params = event_assignment_filter("e")
    adviser_filter = ""
    adviser_params = ()
    if session.get("role") == "adviser":
        program = adviser_program(cursor)
        if not program:
            return render_template("reports.html", events=[])
        adviser_filter = """
            AND EXISTS (
                SELECT 1 FROM attendance a
                JOIN students s ON s.id = a.student_id
                WHERE a.event_id = e.id AND s.course = %s
            )
        """
        adviser_params = (program,)
    cursor.execute(
        f"""
        SELECT e.id, e.title, e.event_date, e.location
        FROM events e
        WHERE 1 = 1 {event_filter} {adviser_filter}
        ORDER BY e.event_date DESC, e.id DESC
        """,
        event_params + adviser_params,
    )
    events = [dict(row) for row in cursor.fetchall()]
    return render_template("reports.html", events=events)


@app.get("/reports/events/<int:event_id>")
@roles_required("admin", "officer", "adviser")
def event_report(event_id):
    _, cursor = get_db()
    event_fields = (
        "id, title, event_date, location"
        if session.get("role") == "adviser"
        else "*"
    )
    cursor.execute(f"SELECT {event_fields} FROM events WHERE id = %s", (event_id,))
    event = cursor.fetchone()
    if event is None:
        abort(404)
    event = dict(event)
    if not can_access_event_assignment(event):
        abort(404)
    program = adviser_program(cursor)
    if session.get("role") == "adviser" and not program:
        abort(404)
    if session.get("role") == "adviser":
        cursor.execute(
            """
            SELECT 1
            FROM attendance a
            JOIN students s ON s.id = a.student_id
            WHERE a.event_id = %s AND s.course = %s
            LIMIT 1
            """,
            (event_id, program),
        )
        if cursor.fetchone() is None:
            abort(404)
    adviser_filter = "AND s.course = %s" if session.get("role") == "adviser" else ""
    filter_values = [event_id]
    if session.get("role") == "adviser":
        filter_values.append(program)
    if session.get("role") == "adviser":
        cursor.execute(
            """
            SELECT COUNT(DISTINCT s.id) AS student_count,
                   COALESCE(SUM(a.status = 'present'), 0) AS present_count,
                   COALESCE(SUM(a.status = 'absent'), 0) AS absent_count
            FROM attendance a
            JOIN students s ON s.id = a.student_id
            WHERE a.event_id = %s AND s.course = %s
            """,
            (event_id, program),
        )
        summary = [dict(cursor.fetchone() or {})]
        cursor.execute(
            """
            SELECT s.student_id, s.full_name, es.session_name, a.status,
                   a.marked_at, a.check_in_at, a.check_out_at
            FROM attendance a
            JOIN students s ON s.id = a.student_id
            LEFT JOIN event_sessions es ON es.id = a.session_id
            WHERE a.event_id = %s AND s.course = %s
            ORDER BY s.full_name, es.session_name
            """,
            (event_id, program),
        )
        records = [dict(row) for row in cursor.fetchall()]
    else:
        cursor.execute(
            f"""
            SELECT COALESCE(NULLIF(s.institute, ''), 'Not specified') AS institute,
                   COALESCE(NULLIF(s.course, ''), 'Not specified') AS program,
                   COALESCE(NULLIF(s.sex, ''), 'Not specified') AS sex,
                   COUNT(DISTINCT s.id) AS student_count,
                   SUM(CASE WHEN a.status = 'present' THEN 1 ELSE 0 END) AS present_count,
                   SUM(CASE WHEN a.status = 'absent' THEN 1 ELSE 0 END) AS absent_count,
                   COALESCE(SUM(san.amount), 0) AS fine_total
            FROM students s
            LEFT JOIN attendance a ON a.student_id = s.id AND a.event_id = %s
            LEFT JOIN sanctions san ON san.attendance_id = a.id
            WHERE 1 = 1 {adviser_filter}
            GROUP BY institute, program, sex
            ORDER BY institute, program, sex
            """,
            tuple(filter_values),
        )
        summary = [dict(row) for row in cursor.fetchall()]
        cursor.execute(
            f"""
            SELECT s.student_id, s.full_name, s.institute, s.course, s.sex,
                   es.session_name, a.status, a.marked_at, a.check_in_at, a.check_out_at,
                   COALESCE(san.amount, 0) AS fine_amount,
                   COALESCE(san.status, '') AS fine_status
            FROM attendance a
            JOIN students s ON s.id = a.student_id
            LEFT JOIN event_sessions es ON es.id = a.session_id
            LEFT JOIN sanctions san ON san.attendance_id = a.id
            WHERE a.event_id = %s {adviser_filter}
            ORDER BY s.institute, s.course, s.sex, s.full_name, es.session_name
            """,
            tuple(filter_values),
        )
        records = [dict(row) for row in cursor.fetchall()]
    cursor.execute(
        "SELECT session_name, attendance_starts_at, attendance_cutoff_at FROM event_sessions WHERE event_id = %s ORDER BY attendance_starts_at",
        (event_id,),
    )
    sessions = [dict(row) for row in cursor.fetchall()]
    return render_template(
        "event_report.html",
        event=event,
        summary=summary,
        records=records,
        sessions=sessions,
        role=session.get("role"),
        program=program,
    )


@app.get("/api/adviser/overview")
@roles_required("adviser")
def adviser_overview():
    _, cursor = get_db()
    program = adviser_program(cursor)
    if not program:
        return jsonify({
            "program": "",
            "students": 0,
            "events": 0,
            "present": 0,
            "absent": 0,
            "attendance_rate": 0,
        })

    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    for label, value in (("start date", start_date), ("end date", end_date)):
        if value:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError:
                return jsonify({"error": f"Enter a valid {label}."}), 400
    if start_date and end_date and start_date > end_date:
        return jsonify({"error": "Start date must be on or before end date."}), 400

    date_filter = ""
    params = [program, program]
    if start_date:
        date_filter += " AND e.event_date >= %s"
        params.append(start_date)
    if end_date:
        date_filter += " AND e.event_date <= %s"
        params.append(end_date)
    cursor.execute(
        f"""
        SELECT
            (SELECT COUNT(*) FROM students WHERE course = %s) AS student_count,
            COUNT(DISTINCT e.id) AS event_count,
            COALESCE(SUM(a.status = 'present'), 0) AS present_count,
            COALESCE(SUM(a.status = 'absent'), 0) AS absent_count
        FROM events e
        JOIN attendance a ON a.event_id = e.id
        JOIN students s ON s.id = a.student_id
        WHERE s.course = %s {date_filter}
        """,
        tuple(params),
    )
    row = cursor.fetchone() or {}
    present = int(row.get("present_count") or 0)
    absent = int(row.get("absent_count") or 0)
    total = present + absent
    return jsonify({
        "program": program,
        "students": int(row.get("student_count") or 0),
        "events": int(row.get("event_count") or 0),
        "present": present,
        "absent": absent,
        "attendance_rate": round(present * 100 / total, 1) if total else 0,
    })


@app.get("/api/adviser/students")
@roles_required("adviser")
def adviser_student_search():
    query = request.args.get("q", "").strip()
    if not query or len(query) > 100:
        return jsonify({"error": "Enter a student ID or name to search."}), 400

    _, cursor = get_db()
    program = adviser_program(cursor)
    if not program:
        return jsonify({"students": [], "has_more": False})

    escaped_query = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = "%" + escaped_query + "%"
    cursor.execute(
        """
        SELECT id, student_id, full_name, course
        FROM students
        WHERE course = %s AND (student_id LIKE %s OR full_name LIKE %s)
        ORDER BY full_name, student_id
        LIMIT 26
        """,
        (program, pattern, pattern),
    )
    rows = cursor.fetchall()
    return jsonify({"students": [dict(row) for row in rows[:25]], "has_more": len(rows) > 25})


@app.get("/api/adviser/students/<int:student_pk>/attendance")
@roles_required("adviser")
def adviser_student_attendance_history(student_pk):
    _, cursor = get_db()
    program = adviser_program(cursor)
    if not program:
        return jsonify({"error": "No program is assigned to your Adviser account."}), 403
    cursor.execute(
        """
        SELECT id, student_id, full_name, course
        FROM students
        WHERE id = %s AND course = %s
        """,
        (student_pk, program),
    )
    student = cursor.fetchone()
    if student is None:
        return jsonify({"error": "Student not found in your assigned program."}), 404
    cursor.execute(
        """
        SELECT e.title AS event_title, e.event_date, es.session_name,
               a.status AS attendance_status, a.marked_at, a.check_in_at, a.check_out_at
        FROM attendance a
        JOIN events e ON e.id = a.event_id
        JOIN students s ON s.id = a.student_id
        LEFT JOIN event_sessions es ON es.id = a.session_id
        WHERE a.student_id = %s AND s.course = %s
        ORDER BY e.event_date DESC, a.marked_at DESC
        """,
        (student_pk, program),
    )
    return jsonify({"student": dict(student), "records": [dict(row) for row in cursor.fetchall()]})


@app.post("/api/adviser/correction-requests")
@roles_required("adviser")
def create_adviser_correction_request():
    data = request.get_json(silent=True) or {}
    try:
        event_id = int(data.get("event_id"))
        student_pk = int(data.get("student_pk"))
        session_id = int(data["session_id"]) if data.get("session_id") is not None else None
    except (TypeError, ValueError):
        return jsonify({"error": "Choose a valid event, session, and student."}), 400
    requested_status = data.get("requested_status")
    reason = str(data.get("reason") or "").strip()
    if requested_status not in ("present", "absent"):
        return jsonify({"error": "Choose the attendance status you believe is correct."}), 400
    if len(reason) < 10 or len(reason) > 2000:
        return jsonify({"error": "Explain the issue in 10 to 2000 characters."}), 400

    db, cursor = get_db()
    program = adviser_program(cursor)
    if not program:
        return jsonify({"error": "No program is assigned to your Adviser account."}), 403
    cursor.execute("SELECT id FROM events WHERE id = %s", (event_id,))
    if cursor.fetchone() is None:
        return jsonify({"error": "Event not found."}), 404
    if session_id is not None:
        cursor.execute(
            "SELECT id FROM event_sessions WHERE id = %s AND event_id = %s",
            (session_id, event_id),
        )
        if cursor.fetchone() is None:
            return jsonify({"error": "Event session not found."}), 404
    cursor.execute(
        "SELECT id FROM students WHERE id = %s AND course = %s",
        (student_pk, program),
    )
    if cursor.fetchone() is None:
        return jsonify({"error": "Student not found in your assigned program."}), 404
    cursor.execute(
        """
        SELECT status FROM attendance
        WHERE event_id = %s AND student_id = %s AND session_id <=> %s
        """,
        (event_id, student_pk, session_id),
    )
    attendance = cursor.fetchone()
    current_status = attendance.get("status") if attendance else None
    if current_status == requested_status:
        return jsonify({"error": "The requested status already matches the recorded attendance."}), 409
    cursor.execute(
        """
        SELECT id FROM attendance_correction_requests
        WHERE event_id = %s AND session_id <=> %s AND student_id = %s AND status = 'pending'
        LIMIT 1
        """,
        (event_id, session_id, student_pk),
    )
    if cursor.fetchone():
        return jsonify({"error": "A review request is already pending for this student and session."}), 409
    cursor.execute(
        """
        INSERT INTO attendance_correction_requests (
            event_id, session_id, student_id, requester_id, current_status,
            requested_status, reason, status, reviewer_note, created_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', '', %s)
        """,
        (
            event_id,
            session_id,
            student_pk,
            session["user_id"],
            current_status,
            requested_status,
            reason,
            now_iso(),
        ),
    )
    request_id = cursor.lastrowid
    record_audit(
        cursor,
        "requested",
        "attendance_correction",
        request_id,
        {
            "event_id": event_id,
            "session_id": session_id,
            "student_id": student_pk,
            "current_status": current_status,
            "requested_status": requested_status,
        },
    )
    db.commit()
    return jsonify({"ok": True, "id": request_id}), 201


@app.get("/api/adviser/correction-requests/mine")
@roles_required("adviser")
def list_my_adviser_correction_requests():
    _, cursor = get_db()
    program = adviser_program(cursor)
    if not program:
        return jsonify([])
    cursor.execute(
        """
        SELECT acr.id, acr.current_status, acr.requested_status, acr.reason,
               acr.status, acr.reviewer_note, acr.created_at, acr.reviewed_at,
               e.title AS event_title, e.event_date, es.session_name,
               s.full_name AS student_name
        FROM attendance_correction_requests acr
        JOIN events e ON e.id = acr.event_id
        JOIN students s ON s.id = acr.student_id
        LEFT JOIN event_sessions es ON es.id = acr.session_id
        WHERE acr.requester_id = %s AND s.course = %s
        ORDER BY acr.created_at DESC, acr.id DESC
        LIMIT 100
        """,
        (session["user_id"], program),
    )
    return jsonify([dict(row) for row in cursor.fetchall()])


@app.get("/api/adviser/correction-requests")
@roles_required("admin", "officer")
def list_adviser_correction_requests():
    status_filter = request.args.get("status", "pending")
    if status_filter not in ("pending", "reviewed", "dismissed", "all"):
        return jsonify({"error": "Choose a valid request status."}), 400
    event_filter, event_params = event_assignment_filter("e")
    status_clause = "" if status_filter == "all" else "AND acr.status = %s"
    params = event_params + (() if status_filter == "all" else (status_filter,))
    _, cursor = get_db()
    cursor.execute(
        f"""
        SELECT acr.id, acr.event_id, acr.session_id, acr.current_status,
               acr.requested_status, acr.reason, acr.status, acr.reviewer_note,
               acr.created_at, acr.reviewed_at,
               e.title AS event_title, e.event_date, es.session_name,
               s.student_id, s.full_name AS student_name,
               requester.full_name AS requester_name,
               reviewer.full_name AS reviewer_name
        FROM attendance_correction_requests acr
        JOIN events e ON e.id = acr.event_id
        JOIN students s ON s.id = acr.student_id
        JOIN users requester ON requester.id = acr.requester_id
        LEFT JOIN users reviewer ON reviewer.id = acr.reviewer_id
        LEFT JOIN event_sessions es ON es.id = acr.session_id
        WHERE 1 = 1 {event_filter} {status_clause}
        ORDER BY CASE acr.status WHEN 'pending' THEN 0 ELSE 1 END,
                 acr.created_at DESC, acr.id DESC
        LIMIT 200
        """,
        params,
    )
    return jsonify([dict(row) for row in cursor.fetchall()])


@app.post("/api/adviser/correction-requests/<int:request_id>/review")
@roles_required("admin", "officer")
def review_adviser_correction_request(request_id):
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    reviewer_note = str(data.get("reviewer_note") or "").strip()
    if status not in ("reviewed", "dismissed"):
        return jsonify({"error": "Choose reviewed or dismissed."}), 400
    if len(reviewer_note) < 3 or len(reviewer_note) > 2000:
        return jsonify({"error": "Add a review note between 3 and 2000 characters."}), 400

    db, cursor = get_db()
    event_filter, event_params = event_assignment_filter("e")
    cursor.execute(
        f"""
        SELECT acr.id, acr.status, e.id AS event_id, e.assigned_officer_id
        FROM attendance_correction_requests acr
        JOIN events e ON e.id = acr.event_id
        WHERE acr.id = %s {event_filter}
        FOR UPDATE
        """,
        (request_id,) + event_params,
    )
    request_row = cursor.fetchone()
    if request_row is None:
        return jsonify({"error": "Review request not found."}), 404
    if request_row["status"] != "pending":
        return jsonify({"error": "This request has already been reviewed."}), 409
    cursor.execute(
        """
        UPDATE attendance_correction_requests
        SET status = %s, reviewer_id = %s, reviewer_note = %s, reviewed_at = %s
        WHERE id = %s
        """,
        (status, session["user_id"], reviewer_note, now_iso(), request_id),
    )
    record_audit(
        cursor,
        status,
        "attendance_correction",
        request_id,
        {"event_id": request_row["event_id"], "reviewer_note": reviewer_note},
    )
    db.commit()
    return jsonify({"ok": True})


@app.get("/api/students")
@roles_required("admin", "officer")
def list_students():
    db, cursor = get_db()
    query = request.args.get("q", "").strip()
    course = request.args.get("course", "").strip()
    institute = request.args.get("institute", "").strip()
    try:
        page = max(1, int(request.args.get("page", "1")))
        page_size = min(100, max(10, int(request.args.get("page_size", "25"))))
    except ValueError:
        return jsonify({"error": "Page and page size must be positive numbers."}), 400

    filters = []
    values = []
    if len(query) > 100:
        return jsonify({"error": "Search text must be 100 characters or fewer."}), 400
    if query:
        filters.append("(student_id LIKE %s OR full_name LIKE %s)")
        values.extend([f"%{query}%", f"%{query}%"])
    if course:
        filters.append("course = %s")
        values.append(course)
    if institute:
        filters.append("institute = %s")
        values.append(institute)
    where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""

    cursor.execute(f"SELECT COUNT(*) AS n FROM students {where_clause}", tuple(values))
    total = cursor.fetchone()["n"]
    cursor.execute(
        f"""
        SELECT * FROM students {where_clause}
        ORDER BY full_name ASC, student_id ASC
        LIMIT %s OFFSET %s
        """,
        tuple(values + [page_size, (page - 1) * page_size]),
    )
    rows = cursor.fetchall()
    pages = max(1, math.ceil(total / page_size))
    return jsonify({
        "students": [dict(row) for row in rows],
        "page": page,
        "pages": pages,
        "total": total,
        "page_size": page_size,
    })


@app.post("/api/students")
@roles_required("admin")
def add_student():
    data = request.get_json(force=True)
    student_id = (data.get("student_id") or "").strip()
    full_name = (data.get("full_name") or "").strip()
    course = (data.get("course") or "").strip()
    institute = (data.get("institute") or "").strip()
    sex = (data.get("sex") or "").strip().casefold()
    if sex and sex not in ("male", "female", "other"):
        return jsonify({"error": "Sex must be male, female, or other."}), 400
    if not student_id or not full_name:
        return jsonify({"error": "Student ID and full name are required."}), 400
    db, cursor = get_db()
    try:
        cursor.execute(
            """
            INSERT INTO students (student_id, full_name, course, institute, sex, created_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (student_id, full_name, course, institute, sex, now_iso()),
        )
        last_id = cursor.lastrowid
        db.commit()
    except mysql.connector.Error:
        return jsonify({"error": "That student ID already exists."}), 400
    cursor.execute("SELECT * FROM students WHERE id = %s", (last_id,))
    row = cursor.fetchone()
    return jsonify(dict(row)), 201


@app.post("/api/students/import")
@roles_required("admin")
def import_students():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"error": "Choose an Excel .xlsx file to import."}), 400
    if not upload.filename.lower().endswith(".xlsx"):
        return jsonify({"error": "Use an Excel workbook in .xlsx format."}), 400
    selected_course = request.form.get("course", "").strip()
    if selected_course not in ("BSIT", "BSOA", "CRIMINOLOGY"):
        return jsonify({"error": "Choose BSIT, BSOA, or CRIMINOLOGY for this student list."}), 400

    try:
        students = parse_student_workbook(upload)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as error:
        return jsonify({"error": f"Could not import spreadsheet: {error}"}), 400
    students = [
        (student_id, full_name, selected_course, institute, sex)
        for student_id, full_name, _, institute, sex in students
    ]

    db, cursor = get_db()
    try:
        existing_ids = set()
        for start in range(0, len(students), 500):
            batch_ids = [student[0] for student in students[start:start + 500]]
            placeholders = ", ".join(["%s"] * len(batch_ids))
            cursor.execute(
                f"SELECT student_id FROM students WHERE student_id IN ({placeholders})",
                tuple(batch_ids),
            )
            existing_ids.update(row["student_id"].casefold() for row in cursor.fetchall())

        cursor.executemany(
            """
            INSERT INTO students (student_id, full_name, course, institute, sex, created_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                full_name = VALUES(full_name),
                course = VALUES(course),
                institute = COALESCE(NULLIF(VALUES(institute), ''), institute),
                sex = COALESCE(NULLIF(VALUES(sex), ''), sex)
            """,
            [
                (student_id, full_name, course, institute, sex, now_iso())
                for student_id, full_name, course, institute, sex in students
            ],
        )
        db.commit()
    except mysql.connector.Error:
        db.rollback()
        app.logger.exception("Failed to import student roster.")
        return jsonify({"error": "A database error prevented the roster import. No changes were saved."}), 500

    updated = sum(student[0].casefold() in existing_ids for student in students)
    return jsonify({"imported": len(students), "added": len(students) - updated, "updated": updated})


@app.delete("/api/students/<int:student_pk>")
@roles_required("admin")
def delete_student(student_pk):
    db, cursor = get_db()
    cursor.execute("SELECT student_id, full_name FROM students WHERE id = %s", (student_pk,))
    student = cursor.fetchone()
    if student is None:
        return jsonify({"error": "Student not found."}), 404
    cursor.execute("DELETE FROM students WHERE id = %s", (student_pk,))
    cursor.execute(
        """
        INSERT INTO audit_log (actor_id, action, entity_type, entity_id, details, created_at)
        VALUES (%s, 'deleted', 'student', %s, %s, %s)
        """,
        (
            session["user_id"],
            student_pk,
            json.dumps({"student_id": student["student_id"], "full_name": student["full_name"]}),
            now_iso(),
        ),
    )
    db.commit()
    return jsonify({"ok": True})


@app.get("/api/events")
@roles_required("admin", "officer", "adviser")
def list_events():
    db, cursor = get_db()
    program = adviser_program(cursor)
    if session.get("role") == "adviser":
        scope = "AND s.course = %s" if program else "AND 1 = 0"
        params = (program,) if program else ()
        adviser_event_filter = "" if program else "AND 1 = 0"
        event_fields = "e.id, e.title, e.event_date, e.location"
        assigned_field = ""
    else:
        scope = ""
        params = ()
        adviser_event_filter = ""
        event_fields = "e.*"
        assigned_field = ", assigned.full_name AS assigned_officer_name"
    event_filter, event_params = event_assignment_filter("e")
    cursor.execute(
        f"""
        SELECT {event_fields}{assigned_field},
               (SELECT COUNT(DISTINCT a.student_id)
                FROM attendance a JOIN students s ON s.id = a.student_id
                WHERE a.event_id = e.id AND a.status = 'present' {scope}) AS present_count,
               (SELECT COUNT(DISTINCT a.student_id)
                FROM attendance a JOIN students s ON s.id = a.student_id
                WHERE a.event_id = e.id AND a.status = 'absent' {scope}) AS absent_count
        FROM events e
        LEFT JOIN users assigned ON assigned.id = e.assigned_officer_id
        WHERE 1 = 1 {event_filter} {adviser_event_filter}
        ORDER BY e.event_date DESC, e.id DESC
        """,
        params + params + event_params,
    )
    rows = [dict(row) for row in cursor.fetchall()]
    for row in rows:
        if session.get("role") == "adviser":
            session_scope = "AND s.course = %s" if program else "AND 1 = 0"
            roster_scope = "WHERE course = %s" if program else "WHERE 1 = 0"
            session_params = (
                (program, program, program, program, row["id"])
                if program
                else (row["id"],)
            )
            cursor.execute(
                f"""
                SELECT es.id, es.session_name, es.attendance_starts_at,
                       es.attendance_cutoff_at, es.finalized_at,
                       (SELECT COUNT(*) FROM students {roster_scope}) AS roster_count,
                       (SELECT COUNT(*) FROM attendance a
                        JOIN students s ON s.id = a.student_id
                        WHERE a.session_id = es.id {session_scope}) AS recorded_count,
                       (SELECT COUNT(*) FROM attendance a
                        JOIN students s ON s.id = a.student_id
                        WHERE a.session_id = es.id AND a.status = 'present' {session_scope}) AS present_count,
                       (SELECT COUNT(*) FROM attendance a
                        JOIN students s ON s.id = a.student_id
                        WHERE a.session_id = es.id AND a.status = 'absent' {session_scope}) AS absent_count
                FROM event_sessions es
                WHERE es.event_id = %s
                ORDER BY es.attendance_starts_at, es.id
                """,
                session_params,
            )
        else:
            cursor.execute(
                """
                SELECT es.id, es.session_name, es.attendance_starts_at,
                       es.attendance_cutoff_at, es.fine_amount, es.finalized_at,
                       (SELECT COUNT(*) FROM students) AS roster_count,
                       (SELECT COUNT(*) FROM attendance a WHERE a.session_id = es.id) AS recorded_count,
                       (SELECT COUNT(*) FROM attendance a WHERE a.session_id = es.id AND a.status = 'present') AS present_count,
                       (SELECT COUNT(*) FROM attendance a WHERE a.session_id = es.id AND a.status = 'absent') AS absent_count
                FROM event_sessions es
                WHERE es.event_id = %s
                ORDER BY es.attendance_starts_at, es.id
                """,
                (row["id"],),
            )
        row["sessions"] = [dict(item) for item in cursor.fetchall()]
    return jsonify(rows)


@app.post("/api/events")
@roles_required("admin", "officer")
def add_event():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Event details are required."}), 400
    title = (data.get("title") or "").strip()
    event_date = (data.get("event_date") or "").strip()
    location = (data.get("location") or "").strip()
    notes = (data.get("notes") or "").strip()
    if not title or not event_date:
        return jsonify({"error": "Event title and date are required."}), 400
    try:
        datetime.strptime(event_date, "%Y-%m-%d")
    except ValueError:
        return jsonify({"error": "Enter a valid event date."}), 400
    starts_value = data.get("attendance_starts_at") or ""
    cutoff_value = data.get("attendance_cutoff_at") or ""
    if bool(starts_value) != bool(cutoff_value):
        return jsonify({"error": "Set both the attendance opening and cutoff times."}), 400
    starts_at = parse_local_datetime(starts_value) if starts_value else None
    cutoff_at = parse_local_datetime(cutoff_value) if cutoff_value else None
    if starts_value and (starts_at is None or cutoff_at is None):
        return jsonify({"error": "Enter valid local opening and cutoff date-times."}), 400
    if starts_at and cutoff_at and cutoff_at <= starts_at:
        return jsonify({"error": "The cutoff must be after the attendance opening time."}), 400
    try:
        fine_amount = float(data.get("fine_amount") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "Fine amount must be a number."}), 400
    if fine_amount < 0 or not math.isfinite(fine_amount):
        return jsonify({"error": "Fine amount must be a non-negative number."}), 400
    session_name = str(data.get("session_name") or "Main session").strip()
    if starts_at and not session_name:
        return jsonify({"error": "Session name is required."}), 400
    
    db, cursor = get_db()
    assigned_officer_id = session["user_id"] if session.get("role") == "officer" else None
    requested_officer_id = data.get("assigned_officer_id")
    if session.get("role") == "admin" and requested_officer_id not in (None, ""):
        try:
            assigned_officer_id = int(requested_officer_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Choose a valid Officer."}), 400
        cursor.execute(
            "SELECT id FROM users WHERE id = %s AND role = 'officer' AND is_active = TRUE",
            (assigned_officer_id,),
        )
        if cursor.fetchone() is None:
            return jsonify({"error": "Choose an active Officer for this event."}), 400
    try:
        cursor.execute(
            """
            INSERT INTO events (
                title, event_date, location, notes, created_at,
                attendance_starts_at, attendance_cutoff_at, fine_amount, assigned_officer_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                title,
                event_date,
                location,
                notes,
                now_iso(),
                starts_at.strftime("%Y-%m-%dT%H:%M") if starts_at else None,
                cutoff_at.strftime("%Y-%m-%dT%H:%M") if cutoff_at else None,
                fine_amount,
                assigned_officer_id,
            ),
        )
        last_id = cursor.lastrowid
        if starts_at and cutoff_at:
            cursor.execute(
                """
                INSERT INTO event_sessions (
                    event_id, session_name, attendance_starts_at, attendance_cutoff_at, fine_amount, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    last_id,
                    session_name,
                    starts_at.strftime("%Y-%m-%dT%H:%M"),
                    cutoff_at.strftime("%Y-%m-%dT%H:%M"),
                    fine_amount,
                    now_iso(),
                ),
            )
        cursor.execute("SELECT * FROM events WHERE id = %s", (last_id,))
        row = cursor.fetchone()
        if row is None:
            raise Error("The new event could not be read after saving.")
        db.commit()
    except Error:
        db.rollback()
        app.logger.exception("Failed to save event %r.", title)
        return jsonify({"error": "The event could not be saved. Please try again; if it continues, contact an administrator."}), 500
    return jsonify(dict(row)), 201


@app.post("/api/events/<int:event_id>/assignment")
@roles_required("admin")
def assign_event_officer(event_id):
    data = request.get_json(silent=True) or {}
    officer_id = data.get("officer_id")
    if officer_id in (None, ""):
        officer_id = None
    else:
        try:
            officer_id = int(officer_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Choose a valid Officer."}), 400

    db, cursor = get_db()
    cursor.execute(
        "SELECT id, assigned_officer_id FROM events WHERE id = %s",
        (event_id,),
    )
    event = cursor.fetchone()
    if event is None:
        return jsonify({"error": "Event not found."}), 404
    if officer_id is not None:
        cursor.execute(
            "SELECT id FROM users WHERE id = %s AND role = 'officer' AND is_active = TRUE",
            (officer_id,),
        )
        if cursor.fetchone() is None:
            return jsonify({"error": "Choose an active Officer for this event."}), 400
    cursor.execute(
        "UPDATE events SET assigned_officer_id = %s WHERE id = %s",
        (officer_id, event_id),
    )
    record_audit(
        cursor,
        "assigned",
        "event",
        event_id,
        {"previous_officer_id": event["assigned_officer_id"], "officer_id": officer_id},
    )
    db.commit()
    return jsonify({"ok": True, "officer_id": officer_id})


@app.post("/api/events/<int:event_id>/sessions")
@roles_required("admin", "officer")
def add_event_session(event_id):
    data = request.get_json(silent=True) or {}
    name = str(data.get("session_name") or "").strip()
    start_value = data.get("attendance_starts_at") or ""
    cutoff_value = data.get("attendance_cutoff_at") or ""
    start_at = parse_local_datetime(start_value)
    cutoff_at = parse_local_datetime(cutoff_value)
    if not name or start_at is None or cutoff_at is None:
        return jsonify({"error": "Session name and valid opening and cutoff times are required."}), 400
    if cutoff_at <= start_at:
        return jsonify({"error": "The cutoff must be after the session opening time."}), 400
    try:
        fine_amount = float(data.get("fine_amount") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "Fine amount must be a number."}), 400
    if fine_amount < 0 or not math.isfinite(fine_amount):
        return jsonify({"error": "Fine amount must be a non-negative number."}), 400

    db, cursor = get_db()
    cursor.execute(
        "SELECT id, assigned_officer_id FROM events WHERE id = %s",
        (event_id,),
    )
    event = cursor.fetchone()
    if event is None:
        return jsonify({"error": "Event not found."}), 404
    if not can_access_event_assignment(event):
        return jsonify({"error": "Event not found."}), 404
    cursor.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN finalized_at IS NULL THEN 1 ELSE 0 END) AS unfinished
        FROM event_sessions
        WHERE event_id = %s
        """,
        (event_id,),
    )
    session_summary = cursor.fetchone()
    if session_summary["total"] and not session_summary["unfinished"]:
        return jsonify({"error": "This event is finalized and cannot receive another session."}), 409
    try:
        cursor.execute(
            """
            INSERT INTO event_sessions (
                event_id, session_name, attendance_starts_at, attendance_cutoff_at, fine_amount, created_at
            ) VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                event_id,
                name,
                start_at.strftime("%Y-%m-%dT%H:%M"),
                cutoff_at.strftime("%Y-%m-%dT%H:%M"),
                fine_amount,
                now_iso(),
            ),
        )
    except mysql.connector.IntegrityError:
        return jsonify({"error": "That session name already exists for this event."}), 409
    db.commit()
    return jsonify({"ok": True, "session_id": cursor.lastrowid}), 201


@app.post("/api/events/<int:event_id>/sessions/<int:session_id>/finalize")
@roles_required("admin", "officer")
def finalize_session_attendance(event_id, session_id):
    db, cursor = get_db()
    cursor.execute(
        """
        SELECT es.id, es.attendance_cutoff_at, es.fine_amount,
               es.finalized_at, e.assigned_officer_id
        FROM event_sessions es
        JOIN events e ON e.id = es.event_id
        WHERE es.id = %s AND es.event_id = %s
        FOR UPDATE
        """,
        (session_id, event_id),
    )
    event_session = cursor.fetchone()
    if event_session is None:
        return jsonify({"error": "Event session not found."}), 404
    if not can_access_event_assignment(event_session):
        return jsonify({"error": "Event session not found."}), 404
    if event_session.get("finalized_at"):
        return jsonify({"error": "This session has already been finalized."}), 409
    cutoff_at = parse_local_datetime(event_session["attendance_cutoff_at"])
    if cutoff_at is None or datetime.now() < cutoff_at:
        return jsonify({"error": "Attendance can be finalized only after the session cutoff."}), 409

    cursor.execute(
        """
        SELECT s.id AS student_id, a.id AS attendance_id, a.status
        FROM students s
        LEFT JOIN attendance a
          ON a.student_id = s.id AND a.event_id = %s AND a.session_id = %s
        ORDER BY s.id
        """,
        (event_id, session_id),
    )
    rows = cursor.fetchall()
    absent_count = 0
    fine_amount = event_session["fine_amount"]
    for row in rows:
        attendance_id = row["attendance_id"]
        if attendance_id is None:
            cursor.execute(
                """
                INSERT INTO attendance (event_id, session_id, student_id, status, marked_at)
                VALUES (%s, %s, %s, 'absent', %s)
                """,
                (event_id, session_id, row["student_id"], now_iso()),
            )
            attendance_id = cursor.lastrowid
            row["status"] = "absent"
            absent_count += 1
        if row["status"] == "absent":
            cursor.execute("SELECT id FROM sanctions WHERE attendance_id = %s", (attendance_id,))
            if cursor.fetchone() is None:
                cursor.execute(
                    """
                    INSERT INTO sanctions (attendance_id, amount, status, owner_note, updated_at)
                    VALUES (%s, %s, %s, '', %s)
                    """,
                    (attendance_id, fine_amount, "set" if float(fine_amount) > 0 else "pending", now_iso()),
                )
    finalized_at = now_iso()
    cursor.execute(
        "UPDATE event_sessions SET finalized_at = %s WHERE id = %s AND event_id = %s",
        (finalized_at, session_id, event_id),
    )
    record_audit(
        cursor,
        "finalized",
        "event_session",
        session_id,
        {"event_id": event_id, "newly_absent": absent_count, "students_processed": len(rows)},
    )
    db.commit()
    return jsonify({"ok": True, "newly_absent": absent_count, "students_processed": len(rows)})


@app.delete("/api/events/<int:event_id>")
@roles_required("admin")
def delete_event(event_id):
    db, cursor = get_db()
    cursor.execute("SELECT id, title FROM events WHERE id = %s", (event_id,))
    event = cursor.fetchone()
    if event is None:
        return jsonify({"error": "Event not found."}), 404
    record_audit(cursor, "deleted", "event", event_id, {"title": event["title"]})
    cursor.execute("DELETE FROM events WHERE id = %s", (event_id,))
    db.commit()
    return jsonify({"ok": True})


@app.get("/events/<int:event_id>/check-in")
def event_check_in_page(event_id):
    db, cursor = get_db()
    cursor.execute("SELECT * FROM events WHERE id = %s", (event_id,))
    event = cursor.fetchone()
    if event is None:
        return "Event not found.", 404
    event = dict(event)
    cursor.execute(
        """
        SELECT id, session_name, attendance_starts_at, attendance_cutoff_at
        FROM event_sessions WHERE event_id = %s ORDER BY attendance_starts_at, id
        """,
        (event_id,),
    )
    sessions = [dict(row) for row in cursor.fetchall()]
    selected_session = next(
        (item for item in sessions if str(item["id"]) == request.args.get("session_id")),
        sessions[0] if sessions else None,
    )
    starts_value = selected_session["attendance_starts_at"] if selected_session else event["attendance_starts_at"]
    cutoff_value = selected_session["attendance_cutoff_at"] if selected_session else event["attendance_cutoff_at"]
    starts_at = parse_local_datetime(starts_value)
    cutoff_at = parse_local_datetime(cutoff_value)
    now = datetime.now()
    if starts_at is None or cutoff_at is None:
        attendance_message = "Student check-in has not been scheduled for this event."
    elif now < starts_at:
        attendance_message = f"Check-in opens at {starts_value.replace('T', ' ')}."
    elif now >= cutoff_at:
        attendance_message = "The attendance check-in cutoff has passed."
    else:
        attendance_message = "Attendance is open. Enter your details to check in."
    return render_template(
        "event_checkin.html",
        event=event,
        sessions=sessions,
        selected_session=selected_session,
        attendance_message=attendance_message,
    )


@app.get("/events/<int:event_id>/student-lookup")
@roles_required("admin", "officer", "adviser", "student")
def event_student_lookup_page(event_id):
    db, cursor = get_db()
    cursor.execute(
        "SELECT id, title, event_date, location, assigned_officer_id FROM events WHERE id = %s",
        (event_id,),
    )
    event = cursor.fetchone()
    if event is None:
        return "Event not found.", 404
    if not can_access_event_assignment(event):
        return "Event not found.", 404
    return render_template(
        "event_student_lookup.html",
        event=dict(event),
        is_student=session.get("role") == "student",
        student_id=session.get("username", ""),
    )


@app.get("/api/events/<int:event_id>/student-lookup")
@roles_required("admin", "officer", "adviser", "student")
def event_student_lookup(event_id):
    query = request.args.get("q", "").strip()
    if not query or len(query) > 100:
        return jsonify({"error": "Enter a student ID or first name (up to 100 characters)."}), 400
    if session.get("role") == "student" and query != session.get("username"):
        return jsonify({"error": "You can only look up your own attendance."}), 403

    db, cursor = get_db()
    cursor.execute(
        "SELECT id, assigned_officer_id FROM events WHERE id = %s",
        (event_id,),
    )
    event = cursor.fetchone()
    if event is None:
        return jsonify({"error": "Event not found."}), 404
    if not can_access_event_assignment(event):
        return jsonify({"error": "Event not found."}), 404

    if session.get("role") == "student":
        cursor.execute(
            """
            SELECT s.student_id, s.full_name, es.session_name,
                   a.status AS attendance_status, a.marked_at, a.check_in_at, a.check_out_at
            FROM students s
            LEFT JOIN attendance a ON a.student_id = s.id AND a.event_id = %s
            LEFT JOIN event_sessions es ON es.id = a.session_id
            WHERE s.student_id = %s
            """,
            (event_id, session["username"]),
        )
    else:
        program = adviser_program(cursor)
        program_condition = "AND s.course = %s" if session.get("role") == "adviser" and program else (
            "AND 1 = 0" if session.get("role") == "adviser" else ""
        )
        parameters = [event_id, query, query]
        if session.get("role") == "adviser" and program:
            parameters.append(program)
        cursor.execute(
            f"""
            SELECT s.student_id, s.full_name, es.session_name,
                   a.status AS attendance_status, a.marked_at, a.check_in_at, a.check_out_at
            FROM students s
            LEFT JOIN attendance a ON a.student_id = s.id AND a.event_id = %s
            LEFT JOIN event_sessions es ON es.id = a.session_id
            WHERE (s.student_id = %s
               OR LOWER(SUBSTRING_INDEX(s.full_name, ' ', 1)) = LOWER(%s))
            {program_condition}
            ORDER BY s.full_name ASC
            """,
            tuple(parameters),
        )
    rows = cursor.fetchall()
    if not rows:
        return jsonify({"error": "No roster student matched that student ID or first name."}), 404
    grouped = {}
    for row in rows:
        student = grouped.setdefault(
            row["student_id"],
            {"student_id": row["student_id"], "full_name": row["full_name"], "attendance": []},
        )
        if row["attendance_status"] or row["session_name"]:
            student["attendance"].append({
                "session_name": row["session_name"] or "Main event attendance",
                "status": row["attendance_status"] or "Not recorded",
                "marked_at": row["marked_at"],
                "check_in_at": row["check_in_at"],
                "check_out_at": row["check_out_at"],
            })
    for student in grouped.values():
        if not student["attendance"]:
            student["attendance"].append({
                "session_name": "Event attendance",
                "status": "Not recorded",
                "marked_at": None,
                "check_in_at": None,
                "check_out_at": None,
            })
    return jsonify({"students": list(grouped.values())})


@app.post("/api/events/<int:event_id>/check-in")
def student_check_in(event_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "A student ID and full name are required."}), 400

    student_id = data.get("student_id")
    full_name = data.get("full_name")
    if not isinstance(student_id, str) or not isinstance(full_name, str):
        return jsonify({"error": "A student ID and full name are required."}), 400
    student_id = student_id.strip()
    full_name = full_name.strip()
    if not student_id or not full_name:
        return jsonify({"error": "A student ID and full name are required."}), 400

    db, cursor = get_db()
    cursor.execute(
        "SELECT id, attendance_starts_at, attendance_cutoff_at, fine_amount FROM events WHERE id = %s",
        (event_id,),
    )
    event = cursor.fetchone()
    if event is None:
        return jsonify({"error": "Event not found."}), 404

    session_id = data.get("session_id")
    session_row = None
    if session_id is not None:
        try:
            session_id = int(session_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Choose a valid event session."}), 400
        cursor.execute(
            """
            SELECT id, attendance_starts_at, attendance_cutoff_at, fine_amount
            FROM event_sessions WHERE id = %s AND event_id = %s
            """,
            (session_id, event_id),
        )
        session_row = cursor.fetchone()
        if session_row is None:
            return jsonify({"error": "Event session not found."}), 404
    schedule = session_row or event
    starts_at = parse_local_datetime(schedule["attendance_starts_at"])
    cutoff_at = parse_local_datetime(schedule["attendance_cutoff_at"])
    if starts_at is None or cutoff_at is None:
        return jsonify({"error": "Attendance check-in is not scheduled for this event."}), 409

    now = datetime.now()
    if now < starts_at:
        return jsonify({"error": "Attendance check-in has not opened yet."}), 409
    if now >= cutoff_at:
        return jsonify({"error": "The attendance check-in cutoff has passed."}), 409

    cursor.execute(
        "SELECT id, student_id, full_name FROM students WHERE student_id = %s",
        (student_id,),
    )
    student = cursor.fetchone()
    if student is None:
        cursor.execute(
            """
            INSERT INTO students (student_id, full_name, course, created_at)
            VALUES (%s, %s, '', %s)
            ON DUPLICATE KEY UPDATE full_name = VALUES(full_name)
            """,
            (student_id, full_name, now_iso()),
        )
        db.commit()
        cursor.execute(
            "SELECT id, student_id, full_name FROM students WHERE student_id = %s",
            (student_id,),
        )
        student = cursor.fetchone()

    if normalized_name(full_name) != normalized_name(student["full_name"]):
        return jsonify({"error": "Student ID and full name did not match the roster."}), 404

    cursor.execute(
        "SELECT id, status, check_in_at, check_out_at FROM attendance WHERE event_id = %s AND student_id = %s AND session_id <=> %s",
        (event_id, student["id"], session_id),
    )
    attendance = cursor.fetchone()
    marked_at = now.strftime("%Y-%m-%d %H:%M")
    if attendance:
        if attendance["status"] == "present" and attendance["check_in_at"]:
            return jsonify({"error": "A check-in is already recorded for this session."}), 409
        attendance_id = attendance["id"]
        cursor.execute(
            """
            UPDATE attendance
            SET status = 'present', marked_at = %s, check_in_at = %s, check_out_at = NULL
            WHERE id = %s
            """,
            (marked_at, marked_at, attendance_id),
        )
    else:
        cursor.execute(
            """
            INSERT INTO attendance (event_id, session_id, student_id, status, marked_at, check_in_at)
            VALUES (%s, %s, %s, 'present', %s, %s)
            """,
            (event_id, session_id, student["id"], marked_at, marked_at),
        )
        attendance_id = cursor.lastrowid

    cursor.execute(
        "SELECT id, status FROM sanctions WHERE attendance_id = %s", (attendance_id,)
    )
    sanction = cursor.fetchone()
    if sanction and sanction["status"] != "paid":
        cursor.execute("DELETE FROM sanctions WHERE id = %s", (sanction["id"],))
    db.commit()
    return jsonify(
        {
            "ok": True,
            "student_id": student["student_id"],
            "full_name": student["full_name"],
            "marked_at": marked_at,
        }
    )


@app.post("/api/events/<int:event_id>/check-out")
def student_check_out(event_id):
    data = request.get_json(silent=True) or {}
    student_id = data.get("student_id")
    full_name = data.get("full_name")
    try:
        session_id = int(data.get("session_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "Choose a valid event session."}), 400
    if not isinstance(student_id, str) or not isinstance(full_name, str):
        return jsonify({"error": "A student ID and full name are required."}), 400
    student_id = student_id.strip()
    full_name = full_name.strip()
    if not student_id or not full_name:
        return jsonify({"error": "A student ID and full name are required."}), 400

    db, cursor = get_db()
    cursor.execute(
        "SELECT id FROM event_sessions WHERE id = %s AND event_id = %s",
        (session_id, event_id),
    )
    if not cursor.fetchone():
        return jsonify({"error": "Event session not found."}), 404
    cursor.execute(
        "SELECT id, full_name FROM students WHERE student_id = %s",
        (student_id,),
    )
    student = cursor.fetchone()
    if student is None or normalized_name(full_name) != normalized_name(student["full_name"]):
        return jsonify({"error": "Student ID and full name did not match the roster."}), 404
    cursor.execute(
        """
        SELECT id, status, check_in_at, check_out_at
        FROM attendance WHERE event_id = %s AND session_id = %s AND student_id = %s
        FOR UPDATE
        """,
        (event_id, session_id, student["id"]),
    )
    attendance = cursor.fetchone()
    if attendance is None or attendance["status"] != "present" or not attendance["check_in_at"]:
        return jsonify({"error": "Check in before checking out."}), 409
    if attendance["check_out_at"]:
        return jsonify({"error": "You have already checked out."}), 409
    checked_out_at = now_iso()
    cursor.execute(
        "UPDATE attendance SET check_out_at = %s WHERE id = %s",
        (checked_out_at, attendance["id"]),
    )
    db.commit()
    return jsonify({"ok": True, "student_id": student_id, "checked_out_at": checked_out_at})


@app.get("/api/events/<int:event_id>/attendance")
@roles_required("admin", "officer", "adviser")
def event_attendance(event_id):
    db, cursor = get_db()
    is_adviser = session.get("role") == "adviser"
    event_fields = "id, title, event_date, location" if is_adviser else "*"
    cursor.execute(f"SELECT {event_fields} FROM events WHERE id = %s", (event_id,))
    event = cursor.fetchone()
    if event is None:
        return jsonify({"error": "Event not found."}), 404
    if not can_access_event_assignment(event):
        return jsonify({"error": "Event not found."}), 404
    session_id = request.args.get("session_id")
    session_fields = (
        "id, session_name, attendance_starts_at, attendance_cutoff_at, finalized_at"
        if is_adviser
        else "id, session_name, attendance_starts_at, attendance_cutoff_at, fine_amount, finalized_at"
    )
    if session_id:
        try:
            session_id = int(session_id)
        except ValueError:
            return jsonify({"error": "Choose a valid event session."}), 400
        cursor.execute(
            f"""
            SELECT {session_fields}
            FROM event_sessions WHERE id = %s AND event_id = %s
            """,
            (session_id, event_id),
        )
        selected_session = cursor.fetchone()
        if selected_session is None:
            return jsonify({"error": "Event session not found."}), 404
    else:
        cursor.execute(
            f"""
            SELECT {session_fields} FROM event_sessions
            WHERE event_id = %s ORDER BY attendance_starts_at, id LIMIT 1
            """,
            (event_id,),
        )
        selected_session = cursor.fetchone()
        session_id = selected_session["id"] if selected_session else None

    program = adviser_program(cursor)
    if session.get("role") == "adviser" and not program:
        return jsonify({"error": "No program is assigned to your Adviser account."}), 403
    session_condition = "a.session_id <=> %s"
    parameters = [event_id, session_id]
    student_condition = ""
    if session.get("role") == "adviser":
        student_condition = "WHERE s.course = %s"
        parameters.append(program)
    student_fields = (
        "s.id, s.student_id, s.full_name, s.course"
        if is_adviser
        else "s.id, s.student_id, s.full_name, s.course, s.institute, s.sex"
    )
    sanction_fields = (
        ""
        if is_adviser
        else ", san.id AS sanction_id, san.amount, san.status AS sanction_status"
    )
    sanction_join = "" if is_adviser else "LEFT JOIN sanctions san ON san.attendance_id = a.id"
    cursor.execute(
        f"""
        SELECT {student_fields},
               a.status AS attendance_status,
               a.marked_at,
               a.check_in_at,
               a.check_out_at{sanction_fields}
        FROM students s
        LEFT JOIN attendance a ON a.student_id = s.id AND a.event_id = %s AND {session_condition}
        {sanction_join}
        {student_condition}
        ORDER BY s.full_name ASC
        """,
        tuple(parameters),
    )
    students = cursor.fetchall()
    return jsonify({
        "event": dict(event),
        "session": dict(selected_session) if selected_session else None,
        "students": [dict(row) for row in students],
    })


@app.post("/api/events/<int:event_id>/attendance")
@roles_required("admin", "officer")
def mark_attendance(event_id):
    data = request.get_json(force=True)
    student_pk = data.get("student_pk")
    status = data.get("status")
    if status not in ("present", "absent"):
        return jsonify({"error": "Status must be present or absent."}), 400
    session_id = data.get("session_id")
    if session_id is not None:
        try:
            session_id = int(session_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Choose a valid event session."}), 400
        
    db, cursor = get_db()
    cursor.execute(
        "SELECT id, fine_amount, assigned_officer_id, attendance_starts_at FROM events WHERE id = %s",
        (event_id,),
    )
    event = cursor.fetchone()
    cursor.execute("SELECT id FROM students WHERE id = %s", (student_pk,))
    student = cursor.fetchone()
    if not event or not student:
        return jsonify({"error": "Event or student not found."}), 404
    if not can_access_event_assignment(event):
        return jsonify({"error": "Event not found."}), 404
    fine_amount = event["fine_amount"]
    if session_id is not None:
        cursor.execute(
            "SELECT id, fine_amount, attendance_starts_at, finalized_at FROM event_sessions WHERE id = %s AND event_id = %s",
            (session_id, event_id),
        )
        selected_session = cursor.fetchone()
        if selected_session is None:
            return jsonify({"error": "Event session not found."}), 404
        if selected_session.get("finalized_at"):
            return jsonify({"error": "This session is finalized and can no longer be changed."}), 409
        starts_at = parse_local_datetime(selected_session.get("attendance_starts_at"))
        if starts_at and datetime.now() < starts_at:
            return jsonify({"error": "Attendance has not opened for this session yet."}), 409
        fine_amount = selected_session["fine_amount"]
    else:
        starts_at = parse_local_datetime(event.get("attendance_starts_at"))
        if starts_at and datetime.now() < starts_at:
            return jsonify({"error": "Attendance has not opened for this event yet."}), 409

    cursor.execute(
        "SELECT id, status FROM attendance WHERE event_id = %s AND student_id = %s AND session_id <=> %s",
        (event_id, student_pk, session_id),
    )
    existing = cursor.fetchone()
    if existing:
        cursor.execute(
            """
            UPDATE attendance
            SET status = %s, marked_at = %s,
                check_in_at = CASE WHEN %s = 'present' THEN COALESCE(check_in_at, %s) ELSE check_in_at END,
                check_out_at = CASE WHEN %s = 'absent' THEN NULL ELSE check_out_at END
            WHERE id = %s
            """,
            (status, now_iso(), status, now_iso(), status, existing["id"]),
        )
        attendance_id = existing["id"]
    else:
        cursor.execute(
            """
            INSERT INTO attendance (event_id, session_id, student_id, status, marked_at, check_in_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (event_id, session_id, student_pk, status, now_iso(), now_iso() if status == "present" else None),
        )
        attendance_id = cursor.lastrowid

    cursor.execute(
        "SELECT id FROM sanctions WHERE attendance_id = %s", (attendance_id,)
    )
    sanction = cursor.fetchone()
    if status == "absent":
        if sanction is None:
            cursor.execute(
                """
                INSERT INTO sanctions (attendance_id, amount, status, owner_note, updated_at)
                VALUES (%s, %s, %s, '', %s)
                """,
                (attendance_id, fine_amount, "set" if float(fine_amount) > 0 else "pending", now_iso()),
            )
    else:
        if sanction:
            cursor.execute(
                "SELECT status FROM sanctions WHERE id = %s", (sanction["id"],)
            )
            paid = cursor.fetchone()
            if paid and paid["status"] != "paid":
                cursor.execute("DELETE FROM sanctions WHERE id = %s", (sanction["id"],))

    record_audit(
        cursor,
        "marked",
        "attendance",
        attendance_id,
        {
            "event_id": event_id,
            "session_id": session_id,
            "student_id": student_pk,
            "previous_status": existing.get("status") if existing else None,
            "status": status,
        },
    )
    db.commit()
    return jsonify({"ok": True})


@app.get("/api/sanctions")
@roles_required("admin", "officer")
def list_sanctions():
    db, cursor = get_db()
    program = adviser_program(cursor)
    if session.get("role") == "adviser" and not program:
        return jsonify([])
    filters = []
    params = []
    if session.get("role") == "adviser":
        filters.append("s.course = %s")
        params.append(program)
    if session.get("role") == "officer":
        filters.append("(e.assigned_officer_id = %s OR e.assigned_officer_id IS NULL)")
        params.append(session["user_id"])
    scope = "WHERE " + " AND ".join(filters) if filters else ""
    cursor.execute(
        f"""
        SELECT san.id, san.amount, san.status, san.owner_note, san.updated_at,
               e.title AS event_title, e.event_date,
               s.student_id, s.full_name, s.course, es.session_name
        FROM sanctions san
        JOIN attendance a ON a.id = san.attendance_id
        JOIN events e ON e.id = a.event_id
        JOIN students s ON s.id = a.student_id
        LEFT JOIN event_sessions es ON es.id = a.session_id
        {scope}
        ORDER BY CASE san.status WHEN 'pending' THEN 0 WHEN 'set' THEN 1 ELSE 2 END,
                 e.event_date DESC, s.full_name ASC
        """,
        tuple(params),
    )
    rows = cursor.fetchall()
    return jsonify([dict(row) for row in rows])


@app.post("/api/sanctions/<int:sanction_id>")
@roles_required("admin", "officer")
def update_sanction(sanction_id):
    data = request.get_json(force=True)
    db, cursor = get_db()
    cursor.execute(
        """
        SELECT san.*, e.assigned_officer_id
        FROM sanctions san
        JOIN attendance a ON a.id = san.attendance_id
        JOIN events e ON e.id = a.event_id
        WHERE san.id = %s
        """,
        (sanction_id,),
    )
    row = cursor.fetchone()
    if row is None:
        return jsonify({"error": "Sanction not found."}), 404
    if not can_access_event_assignment(row):
        return jsonify({"error": "Sanction not found."}), 404

    amount = data.get("amount", row["amount"])
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "Amount must be a number."}), 400
    if amount < 0:
        return jsonify({"error": "Amount cannot be negative."}), 400

    status = data.get("status", row["status"])
    if status not in ("pending", "set", "paid"):
        return jsonify({"error": "Invalid sanction status."}), 400
    if amount > 0 and status == "pending":
        status = "set"

    note = data.get("owner_note", row["owner_note"])
    cursor.execute(
        """
        UPDATE sanctions
        SET amount = %s, status = %s, owner_note = %s,
            updated_at = %s, updated_by = %s
        WHERE id = %s
        """,
        (amount, status, note, now_iso(), session["user_id"], sanction_id),
    )
    cursor.execute(
        """
        INSERT INTO audit_log (actor_id, action, entity_type, entity_id, details, created_at)
        VALUES (%s, %s, 'sanction', %s, %s, %s)
        """,
        (
            session["user_id"],
            "updated",
            sanction_id,
            json.dumps({"amount": amount, "status": status, "owner_note": note}),
            now_iso(),
        ),
    )

    db.commit()
    cursor.execute("SELECT * FROM sanctions WHERE id = %s", (sanction_id,))
    updated = cursor.fetchone()
    return jsonify(dict(updated))


@app.get("/api/lookup/<student_id>")
@roles_required("admin", "officer")
def public_lookup(student_id):
    _, cursor = get_db()
    result = lookup_student_attendance(
        cursor,
        student_id,
        include_owner_notes=session.get("role") == "admin",
    )
    if result is None:
        return jsonify({"error": "No student found with that ID."}), 404
    return jsonify(result)


@app.get("/api/me/attendance")
@roles_required("student")
def my_attendance():
    _, cursor = get_db()
    result = lookup_student_attendance(
        cursor,
        session["username"],
        include_owner_notes=False,
    )
    if result is None:
        return jsonify({"error": "Your account is not linked to a student roster record."}), 404
    return jsonify(result)


def lookup_student_attendance(cursor, student_id, *, include_owner_notes):
    cursor.execute(
        "SELECT id, student_id, full_name, course FROM students WHERE student_id = %s",
        (student_id.strip(),),
    )
    student = cursor.fetchone()
    if student is None:
        return None
    owner_note_column = ", san.owner_note" if include_owner_notes else ""
    event_filter = ""
    attendance_params = [student["id"]]
    if session.get("role") == "officer":
        event_filter = "AND (e.assigned_officer_id = %s OR e.assigned_officer_id IS NULL)"
        attendance_params.append(session["user_id"])
    cursor.execute(
        f"""
        SELECT e.title, e.event_date, es.session_name,
               a.status AS attendance_status, a.check_in_at, a.check_out_at,
               san.amount, san.status AS sanction_status{owner_note_column}
        FROM attendance a
        JOIN events e ON e.id = a.event_id
        LEFT JOIN event_sessions es ON es.id = a.session_id
        LEFT JOIN sanctions san ON san.attendance_id = a.id
        WHERE a.student_id = %s {event_filter}
        ORDER BY e.event_date DESC
        """,
        tuple(attendance_params),
    )
    records = cursor.fetchall()
    return {"student": dict(student), "records": [dict(row) for row in records]}


if __name__ == "__main__":
    debug_mode = os.environ.get("FLASK_DEBUG", "").strip().lower() in ("1", "true", "yes")
    if debug_mode:
        app.run(
            host=os.environ.get("HOST", "127.0.0.1"),
            port=int(os.environ.get("PORT", "5000")),
            debug=True,
        )
    else:
        try:
            from waitress import serve
        except ImportError:
            app.logger.error("Waitress is not installed. Use pip install -r requirements.txt.")
            raise
        serve(
            app,
            host=os.environ.get("HOST", "0.0.0.0"),
            port=int(os.environ.get("PORT", "5000")),
        )