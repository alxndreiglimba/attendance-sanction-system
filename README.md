# Event attendance & sanction system

A Flask and MySQL web app for managing school events, session-based attendance, and absence sanctions.

## What it does

- Admins and Officers create events with one or more scheduled sessions. Students can check in and check out during a session's local-time window.
- The system has Admin, Officer, Adviser, and Student roles with separate dashboard entry points. Admins manage accounts; public registration creates pending Student accounts that require Admin approval.
- Signed-in students can view only their own attendance record. Advisers have read-only access scoped to the program/course entered on their account.
- Users can edit their own profile, upload a JPG/PNG/WebP photo, and change their password after entering the current password. Sign-in supports a 30-day Remember Me session.
- Admins can create, edit, activate/deactivate, search, filter, paginate, and delete accounts. The last active administrator cannot be removed or deactivated.
- Each session has an attendance opening/cutoff and a configurable fine per absence. After the cutoff, Admins/Officers can finalize attendance; students without a recorded check-in are marked absent and receive the configured sanction.
- Share the session's student check-in/out link. Students enter a student ID and full name; existing IDs must match the roster. Check-in is accepted only during the scheduled window.
- Each event also has a **Student look-up** link. Students can search by exact student ID or exact first name to see whether attendance was recorded for that event.
- In the Student roster, choose an event to see the students with attendance records for that event, including their status and recorded time.
- In the Student roster, select BSIT, BSOA, or CRIMINOLOGY before uploading an `.xlsx` workbook to add or update students in bulk. The first worksheet must have `Student ID` and `Full Name` columns; `Institute` and `Sex` (male/female/other) are optional. The selected program is assigned to every student. Store student IDs as text if they contain leading zeros.
- Users can edit their own profile and change their password after entering the current password. Admins can create, edit, activate/deactivate, search, filter, paginate, and delete accounts.
- On an event, mark each student **present** or **absent**.
- Each absence creates a **sanction** at the session's configured amount. Admins/Officers can adjust the amount, add a note, and mark it **paid** when settled.
- Admins/Officers can publish announcements. Signed-in users can read recent announcements and view cached current weather.
- Printable event reports include attendance and sanction records grouped by institute, program/course, and sex.
- Students sign in to `/student/dashboard` (or `/student-lookup`) with their student ID. New registrations remain pending until an administrator activates them.

## Worksheet implementation note

This repository is implemented with Flask/Python and MySQL, not Laravel. It now contains Flask equivalents for the functional worksheet areas reviewed in the completion report, including sessions/check-out, fines, scoped Adviser views, reports, announcements, profile photos, weather integration, and caching. It still cannot provide Laravel-specific code evidence such as Laravel middleware, Eloquent relationships, Gates/Policies, Laravel Cache, File Storage, and HTTP Client. Confirm with the instructor whether Flask equivalents are acceptable.

The weather service uses Open-Meteo and defaults to Manila. Set `WEATHER_LATITUDE`, `WEATHER_LONGITUDE`, and `WEATHER_LOCATION_NAME` to use another location.

## Run it

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000)

Default owner login for a fresh database:

- Username: `alexandrei`
- Password: `galimba@123`

Change the default owner credentials and `SECRET_KEY` in `app.py` before putting this on a public server.

## Files

| File | Role |
| --- | --- |
| `app.py` | Flask server, login, MySQL database, APIs |
| `templates/` | Login, owner dashboard, student lookup pages |
| `static/style.css` | Layout and colors |
| `static/app.js` | Dashboard actions in the browser |
| MySQL database `ssg_db` | Created automatically on startup |
