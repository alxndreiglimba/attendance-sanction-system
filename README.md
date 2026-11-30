# Event attendance & sanction system

A small local web app for holding school events, marking student attendance, and letting the **owner** set a payment amount when a student is absent.

## What it does

- Owner signs in and creates events. Students who check in are automatically added to the student roster.
- The system has Admin, Officer, Adviser, and Student roles with separate dashboard entry points. Admins manage accounts; public registration creates pending Student accounts that require Admin approval.
- Signed-in students can view only their own attendance record. Admins can search records; Advisers have a read-only event attendance view.
- Users can edit their own profile and change their password after entering the current password. Sign-in supports a 30-day Remember Me session.
- Admins can create, edit, activate/deactivate, search, filter, paginate, and delete accounts. The last active administrator cannot be removed or deactivated.
- When creating an event, set its attendance opening and cutoff date/time in the server's local time. Share the event's **Open student check-in** link with students; they enter a student ID and full name, and a new student is added to the roster automatically. For an existing student ID, the name must match the roster. Check-in is accepted only during the scheduled window.
- Each event also has a **Student look-up** link. Students can search by exact student ID or exact first name to see whether attendance was recorded for that event.
- In the Student roster, choose an event to see the students with attendance records for that event, including their status and recorded time.
- In the Student roster, select BSIT, BSOA, or CRIMINOLOGY before uploading an `.xlsx` workbook to add or update students in bulk. The first worksheet must have `Student ID` and `Full Name` columns. The selected course is assigned to every student, overriding any course values in the workbook. Store student IDs as text if they contain leading zeros.
- Users can edit their own profile and change their password after entering the current password. Admins can create, edit, activate/deactivate, search, filter, paginate, and delete accounts.
- On an event, mark each student **present** or **absent**.
- An absence creates a **sanction**. The owner decides how much the student must pay, can add a note, and mark it **paid** when settled.
- Students sign in to `/student/dashboard` (or `/student-lookup`) with their student ID. New registrations remain pending until an administrator activates them.

## Worksheet implementation note

This repository is implemented with Flask/Python and MySQL, not Laravel. It now includes Flask equivalents for account roles, protected dashboards, pending student approval, profile/password editing, and account management. Many other worksheet requirements are still unimplemented, and this code does not provide the Laravel-specific topic evidence requested by the worksheet.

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
