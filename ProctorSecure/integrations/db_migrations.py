"""Safe SQLite migrations and persistence helpers for ProctorSecure."""

from contextlib import closing
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from integrations.config_store import sanitize_error_message

BASE_DIR = Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    custom = os.environ.get("PROCTORSECURE_DATA_DIR", "").strip()
    return Path(custom) if custom else (BASE_DIR / "data")


def ensure_data_directories() -> Dict[str, Path]:
    data_dir = get_data_dir()
    dirs = {
        "data": data_dir,
        "submissions": data_dir / "submissions",
        "examination_results": data_dir / "examination_results",
        "reports": data_dir / "reports",
        "logs": data_dir / "logs",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return dirs


def _column_names(connection: sqlite3.Connection, table_name: str) -> set:
    rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row[1] for row in rows}


def _ensure_users_supports_faculty(connection: sqlite3.Connection) -> None:
    """Safely migrate users table CHECK constraint to allow ('admin', 'faculty', 'student')."""
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if row is None:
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
        return

    table_sql = (row[0] or "").lower()
    if "'faculty'" in table_sql:
        return

    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        connection.execute("""
            CREATE TABLE users_migrated (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'faculty', 'student')),
                full_name TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("""
            INSERT INTO users_migrated (id, username, password_hash, role, full_name, created_at)
            SELECT id, username, password_hash, role, full_name, created_at FROM users
        """)
        connection.execute("DROP TABLE users")
        connection.execute("ALTER TABLE users_migrated RENAME TO users")
    finally:
        connection.execute("PRAGMA foreign_keys = ON")


def initialize_integration_tables(get_conn: Callable[[], sqlite3.Connection]) -> None:
    """Create and safely migrate all ProctorSecure tables without removing existing data."""
    ensure_data_directories()

    with closing(get_conn()) as connection:
        _ensure_users_supports_faculty(connection)

        # Extend examinations safely with smart exam fields
        exam_cols = _column_names(connection, "examinations")
        if "exam_type" not in exam_cols:
            connection.execute(
                "ALTER TABLE examinations ADD COLUMN exam_type TEXT NOT NULL DEFAULT 'MCQ'"
            )
        if "end_time" not in exam_cols:
            connection.execute(
                "ALTER TABLE examinations ADD COLUMN end_time TEXT NOT NULL DEFAULT ''"
            )
        if "instructions" not in exam_cols:
            connection.execute(
                "ALTER TABLE examinations ADD COLUMN instructions TEXT NOT NULL DEFAULT ''"
            )
        if "created_by" not in exam_cols:
            connection.execute(
                "ALTER TABLE examinations ADD COLUMN created_by INTEGER"
            )

        # Student profiles linked to users
        connection.execute("""
            CREATE TABLE IF NOT EXISTS students (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER UNIQUE NOT NULL,
                registration_number TEXT UNIQUE NOT NULL,
                department TEXT NOT NULL DEFAULT 'Computer Science',
                course TEXT NOT NULL DEFAULT 'B.E. Computer Science',
                semester TEXT NOT NULL DEFAULT 'Semester 1',
                email TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # Backfill existing student users into students table safely
        existing_students = connection.execute(
            "SELECT id, username FROM users WHERE role = 'student'"
        ).fetchall()
        for stu in existing_students:
            uid = stu[0] if not isinstance(stu, sqlite3.Row) else stu["id"]
            uname = stu[1] if not isinstance(stu, sqlite3.Row) else stu["username"]
            exists_row = connection.execute(
                "SELECT id FROM students WHERE user_id = ?", (uid,)
            ).fetchone()
            if exists_row is None:
                reg = f"REG-{uid:04d}"
                taken = connection.execute(
                    "SELECT id FROM students WHERE registration_number = ?", (reg,)
                ).fetchone()
                if taken is not None:
                    reg = f"REG-{uid:04d}-{uname[:10]}"
                connection.execute("""
                    INSERT INTO students (user_id, registration_number, department, course, email)
                    VALUES (?, ?, 'Computer Science', 'Software Engineering', ?)
                """, (uid, reg, uname if "@" in uname else ""))

        # Faculty profiles linked to users
        connection.execute("""
            CREATE TABLE IF NOT EXISTS faculty (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER UNIQUE NOT NULL,
                employee_id TEXT UNIQUE NOT NULL,
                department TEXT NOT NULL DEFAULT 'Computer Science',
                designation TEXT NOT NULL DEFAULT 'Assistant Professor',
                email TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # Examination student enrollments
        connection.execute("""
            CREATE TABLE IF NOT EXISTS exam_student_enrollments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                student_user_id INTEGER NOT NULL,
                enrolled_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(exam_id, student_user_id),
                FOREIGN KEY (exam_id) REFERENCES examinations(id) ON DELETE CASCADE,
                FOREIGN KEY (student_user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # Programming questions & test cases
        connection.execute("""
            CREATE TABLE IF NOT EXISTS programming_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                problem_statement TEXT NOT NULL,
                input_format TEXT NOT NULL DEFAULT '',
                output_format TEXT NOT NULL DEFAULT '',
                constraints_text TEXT NOT NULL DEFAULT '',
                sample_test_cases_json TEXT NOT NULL DEFAULT '[]',
                hidden_test_cases_json TEXT NOT NULL DEFAULT '[]',
                supported_languages TEXT NOT NULL DEFAULT 'python,java',
                starter_code_python TEXT NOT NULL DEFAULT '',
                starter_code_java TEXT NOT NULL DEFAULT '',
                marks INTEGER NOT NULL DEFAULT 10,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (exam_id) REFERENCES examinations(id) ON DELETE CASCADE
            )
        """)

        # Programming submissions
        connection.execute("""
            CREATE TABLE IF NOT EXISTS programming_submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                question_id INTEGER NOT NULL,
                student_user_id INTEGER,
                student_name TEXT NOT NULL,
                registration_number TEXT NOT NULL,
                language TEXT NOT NULL,
                source_code TEXT NOT NULL,
                local_file_path TEXT NOT NULL DEFAULT '',
                github_repo TEXT NOT NULL DEFAULT '',
                github_path TEXT NOT NULL DEFAULT '',
                github_commit_sha TEXT NOT NULL DEFAULT '',
                github_commit_url TEXT NOT NULL DEFAULT '',
                github_status TEXT NOT NULL DEFAULT 'Local Only',
                test_passed INTEGER NOT NULL DEFAULT 0,
                test_total INTEGER NOT NULL DEFAULT 0,
                marks_obtained INTEGER NOT NULL DEFAULT 0,
                max_marks INTEGER NOT NULL DEFAULT 10,
                evaluation_status TEXT NOT NULL DEFAULT 'Pending',
                faculty_feedback TEXT NOT NULL DEFAULT '',
                evaluated_by TEXT NOT NULL DEFAULT '',
                evaluated_at TIMESTAMP,
                submitted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (exam_id) REFERENCES examinations(id) ON DELETE CASCADE,
                FOREIGN KEY (question_id) REFERENCES programming_questions(id) ON DELETE CASCADE
            )
        """)

        # Individual test case results per programming submission
        connection.execute("""
            CREATE TABLE IF NOT EXISTS test_case_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                submission_id INTEGER NOT NULL,
                case_index INTEGER NOT NULL,
                is_sample INTEGER NOT NULL DEFAULT 1,
                input_data TEXT NOT NULL DEFAULT '',
                expected_output TEXT NOT NULL DEFAULT '',
                actual_output TEXT NOT NULL DEFAULT '',
                passed INTEGER NOT NULL DEFAULT 0,
                execution_time_ms INTEGER NOT NULL DEFAULT 0,
                error_message TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (submission_id) REFERENCES programming_submissions(id) ON DELETE CASCADE
            )
        """)

        # Unified examination results table (supports MCQ + Programming release & review)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS examination_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                student_user_id INTEGER,
                student_name TEXT NOT NULL,
                registration_number TEXT NOT NULL,
                mcq_marks INTEGER NOT NULL DEFAULT 0,
                programming_marks INTEGER NOT NULL DEFAULT 0,
                total_marks_obtained INTEGER NOT NULL DEFAULT 0,
                max_marks INTEGER NOT NULL DEFAULT 0,
                percentage REAL NOT NULL DEFAULT 0.0,
                result_status TEXT NOT NULL DEFAULT 'Evaluated',
                released_to_student INTEGER NOT NULL DEFAULT 1,
                evaluated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(exam_id, registration_number),
                FOREIGN KEY (exam_id) REFERENCES examinations(id) ON DELETE CASCADE
            )
        """)

        # Persistent surveillance alerts log
        connection.execute("""
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event TEXT NOT NULL,
                description TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'Medium',
                review_status TEXT NOT NULL DEFAULT 'Pending Review',
                reviewed_by TEXT NOT NULL DEFAULT '',
                exam_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Jira-style Project & Task Management tables
        connection.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                key_prefix TEXT NOT NULL DEFAULT 'PS',
                description TEXT NOT NULL DEFAULT '',
                lead_name TEXT NOT NULL DEFAULT 'Administrator',
                status TEXT NOT NULL DEFAULT 'Active',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER NOT NULL,
                task_key TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'TO DO'
                    CHECK(status IN ('TO DO', 'IN PROGRESS', 'TESTING', 'COMPLETED')),
                priority TEXT NOT NULL DEFAULT 'Medium'
                    CHECK(priority IN ('Critical', 'High', 'Medium', 'Low')),
                assigned_to_user_id INTEGER,
                assigned_to_name TEXT NOT NULL DEFAULT 'Unassigned',
                deadline TEXT NOT NULL DEFAULT '',
                exam_id INTEGER,
                jira_issue_key TEXT NOT NULL DEFAULT '',
                created_by TEXT NOT NULL DEFAULT 'Administrator',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS task_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                author_name TEXT NOT NULL,
                comment_text TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS task_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                actor_name TEXT NOT NULL,
                action TEXT NOT NULL,
                old_value TEXT NOT NULL DEFAULT '',
                new_value TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)

        # GitHub commit tracking for programming submissions
        connection.execute("""
            CREATE TABLE IF NOT EXISTS github_commits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                submission_id INTEGER,
                repo_full_name TEXT NOT NULL,
                branch TEXT NOT NULL DEFAULT 'main',
                file_path TEXT NOT NULL,
                commit_sha TEXT NOT NULL,
                commit_message TEXT NOT NULL,
                commit_url TEXT NOT NULL DEFAULT '',
                author_name TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Committed',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (submission_id) REFERENCES programming_submissions(id) ON DELETE SET NULL
            )
        """)

        # System settings & general audit activity logs
        connection.execute("""
            CREATE TABLE IF NOT EXISTS system_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_username TEXT NOT NULL DEFAULT 'system',
                actor_role TEXT NOT NULL DEFAULT 'system',
                module TEXT NOT NULL,
                action TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Existing integration hub tables
        connection.execute("""
            CREATE TABLE IF NOT EXISTS integration_metadata (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tool_name TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'Not Connected',
                configured_summary TEXT NOT NULL DEFAULT '',
                last_tested_at TIMESTAMP,
                last_error TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS integration_activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tool_name TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS testing_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                total_tests INTEGER NOT NULL DEFAULT 0,
                passed_tests INTEGER NOT NULL DEFAULT 0,
                failed_tests INTEGER NOT NULL DEFAULT 0,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'Unknown',
                report_json TEXT NOT NULL DEFAULT '[]'
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS diagrams_metadata (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                diagram_key TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                diagram_type TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                file_path TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.commit()


def log_activity(
    get_conn: Callable[[], sqlite3.Connection],
    actor_username: str,
    actor_role: str,
    module: str,
    action: str,
    details: str = "",
) -> None:
    safe_details = sanitize_error_message(details)
    with closing(get_conn()) as connection:
        connection.execute("""
            INSERT INTO activity_logs (actor_username, actor_role, module, action, details)
            VALUES (?, ?, ?, ?, ?)
        """, (
            (actor_username or "system")[:80],
            (actor_role or "system")[:30],
            (module or "Core")[:60],
            (action or "")[:120],
            safe_details,
        ))
        connection.commit()


def upsert_integration_status(
    get_conn: Callable[[], sqlite3.Connection],
    tool_name: str,
    status: str,
    configured_summary: str = "",
    last_error: str = "",
) -> None:
    """Persist non-secret connection status metadata."""
    safe_error = sanitize_error_message(last_error)
    with closing(get_conn()) as connection:
        connection.execute("""
            INSERT INTO integration_metadata (
                tool_name, status, configured_summary, last_tested_at, last_error, updated_at
            )
            VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(tool_name) DO UPDATE SET
                status = excluded.status,
                configured_summary = excluded.configured_summary,
                last_tested_at = CURRENT_TIMESTAMP,
                last_error = excluded.last_error,
                updated_at = CURRENT_TIMESTAMP
        """, (tool_name, status, configured_summary[:250], safe_error))
        connection.commit()


def get_integration_metadata(
    get_conn: Callable[[], sqlite3.Connection],
) -> Dict[str, Dict[str, Any]]:
    with closing(get_conn()) as connection:
        rows = connection.execute("""
            SELECT tool_name, status, configured_summary, last_tested_at, last_error, updated_at
            FROM integration_metadata
        """).fetchall()
    return {row["tool_name"]: dict(row) for row in rows}


def log_integration_activity(
    get_conn: Callable[[], sqlite3.Connection],
    tool_name: str,
    action: str,
    status: str,
    details: str = "",
) -> None:
    safe_details = sanitize_error_message(details)
    with closing(get_conn()) as connection:
        connection.execute("""
            INSERT INTO integration_activity_logs (tool_name, action, status, details)
            VALUES (?, ?, ?, ?)
        """, (tool_name, action[:120], status[:40], safe_details))
        connection.commit()


def get_recent_activity_logs(
    get_conn: Callable[[], sqlite3.Connection],
    tool_name: Optional[str] = None,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    with closing(get_conn()) as connection:
        if tool_name:
            rows = connection.execute("""
                SELECT id, tool_name, action, status, details, created_at
                FROM integration_activity_logs
                WHERE tool_name = ?
                ORDER BY id DESC
                LIMIT ?
            """, (tool_name, limit)).fetchall()
        else:
            rows = connection.execute("""
                SELECT id, tool_name, action, status, details, created_at
                FROM integration_activity_logs
                ORDER BY id DESC
                LIMIT ?
            """, (limit,)).fetchall()
    return [dict(row) for row in rows]


def save_test_run(
    get_conn: Callable[[], sqlite3.Connection],
    total_tests: int,
    passed_tests: int,
    failed_tests: int,
    duration_ms: int,
    status: str,
    report_items: List[Dict[str, Any]],
) -> int:
    with closing(get_conn()) as connection:
        cursor = connection.execute("""
            INSERT INTO testing_history (
                total_tests, passed_tests, failed_tests, duration_ms, status, report_json
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            total_tests,
            passed_tests,
            failed_tests,
            duration_ms,
            status,
            json.dumps(report_items),
        ))
        connection.commit()
        return int(cursor.lastrowid)


def get_latest_test_run(
    get_conn: Callable[[], sqlite3.Connection],
) -> Optional[Dict[str, Any]]:
    with closing(get_conn()) as connection:
        row = connection.execute("""
            SELECT * FROM testing_history ORDER BY id DESC LIMIT 1
        """).fetchone()
    if row is None:
        return None
    data = dict(row)
    try:
        data["report_items"] = json.loads(data.get("report_json") or "[]")
    except ValueError:
        data["report_items"] = []
    return data


def get_test_history(
    get_conn: Callable[[], sqlite3.Connection],
    limit: int = 10,
) -> List[Dict[str, Any]]:
    with closing(get_conn()) as connection:
        rows = connection.execute("""
            SELECT id, run_at, total_tests, passed_tests, failed_tests, duration_ms, status
            FROM testing_history
            ORDER BY id DESC
            LIMIT ?
        """, (limit,)).fetchall()
    return [dict(row) for row in rows]


def upsert_diagram_metadata(
    get_conn: Callable[[], sqlite3.Connection],
    diagram_key: str,
    title: str,
    diagram_type: str,
    description: str,
    file_path: str,
) -> None:
    with closing(get_conn()) as connection:
        connection.execute("""
            INSERT INTO diagrams_metadata (
                diagram_key, title, diagram_type, description, file_path, updated_at
            )
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(diagram_key) DO UPDATE SET
                title = excluded.title,
                diagram_type = excluded.diagram_type,
                description = excluded.description,
                file_path = excluded.file_path,
                updated_at = CURRENT_TIMESTAMP
        """, (diagram_key, title, diagram_type, description, file_path))
        connection.commit()


def get_all_diagrams_metadata(
    get_conn: Callable[[], sqlite3.Connection],
) -> List[Dict[str, Any]]:
    with closing(get_conn()) as connection:
        rows = connection.execute("""
            SELECT diagram_key, title, diagram_type, description, file_path, updated_at
            FROM diagrams_metadata
            ORDER BY id ASC
        """).fetchall()
    return [dict(row) for row in rows]
