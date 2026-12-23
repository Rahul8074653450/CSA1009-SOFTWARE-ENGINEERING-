"""SQLite-backed Project, Kanban Task, Comment, and Audit History services."""

from contextlib import closing
from datetime import date
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Tuple

from integrations.db_migrations import log_activity

TASK_STATUSES = ("TO DO", "IN PROGRESS", "TESTING", "COMPLETED")
TASK_PRIORITIES = ("Critical", "High", "Medium", "Low")

DEFAULT_SEED_TASKS = [
    ("Student Registration Module", "Implement student profile registration, registration numbers, department tracking, and secure login.", "COMPLETED", "High"),
    ("Examination Creation", "Smart examination scheduling with duration, exam type, instructions, start/end times, and public links.", "COMPLETED", "High"),
    ("Programming Examination", "Integrated Python & Java code editor with sandboxed test case execution and faculty review.", "IN PROGRESS", "Critical"),
    ("GitHub Integration", "Commit student programming submissions to GitHub and inspect commit version history.", "IN PROGRESS", "High"),
    ("Docker Deployment", "Containerize ProctorSecure with Dockerfile, Compose, and persistent data/volumes.", "TESTING", "High"),
    ("Draw.io Architecture", "Maintain editable Student Structure, UML, ER, DFD, and Docker architecture diagrams.", "COMPLETED", "Medium"),
    ("Result Management", "Aggregate MCQ and programming marks into student transcripts and downloadable reports.", "IN PROGRESS", "High"),
    ("System Testing", "Run automated Python unittest verification across all 14 core modules and export QA reports.", "TO DO", "High"),
]


def ensure_default_project_and_tasks(get_conn: Callable[[], sqlite3.Connection]) -> int:
    """Seed the default 'ProctorSecure Development' project and tasks if none exist."""
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT id FROM projects ORDER BY id ASC LIMIT 1").fetchone()
        if row is not None:
            return int(row["id"])

        cur = conn.execute("""
            INSERT INTO projects (name, key_prefix, description, lead_name, status)
            VALUES (?, 'PS', ?, 'ProctorSecure Administrator', 'Active')
        """, (
            "ProctorSecure Development",
            "End-to-end Software Engineering capstone delivery: Examination Management, Programming Exams, GitHub Versioning, Docker Storage, Draw.io Architecture, and QA Testing.",
        ))
        project_id = int(cur.lastrowid)

        for idx, (title, desc, status, priority) in enumerate(DEFAULT_SEED_TASKS, start=1):
            tkey = f"PS-{idx:02d}"
            tcur = conn.execute("""
                INSERT INTO tasks (
                    project_id, task_key, title, description, status, priority,
                    assigned_to_name, created_by
                )
                VALUES (?, ?, ?, ?, ?, ?, 'ProctorSecure Administrator', 'System')
            """, (project_id, tkey, title, desc, status, priority))
            conn.execute("""
                INSERT INTO task_history (task_id, actor_name, action, old_value, new_value)
                VALUES (?, 'System', 'Created task', '', ?)
            """, (int(tcur.lastrowid), status))

        conn.commit()
        return project_id


def list_projects(get_conn: Callable[[], sqlite3.Connection]) -> List[Dict[str, Any]]:
    ensure_default_project_and_tasks(get_conn)
    with closing(get_conn()) as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


def create_project(
    get_conn: Callable[[], sqlite3.Connection],
    name: str,
    key_prefix: str,
    description: str,
    lead_name: str,
) -> Tuple[bool, str, Optional[int]]:
    clean_name = (name or "").strip()
    clean_key = "".join(ch for ch in (key_prefix or "PS").upper() if ch.isalnum())[:10] or "PS"
    if not clean_name:
        return False, "Project name is required.", None
    with closing(get_conn()) as conn:
        cur = conn.execute("""
            INSERT INTO projects (name, key_prefix, description, lead_name, status)
            VALUES (?, ?, ?, ?, 'Active')
        """, (clean_name[:120], clean_key, (description or "").strip()[:500], lead_name[:80]))
        conn.commit()
        pid = int(cur.lastrowid)
    log_activity(get_conn, lead_name, "admin", "Projects", f"Created project {clean_name}", f"Key: {clean_key}")
    return True, f"Project '{clean_name}' created.", pid


def get_project_board_data(
    get_conn: Callable[[], sqlite3.Connection],
    project_id: Optional[int] = None,
) -> Dict[str, Any]:
    default_pid = ensure_default_project_and_tasks(get_conn)
    projects = list_projects(get_conn)
    active_project = next((p for p in projects if p["id"] == project_id), None) or projects[0]
    pid = active_project["id"] if active_project else default_pid

    today_str = date.today().isoformat()
    with closing(get_conn()) as conn:
        raw_tasks = conn.execute("""
            SELECT t.*, e.exam_name
            FROM tasks t
            LEFT JOIN examinations e ON e.id = t.exam_id
            WHERE t.project_id = ?
            ORDER BY t.id DESC
        """, (pid,)).fetchall()

        comments_rows = conn.execute("""
            SELECT tc.*
            FROM task_comments tc
            JOIN tasks t ON t.id = tc.task_id
            WHERE t.project_id = ?
            ORDER BY tc.id DESC
        """, (pid,)).fetchall()

        history_rows = conn.execute("""
            SELECT th.*, t.task_key, t.title AS task_title
            FROM task_history th
            JOIN tasks t ON t.id = th.task_id
            WHERE t.project_id = ?
            ORDER BY th.id DESC
            LIMIT 25
        """, (pid,)).fetchall()

        assignable_users = conn.execute("""
            SELECT id, username, full_name, role
            FROM users
            ORDER BY role ASC, full_name ASC
        """).fetchall()

        exams = conn.execute("""
            SELECT id, exam_name, subject FROM examinations ORDER BY id DESC
        """).fetchall()

    comments_by_task: Dict[int, List[Dict[str, Any]]] = {}
    for c in comments_rows:
        comments_by_task.setdefault(c["task_id"], []).append(dict(c))

    columns: Dict[str, List[Dict[str, Any]]] = {status: [] for status in TASK_STATUSES}
    tasks: List[Dict[str, Any]] = []
    overdue_count = 0

    for row in raw_tasks:
        item = dict(row)
        deadline = (item.get("deadline") or "").strip()
        is_overdue = bool(deadline and deadline < today_str and item["status"] != "COMPLETED")
        item["is_overdue"] = is_overdue
        item["comments"] = comments_by_task.get(item["id"], [])
        if is_overdue:
            overdue_count += 1
        tasks.append(item)
        if item["status"] in columns:
            columns[item["status"]].append(item)

    total = len(tasks)
    completed = len(columns["COMPLETED"])
    in_progress = len(columns["IN PROGRESS"])
    testing = len(columns["TESTING"])
    todo = len(columns["TO DO"])
    pending = todo + testing
    completion_pct = round((completed / total) * 100.0, 1) if total > 0 else 0.0

    return {
        "projects": projects,
        "active_project": active_project,
        "tasks": tasks,
        "columns": columns,
        "metrics": {
            "total": total,
            "completed": completed,
            "pending": pending,
            "todo": todo,
            "in_progress": in_progress,
            "testing": testing,
            "overdue": overdue_count,
            "completion_pct": completion_pct,
        },
        "history": [dict(h) for h in history_rows],
        "assignable_users": [dict(u) for u in assignable_users],
        "exams": [dict(e) for e in exams],
        "statuses": TASK_STATUSES,
        "priorities": TASK_PRIORITIES,
    }


def create_task(
    get_conn: Callable[[], sqlite3.Connection],
    project_id: int,
    title: str,
    description: str = "",
    priority: str = "Medium",
    status: str = "TO DO",
    assigned_to_user_id: Optional[int] = None,
    deadline: str = "",
    exam_id: Optional[int] = None,
    created_by: str = "Administrator",
    jira_issue_key: str = "",
) -> Tuple[bool, str, Optional[int]]:
    clean_title = (title or "").strip()
    if not clean_title:
        return False, "Task title is required.", None
    if priority not in TASK_PRIORITIES:
        priority = "Medium"
    if status not in TASK_STATUSES:
        status = "TO DO"

    with closing(get_conn()) as conn:
        proj = conn.execute("SELECT id, key_prefix FROM projects WHERE id = ?", (project_id,)).fetchone()
        if proj is None:
            return False, "Selected project does not exist.", None

        assigned_name = "Unassigned"
        if assigned_to_user_id:
            u = conn.execute("SELECT full_name FROM users WHERE id = ?", (assigned_to_user_id,)).fetchone()
            if u:
                assigned_name = u["full_name"]

        count = conn.execute("SELECT COUNT(*) FROM tasks WHERE project_id = ?", (project_id,)).fetchone()[0]
        task_key = f"{proj['key_prefix']}-{count + 1:02d}"

        cur = conn.execute("""
            INSERT INTO tasks (
                project_id, task_key, title, description, status, priority,
                assigned_to_user_id, assigned_to_name, deadline, exam_id,
                jira_issue_key, created_by
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            project_id, task_key, clean_title[:200], (description or "").strip()[:1000],
            status, priority, assigned_to_user_id, assigned_name,
            (deadline or "").strip()[:20], exam_id, jira_issue_key, created_by[:80],
        ))
        task_id = int(cur.lastrowid)
        conn.execute("""
            INSERT INTO task_history (task_id, actor_name, action, old_value, new_value)
            VALUES (?, ?, 'Created task', '', ?)
        """, (task_id, created_by[:80], f"{status} ({priority})"))
        conn.commit()

    log_activity(get_conn, created_by, "admin", "Project & Tasks", f"Created task {task_key}", clean_title)
    return True, f"Task {task_key} created successfully.", task_id


def update_task_status(
    get_conn: Callable[[], sqlite3.Connection],
    task_id: int,
    new_status: str,
    actor_name: str,
) -> Tuple[bool, str]:
    if new_status not in TASK_STATUSES:
        return False, "Invalid task status."

    with closing(get_conn()) as conn:
        task = conn.execute("SELECT id, task_key, status FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            return False, "Task not found."
        old_status = task["status"]
        conn.execute("""
            UPDATE tasks SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?
        """, (new_status, task_id))
        conn.execute("""
            INSERT INTO task_history (task_id, actor_name, action, old_value, new_value)
            VALUES (?, ?, 'Status changed', ?, ?)
        """, (task_id, actor_name[:80], old_status, new_status))
        conn.commit()
    return True, f"Updated {task['task_key']} to {new_status}."


def add_task_comment(
    get_conn: Callable[[], sqlite3.Connection],
    task_id: int,
    author_name: str,
    comment_text: str,
) -> Tuple[bool, str]:
    clean = (comment_text or "").strip()
    if not clean:
        return False, "Comment cannot be empty."
    with closing(get_conn()) as conn:
        task = conn.execute("SELECT id, task_key FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if task is None:
            return False, "Task not found."
        conn.execute("""
            INSERT INTO task_comments (task_id, author_name, comment_text)
            VALUES (?, ?, ?)
        """, (task_id, author_name[:80], clean[:1000]))
        conn.execute("""
            INSERT INTO task_history (task_id, actor_name, action, old_value, new_value)
            VALUES (?, ?, 'Added comment', '', ?)
        """, (task_id, author_name[:80], clean[:120]))
        conn.commit()
    return True, f"Comment added to {task['task_key']}."
