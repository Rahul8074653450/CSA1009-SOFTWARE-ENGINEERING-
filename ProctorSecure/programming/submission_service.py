"""Programming examination submission persistence, evaluation, and GitHub versioning."""

from contextlib import closing
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from integrations.db_migrations import ensure_data_directories, log_activity, log_integration_activity
from integrations.github_integration import commit_student_submission
from programming.code_execution import execute_against_test_cases


def _safe_slug(val: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (val or "").strip()).strip("-.")
    return cleaned[:48] or fallback


def parse_test_cases(raw_json: str, is_sample: bool) -> List[Dict[str, Any]]:
    try:
        items = json.loads(raw_json or "[]")
    except ValueError:
        return []
    parsed: List[Dict[str, Any]] = []
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                parsed.append({
                    "input": str(item.get("input") or ""),
                    "expected": str(item.get("expected") or ""),
                    "is_sample": is_sample,
                })
    return parsed


def recalculate_student_exam_result(
    connection: sqlite3.Connection,
    exam_id: int,
    registration_number: str,
    student_name: str,
    student_user_id: Optional[int] = None,
) -> None:
    """Aggregate MCQ + Programming marks into examination_results."""
    mcq_row = connection.execute("""
        SELECT marks_obtained, total_marks
        FROM exam_submissions
        WHERE exam_id = ? AND registration_number = ?
    """, (exam_id, registration_number)).fetchone()
    mcq_marks = int(mcq_row["marks_obtained"]) if mcq_row else 0
    mcq_total = int(mcq_row["total_marks"]) if mcq_row else 0

    # Latest programming submission per question for this student & exam
    prog_rows = connection.execute("""
        SELECT ps.question_id, ps.marks_obtained, ps.max_marks, ps.evaluation_status
        FROM programming_submissions ps
        JOIN (
            SELECT question_id, MAX(id) AS latest_id
            FROM programming_submissions
            WHERE exam_id = ? AND registration_number = ?
            GROUP BY question_id
        ) latest ON latest.latest_id = ps.id
    """, (exam_id, registration_number)).fetchall()

    prog_marks = sum(int(r["marks_obtained"]) for r in prog_rows)
    prog_total = sum(int(r["max_marks"]) for r in prog_rows)

    exam_row = connection.execute(
        "SELECT total_marks FROM examinations WHERE id = ?", (exam_id,)
    ).fetchone()
    configured_total = int(exam_row["total_marks"]) if exam_row else 0
    max_marks = max(mcq_total + prog_total, configured_total, 1)
    total_obtained = mcq_marks + prog_marks
    percentage = round((total_obtained / max_marks) * 100.0, 2)

    pending_prog = any(r["evaluation_status"] == "Pending" for r in prog_rows)
    result_status = "Pending Review" if pending_prog else "Evaluated"

    connection.execute("""
        INSERT INTO examination_results (
            exam_id, student_user_id, student_name, registration_number,
            mcq_marks, programming_marks, total_marks_obtained, max_marks,
            percentage, result_status, evaluated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(exam_id, registration_number) DO UPDATE SET
            student_user_id = COALESCE(excluded.student_user_id, examination_results.student_user_id),
            student_name = excluded.student_name,
            mcq_marks = excluded.mcq_marks,
            programming_marks = excluded.programming_marks,
            total_marks_obtained = excluded.total_marks_obtained,
            max_marks = excluded.max_marks,
            percentage = excluded.percentage,
            result_status = excluded.result_status,
            evaluated_at = CURRENT_TIMESTAMP
    """, (
        exam_id, student_user_id, student_name, registration_number,
        mcq_marks, prog_marks, total_obtained, max_marks,
        percentage, result_status,
    ))


def submit_programming_solution(
    get_conn: Callable[[], sqlite3.Connection],
    exam_id: int,
    question_id: int,
    student_user_id: Optional[int],
    student_name: str,
    registration_number: str,
    language: str,
    source_code: str,
) -> Dict[str, Any]:
    """Execute against sample + hidden tests, persist to SQLite + data/submissions/, and commit to GitHub if configured."""
    with closing(get_conn()) as conn:
        question = conn.execute(
            "SELECT * FROM programming_questions WHERE id = ? AND exam_id = ?",
            (question_id, exam_id),
        ).fetchone()
        if question is None:
            return {"ok": False, "error": "Programming question not found for this examination."}

    sample_cases = parse_test_cases(question["sample_test_cases_json"], is_sample=True)
    hidden_cases = parse_test_cases(question["hidden_test_cases_json"], is_sample=False)
    all_cases = sample_cases + hidden_cases

    exec_res = execute_against_test_cases(language, source_code, all_cases)
    passed_count = exec_res["passed_count"]
    total_count = max(exec_res["total_count"], 1)
    max_marks = int(question["marks"] or 10)
    auto_marks = round((passed_count / total_count) * max_marks) if exec_res["ok"] else 0

    # Persist local file under data/submissions/
    dirs = ensure_data_directories()
    ext = "py" if language == "python" else "java"
    reg_slug = _safe_slug(registration_number, "Student")
    exam_folder = dirs["submissions"] / f"Examination-{int(exam_id):03d}" / f"Student-{reg_slug}"
    exam_folder.mkdir(parents=True, exist_ok=True)
    latest_file = exam_folder / f"Question-{int(question_id):03d}.{ext}"
    latest_file.write_text(source_code, encoding="utf-8")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    version_file = exam_folder / f"Question-{int(question_id):03d}_v_{stamp}.{ext}"
    version_file.write_text(source_code, encoding="utf-8")
    rel_local_path = str(latest_file.relative_to(dirs["data"].parent)).replace("\\", "/")

    # Commit to GitHub (never fakes success)
    gh_res = commit_student_submission(
        exam_id=exam_id,
        registration_number=registration_number,
        student_name=student_name,
        question_id=question_id,
        language=language,
        source_code=source_code,
    )

    with closing(get_conn()) as conn:
        cursor = conn.execute("""
            INSERT INTO programming_submissions (
                exam_id, question_id, student_user_id, student_name, registration_number,
                language, source_code, local_file_path, github_repo, github_path,
                github_commit_sha, github_commit_url, github_status,
                test_passed, test_total, marks_obtained, max_marks, evaluation_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending')
        """, (
            exam_id, question_id, student_user_id, student_name, registration_number,
            language, source_code, rel_local_path,
            gh_res.get("repo_full_name", ""),
            gh_res.get("file_path", ""),
            gh_res.get("commit_sha", ""),
            gh_res.get("commit_url", ""),
            gh_res.get("status", "Local Only"),
            passed_count, exec_res["total_count"], auto_marks, max_marks,
        ))
        submission_id = int(cursor.lastrowid)

        for item in exec_res["results"]:
            conn.execute("""
                INSERT INTO test_case_results (
                    submission_id, case_index, is_sample, input_data,
                    expected_output, actual_output, passed, execution_time_ms, error_message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                submission_id,
                item["case_index"],
                1 if item["is_sample"] else 0,
                item["input"],
                item["expected"],
                item["actual"],
                1 if item["passed"] else 0,
                item["execution_time_ms"],
                item["error"],
            ))

        if gh_res.get("committed"):
            conn.execute("""
                INSERT INTO github_commits (
                    submission_id, repo_full_name, branch, file_path,
                    commit_sha, commit_message, commit_url, author_name, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Committed')
            """, (
                submission_id,
                gh_res["repo_full_name"],
                gh_res["branch"],
                gh_res["file_path"],
                gh_res["commit_sha"],
                gh_res.get("commit_message", "Programming submission"),
                gh_res["commit_url"],
                student_name,
            ))

        recalculate_student_exam_result(
            conn, exam_id, registration_number, student_name, student_user_id
        )
        conn.commit()

    log_activity(
        get_conn,
        registration_number,
        "student",
        "Programming Exam",
        f"Submitted Q#{question_id} ({language})",
        f"Passed {passed_count}/{exec_res['total_count']} tests | GitHub: {gh_res['status']}",
    )
    if gh_res.get("committed"):
        log_integration_activity(
            get_conn, "github", "Committed student submission", "Success",
            f"{gh_res['file_path']} ({gh_res['commit_sha'][:7]})",
        )

    return {
        "ok": True,
        "submission_id": submission_id,
        "execution": exec_res,
        "marks_obtained": auto_marks,
        "max_marks": max_marks,
        "local_file_path": rel_local_path,
        "github": gh_res,
    }
