"""Integrated Flask Blueprint routes for Programming Exams, GitHub, Projects, Architecture, Docker, Testing, Results, Reports, and Settings."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from typing import Callable, Optional

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

from integrations.config_store import (
    get_env_value,
    mask_secret_status,
    update_env_values,
    verify_csrf_request,
)
from integrations.db_migrations import (
    get_integration_metadata,
    get_latest_test_run,
    get_recent_activity_logs,
    get_test_history,
    log_activity,
    log_integration_activity,
    upsert_integration_status,
)
from integrations.docker_integration import get_docker_status
from integrations.drawio_integration import (
    DIAGRAMS_DIR,
    PREDEFINED_DIAGRAMS,
    export_diagram_pdf_bytes,
    export_diagram_png_bytes,
    get_diagram_xml,
    list_diagrams_with_files,
    render_drawio_xml_to_svg,
    save_diagram_xml,
    save_uploaded_diagram_file,
)
from integrations.github_integration import (
    get_file_commit_history,
    get_file_content_at_commit,
    get_github_config,
    get_github_dashboard_data,
    test_github_connection,
    validate_github_inputs,
)
from integrations.jira_integration import (
    create_jira_issue,
    get_jira_config,
    test_jira_connection,
    validate_jira_inputs,
)
from integrations.report_service import generate_report_export
from integrations.testing_runner import (
    export_test_report_csv,
    export_test_report_pdf,
    run_application_tests,
)
from programming.code_execution import execute_against_test_cases
from programming.submission_service import (
    parse_test_cases,
    recalculate_student_exam_result,
    submit_programming_solution,
)
from project_management.task_service import (
    add_task_comment,
    create_project,
    create_task,
    get_project_board_data,
    update_task_status,
)

SE_CONCEPTS_CATALOG = [
    {
        "unit": "1. Software Engineering Lifecycle & Methodology",
        "concepts": [
            ("SDLC (Software Development Life Cycle)", "Requirements, system architecture, full-stack coding, automated testing, Docker deployment, and maintenance.", "System Architecture & QA", "se_hub.system_architecture"),
            ("Agile Methodology & Scrum", "Iterative sprint delivery with backlog tracking across TO DO, IN PROGRESS, TESTING, and COMPLETED.", "Project & Task Management", "se_hub.projects_board"),
            ("Jira-Style Task Management", "Built-in Kanban board, priorities, deadlines, comments, and task history with optional Jira Cloud sync.", "Project & Task Management", "se_hub.projects_board"),
            ("Requirement Analysis", "Role-based workflows for Administrator, Faculty, and Student actors documented in Use Case & Workflow diagrams.", "System Architecture", "se_hub.system_architecture"),
        ],
    },
    {
        "unit": "2. Full-Stack, Version Control & Containerization",
        "concepts": [
            ("Full-Stack Application Development", "Python Flask, SQLite relational schema, Jinja2 templates, Glassmorphism CSS, and interactive JavaScript.", "Central Dashboard", "dashboard"),
            ("Git & GitHub Version Control", "Automated GitHub commits for student programming submissions, commit version history, and branch tracking.", "GitHub Integration", "se_hub.github_dashboard"),
            ("Docker Containerization & Volumes", "Dockerfile, docker-compose.yml, .dockerignore, isolated sandbox awareness, and persistent data/volumes.", "Docker & Storage", "se_hub.docker_storage"),
            ("Database Management (SQLite)", "18 relational tables with foreign keys, safe idempotent migrations, and transaction integrity.", "Docker & Storage", "se_hub.docker_storage"),
        ],
    },
    {
        "unit": "3. Design, Testing, Security & Maintenance",
        "concepts": [
            ("UML & Architecture Diagrams (Draw.io)", "10 editable .drawio diagrams (Student Structure, Use Case, Class, Activity, ER, DFD, Docker) with PNG/SVG/PDF export.", "System Architecture", "se_hub.system_architecture"),
            ("Software Testing & Quality Assurance", "14 automated Python unittest cases verifying auth, exams, code execution, GitHub, Docker, OpenCV, and alerts.", "Testing & QA", "se_hub.testing_dashboard"),
            ("Application Security", "Werkzeug password hashing, RBAC (Admin/Faculty/Student), CSRF tokens, parameterized SQL, and sandboxed code execution.", "Settings & Security", "se_hub.system_settings"),
            ("Deployment & Maintenance", "Health checks, rotating application logs in data/logs/, CSV/PDF reports, and backward-compatible schema migrations.", "Reports", "se_hub.reports_dashboard"),
        ],
    },
]


def create_se_blueprint(
    get_conn: Callable[[], sqlite3.Connection],
    role_required: Callable,
    project_title: str,
    get_db_path: Optional[Callable[[], Path]] = None,
) -> Blueprint:
    se_bp = Blueprint("se_hub", __name__)

    def _reject_csrf_if_invalid(is_json: bool = False):
        ok, err = verify_csrf_request()
        if ok:
            return None
        if is_json:
            return jsonify({"status": "error", "message": err}), 403
        flash(err, "error")
        return redirect(request.referrer or url_for("dashboard"))

    # =================================================
    # MODULE 2: PROGRAMMING EXAMINATION & EDITOR
    # =================================================
    @se_bp.route("/programming", methods=["GET", "POST"])
    @role_required("admin", "faculty", "student")
    def programming_hub():
        role = session.get("role")
        if request.method == "POST":
            if role not in ("admin", "faculty"):
                abort(403)
            try:
                exam_id = int(request.form.get("exam_id", "0"))
                marks = int(request.form.get("marks", "10"))
            except ValueError:
                exam_id = 0
                marks = 10

            title = request.form.get("title", "").strip()
            problem_statement = request.form.get("problem_statement", "").strip()
            input_format = request.form.get("input_format", "").strip()
            output_format = request.form.get("output_format", "").strip()
            constraints_text = request.form.get("constraints_text", "").strip()
            langs = ",".join(request.form.getlist("supported_languages")) or "python,java"
            starter_py = request.form.get("starter_code_python", "").strip() or (
                "# Read input using input()\n"
                "def solve():\n    pass\n\nif __name__ == '__main__':\n    solve()\n"
            )
            starter_java = request.form.get("starter_code_java", "").strip() or (
                "import java.util.*;\n\npublic class Main {\n    public static void main(String[] args) {\n"
                "        Scanner sc = new Scanner(System.in);\n    }\n}\n"
            )

            sample_in = request.form.getlist("sample_input")
            sample_out = request.form.getlist("sample_expected")
            sample_cases = [
                {"input": i, "expected": o}
                for i, o in zip(sample_in, sample_out)
                if o.strip() or i.strip()
            ]
            if not sample_cases:
                raw_in = request.form.get("sample_input_single", "")
                raw_out = request.form.get("sample_expected_single", "")
                if raw_out.strip() or raw_in.strip():
                    sample_cases = [{"input": raw_in, "expected": raw_out}]

            hidden_in = request.form.get("hidden_input_single", "")
            hidden_out = request.form.get("hidden_expected_single", "")
            hidden_cases = [{"input": hidden_in, "expected": hidden_out}] if (hidden_out.strip() or hidden_in.strip()) else []

            if not exam_id or not title or not problem_statement:
                flash("Please select an examination and enter question title and problem statement.", "error")
            else:
                with closing(get_conn()) as conn:
                    conn.execute("""
                        INSERT INTO programming_questions (
                            exam_id, title, problem_statement, input_format, output_format,
                            constraints_text, sample_test_cases_json, hidden_test_cases_json,
                            supported_languages, starter_code_python, starter_code_java, marks
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        exam_id, title[:200], problem_statement, input_format, output_format,
                        constraints_text, json.dumps(sample_cases), json.dumps(hidden_cases),
                        langs, starter_py, starter_java, max(1, marks),
                    ))
                    conn.commit()
                log_activity(
                    get_conn, session.get("username", ""), role,
                    "Programming Exam", f"Added programming question: {title}", f"Exam #{exam_id}",
                )
                flash(f"Programming question '{title}' added successfully.", "success")
            return redirect(url_for("se_hub.programming_hub"))

        with closing(get_conn()) as conn:
            exams = conn.execute("""
                SELECT e.*,
                       (SELECT COUNT(*) FROM programming_questions pq WHERE pq.exam_id = e.id) AS prog_count
                FROM examinations e
                ORDER BY e.id DESC
            """).fetchall()
            questions = conn.execute("""
                SELECT pq.*, e.exam_name, e.subject, e.status AS exam_status
                FROM programming_questions pq
                JOIN examinations e ON e.id = pq.exam_id
                ORDER BY pq.id DESC
            """).fetchall()

        return render_template(
            "programming_exam.html",
            project_title=project_title,
            exams=exams,
            questions=questions,
            active_exam=None,
            exam_questions=[],
            student_profile=None,
            submissions=[],
            is_editor_mode=False,
        )

    @se_bp.route("/programming/exam/<int:exam_id>")
    @role_required("admin", "faculty", "student")
    def programming_take_exam(exam_id):
        uid = session.get("user_id")
        role = session.get("role")
        with closing(get_conn()) as conn:
            exam = conn.execute("SELECT * FROM examinations WHERE id = ?", (exam_id,)).fetchone()
            if exam is None:
                abort(404)
            if role == "student" and exam["status"] != "Active":
                flash("This programming examination is not currently active.", "error")
                return redirect(url_for("student_dashboard"))

            exam_questions = conn.execute("""
                SELECT * FROM programming_questions WHERE exam_id = ? ORDER BY id ASC
            """, (exam_id,)).fetchall()

            parsed_questions = []
            for q in exam_questions:
                qd = dict(q)
                qd["sample_cases"] = parse_test_cases(q["sample_test_cases_json"], is_sample=True)
                parsed_questions.append(qd)

            stu_profile = None
            reg_no = session.get("username", "")
            if role == "student":
                stu_profile = conn.execute("""
                    SELECT u.full_name, u.username,
                           COALESCE(s.registration_number, 'REG-' || printf('%04d', u.id)) AS registration_number
                    FROM users u LEFT JOIN students s ON s.user_id = u.id
                    WHERE u.id = ?
                """, (uid,)).fetchone()
                if stu_profile:
                    reg_no = stu_profile["registration_number"]
                subs = conn.execute("""
                    SELECT ps.*, pq.title AS question_title
                    FROM programming_submissions ps
                    JOIN programming_questions pq ON pq.id = ps.question_id
                    WHERE ps.exam_id = ? AND (ps.student_user_id = ? OR ps.registration_number = ?)
                    ORDER BY ps.id DESC
                """, (exam_id, uid, reg_no)).fetchall()
            else:
                subs = conn.execute("""
                    SELECT ps.*, pq.title AS question_title
                    FROM programming_submissions ps
                    JOIN programming_questions pq ON pq.id = ps.question_id
                    WHERE ps.exam_id = ?
                    ORDER BY ps.id DESC LIMIT 20
                """, (exam_id,)).fetchall()

        return render_template(
            "programming_exam.html",
            project_title=project_title,
            exams=[],
            questions=[],
            active_exam=exam,
            exam_questions=parsed_questions,
            student_profile=stu_profile,
            submissions=subs,
            is_editor_mode=True,
        )

    @se_bp.route("/programming/run", methods=["POST"])
    @role_required("admin", "faculty", "student")
    def programming_run_sample():
        csrf_resp = _reject_csrf_if_invalid(is_json=True)
        if csrf_resp is not None:
            return csrf_resp

        payload = request.get_json(silent=True) or {}
        try:
            question_id = int(payload.get("question_id") or 0)
        except ValueError:
            question_id = 0
        language = str(payload.get("language") or "python").strip().lower()
        source_code = str(payload.get("source_code") or "")

        with closing(get_conn()) as conn:
            q = conn.execute("SELECT * FROM programming_questions WHERE id = ?", (question_id,)).fetchone()
            if q is None:
                return jsonify({"ok": False, "error": "Programming question not found."}), 404

        sample_cases = parse_test_cases(q["sample_test_cases_json"], is_sample=True)
        result = execute_against_test_cases(language, source_code, sample_cases)
        return jsonify(result)

    @se_bp.route("/programming/submit", methods=["POST"])
    @role_required("admin", "faculty", "student")
    def programming_submit_code():
        csrf_resp = _reject_csrf_if_invalid(is_json=True)
        if csrf_resp is not None:
            return csrf_resp

        payload = request.get_json(silent=True) or {}
        try:
            exam_id = int(payload.get("exam_id") or 0)
            question_id = int(payload.get("question_id") or 0)
        except ValueError:
            return jsonify({"ok": False, "error": "Invalid exam or question ID."}), 400

        language = str(payload.get("language") or "python").strip().lower()
        source_code = str(payload.get("source_code") or "")
        role = session.get("role")
        uid = session.get("user_id")

        with closing(get_conn()) as conn:
            exam = conn.execute("SELECT status FROM examinations WHERE id = ?", (exam_id,)).fetchone()
            if exam is None:
                return jsonify({"ok": False, "error": "Examination not found."}), 404
            if role == "student" and exam["status"] != "Active":
                return jsonify({"ok": False, "error": "This examination is not active."}), 403

            stu_name = session.get("full_name", session.get("username", "Student"))
            reg_no = session.get("username", "REG")
            if role == "student":
                stu_row = conn.execute(
                    "SELECT registration_number FROM students WHERE user_id = ?", (uid,)
                ).fetchone()
                if stu_row:
                    reg_no = stu_row["registration_number"]
            else:
                reg_no = str(payload.get("registration_number") or reg_no).strip() or reg_no

        res = submit_programming_solution(
            get_conn=get_conn,
            exam_id=exam_id,
            question_id=question_id,
            student_user_id=uid,
            student_name=stu_name,
            registration_number=reg_no,
            language=language,
            source_code=source_code,
        )
        return jsonify(res), (200 if res.get("ok") else 400)

    # =================================================
    # SUBMISSIONS & FACULTY REVIEW + GITHUB VERSIONS
    # =================================================
    @se_bp.route("/submissions")
    @role_required("admin", "faculty", "student")
    def submissions_dashboard():
        role = session.get("role")
        uid = session.get("user_id")
        username = session.get("username", "")

        with closing(get_conn()) as conn:
            if role == "student":
                stu_row = conn.execute("SELECT registration_number FROM students WHERE user_id = ?", (uid,)).fetchone()
                reg_no = stu_row["registration_number"] if stu_row else username
                prog_subs = conn.execute("""
                    SELECT ps.*, e.exam_name, pq.title AS question_title
                    FROM programming_submissions ps
                    JOIN examinations e ON e.id = ps.exam_id
                    JOIN programming_questions pq ON pq.id = ps.question_id
                    WHERE ps.student_user_id = ? OR ps.registration_number = ? OR ps.registration_number = ?
                    ORDER BY ps.id DESC
                """, (uid, reg_no, username)).fetchall()
                mcq_subs = conn.execute("""
                    SELECT es.*, e.exam_name, e.subject
                    FROM exam_submissions es
                    JOIN examinations e ON e.id = es.exam_id
                    WHERE es.registration_number = ? OR es.registration_number = ?
                    ORDER BY es.submitted_at DESC
                """, (reg_no, username)).fetchall()
            else:
                prog_subs = conn.execute("""
                    SELECT ps.*, e.exam_name, pq.title AS question_title
                    FROM programming_submissions ps
                    JOIN examinations e ON e.id = ps.exam_id
                    JOIN programming_questions pq ON pq.id = ps.question_id
                    ORDER BY ps.id DESC
                """).fetchall()
                mcq_subs = conn.execute("""
                    SELECT es.*, e.exam_name, e.subject
                    FROM exam_submissions es
                    JOIN examinations e ON e.id = es.exam_id
                    ORDER BY es.submitted_at DESC
                """).fetchall()

        return render_template(
            "submissions.html",
            project_title=project_title,
            prog_subs=prog_subs,
            mcq_subs=mcq_subs,
        )

    @se_bp.route("/submissions/programming/<int:submission_id>", methods=["GET", "POST"])
    @role_required("admin", "faculty", "student")
    def programming_submission_detail(submission_id):
        role = session.get("role")
        uid = session.get("user_id")
        username = session.get("username", "")

        with closing(get_conn()) as conn:
            sub = conn.execute("""
                SELECT ps.*, e.exam_name, e.subject, pq.title AS question_title, pq.problem_statement
                FROM programming_submissions ps
                JOIN examinations e ON e.id = ps.exam_id
                JOIN programming_questions pq ON pq.id = ps.question_id
                WHERE ps.id = ?
            """, (submission_id,)).fetchone()
            if sub is None:
                abort(404)

            if role == "student":
                stu_row = conn.execute("SELECT registration_number FROM students WHERE user_id = ?", (uid,)).fetchone()
                reg_no = stu_row["registration_number"] if stu_row else username
                if sub["student_user_id"] != uid and sub["registration_number"] not in (reg_no, username):
                    abort(403)

            if request.method == "POST":
                if role not in ("admin", "faculty"):
                    abort(403)
                try:
                    marks = int(request.form.get("marks_obtained", sub["marks_obtained"]))
                except ValueError:
                    marks = sub["marks_obtained"]
                marks = max(0, min(marks, int(sub["max_marks"] or 100)))
                feedback = request.form.get("faculty_feedback", "").strip()
                conn.execute("""
                    UPDATE programming_submissions
                    SET marks_obtained = ?, faculty_feedback = ?, evaluation_status = 'Evaluated',
                        evaluated_by = ?, evaluated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (marks, feedback[:1000], session.get("username", "faculty"), submission_id))
                recalculate_student_exam_result(
                    conn, sub["exam_id"], sub["registration_number"],
                    sub["student_name"], sub["student_user_id"]
                )
                conn.commit()
                flash("Programming submission evaluated and marks updated.", "success")
                return redirect(url_for("se_hub.programming_submission_detail", submission_id=submission_id))

            test_results = conn.execute("""
                SELECT * FROM test_case_results WHERE submission_id = ? ORDER BY case_index ASC
            """, (submission_id,)).fetchall()

            local_versions = conn.execute("""
                SELECT id, language, test_passed, test_total, marks_obtained, github_commit_sha, github_status, submitted_at
                FROM programming_submissions
                WHERE exam_id = ? AND question_id = ? AND registration_number = ?
                ORDER BY id DESC
            """, (sub["exam_id"], sub["question_id"], sub["registration_number"])).fetchall()

        gh_history = {"ok": False, "commits": [], "error": None}
        if role in ("admin", "faculty") and sub["github_path"] and sub["github_repo"]:
            owner, _, repo = sub["github_repo"].partition("/")
            gh_history = get_file_commit_history(sub["github_path"], owner=owner, repo=repo)

        selected_ref = request.args.get("ref", "").strip()
        ref_content = None
        if selected_ref and role in ("admin", "faculty") and sub["github_path"] and sub["github_repo"]:
            owner, _, repo = sub["github_repo"].partition("/")
            ref_res = get_file_content_at_commit(sub["github_path"], selected_ref, owner=owner, repo=repo)
            if ref_res["ok"]:
                ref_content = ref_res["content"]

        return render_template(
            "programming_submission.html",
            project_title=project_title,
            sub=sub,
            test_results=test_results,
            local_versions=local_versions,
            gh_history=gh_history,
            selected_ref=selected_ref,
            ref_content=ref_content,
        )

    # =================================================
    # RESULTS DASHBOARD (ADMIN / FACULTY)
    # =================================================
    @se_bp.route("/results", methods=["GET", "POST"])
    @role_required("admin", "faculty")
    def results_dashboard():
        if request.method == "POST":
            try:
                res_id = int(request.form.get("result_id", "0"))
                release_val = 1 if request.form.get("release", "1") == "1" else 0
                with closing(get_conn()) as conn:
                    conn.execute(
                        "UPDATE examination_results SET released_to_student = ? WHERE id = ?",
                        (release_val, res_id),
                    )
                    conn.commit()
                flash("Result visibility updated.", "success")
            except ValueError:
                pass
            return redirect(url_for("se_hub.results_dashboard"))

        with closing(get_conn()) as conn:
            unified_results = conn.execute("""
                SELECT r.*, e.exam_name, e.subject, e.exam_type
                FROM examination_results r
                JOIN examinations e ON e.id = r.exam_id
                ORDER BY r.evaluated_at DESC
            """).fetchall()
            mcq_legacy = conn.execute("""
                SELECT s.*, e.exam_name, e.subject
                FROM exam_submissions s
                JOIN examinations e ON e.id = s.exam_id
                ORDER BY s.submitted_at DESC
            """).fetchall()

        return render_template(
            "results_dashboard.html",
            project_title=project_title,
            unified_results=unified_results,
            mcq_legacy=mcq_legacy,
        )

    # =================================================
    # MODULE 2B: GITHUB INTEGRATION
    # =================================================
    @se_bp.route("/se-hub/github")
    @se_bp.route("/github")
    @role_required("admin", "faculty")
    def github_dashboard():
        subpath = request.args.get("path", "").strip()
        data = get_github_dashboard_data(subpath=subpath)
        if data["configured"]:
            upsert_integration_status(
                get_conn, "github", data["status"],
                configured_summary=f"{data['config']['owner']}/{data['config']['repo']}",
                last_error=data.get("error") or "",
            )
        with closing(get_conn()) as conn:
            submission_commits = conn.execute("""
                SELECT gc.*, ps.student_name, ps.registration_number, ps.language, e.exam_name
                FROM github_commits gc
                LEFT JOIN programming_submissions ps ON ps.id = gc.submission_id
                LEFT JOIN examinations e ON e.id = ps.exam_id
                ORDER BY gc.id DESC LIMIT 20
            """).fetchall()
        return render_template(
            "github_dashboard.html",
            project_title=project_title,
            github=data,
            submission_commits=submission_commits,
        )

    # =================================================
    # MODULE 5: JIRA-STYLE PROJECT & TASK MANAGEMENT
    # =================================================
    @se_bp.route("/se-hub/jira", methods=["GET", "POST"])
    @se_bp.route("/projects", methods=["GET", "POST"])
    @role_required("admin", "faculty")
    def projects_board():
        if request.method == "POST":
            action = request.form.get("action", "create_task")
            actor = session.get("full_name") or session.get("username", "Administrator")

            if action == "create_project":
                ok, msg, new_pid = create_project(
                    get_conn,
                    name=request.form.get("name", ""),
                    key_prefix=request.form.get("key_prefix", "PS"),
                    description=request.form.get("description", ""),
                    lead_name=actor,
                )
                flash(msg, "success" if ok else "error")
                return redirect(url_for("se_hub.projects_board", project_id=new_pid or 1))

            if action == "create_task":
                try:
                    pid = int(request.form.get("project_id", "1"))
                except ValueError:
                    pid = 1
                uid_raw = request.form.get("assigned_to_user_id", "").strip()
                assigned_uid = int(uid_raw) if uid_raw.isdigit() else None
                exam_raw = request.form.get("exam_id", "").strip()
                exam_id = int(exam_raw) if exam_raw.isdigit() else None
                title = request.form.get("title", "")
                desc = request.form.get("description", "")
                priority = request.form.get("priority", "Medium")
                deadline = request.form.get("deadline", "")

                jira_key = ""
                if request.form.get("sync_jira") == "1" and get_jira_config()["configured"]:
                    ok_j, created_j, _ = create_jira_issue(title, desc or title, priority=priority)
                    if ok_j and created_j:
                        jira_key = created_j.get("key", "")

                ok, msg, _ = create_task(
                    get_conn, project_id=pid, title=title, description=desc,
                    priority=priority, assigned_to_user_id=assigned_uid,
                    deadline=deadline, exam_id=exam_id, created_by=actor,
                    jira_issue_key=jira_key,
                )
                flash(msg + (f" (Synced Jira: {jira_key})" if jira_key else ""), "success" if ok else "error")
                return redirect(url_for("se_hub.projects_board", project_id=pid))

            if action == "update_status":
                try:
                    task_id = int(request.form.get("task_id", "0"))
                    pid = int(request.form.get("project_id", "1"))
                except ValueError:
                    task_id, pid = 0, 1
                new_status = request.form.get("status", "TO DO")
                ok, msg = update_task_status(get_conn, task_id, new_status, actor)
                flash(msg, "success" if ok else "error")
                return redirect(url_for("se_hub.projects_board", project_id=pid))

            if action == "add_comment":
                try:
                    task_id = int(request.form.get("task_id", "0"))
                    pid = int(request.form.get("project_id", "1"))
                except ValueError:
                    task_id, pid = 0, 1
                ok, msg = add_task_comment(get_conn, task_id, actor, request.form.get("comment_text", ""))
                flash(msg, "success" if ok else "error")
                return redirect(url_for("se_hub.projects_board", project_id=pid))

        pid_arg = request.args.get("project_id", "")
        pid_val = int(pid_arg) if pid_arg.isdigit() else None
        board = get_project_board_data(get_conn, project_id=pid_val)
        jira_cfg = get_jira_config()
        return render_template(
            "project_management.html",
            project_title=project_title,
            board=board,
            jira_configured=jira_cfg["configured"],
        )

    # =================================================
    # MODULE 4: SYSTEM ARCHITECTURE & STUDENT STRUCTURE
    # =================================================
    @se_bp.route("/se-hub/drawio")
    @se_bp.route("/architecture")
    @role_required("admin", "faculty")
    def system_architecture():
        listing = list_diagrams_with_files(get_conn)
        selected_key = request.args.get("diagram", "student_structure")
        valid_keys = {d["key"] for d in PREDEFINED_DIAGRAMS}
        if selected_key not in valid_keys:
            selected_key = "student_structure"

        _, xml_text, _ = get_diagram_xml(selected_key)
        inline_svg = render_drawio_xml_to_svg(xml_text)

        # Build live Student Structure relationship tree from SQLite
        with closing(get_conn()) as conn:
            student_tree = conn.execute("""
                SELECT u.full_name, u.username,
                       COALESCE(s.registration_number, 'REG-' || printf('%04d', u.id)) AS registration_number,
                       COALESCE(s.department, 'Computer Science') AS department,
                       COALESCE(s.course, 'Software Engineering') AS course,
                       (SELECT COUNT(*) FROM exam_submissions es WHERE es.registration_number = COALESCE(s.registration_number, u.username)) AS mcq_count,
                       (SELECT COUNT(*) FROM programming_submissions ps WHERE ps.student_user_id = u.id OR ps.registration_number = COALESCE(s.registration_number, u.username)) AS prog_count,
                       (SELECT COUNT(*) FROM examination_results er WHERE er.student_user_id = u.id OR er.registration_number = COALESCE(s.registration_number, u.username)) AS result_count
                FROM users u
                LEFT JOIN students s ON s.user_id = u.id
                WHERE u.role = 'student'
                ORDER BY u.id ASC
            """).fetchall()

        selected_diagram = next((d for d in listing["diagrams"] if d["key"] == selected_key), listing["diagrams"][0])

        return render_template(
            "system_architecture.html",
            project_title=project_title,
            diagrams=listing["diagrams"],
            extra_files=listing["extra_files"],
            selected_key=selected_key,
            selected_diagram=selected_diagram,
            inline_svg=inline_svg,
            student_tree=student_tree,
        )

    @se_bp.route("/drawio/xml/<diagram_key>")
    @se_bp.route("/se-hub/drawio/xml/<diagram_key>")
    @role_required("admin", "faculty")
    def drawio_get_xml(diagram_key):
        ok, xml_text, err = get_diagram_xml(diagram_key)
        if not ok:
            return jsonify({"status": "error", "message": err}), 404
        return jsonify({"status": "success", "diagram_key": diagram_key, "xml": xml_text})

    @se_bp.route("/drawio/save", methods=["POST"])
    @se_bp.route("/se-hub/drawio/save", methods=["POST"])
    @role_required("admin", "faculty")
    def drawio_save():
        csrf_resp = _reject_csrf_if_invalid(is_json=True)
        if csrf_resp is not None:
            return csrf_resp

        payload = request.get_json(silent=True) or {}
        diagram_key = str(payload.get("diagram_key") or "").strip()
        xml_content = str(payload.get("xml") or "")
        svg_content = str(payload.get("svg") or "")
        ok, msg = save_diagram_xml(get_conn, diagram_key, xml_content, svg_content)
        if not ok:
            return jsonify({"status": "error", "message": msg}), 400
        log_integration_activity(get_conn, "drawio", f"Saved {diagram_key}", "Success", msg)
        return jsonify({"status": "success", "message": msg})

    @se_bp.route("/drawio/upload", methods=["POST"])
    @se_bp.route("/se-hub/drawio/upload", methods=["POST"])
    @role_required("admin", "faculty")
    def drawio_upload():
        csrf_resp = _reject_csrf_if_invalid()
        if csrf_resp is not None:
            return csrf_resp

        file = request.files.get("diagram_file")
        if file is None or not file.filename:
            flash("Please choose a .drawio, .xml, .svg, .png, or .pdf file to save.", "error")
            return redirect(url_for("se_hub.system_architecture"))

        raw_bytes = file.read(5 * 1024 * 1024 + 1)
        ok, msg = save_uploaded_diagram_file(file.filename, raw_bytes)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("se_hub.system_architecture"))

    @se_bp.route("/drawio/export/<diagram_key>/<fmt>")
    @role_required("admin", "faculty")
    def drawio_export_format(diagram_key, fmt):
        fmt = fmt.lower().strip()
        if fmt == "svg":
            ok, xml_text, _ = get_diagram_xml(diagram_key)
            if not ok:
                abort(404)
            svg_text = render_drawio_xml_to_svg(xml_text)
            (DIAGRAMS_DIR / f"{diagram_key}.svg").write_text(svg_text, encoding="utf-8")
            return Response(
                svg_text,
                mimetype="image/svg+xml",
                headers={"Content-Disposition": f'attachment; filename="{diagram_key}.svg"'},
            )
        if fmt == "png":
            data = export_diagram_png_bytes(diagram_key)
            if not data:
                abort(404)
            return Response(
                data,
                mimetype="image/png",
                headers={"Content-Disposition": f'attachment; filename="{diagram_key}.png"'},
            )
        if fmt == "pdf":
            data = export_diagram_pdf_bytes(diagram_key)
            if not data:
                abort(404)
            return Response(
                data,
                mimetype="application/pdf",
                headers={"Content-Disposition": f'attachment; filename="{diagram_key}.pdf"'},
            )
        return redirect(url_for("se_hub.drawio_download", filename=f"{diagram_key}.drawio"))

    @se_bp.route("/drawio/download/<path:filename>")
    @se_bp.route("/se-hub/drawio/download/<path:filename>")
    @role_required("admin", "faculty")
    def drawio_download(filename):
        safe_name = Path(filename).name
        target = (DIAGRAMS_DIR / safe_name).resolve()
        if target.parent != DIAGRAMS_DIR.resolve() or not target.is_file():
            abort(404)
        return send_from_directory(DIAGRAMS_DIR, safe_name, as_attachment=True)

    # =================================================
    # MODULE 3: DOCKER & PERSISTENT STORAGE
    # =================================================
    @se_bp.route("/se-hub/docker")
    @se_bp.route("/docker-storage")
    @role_required("admin", "faculty")
    def docker_storage():
        db_path = get_db_path() if callable(get_db_path) else None
        docker_info = get_docker_status(get_conn=get_conn, db_path=db_path)
        status_text = (
            "Connected" if docker_info["engine_running"]
            else ("Connection Failed" if docker_info["cli_available"] else "Not Connected")
        )
        upsert_integration_status(
            get_conn, "docker", status_text,
            configured_summary=docker_info["cli_version"],
            last_error="" if docker_info["engine_running"] else docker_info["engine_message"],
        )
        return render_template(
            "docker_storage.html",
            project_title=project_title,
            docker=docker_info,
        )

    # =================================================
    # MODULE 6: AUTOMATED SOFTWARE TESTING & QA
    # =================================================
    @se_bp.route("/se-hub/testing")
    @se_bp.route("/testing")
    @role_required("admin", "faculty")
    def testing_dashboard():
        latest_run = get_latest_test_run(get_conn)
        history = get_test_history(get_conn, limit=10)
        planned_cases = [
            "Admin login", "Student login", "Student registration",
            "Examination creation", "Question creation (MCQ & Programming)",
            "MCQ submission & auto-grading", "Programming submission",
            "Sandboxed code execution (Python & Java)", "GitHub integration & commit guard",
            "Result generation", "Database storage & migrations",
            "Docker deployment configuration", "Webcam functionality", "Alert management",
        ]
        return render_template(
            "testing_dashboard.html",
            project_title=project_title,
            latest_run=latest_run,
            history=history,
            planned_cases=planned_cases,
        )

    @se_bp.route("/testing/run", methods=["POST"])
    @se_bp.route("/se-hub/testing/run", methods=["POST"])
    @role_required("admin", "faculty")
    def testing_run():
        csrf_resp = _reject_csrf_if_invalid()
        if csrf_resp is not None:
            return csrf_resp

        report = run_application_tests(get_conn)
        log_integration_activity(
            get_conn, "testing", "Executed automated test suite", report["status"],
            f"{report['passed_tests']}/{report['total_tests']} passed in {report['duration_ms']} ms",
        )
        if report["status"] == "Passed":
            flash(f"All {report['passed_tests']} of {report['total_tests']} tests passed in {report['duration_ms']} ms.", "success")
        else:
            flash(f"Test run finished with {report['failed_tests']} failure(s) out of {report['total_tests']} tests.", "error")
        return redirect(url_for("se_hub.testing_dashboard"))

    @se_bp.route("/testing/report/<fmt>")
    @role_required("admin", "faculty")
    def testing_download_report(fmt):
        latest_run = get_latest_test_run(get_conn)
        if not latest_run:
            flash("Run the automated tests first to generate a downloadable report.", "error")
            return redirect(url_for("se_hub.testing_dashboard"))
        fmt = fmt.lower().strip()
        if fmt == "pdf":
            return Response(
                export_test_report_pdf(latest_run),
                mimetype="application/pdf",
                headers={"Content-Disposition": 'attachment; filename="proctorsecure_qa_report.pdf"'},
            )
        return Response(
            export_test_report_csv(latest_run),
            mimetype="text/csv",
            headers={"Content-Disposition": 'attachment; filename="proctorsecure_qa_report.csv"'},
        )

    # =================================================
    # MODULE 12 & REPORTS
    # =================================================
    @se_bp.route("/reports")
    @role_required("admin", "faculty")
    def reports_dashboard():
        latest_test = get_latest_test_run(get_conn)
        with closing(get_conn()) as conn:
            counts = {
                "results": conn.execute("SELECT COUNT(*) FROM examination_results").fetchone()[0] + conn.execute("SELECT COUNT(*) FROM exam_submissions").fetchone()[0],
                "programming": conn.execute("SELECT COUNT(*) FROM programming_submissions").fetchone()[0],
                "alerts": conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0],
                "tasks": conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
            }
        return render_template(
            "reports.html",
            project_title=project_title,
            counts=counts,
            latest_test=latest_test,
            concepts=SE_CONCEPTS_CATALOG,
        )

    @se_bp.route("/reports/export/<report_type>/<fmt>")
    @role_required("admin", "faculty")
    def export_report(report_type, fmt):
        if report_type not in ("results", "programming", "alerts", "projects"):
            abort(404)
        payload, mime, filename = generate_report_export(get_conn, report_type, fmt)
        return Response(
            payload,
            mimetype=mime,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @se_bp.route("/se-concepts")
    @se_bp.route("/se-hub/concepts")
    @role_required("admin", "faculty")
    def concepts_demo():
        return render_template(
            "se_concepts_demo.html",
            project_title=project_title,
            concepts_catalog=SE_CONCEPTS_CATALOG,
        )

    # =================================================
    # SETTINGS (ADMIN)
    # =================================================
    @se_bp.route("/se-hub/settings")
    @se_bp.route("/settings")
    @role_required("admin")
    def system_settings():
        jira_cfg = get_jira_config()
        github_cfg = get_github_config()
        docker_info = get_docker_status(get_conn=get_conn)
        metadata = get_integration_metadata(get_conn)

        jira_status = metadata.get("jira", {}).get("status") if jira_cfg["configured"] else "Not Connected"
        github_status = metadata.get("github", {}).get("status") if github_cfg["configured"] else "Not Connected"
        docker_status = (
            "Connected" if docker_info["engine_running"]
            else ("Connection Failed" if docker_info["cli_available"] else "Not Connected")
        )

        return render_template(
            "integration_settings.html",
            project_title=project_title,
            jira_cfg=jira_cfg,
            github_cfg=github_cfg,
            jira_secret=mask_secret_status("JIRA_API_TOKEN"),
            github_secret=mask_secret_status("GITHUB_TOKEN"),
            jira_meta=metadata.get("jira", {}),
            github_meta=metadata.get("github", {}),
            jira_status=jira_status or "Not Connected",
            github_status=github_status or "Not Connected",
            drawio_status="Connected" if DIAGRAMS_DIR.exists() else "Not Connected",
            docker_status=docker_status,
            docker_info=docker_info,
        )

    @se_bp.route("/settings/save", methods=["POST"])
    @se_bp.route("/se-hub/settings/save", methods=["POST"])
    @role_required("admin")
    def integration_settings_save():
        csrf_resp = _reject_csrf_if_invalid()
        if csrf_resp is not None:
            return csrf_resp

        provider = request.form.get("provider", "").strip().lower()
        if provider == "jira":
            base_url = request.form.get("jira_base_url", "").strip().rstrip("/")
            email = request.form.get("jira_email", "").strip()
            project_key = request.form.get("jira_project_key", "").strip().upper()
            new_token = request.form.get("jira_api_token", "").strip()

            err = validate_jira_inputs(base_url, email, project_key)
            if err:
                flash(err, "error")
                return redirect(url_for("se_hub.system_settings") + "#jira")

            token_to_save = new_token or get_env_value("JIRA_API_TOKEN")
            if not token_to_save:
                flash("Jira API token is required.", "error")
                return redirect(url_for("se_hub.system_settings") + "#jira")

            update_env_values({
                "JIRA_BASE_URL": base_url,
                "JIRA_EMAIL": email,
                "JIRA_PROJECT_KEY": project_key,
                "JIRA_API_TOKEN": token_to_save,
            })
            test_res = test_jira_connection()
            upsert_integration_status(
                get_conn, "jira", test_res["status"],
                configured_summary=f"{base_url} ({project_key})",
                last_error="" if test_res["connected"] else test_res["message"],
            )
            flash(test_res["message"], "success" if test_res["connected"] else "error")
            return redirect(url_for("se_hub.system_settings") + "#jira")

        if provider == "github":
            username = request.form.get("github_username", "").strip()
            owner = request.form.get("github_owner", "").strip()
            repo = request.form.get("github_repo", "").strip()
            branch = request.form.get("github_branch", "main").strip() or "main"
            sub_owner = request.form.get("github_submissions_owner", "").strip() or owner
            sub_repo = request.form.get("github_submissions_repo", "").strip() or repo
            sub_path = request.form.get("github_submissions_path", "ProctorSecure-Submissions").strip().strip("/")
            new_token = request.form.get("github_token", "").strip()

            err = validate_github_inputs(username, owner, repo)
            if err:
                flash(err, "error")
                return redirect(url_for("se_hub.system_settings") + "#github")

            token_to_save = new_token or get_env_value("GITHUB_TOKEN")
            if not token_to_save:
                flash("GitHub Personal Access Token is required.", "error")
                return redirect(url_for("se_hub.system_settings") + "#github")

            update_env_values({
                "GITHUB_USERNAME": username,
                "GITHUB_OWNER": owner,
                "GITHUB_REPO": repo,
                "GITHUB_BRANCH": branch,
                "GITHUB_SUBMISSIONS_OWNER": sub_owner,
                "GITHUB_SUBMISSIONS_REPO": sub_repo,
                "GITHUB_SUBMISSIONS_PATH": sub_path,
                "GITHUB_TOKEN": token_to_save,
            })
            test_res = test_github_connection()
            upsert_integration_status(
                get_conn, "github", test_res["status"],
                configured_summary=f"{owner}/{repo}",
                last_error="" if test_res["connected"] else test_res["message"],
            )
            flash(test_res["message"], "success" if test_res["connected"] else "error")
            return redirect(url_for("se_hub.system_settings") + "#github")

        flash("Unknown integration provider.", "error")
        return redirect(url_for("se_hub.system_settings"))

    @se_bp.route("/settings/test", methods=["POST"])
    @se_bp.route("/se-hub/settings/test", methods=["POST"])
    @role_required("admin")
    def integration_settings_test():
        csrf_resp = _reject_csrf_if_invalid()
        if csrf_resp is not None:
            return csrf_resp

        provider = request.form.get("provider", "").strip().lower()
        if provider == "jira":
            res = test_jira_connection()
            flash(res["message"], "success" if res["connected"] else "error")
            return redirect(url_for("se_hub.system_settings") + "#jira")
        if provider == "github":
            res = test_github_connection()
            flash(res["message"], "success" if res["connected"] else "error")
            return redirect(url_for("se_hub.system_settings") + "#github")
        if provider == "docker":
            info = get_docker_status(get_conn=get_conn)
            flash(info["engine_message"], "success" if info["engine_running"] else "error")
            return redirect(url_for("se_hub.system_settings") + "#docker")
        if provider == "drawio":
            listing = list_diagrams_with_files(get_conn)
            flash(f"Draw.io diagram store ready ({len(listing['diagrams'])} diagrams).", "success")
            return redirect(url_for("se_hub.system_settings") + "#drawio")
        return redirect(url_for("se_hub.system_settings"))

    # Legacy alias
    @se_bp.route("/se-hub/")
    @role_required("admin", "faculty")
    def hub_home():
        return redirect(url_for("dashboard" if session.get("role") == "admin" else "faculty_dashboard"))

    return se_bp
