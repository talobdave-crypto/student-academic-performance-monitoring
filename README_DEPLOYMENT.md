# Student Academic Performance Monitoring System — Web Version

## Local run on Windows
1. Install Python 3.10 or newer from https://www.python.org/downloads/ (select **Add Python to PATH**).
2. Extract this folder.
3. Open the folder in File Explorer, click the address bar, type `cmd`, and press Enter.
4. Run `py -m venv .venv`
5. Run `.venv\\Scripts\\activate`
6. Run `py -m pip install -r requirements.txt`
7. Run `py -m streamlit run app.py`
8. Open the local address printed in the terminal (usually `http://localhost:8501`).

Without `DATABASE_URL`, the app uses a local SQLite database named `student_monitor_local.db` in this folder.

## Deploy online with persistent data
1. Create a GitHub account and a new repository. Upload `app.py`, `requirements.txt`, and this README. Do not upload a database file, passwords, or `.streamlit/secrets.toml`.
2. Create a PostgreSQL database. Supabase is one option: https://supabase.com/ . Create a project and copy its PostgreSQL connection string from the database connection settings. Use the provider's recommended connection method/string.
3. In Streamlit Community Cloud, sign in with GitHub: https://share.streamlit.io/ . Choose **Create app**, select the repository, branch, and `app.py` as the main file.
4. Open the app's **Settings → Secrets** and add the connection string:

```toml
DATABASE_URL = "postgresql://postgres:YOUR_PASSWORD@YOUR_HOST:5432/postgres?sslmode=require"
```

Replace the example values with the real connection string from your database provider. Keep this secret private. Never commit it to GitHub or send it in chat.
5. Save the secret and let Streamlit deploy. Open the generated website URL and test account creation, login, adding a subject, saving subject-specific grading components, assessment scores, attendance, and report downloads.

The app creates its tables automatically on first startup. It accepts `postgresql://` and `postgres://` URLs and uses psycopg 3. Do not use the temporary local SQLite database for the hosted multi-user site; hosted local files may not be durable.

## Subject-specific grading
Each subject can have its own grading components and weights. In the Subjects page, add components such as Quizzes, Activities, Laboratory, Attendance, Midterm Exam, Assignments, or Final Project. Component weights must add up to exactly 100%. In the Grades page, enter every scored item—including individual assignments and projects—under its appropriate component. The component percentage is calculated from total points earned divided by total possible points, then multiplied by that component's weight.

If a component is named exactly `Attendance`, `Class Attendance`, or `Attendance Rate`, its percentage is calculated automatically from the Attendance page (classes attended / total classes). Every configured component needs at least one recorded score or attendance record before the final grade is displayed. There is no separate Assignments page; assignment work is recorded in Grades as an assessment under the chosen grading component.

Example grading setup for one subject: Quizzes 20%, Activities 20%, Midterm Exam 25%, Assignments 15%, Final Exam 20%. Another subject can use completely different components and weights.

## Accounts and privacy
Each person creates their own account. A logged-in user can view and edit only their own subjects and records. Share the website URL with your instructor/classmates; each person registers separately. This version does not include an instructor/admin dashboard to inspect every student's records.

Passwords are stored as salted PBKDF2-SHA256 hashes, not plaintext. The app validates blank/nonnumeric/non-finite/out-of-range scores, whole-number attendance, attendance greater than total classes, blank names, duplicate subjects/usernames/components/assessments, component weights above 100%, component weights that do not total 100%, and scores greater than maximum scores.

## Important limitations
- Use PostgreSQL for the hosted version. Streamlit Community Cloud's local filesystem should not be treated as permanent storage.
- Keep the database URL private and rotate it if accidentally exposed.
- This is a student project, not a certified production student-records platform. Do not upload real sensitive student records without your school's approval and an appropriate privacy/security review.
- A hosting provider, internet connection, or database outage can still make a website temporarily unavailable. The app catches common input and database errors, but no software can guarantee zero errors in every environment.
