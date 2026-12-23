from contextlib import closing
from functools import wraps
import logging
from logging.handlers import RotatingFileHandler
import os
import secrets
import sqlite3
from pathlib import Path

from flask import (
    Flask, abort, flash, jsonify, redirect, render_template,
    request, session, url_for
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from camera import CameraManager
from integrations.config_store import get_or_create_csrf_token, load_env_file
from integrations.db_migrations import (
    ensure_data_directories,
    initialize_integration_tables,
    log_activity,
)
from integrations.drawio_integration import ensure_default_diagrams
from integrations.routes import create_se_blueprint
from programming.submission_service import recalculate_student_exam_result
from project_management.task_service import ensure_default_project_and_tasks


# =====================================================
# APPLICATION CONFIGURATION
# =====================================================

load_env_file()

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

BASE_DIR = Path(__file__).resolve().parent
DATA_DIRS = ensure_data_directories()

# Persist a stable secret key in .env / data if none provided so sessions survive restarts
_env_secret = os.environ.get("PROCTORSECURE_SECRET_KEY", "").strip()
if not _env_secret:
    _secret_file = DATA_DIRS["data"] / ".secret_key"
    if _secret_file.exists():
        _env_secret = _secret_file.read_text(encoding="utf-8").strip()
    else:
        _env_secret = secrets.token_hex(32)
        _secret_file.write_text(_env_secret, encoding="utf-8")
app.config["SECRET_KEY"] = _env_secret

PROJECT_TITLE = (
    "ProctorSecure: AI-Driven Examination Surveillance "
    "and Integrity Management System"
)

_custom_db = os.environ.get("PROCTORSECURE_DB_PATH", "").strip()
DATABASE_PATH = Path(_custom_db) if _custom_db else (BASE_DIR / "database" / "proctorsecure.db")

# Configure rotating application log in data/logs/
_log_path = DATA_DIRS["logs"] / "proctorsecure.log"
_file_handler = RotatingFileHandler(str(_log_path), maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
_file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
app.logger.addHandler(_file_handler)
app.logger.setLevel(logging.INFO)


# =====================================================
# DATABASE CONNECTION
# =====================================================

def get_database_connection():
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _persist_alert_to_db(alert_dict):
    try:
        with closing(get_database_connection()) as conn:
            conn.execute("""
                INSERT INTO alerts (event, description, severity, review_status)
                VALUES (?, ?, ?, ?)
            """, (
                alert_dict.get("event", "Surveillance Event")[:120],
                alert_dict.get("description", "")[:500],
                alert_dict.get("severity", "Medium")[:30],
                alert_dict.get("status", "Pending Review")[:40],
            ))
            conn.commit()
    except sqlite3.Error:
        pass


camera_manager = CameraManager()
camera_manager.alert_manager.persist_callback = _persist_alert_to_db


def initialize_exam_table():
    with get_database_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'faculty', 'student')),
                full_name TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS examinations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_name TEXT NOT NULL,
                subject TEXT NOT NULL,
                exam_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                duration INTEGER NOT NULL,
                total_marks INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'Scheduled',
                exam_type TEXT NOT NULL DEFAULT 'MCQ',
                end_time TEXT NOT NULL DEFAULT '',
                instructions TEXT NOT NULL DEFAULT '',
                created_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS exam_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                question_text TEXT NOT NULL,
                option_a TEXT NOT NULL,
                option_b TEXT NOT NULL,
                option_c TEXT NOT NULL,
                option_d TEXT NOT NULL,
                correct_option TEXT NOT NULL,
                marks INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (exam_id) REFERENCES examinations(id)
                    ON DELETE CASCADE
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS exam_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL UNIQUE,
                token TEXT NOT NULL UNIQUE,
                FOREIGN KEY (exam_id) REFERENCES examinations(id)
                    ON DELETE CASCADE
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS exam_submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                student_name TEXT NOT NULL,
                registration_number TEXT NOT NULL,
                marks_obtained INTEGER NOT NULL DEFAULT 0,
                total_marks INTEGER NOT NULL DEFAULT 0,
                submitted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(exam_id, registration_number),
                FOREIGN KEY (exam_id) REFERENCES examinations(id)
                    ON DELETE CASCADE
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS exam_answers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                submission_id INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                selected_option TEXT NOT NULL,
                FOREIGN KEY (submission_id) REFERENCES exam_submissions(id)
                    ON DELETE CASCADE,
                FOREIGN KEY (question_id) REFERENCES exam_questions(id)
                    ON DELETE CASCADE
            )
        """)

        # Ensure a default admin exists if database is brand new
        existing_admin = connection.execute(
            "SELECT id FROM users WHERE role = 'admin' LIMIT 1"
        ).fetchone()
        if existing_admin is None:
            connection.execute(
                "INSERT OR IGNORE INTO users (username, password_hash, role, full_name) VALUES (?, ?, 'admin', ?)",
                ("admin", generate_password_hash("Admin@123"), "ProctorSecure Administrator"),
            )

        connection.commit()


# =====================================================
# LOGIN AND ROLE PROTECTION
# =====================================================

def login_required(route_function):
    @wraps(route_function)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return route_function(*args, **kwargs)
    return wrapper


def role_required(*allowed_roles):
    def decorator(route_function):
        @wraps(route_function)
        @login_required
        def wrapper(*args, **kwargs):
            user_role = session.get("role")
            if user_role not in allowed_roles:
                if user_role == "student":
                    return redirect(url_for("student_dashboard"))
                if user_role == "faculty":
                    return redirect(url_for("faculty_dashboard"))
                if user_role == "admin":
                    return redirect(url_for("dashboard"))
                return redirect(url_for("login"))
            return route_function(*args, **kwargs)
        return wrapper
    return decorator


def _home_redirect_for_role(role: str):
    if role == "admin":
        return redirect(url_for("dashboard"))
    if role == "faculty":
        return redirect(url_for("faculty_dashboard"))
    if role == "student":
        return redirect(url_for("student_dashboard"))
    return redirect(url_for("login"))


# =====================================================
# LOGIN & LOGOUT
# =====================================================

@app.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        role = session.get("role")
        if role in ("admin", "faculty", "student"):
            return _home_redirect_for_role(role)
        session.clear()

    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if not username or not password:
            error = "Please enter your username and password."
        else:
            connection = get_database_connection()
            try:
                user = connection.execute("""
                    SELECT id, username, password_hash, role, full_name
                    FROM users
                    WHERE username = ?
                """, (username,)).fetchone()
            except sqlite3.Error:
                user = None
                error = "Unable to access the user database."
            finally:
                connection.close()

            if error is None:
                if user is not None and check_password_hash(user["password_hash"], password):
                    if user["role"] not in ("admin", "faculty", "student"):
                        error = "This account has an invalid role."
                    else:
                        session.clear()
                        session["user_id"] = user["id"]
                        session["username"] = user["username"]
                        session["role"] = user["role"]
                        session["full_name"] = user["full_name"]
                        app.logger.info("User login: %s (%s)", user["username"], user["role"])
                        log_activity(
                            get_database_connection,
                            user["username"],
                            user["role"],
                            "Auth",
                            "User signed in",
                        )
                        return _home_redirect_for_role(user["role"])
                else:
                    error = "Invalid username or password."

    return render_template(
        "login.html",
        project_title=PROJECT_TITLE,
        error=error
    )


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    uname = session.get("username", "")
    role = session.get("role", "")
    session.clear()
    if uname:
        log_activity(get_database_connection, uname, role, "Auth", "User signed out")
    return redirect(url_for("login"))


@app.route("/")
def home():
    if "user_id" not in session:
        return redirect(url_for("login"))
    role = session.get("role")
    if role in ("admin", "faculty", "student"):
        return _home_redirect_for_role(role)
    session.clear()
    return redirect(url_for("login"))


# =====================================================
# CENTRAL ADMIN DASHBOARD
# =====================================================

@app.route("/admin")
@role_required("admin")
def dashboard():
    from integrations.docker_integration import get_docker_status
    from integrations.github_integration import get_github_config
    from integrations.db_migrations import get_integration_metadata, get_latest_test_run

    connection = get_database_connection()
    try:
        total_students = connection.execute("SELECT COUNT(*) FROM users WHERE role = 'student'").fetchone()[0]
        total_faculty = connection.execute("SELECT COUNT(*) FROM users WHERE role = 'faculty'").fetchone()[0]
        total_examinations = connection.execute("SELECT COUNT(*) FROM examinations").fetchone()[0]
        scheduled_examinations = connection.execute("SELECT COUNT(*) FROM examinations WHERE status = 'Scheduled'").fetchone()[0]
        active_examinations = connection.execute("SELECT COUNT(*) FROM examinations WHERE status = 'Active'").fetchone()[0]
        completed_examinations = connection.execute("SELECT COUNT(*) FROM examinations WHERE status = 'Completed'").fetchone()[0]
        mcq_submissions = connection.execute("SELECT COUNT(*) FROM exam_submissions").fetchone()[0]
        programming_submissions = connection.execute("SELECT COUNT(*) FROM programming_submissions").fetchone()[0]
        total_submissions = mcq_submissions + programming_submissions
        completed_evaluations = connection.execute(
            "SELECT COUNT(*) FROM programming_submissions WHERE evaluation_status = 'Evaluated'"
        ).fetchone()[0] + mcq_submissions
        pending_evaluations = connection.execute(
            "SELECT COUNT(*) FROM programming_submissions WHERE evaluation_status = 'Pending'"
        ).fetchone()[0]

        recent_examinations = connection.execute("""
            SELECT id, exam_name, subject, exam_type, exam_date, status
            FROM examinations
            ORDER BY id DESC
            LIMIT 6
        """).fetchall()

        recent_activities = connection.execute("""
            SELECT actor_username, actor_role, module, action, details, created_at
            FROM activity_logs
            ORDER BY id DESC
            LIMIT 8
        """).fetchall()
        db_status = "Healthy (SQLite)"
    except sqlite3.Error:
        total_students = total_faculty = total_examinations = scheduled_examinations = 0
        active_examinations = completed_examinations = total_submissions = programming_submissions = 0
        completed_evaluations = pending_evaluations = 0
        recent_examinations = []
        recent_activities = []
        db_status = "Error"
    finally:
        connection.close()

    alerts = camera_manager.alert_manager.get_alerts()
    total_alerts = len(alerts)

    meta = get_integration_metadata(get_database_connection)
    gh_cfg = get_github_config()
    github_status = meta.get("github", {}).get("status") if gh_cfg["configured"] else "Not Connected"
    if gh_cfg["configured"] and not github_status:
        github_status = "Configured"

    docker_info = get_docker_status()
    docker_status = (
        "Running" if docker_info["engine_running"]
        else ("CLI Ready (Stopped)" if docker_info["cli_available"] else "Local Mode")
    )

    latest_test = get_latest_test_run(get_database_connection)
    testing_status = (
        f"{latest_test['passed_tests']}/{latest_test['total_tests']} Passed"
        if latest_test else "Not Run"
    )

    return render_template(
        "dashboard.html",
        project_title=PROJECT_TITLE,
        total_students=total_students,
        total_faculty=total_faculty,
        total_examinations=total_examinations,
        scheduled_examinations=scheduled_examinations,
        active_examinations=active_examinations,
        completed_examinations=completed_examinations,
        total_submissions=total_submissions,
        programming_submissions=programming_submissions,
        completed_evaluations=completed_evaluations,
        pending_evaluations=pending_evaluations,
        github_status=github_status,
        docker_status=docker_status,
        db_status=db_status,
        testing_status=testing_status,
        total_alerts=total_alerts,
        recent_examinations=recent_examinations,
        recent_activities=recent_activities,
    )


# =====================================================
# FACULTY DASHBOARD
# =====================================================

@app.route("/faculty")
@role_required("faculty", "admin")
def faculty_dashboard():
    connection = get_database_connection()
    try:
        total_students = connection.execute("SELECT COUNT(*) FROM users WHERE role = 'student'").fetchone()[0]
        total_examinations = connection.execute("SELECT COUNT(*) FROM examinations").fetchone()[0]
        active_examinations = connection.execute("SELECT COUNT(*) FROM examinations WHERE status = 'Active'").fetchone()[0]
        completed_examinations = connection.execute("SELECT COUNT(*) FROM examinations WHERE status = 'Completed'").fetchone()[0]
        mcq_subs = connection.execute("SELECT COUNT(*) FROM exam_submissions").fetchone()[0]
        prog_subs = connection.execute("SELECT COUNT(*) FROM programming_submissions").fetchone()[0]
        pending_evals = connection.execute(
            "SELECT COUNT(*) FROM programming_submissions WHERE evaluation_status = 'Pending'"
        ).fetchone()[0]

        avg_row = connection.execute("""
            SELECT AVG(percentage) FROM examination_results
        """).fetchone()
        avg_marks = round(float(avg_row[0]), 1) if avg_row and avg_row[0] is not None else 0.0
        if avg_marks == 0.0 and mcq_subs > 0:
            avg_sub = connection.execute("""
                SELECT AVG(CASE WHEN total_marks > 0 THEN (marks_obtained * 100.0 / total_marks) ELSE 0 END)
                FROM exam_submissions
            """).fetchone()
            avg_marks = round(float(avg_sub[0]), 1) if avg_sub and avg_sub[0] is not None else 0.0

        recent_examinations = connection.execute("""
            SELECT id, exam_name, subject, exam_type, exam_date, status
            FROM examinations ORDER BY id DESC LIMIT 6
        """).fetchall()

        pending_queue = connection.execute("""
            SELECT ps.id, ps.student_name, ps.registration_number, ps.language,
                   ps.test_passed, ps.test_total, ps.github_status, ps.submitted_at,
                   e.exam_name, pq.title AS question_title
            FROM programming_submissions ps
            JOIN examinations e ON e.id = ps.exam_id
            JOIN programming_questions pq ON pq.id = ps.question_id
            WHERE ps.evaluation_status = 'Pending'
            ORDER BY ps.id DESC LIMIT 6
        """).fetchall()

        recent_activities = connection.execute("""
            SELECT actor_username, module, action, details, created_at
            FROM activity_logs ORDER BY id DESC LIMIT 8
        """).fetchall()
    finally:
        connection.close()

    return render_template(
        "faculty_dashboard.html",
        project_title=PROJECT_TITLE,
        total_students=total_students,
        total_examinations=total_examinations,
        active_examinations=active_examinations,
        completed_examinations=completed_examinations,
        total_submissions=mcq_subs + prog_subs,
        programming_submissions=prog_subs,
        pending_evaluations=pending_evals,
        avg_marks=avg_marks,
        recent_examinations=recent_examinations,
        pending_queue=pending_queue,
        recent_activities=recent_activities,
    )


# =====================================================
# STUDENT MANAGEMENT
# =====================================================

@app.route("/students", methods=["GET", "POST"])
@role_required("admin", "faculty")
def student_management():
    message = None
    error = None

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        registration_number = request.form.get("registration_number", "").strip()
        department = request.form.get("department", "Computer Science").strip() or "Computer Science"
        course = request.form.get("course", "B.E. Computer Science").strip() or "B.E. Computer Science"
        semester = request.form.get("semester", "Semester 1").strip() or "Semester 1"
        email = request.form.get("email", "").strip()

        if not full_name or not username or not password:
            error = "Please fill in all required fields."
        elif len(full_name) > 100:
            error = "Full name must not exceed 100 characters."
        elif len(username) < 3 or len(username) > 50:
            error = "Username must contain 3 to 50 characters."
        elif len(password) < 8:
            error = "Password must contain at least 8 characters."
        elif registration_number and (len(registration_number) < 2 or len(registration_number) > 40):
            error = "Registration number must be 2 to 40 characters."
        else:
            connection = get_database_connection()
            try:
                existing_user = connection.execute(
                    "SELECT id FROM users WHERE username = ?", (username,)
                ).fetchone()

                if existing_user:
                    error = "This username already exists."
                else:
                    if registration_number:
                        existing_reg = connection.execute(
                            "SELECT id FROM students WHERE registration_number = ?",
                            (registration_number,),
                        ).fetchone()
                        if existing_reg:
                            error = "This registration number is already assigned to another student."

                    if error is None:
                        cur = connection.execute("""
                            INSERT INTO users (username, password_hash, role, full_name)
                            VALUES (?, ?, 'student', ?)
                        """, (username, generate_password_hash(password), full_name))
                        new_uid = int(cur.lastrowid)
                        final_reg = registration_number or f"REG-{new_uid:04d}"
                        connection.execute("""
                            INSERT INTO students (
                                user_id, registration_number, department, course, semester, email
                            )
                            VALUES (?, ?, ?, ?, ?, ?)
                        """, (new_uid, final_reg, department[:80], course[:80], semester[:40], email[:120]))
                        connection.commit()
                        log_activity(
                            get_database_connection,
                            session.get("username", "admin"),
                            session.get("role", "admin"),
                            "Student Management",
                            f"Created student {username}",
                            f"Reg: {final_reg}",
                        )
                        return redirect(url_for("student_management", created="1"))
            except sqlite3.Error:
                connection.rollback()
                error = "A database error occurred while creating the account."
            finally:
                connection.close()

    if request.args.get("created") == "1":
        message = "Student account created successfully."

    connection = get_database_connection()
    try:
        students = connection.execute("""
            SELECT u.id, u.username, u.full_name, u.created_at,
                   COALESCE(s.registration_number, 'REG-' || printf('%04d', u.id)) AS registration_number,
                   COALESCE(s.department, 'Computer Science') AS department,
                   COALESCE(s.course, 'Software Engineering') AS course,
                   COALESCE(s.semester, 'Semester 1') AS semester,
                   COALESCE(s.email, '') AS email
            FROM users u
            LEFT JOIN students s ON s.user_id = u.id
            WHERE u.role = 'student'
            ORDER BY u.id DESC
        """).fetchall()
    finally:
        connection.close()

    return render_template(
        "student_management.html",
        project_title=PROJECT_TITLE,
        students=students,
        message=message,
        error=error
    )


@app.route("/students/delete/<int:student_id>", methods=["POST"])
@role_required("admin", "faculty")
def delete_student(student_id):
    connection = get_database_connection()
    try:
        student = connection.execute(
            "SELECT id, username FROM users WHERE id = ? AND role = 'student'",
            (student_id,),
        ).fetchone()
        if student is None:
            abort(404)
        connection.execute("DELETE FROM users WHERE id = ? AND role = 'student'", (student_id,))
        connection.commit()
        log_activity(
            get_database_connection,
            session.get("username", "admin"),
            session.get("role", "admin"),
            "Student Management",
            f"Deleted student {student['username']}",
        )
    except sqlite3.IntegrityError:
        connection.rollback()
        return "This student has related records and cannot be deleted.", 409
    finally:
        connection.close()

    return redirect(url_for("student_management"))


# =====================================================
# FACULTY MANAGEMENT
# =====================================================

@app.route("/faculty-management", methods=["GET", "POST"])
@role_required("admin", "faculty")
def faculty_management():
    message = None
    error = None

    if request.method == "POST":
        if session.get("role") != "admin":
            flash("Only Administrators can add faculty accounts.", "error")
            return redirect(url_for("faculty_management"))

        full_name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        employee_id = request.form.get("employee_id", "").strip()
        department = request.form.get("department", "Computer Science").strip() or "Computer Science"
        designation = request.form.get("designation", "Assistant Professor").strip() or "Assistant Professor"
        email = request.form.get("email", "").strip()

        if not full_name or not username or not password:
            error = "Please fill in full name, username, and password."
        elif len(username) < 3 or len(username) > 50:
            error = "Username must contain 3 to 50 characters."
        elif len(password) < 8:
            error = "Password must contain at least 8 characters."
        else:
            connection = get_database_connection()
            try:
                if connection.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
                    error = "This username already exists."
                elif employee_id and connection.execute(
                    "SELECT id FROM faculty WHERE employee_id = ?", (employee_id,)
                ).fetchone():
                    error = "This Employee ID already exists."
                else:
                    cur = connection.execute("""
                        INSERT INTO users (username, password_hash, role, full_name)
                        VALUES (?, ?, 'faculty', ?)
                    """, (username, generate_password_hash(password), full_name[:100]))
                    uid = int(cur.lastrowid)
                    emp = employee_id or f"FAC-{uid:04d}"
                    connection.execute("""
                        INSERT INTO faculty (user_id, employee_id, department, designation, email)
                        VALUES (?, ?, ?, ?, ?)
                    """, (uid, emp[:40], department[:80], designation[:80], email[:120]))
                    connection.commit()
                    log_activity(
                        get_database_connection,
                        session.get("username", "admin"),
                        "admin",
                        "Faculty Management",
                        f"Created faculty {username}",
                        f"EmpID: {emp}",
                    )
                    return redirect(url_for("faculty_management", created="1"))
            except sqlite3.Error:
                connection.rollback()
                error = "Database error while creating faculty account."
            finally:
                connection.close()

    if request.args.get("created") == "1":
        message = "Faculty account created successfully."

    connection = get_database_connection()
    try:
        faculty_list = connection.execute("""
            SELECT u.id, u.username, u.full_name, u.created_at,
                   COALESCE(f.employee_id, 'FAC-' || printf('%04d', u.id)) AS employee_id,
                   COALESCE(f.department, 'Computer Science') AS department,
                   COALESCE(f.designation, 'Faculty') AS designation,
                   COALESCE(f.email, '') AS email
            FROM users u
            LEFT JOIN faculty f ON f.user_id = u.id
            WHERE u.role = 'faculty'
            ORDER BY u.id DESC
        """).fetchall()
    finally:
        connection.close()

    return render_template(
        "faculty_management.html",
        project_title=PROJECT_TITLE,
        faculty_list=faculty_list,
        message=message,
        error=error,
    )


@app.route("/faculty-management/delete/<int:faculty_id>", methods=["POST"])
@role_required("admin")
def delete_faculty(faculty_id):
    connection = get_database_connection()
    try:
        fac = connection.execute(
            "SELECT id, username FROM users WHERE id = ? AND role = 'faculty'", (faculty_id,)
        ).fetchone()
        if fac is None:
            abort(404)
        connection.execute("DELETE FROM users WHERE id = ? AND role = 'faculty'", (faculty_id,))
        connection.commit()
        log_activity(
            get_database_connection,
            session.get("username", "admin"),
            "admin",
            "Faculty Management",
            f"Deleted faculty {fac['username']}",
        )
    finally:
        connection.close()
    return redirect(url_for("faculty_management"))


# =====================================================
# EXAMINATION MANAGEMENT
# =====================================================

@app.route("/examinations", methods=["GET", "POST"])
@role_required("admin", "faculty")
def examination_management():
    error = None
    message = None

    if request.method == "POST":
        exam_name = request.form.get("exam_name", "").strip()
        subject = request.form.get("subject", "").strip()
        exam_date = request.form.get("exam_date", "").strip()
        start_time = request.form.get("start_time", "").strip()
        end_time = request.form.get("end_time", "").strip()
        exam_type = request.form.get("exam_type", "MCQ").strip()
        instructions = request.form.get("instructions", "").strip()

        if exam_type not in ("MCQ", "Programming", "Mixed"):
            exam_type = "MCQ"

        try:
            duration = int(request.form.get("duration", "0"))
            total_marks = int(request.form.get("total_marks", "0"))
        except ValueError:
            duration = 0
            total_marks = 0

        if not exam_name or not subject or not exam_date or not start_time:
            error = "Please complete all examination fields."
        elif len(exam_name) > 150 or len(subject) > 100:
            error = "The examination name or subject is too long."
        elif duration < 1 or duration > 600:
            error = "Duration must be between 1 and 600 minutes."
        elif total_marks < 1 or total_marks > 10000:
            error = "Total marks must be between 1 and 10000."
        else:
            connection = get_database_connection()
            try:
                cur = connection.execute("""
                    INSERT INTO examinations (
                        exam_name, subject, exam_date, start_time, end_time,
                        duration, total_marks, status, exam_type, instructions, created_by
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'Scheduled', ?, ?, ?)
                """, (
                    exam_name, subject, exam_date, start_time, end_time,
                    duration, total_marks, exam_type, instructions[:2000], session.get("user_id")
                ))
                exam_id = int(cur.lastrowid)
                # Optionally enroll selected students
                for stu_id_raw in request.form.getlist("student_ids"):
                    try:
                        stu_uid = int(stu_id_raw)
                        connection.execute("""
                            INSERT OR IGNORE INTO exam_student_enrollments (exam_id, student_user_id)
                            VALUES (?, ?)
                        """, (exam_id, stu_uid))
                    except ValueError:
                        pass
                connection.commit()
                log_activity(
                    get_database_connection,
                    session.get("username", "admin"),
                    session.get("role", "admin"),
                    "Examination Management",
                    f"Created {exam_type} exam: {exam_name}",
                    f"Subject: {subject}",
                )
                return redirect(url_for("examination_management", created="1"))
            except sqlite3.Error:
                connection.rollback()
                error = "Unable to save the examination."
            finally:
                connection.close()

    if request.args.get("created") == "1":
        message = "Examination created successfully."

    connection = get_database_connection()
    try:
        examinations = connection.execute("""
            SELECT e.*, l.token AS public_token,
                   (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id = e.id) AS mcq_count,
                   (SELECT COUNT(*) FROM programming_questions pq WHERE pq.exam_id = e.id) AS prog_count,
                   (SELECT COUNT(*) FROM exam_student_enrollments ese WHERE ese.exam_id = e.id) AS enrolled_count,
                   (SELECT COUNT(*) FROM exam_submissions es WHERE es.exam_id = e.id) AS mcq_sub_count,
                   (SELECT COUNT(DISTINCT registration_number) FROM programming_submissions ps WHERE ps.exam_id = e.id) AS prog_sub_count
            FROM examinations e
            LEFT JOIN exam_links l ON e.id = l.exam_id
            ORDER BY e.exam_date DESC, e.start_time DESC, e.id DESC
        """).fetchall()

        all_students = connection.execute("""
            SELECT u.id, u.full_name, u.username,
                   COALESCE(s.registration_number, 'REG-' || printf('%04d', u.id)) AS registration_number
            FROM users u
            LEFT JOIN students s ON s.user_id = u.id
            WHERE u.role = 'student'
            ORDER BY u.full_name ASC
        """).fetchall()
    finally:
        connection.close()

    return render_template(
        "exam_management.html",
        project_title=PROJECT_TITLE,
        examinations=examinations,
        all_students=all_students,
        message=message,
        error=error
    )


@app.route("/examinations/<int:exam_id>/students", methods=["GET", "POST"])
@role_required("admin", "faculty")
def exam_students_enrollment(exam_id):
    connection = get_database_connection()
    try:
        examination = connection.execute("SELECT * FROM examinations WHERE id = ?", (exam_id,)).fetchone()
        if examination is None:
            abort(404)

        if request.method == "POST":
            action = request.form.get("action", "enroll")
            if action == "enroll":
                for raw_id in request.form.getlist("student_ids"):
                    try:
                        connection.execute("""
                            INSERT OR IGNORE INTO exam_student_enrollments (exam_id, student_user_id)
                            VALUES (?, ?)
                        """, (exam_id, int(raw_id)))
                    except ValueError:
                        pass
                connection.commit()
                flash("Selected students enrolled in examination.", "success")
            elif action == "remove":
                try:
                    uid = int(request.form.get("student_user_id", "0"))
                    connection.execute("""
                        DELETE FROM exam_student_enrollments
                        WHERE exam_id = ? AND student_user_id = ?
                    """, (exam_id, uid))
                    connection.commit()
                    flash("Student removed from examination roster.", "success")
                except ValueError:
                    pass
            return redirect(url_for("exam_students_enrollment", exam_id=exam_id))

        enrolled = connection.execute("""
            SELECT u.id, u.full_name, u.username, ese.enrolled_at,
                   COALESCE(s.registration_number, 'REG-' || printf('%04d', u.id)) AS registration_number,
                   COALESCE(s.department, 'Computer Science') AS department
            FROM exam_student_enrollments ese
            JOIN users u ON u.id = ese.student_user_id
            LEFT JOIN students s ON s.user_id = u.id
            WHERE ese.exam_id = ?
            ORDER BY u.full_name ASC
        """, (exam_id,)).fetchall()

        available = connection.execute("""
            SELECT u.id, u.full_name, u.username,
                   COALESCE(s.registration_number, 'REG-' || printf('%04d', u.id)) AS registration_number
            FROM users u
            LEFT JOIN students s ON s.user_id = u.id
            WHERE u.role = 'student'
              AND u.id NOT IN (SELECT student_user_id FROM exam_student_enrollments WHERE exam_id = ?)
            ORDER BY u.full_name ASC
        """, (exam_id,)).fetchall()
    finally:
        connection.close()

    return render_template(
        "exam_students.html",
        project_title=PROJECT_TITLE,
        examination=examination,
        enrolled=enrolled,
        available=available,
    )


@app.route("/examinations/edit/<int:exam_id>", methods=["GET", "POST"])
@role_required("admin", "faculty")
def edit_examination(exam_id):
    connection = get_database_connection()
    try:
        examination = connection.execute("SELECT * FROM examinations WHERE id = ?", (exam_id,)).fetchone()
        if examination is None:
            abort(404)
        if examination["status"] != "Scheduled":
            return "Only scheduled examinations can be edited.", 409

        error = None
        if request.method == "POST":
            exam_name = request.form.get("exam_name", "").strip()
            subject = request.form.get("subject", "").strip()
            exam_date = request.form.get("exam_date", "").strip()
            start_time = request.form.get("start_time", "").strip()
            end_time = request.form.get("end_time", "").strip()
            exam_type = request.form.get("exam_type", examination["exam_type"] or "MCQ").strip()
            instructions = request.form.get("instructions", "").strip()
            if exam_type not in ("MCQ", "Programming", "Mixed"):
                exam_type = "MCQ"

            try:
                duration = int(request.form.get("duration", "0"))
                total_marks = int(request.form.get("total_marks", "0"))
            except ValueError:
                duration = 0
                total_marks = 0

            if not all([exam_name, subject, exam_date, start_time]):
                error = "Please complete all examination fields."
            elif len(exam_name) > 150 or len(subject) > 100:
                error = "The examination name or subject is too long."
            elif not (1 <= duration <= 600):
                error = "Duration must be between 1 and 600 minutes."
            elif not (1 <= total_marks <= 10000):
                error = "Total marks must be between 1 and 10000."
            else:
                connection.execute("""
                    UPDATE examinations
                    SET exam_name = ?, subject = ?, exam_date = ?, start_time = ?,
                        end_time = ?, duration = ?, total_marks = ?, exam_type = ?, instructions = ?
                    WHERE id = ? AND status = 'Scheduled'
                """, (
                    exam_name, subject, exam_date, start_time, end_time,
                    duration, total_marks, exam_type, instructions[:2000], exam_id
                ))
                connection.commit()
                return redirect(url_for("examination_management"))

        return render_template(
            "exam_edit.html",
            project_title=PROJECT_TITLE,
            examination=examination,
            error=error
        )
    finally:
        connection.close()


@app.route("/examinations/start/<int:exam_id>", methods=["POST"])
@role_required("admin", "faculty")
def start_examination(exam_id):
    connection = get_database_connection()
    try:
        examination = connection.execute("SELECT status FROM examinations WHERE id = ?", (exam_id,)).fetchone()
        if examination is None:
            abort(404)
        if examination["status"] != "Scheduled":
            return "This examination is not scheduled.", 409

        mcq_count = connection.execute(
            "SELECT COUNT(*) FROM exam_questions WHERE exam_id = ?", (exam_id,)
        ).fetchone()[0]
        prog_count = connection.execute(
            "SELECT COUNT(*) FROM programming_questions WHERE exam_id = ?", (exam_id,)
        ).fetchone()[0]

        if mcq_count + prog_count == 0:
            return (
                "Add at least one MCQ or programming question before starting the examination. "
                "Return to Examination Management and add questions.",
                400,
            )

        token = secrets.token_urlsafe(24)
        connection.execute("INSERT OR IGNORE INTO exam_links (exam_id, token) VALUES (?, ?)", (exam_id, token))
        connection.execute("UPDATE examinations SET status = 'Active' WHERE id = ? AND status = 'Scheduled'", (exam_id,))
        connection.commit()
        log_activity(
            get_database_connection,
            session.get("username", "admin"),
            session.get("role", "admin"),
            "Examination Management",
            f"Started examination #{exam_id}",
        )
    except sqlite3.Error:
        connection.rollback()
        return "Unable to start the examination.", 500
    finally:
        connection.close()

    return redirect(url_for("examination_management"))


@app.route("/examinations/end/<int:exam_id>", methods=["POST"])
@role_required("admin", "faculty")
def end_examination(exam_id):
    connection = get_database_connection()
    try:
        cursor = connection.execute(
            "UPDATE examinations SET status = 'Completed' WHERE id = ? AND status = 'Active'",
            (exam_id,),
        )
        connection.commit()
        if cursor.rowcount == 0:
            return "Examination not found or is not active.", 409
    finally:
        connection.close()
    return redirect(url_for("examination_management"))


@app.route("/examinations/delete/<int:exam_id>", methods=["POST"])
@role_required("admin", "faculty")
def delete_examination(exam_id):
    connection = get_database_connection()
    try:
        cursor = connection.execute(
            "DELETE FROM examinations WHERE id = ? AND status = 'Scheduled'",
            (exam_id,),
        )
        connection.commit()
        if cursor.rowcount == 0:
            return "Only scheduled examinations can be deleted.", 409
    finally:
        connection.close()
    return redirect(url_for("examination_management"))


@app.route("/examinations/delete-all", methods=["POST"])
@role_required("admin")
def delete_all_examinations():
    connection = get_database_connection()
    try:
        connection.execute("DELETE FROM examinations")
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        return "Unable to delete examination records.", 500
    finally:
        connection.close()
    return redirect(url_for("examination_management"))


# =====================================================
# COMPLETE STUDENT DASHBOARD
# =====================================================

@app.route("/student")
@role_required("student")
def student_dashboard():
    uid = session.get("user_id")
    username = session.get("username", "")
    connection = get_database_connection()
    try:
        profile = connection.execute("""
            SELECT u.id, u.username, u.full_name,
                   COALESCE(s.registration_number, 'REG-' || printf('%04d', u.id)) AS registration_number,
                   COALESCE(s.department, 'Computer Science') AS department,
                   COALESCE(s.course, 'Software Engineering') AS course,
                   COALESCE(s.semester, 'Semester 1') AS semester,
                   COALESCE(s.email, '') AS email
            FROM users u
            LEFT JOIN students s ON s.user_id = u.id
            WHERE u.id = ?
        """, (uid,)).fetchone()
        reg_no = profile["registration_number"] if profile else username

        examinations = connection.execute("""
            SELECT e.*, l.token AS public_token,
                   (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id = e.id) AS mcq_count,
                   (SELECT COUNT(*) FROM programming_questions pq WHERE pq.exam_id = e.id) AS prog_count
            FROM examinations e
            LEFT JOIN exam_links l ON l.exam_id = e.id
            ORDER BY e.exam_date DESC, e.start_time DESC, e.id DESC
        """).fetchall()

        mcq_submissions = connection.execute("""
            SELECT es.*, e.exam_name, e.subject
            FROM exam_submissions es
            JOIN examinations e ON e.id = es.exam_id
            WHERE es.registration_number = ? OR es.registration_number = ?
            ORDER BY es.submitted_at DESC
        """, (reg_no, username)).fetchall()

        prog_submissions = connection.execute("""
            SELECT ps.*, e.exam_name, pq.title AS question_title
            FROM programming_submissions ps
            JOIN examinations e ON e.id = ps.exam_id
            JOIN programming_questions pq ON pq.id = ps.question_id
            WHERE ps.student_user_id = ? OR ps.registration_number = ? OR ps.registration_number = ?
            ORDER BY ps.id DESC
        """, (uid, reg_no, username)).fetchall()

        released_results = connection.execute("""
            SELECT r.*, e.exam_name, e.subject
            FROM examination_results r
            JOIN examinations e ON e.id = r.exam_id
            WHERE r.released_to_student = 1
              AND (r.student_user_id = ? OR r.registration_number = ? OR r.registration_number = ?)
            ORDER BY r.evaluated_at DESC
        """, (uid, reg_no, username)).fetchall()
    finally:
        connection.close()

    submitted_exam_ids = {s["exam_id"] for s in mcq_submissions} | {p["exam_id"] for p in prog_submissions}
    available_exams = [e for e in examinations if e["status"] == "Active"]
    programming_exams = [e for e in examinations if e["status"] == "Active" and (e["prog_count"] > 0 or e["exam_type"] in ("Programming", "Mixed"))]
    completed_exams = [e for e in examinations if e["id"] in submitted_exam_ids or e["status"] == "Completed"]
    pending_exams = [e for e in available_exams if e["id"] not in submitted_exam_ids]

    avg_pct = 0.0
    if released_results:
        avg_pct = round(sum(float(r["percentage"]) for r in released_results) / len(released_results), 1)
    elif mcq_submissions:
        pcts = [(s["marks_obtained"] / s["total_marks"] * 100.0) if s["total_marks"] else 0.0 for s in mcq_submissions]
        avg_pct = round(sum(pcts) / len(pcts), 1)

    return render_template(
        "student_dashboard.html",
        project_title=PROJECT_TITLE,
        student_name=session.get("full_name"),
        profile=profile,
        examinations=examinations,
        available_exams=available_exams,
        programming_exams=programming_exams,
        completed_exams=completed_exams,
        pending_exams=pending_exams,
        mcq_submissions=mcq_submissions,
        prog_submissions=prog_submissions,
        released_results=released_results,
        submitted_exam_ids=submitted_exam_ids,
        avg_pct=avg_pct,
    )


# =====================================================
# STUDENT EXAMINATION ROOM & PUBLIC LINK
# =====================================================

@app.route("/examination/<int:exam_id>")
@role_required("student")
def examination_room(exam_id):
    connection = get_database_connection()
    try:
        exam = connection.execute("SELECT id, exam_type, status FROM examinations WHERE id = ?", (exam_id,)).fetchone()
        if exam is None:
            abort(404)
        if exam["status"] != "Active":
            return "The administrator has not started this examination yet.", 403
        link = connection.execute("SELECT token FROM exam_links WHERE exam_id = ?", (exam_id,)).fetchone()
        mcq_count = connection.execute("SELECT COUNT(*) FROM exam_questions WHERE exam_id = ?", (exam_id,)).fetchone()[0]
        prog_count = connection.execute("SELECT COUNT(*) FROM programming_questions WHERE exam_id = ?", (exam_id,)).fetchone()[0]
    finally:
        connection.close()

    if mcq_count == 0 and prog_count > 0:
        return redirect(url_for("se_hub.programming_take_exam", exam_id=exam_id))
    if link is None:
        return "The administrator has not started this examination yet.", 403
    return redirect(url_for("public_exam", token=link["token"]))


@app.route("/examinations/questions/<int:exam_id>", methods=["GET", "POST"])
@role_required("admin", "faculty")
def manage_exam_questions(exam_id):
    connection = get_database_connection()
    try:
        examination = connection.execute("SELECT * FROM examinations WHERE id = ?", (exam_id,)).fetchone()
        if examination is None:
            abort(404)

        error = None
        message = None

        if request.method == "POST":
            question_text = request.form.get("question_text", "").strip()
            option_a = request.form.get("option_a", "").strip()
            option_b = request.form.get("option_b", "").strip()
            option_c = request.form.get("option_c", "").strip()
            option_d = request.form.get("option_d", "").strip()
            correct_option = request.form.get("correct_option", "").strip().upper()

            try:
                marks = int(request.form.get("marks", "1"))
            except ValueError:
                marks = 0

            if examination["status"] != "Scheduled":
                error = "Questions can only be added before the exam starts."
            elif not all([question_text, option_a, option_b, option_c, option_d]):
                error = "Please fill in the question and all four options."
            elif correct_option not in ("A", "B", "C", "D"):
                error = "Please select the correct option."
            elif marks < 1 or marks > 1000:
                error = "Marks must be between 1 and 1000."
            else:
                connection.execute("""
                    INSERT INTO exam_questions (
                        exam_id, question_text,
                        option_a, option_b, option_c, option_d,
                        correct_option, marks
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (exam_id, question_text, option_a, option_b, option_c, option_d, correct_option, marks))
                connection.commit()
                message = "Question added successfully."

        questions = connection.execute("""
            SELECT id, question_text, option_a, option_b, option_c, option_d, marks
            FROM exam_questions
            WHERE exam_id = ?
            ORDER BY id
        """, (exam_id,)).fetchall()

        prog_questions = connection.execute("""
            SELECT id, title, supported_languages, marks
            FROM programming_questions
            WHERE exam_id = ?
            ORDER BY id
        """, (exam_id,)).fetchall()

        return render_template(
            "exam_questions.html",
            project_title=PROJECT_TITLE,
            examination=examination,
            questions=questions,
            prog_questions=prog_questions,
            error=error,
            message=message
        )
    finally:
        connection.close()


@app.route("/take-exam/<token>", methods=["GET", "POST"])
def public_exam(token):
    connection = get_database_connection()
    try:
        examination = connection.execute("""
            SELECT e.*
            FROM examinations e
            JOIN exam_links l ON l.exam_id = e.id
            WHERE l.token = ?
        """, (token,)).fetchone()

        if examination is None:
            abort(404)

        if examination["status"] != "Active":
            return "This examination is not currently active.", 403

        questions = connection.execute("""
            SELECT id, question_text, option_a, option_b, option_c, option_d, marks
            FROM exam_questions
            WHERE exam_id = ?
            ORDER BY id
        """, (examination["id"],)).fetchall()

        prog_questions = connection.execute("""
            SELECT id, title, marks
            FROM programming_questions
            WHERE exam_id = ?
            ORDER BY id
        """, (examination["id"],)).fetchall()

        # Pre-fill details when a logged-in student opens the exam
        default_name = ""
        default_reg = ""
        logged_uid = session.get("user_id") if session.get("role") == "student" else None
        if logged_uid:
            stu = connection.execute(
                "SELECT registration_number FROM students WHERE user_id = ?", (logged_uid,)
            ).fetchone()
            default_name = session.get("full_name", "")
            default_reg = stu["registration_number"] if stu else session.get("username", "")

        error = None
        if request.method == "POST":
            student_name = request.form.get("student_name", "").strip()
            registration_number = request.form.get("registration_number", "").strip()

            if not student_name or not registration_number:
                error = "Enter your name and registration number."
            elif len(student_name) > 100 or len(registration_number) > 50:
                error = "Name or registration number is too long."
            else:
                existing = connection.execute("""
                    SELECT id FROM exam_submissions
                    WHERE exam_id = ? AND registration_number = ?
                """, (examination["id"], registration_number)).fetchone()

                if existing:
                    error = "You have already submitted this examination."
                else:
                    score = 0
                    total_marks = 0
                    selected_answers = []

                    for question in questions:
                        total_marks += question["marks"]
                        selected = request.form.get("question_" + str(question["id"]), "").strip().upper()
                        if selected not in ("A", "B", "C", "D"):
                            selected = ""

                        correct = connection.execute("""
                            SELECT correct_option
                            FROM exam_questions
                            WHERE id = ? AND exam_id = ?
                        """, (question["id"], examination["id"])).fetchone()

                        if correct and selected == correct["correct_option"]:
                            score += question["marks"]
                        if selected:
                            selected_answers.append((question["id"], selected))

                    try:
                        cursor = connection.execute("""
                            INSERT INTO exam_submissions (
                                exam_id, student_name, registration_number,
                                marks_obtained, total_marks
                            )
                            VALUES (?, ?, ?, ?, ?)
                        """, (examination["id"], student_name, registration_number, score, total_marks))
                        submission_id = cursor.lastrowid

                        for question_id, selected in selected_answers:
                            connection.execute("""
                                INSERT INTO exam_answers (submission_id, question_id, selected_option)
                                VALUES (?, ?, ?)
                            """, (submission_id, question_id, selected))

                        recalculate_student_exam_result(
                            connection, examination["id"], registration_number, student_name, logged_uid
                        )
                        connection.commit()

                        log_activity(
                            get_database_connection,
                            registration_number,
                            "student",
                            "Examination",
                            f"Submitted MCQ exam #{examination['id']}",
                            f"Score: {score}/{total_marks}",
                        )
                        return render_template(
                            "exam_submitted.html",
                            project_title=PROJECT_TITLE,
                            student_name=student_name,
                            examination=examination,
                            score=score,
                            total_marks=total_marks,
                            has_programming=len(prog_questions) > 0,
                        )
                    except sqlite3.IntegrityError:
                        connection.rollback()
                        error = "You have already submitted this examination."

        return render_template(
            "examination_room.html",
            project_title=PROJECT_TITLE,
            examination=examination,
            questions=questions,
            prog_questions=prog_questions,
            token=token,
            default_name=default_name,
            default_reg=default_reg,
            error=error
        )
    finally:
        connection.close()


# =====================================================
# EXAMINATION RESULTS (PER EXAM & UNIFIED)
# =====================================================

@app.route("/examinations/results/<int:exam_id>")
@role_required("admin", "faculty")
def examination_results(exam_id):
    connection = get_database_connection()
    try:
        examination = connection.execute("SELECT * FROM examinations WHERE id = ?", (exam_id,)).fetchone()
        if examination is None:
            abort(404)

        submissions = connection.execute("""
            SELECT * FROM exam_submissions
            WHERE exam_id = ?
            ORDER BY submitted_at DESC
        """, (exam_id,)).fetchall()

        prog_submissions = connection.execute("""
            SELECT ps.*, pq.title AS question_title
            FROM programming_submissions ps
            JOIN programming_questions pq ON pq.id = ps.question_id
            WHERE ps.exam_id = ?
            ORDER BY ps.id DESC
        """, (exam_id,)).fetchall()

        unified_results = connection.execute("""
            SELECT * FROM examination_results
            WHERE exam_id = ?
            ORDER BY evaluated_at DESC
        """, (exam_id,)).fetchall()

        return render_template(
            "exam_results.html",
            project_title=PROJECT_TITLE,
            examination=examination,
            submissions=submissions,
            prog_submissions=prog_submissions,
            unified_results=unified_results,
        )
    finally:
        connection.close()


# =====================================================
# LIVE SURVEILLANCE & CAMERA API
# =====================================================

@app.route("/surveillance")
@role_required("admin", "faculty")
def surveillance():
    return render_template(
        "surveillance.html",
        project_title=PROJECT_TITLE
    )


@app.route("/health")
def health():
    db_ok = False
    try:
        with closing(get_database_connection()) as conn:
            conn.execute("SELECT 1").fetchone()
            db_ok = True
    except sqlite3.Error:
        db_ok = False

    return jsonify({
        "status": "running",
        "database": "connected" if db_ok else "error",
        "application": PROJECT_TITLE
    })


@app.route("/camera/start", methods=["POST"])
@role_required("admin", "faculty")
def start_camera():
    if camera_manager.start_camera():
        return jsonify({
            "status": "success",
            "message": "Camera started successfully"
        })
    return jsonify({
        "status": "error",
        "message": "Unable to access the webcam"
    }), 500


@app.route("/camera/frame")
@role_required("admin", "faculty")
def camera_frame():
    result = camera_manager.get_frame()
    if result is None:
        return jsonify({
            "status": "error",
            "message": "No camera frame available"
        }), 503

    return jsonify({
        "status": "success",
        "frame": result["image"],
        "face_count": result["face_count"],
        "analysis_status": result["status"]
    })


@app.route("/camera/stop", methods=["POST"])
@role_required("admin", "faculty")
def stop_camera():
    camera_manager.stop_camera()
    return jsonify({
        "status": "success",
        "message": "Camera stopped successfully"
    })


# =====================================================
# ALERT MANAGEMENT
# =====================================================

@app.route("/alerts")
@role_required("admin", "faculty")
def alerts_page():
    with closing(get_database_connection()) as conn:
        db_alerts = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT 100").fetchall()
    return render_template(
        "alerts.html",
        project_title=PROJECT_TITLE,
        alerts=camera_manager.alert_manager.get_alerts(),
        db_alerts=db_alerts,
    )


@app.route("/api/alerts")
@role_required("admin", "faculty")
def get_alert_history():
    return jsonify(camera_manager.alert_manager.get_alerts())


@app.route("/api/alerts/clear", methods=["POST"])
@role_required("admin", "faculty")
def clear_alert_history():
    camera_manager.alert_manager.clear_alerts()
    with closing(get_database_connection()) as conn:
        conn.execute("DELETE FROM alerts")
        conn.commit()
    return jsonify({
        "status": "success",
        "message": "Alert history deleted successfully"
    })


@app.route("/alerts/review/<int:alert_id>", methods=["POST"])
@role_required("admin", "faculty")
def review_db_alert(alert_id):
    new_status = request.form.get("review_status", "Reviewed").strip()
    if new_status not in ("Pending Review", "Reviewed", "Escalated", "Dismissed"):
        new_status = "Reviewed"
    with closing(get_database_connection()) as conn:
        conn.execute("""
            UPDATE alerts SET review_status = ?, reviewed_by = ? WHERE id = ?
        """, (new_status, session.get("username", "admin"), alert_id))
        conn.commit()
    return redirect(url_for("alerts_page"))


# =====================================================
# INTEGRATED SE MODULES & BLUEPRINT
# =====================================================

@app.context_processor
def inject_se_csrf_token():
    return {"csrf_token": get_or_create_csrf_token()}


app.register_blueprint(
    create_se_blueprint(get_database_connection, role_required, PROJECT_TITLE, lambda: DATABASE_PATH)
)


# =====================================================
# START APPLICATION
# =====================================================

initialize_exam_table()
initialize_integration_tables(get_database_connection)
ensure_default_diagrams(get_database_connection)
ensure_default_project_and_tasks(get_database_connection)

if __name__ == "__main__":
    host = os.environ.get("FLASK_HOST", "127.0.0.1")
    port = int(os.environ.get("FLASK_PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"

    print("Starting ProctorSecure...")
    print(f"Login: http://{host}:{port}/login")
    print(f"Admin Dashboard: http://{host}:{port}/admin")
    print(f"Faculty Dashboard: http://{host}:{port}/faculty")
    print(f"Student Dashboard: http://{host}:{port}/student")
    print(f"Programming Exams: http://{host}:{port}/programming")
    print(f"Project Management: http://{host}:{port}/projects")

    app.run(host=host, port=port, debug=debug, use_reloader=False)
