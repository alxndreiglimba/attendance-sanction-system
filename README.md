# Event attendance & sanction system

A Flask and MySQL web app for managing school events, session-based attendance, and absence sanctions.

## What it does

- Admins and Officers create events with one or more scheduled sessions. Students can check in and check out during a session's local-time window.
- The system has Admin, Officer, Adviser, and Student roles with separate dashboard entry points. Admins manage accounts; public registration creates pending Student accounts that require Admin approval.
- Officers manage attendance and sanctions for events assigned to them. New Officer-created events are assigned to their creator; Admins can assign or reassign events. Legacy and explicitly unassigned events remain shared with Officers.
- Officers have read-only student-roster access. Only Admins can import or remove students, delete events, or manage accounts.
- Signed-in students get a personal attendance dashboard that shows only their own attendance and sanction information. Advisers have read-only access scoped to the program/course entered on their account, including filtered attendance summaries, student histories, and program-scoped reports; internal sanction details are not shown.
- Advisers can submit attendance review requests without editing official records. Admins and Officers can review or dismiss requests; each outcome is audited, and an outcome does not itself change attendance.
- Users can edit their own profile, upload a JPG/PNG/WebP photo, and change their password after entering the current password. Sign-in supports a 30-day Remember Me session.
- Admins can create, edit, activate/deactivate, search, filter, paginate, and delete accounts. The last active administrator cannot be removed or deactivated.
- Each session has an attendance opening/cutoff and a configurable fine per absence. After the cutoff, Admins/assigned Officers can finalize attendance; students without a recorded check-in are marked absent and receive the configured sanction. Finalized sessions are locked and changes are audited.
- Share the session's student check-in/out link. Students enter a student ID and full name; existing IDs must match the roster. Check-in is accepted only during the scheduled window.
- Each event also has a **Student look-up** link. Admins and Advisers can search by exact student ID or first name; students can view only their own event attendance.
- In the Student roster, choose an event to see the students with attendance records for that event, including their status and recorded time.
- In the Student roster, select BSIT, BSOA, or CRIMINOLOGY before uploading an `.xlsx` workbook to add or update students in bulk. The first worksheet must have `Student ID` and `Full Name` columns; `Institute` and `Sex` (male/female/other) are optional. The selected program is assigned to every student. Store student IDs as text if they contain leading zeros.
- Users can edit their own profile and change their password after entering the current password. Admins can create, edit, activate/deactivate, search, filter, paginate, and delete accounts.
- On an event, mark each student **present** or **absent**.
- Each absence creates a **sanction** at the session's configured amount. Admins/Officers can adjust the amount, add a note, and mark it **paid** when settled.
- Admins/Officers can publish announcements. Signed-in users can read recent announcements and view cached current weather.
- Printable event reports include attendance and sanction records grouped by institute, program/course, and sex.
- Officers can display and print a shared student-information QR code. It opens public announcements and upcoming events; students sign in from that page to view their own attendance records.
- Students sign in with their student ID and land on `/student/dashboard`. Their attendance page does not allow searching for other students. `/student-lookup` is available to Admins for roster lookups. New registrations remain pending until an administrator activates them.

## Worksheet implementation note

This repository is implemented with Flask/Python and MySQL, not Laravel. It now contains Flask equivalents for the functional worksheet areas reviewed in the completion report, including sessions/check-out, fines, scoped Adviser views, reports, announcements, profile photos, weather integration, and caching. It still cannot provide Laravel-specific code evidence such as Laravel middleware, Eloquent relationships, Gates/Policies, Laravel Cache, File Storage, and HTTP Client. Confirm with the instructor whether Flask equivalents are acceptable.

The weather service uses Open-Meteo and defaults to Manila. Set `WEATHER_LATITUDE`, `WEATHER_LONGITUDE`, and `WEATHER_LOCATION_NAME` to use another location.

For the shared student-information QR code, `STUDENT_RECORD_BASE_URL` can be set to the URL students can reach, for example `http://192.168.1.25:5000` on a shared local network or the deployed HTTPS origin. If it is unset, the QR uses the host name through which the Officer opened the app. A QR created from `localhost` will not work on another device; open the Officer dashboard using the server's reachable LAN or public address.

## Run it

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000)

For development, set `FLASK_DEBUG=true`. Leave it unset for production so the app starts with Waitress instead of Flask's debugger.

Configure credentials and server settings with environment variables:

```text
SECRET_KEY=<long-random-value>
DEFAULT_OWNER_USERNAME=<username>
DEFAULT_OWNER_PASSWORD=<strong-password>
DB_HOST=127.0.0.1
DB_USER=root
DB_PASSWORD=<mysql-password>
DB_NAME=ssg_db
HOST=0.0.0.0
PORT=5000
SESSION_COOKIE_SECURE=true
FAILED_LOGIN_MAX_ATTEMPTS=5
FAILED_LOGIN_WINDOW_SECONDS=900
WEATHER_LATITUDE=14.5995
WEATHER_LONGITUDE=120.9842
WEATHER_LOCATION_NAME=Manila
```

If `SECRET_KEY` is unset for local development, the app generates one in the ignored `data/.flask_secret_key` file and reuses it across restarts. Set a strong `SECRET_KEY` environment variable in production. Changing the key invalidates existing sessions, so users will need to sign in again.

Use HTTPS in production and set `SESSION_COOKIE_SECURE=true`. Do not expose Flask debug mode or the default owner credentials publicly.

Default owner login for a fresh database:

- Username: configured by `DEFAULT_OWNER_USERNAME` (default `alexandrei`)
- Password: configured by `DEFAULT_OWNER_PASSWORD` (default `change-me-now`)

Set the default owner credentials and `SECRET_KEY` through environment variables before putting this on a public server.

## Files

| File | Role |
| --- | --- |
| `app.py` | Flask server, login, MySQL database, APIs |
| `templates/` | Login, owner dashboard, student lookup pages |
| `static/style.css` | Layout and colors |
| `static/app.js` | Dashboard actions in the browser |
| MySQL database `ssg_db` | Created automatically on startup |
