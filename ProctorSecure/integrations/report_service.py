"""CSV and PDF report generation for Examination Results, Submissions, Alerts, and Projects."""

from contextlib import closing
import csv
import io
import sqlite3
from typing import Callable, List, Tuple

from fpdf import FPDF

from integrations.db_migrations import ensure_data_directories


def generate_report_export(
    get_conn: Callable[[], sqlite3.Connection],
    report_type: str,
    fmt: str,
) -> Tuple[bytes, str, str]:
    """Generate real CSV or PDF reports from SQLite records and persist a copy in data/reports/."""
    dirs = ensure_data_directories()
    headers: List[str] = []
    rows: List[List[str]] = []
    title = "ProctorSecure Report"

    with closing(get_conn()) as conn:
        if report_type == "results":
            title = "Examination Results Report"
            headers = ["Exam", "Subject", "Student", "Reg No", "MCQ", "Programming", "Total", "Max", "%", "Status", "Evaluated At"]
            db_rows = conn.execute("""
                SELECT e.exam_name, e.subject, r.student_name, r.registration_number,
                       r.mcq_marks, r.programming_marks, r.total_marks_obtained,
                       r.max_marks, r.percentage, r.result_status, r.evaluated_at
                FROM examination_results r
                JOIN examinations e ON e.id = r.exam_id
                ORDER BY r.evaluated_at DESC
            """).fetchall()
            if not db_rows:
                # Fallback to exam_submissions if examination_results is not yet populated
                db_rows = conn.execute("""
                    SELECT e.exam_name, e.subject, s.student_name, s.registration_number,
                           s.marks_obtained AS mcq_marks, 0 AS programming_marks,
                           s.marks_obtained AS total_marks_obtained, s.total_marks AS max_marks,
                           ROUND(CASE WHEN s.total_marks > 0 THEN (s.marks_obtained * 100.0 / s.total_marks) ELSE 0 END, 2) AS percentage,
                           'Evaluated' AS result_status, s.submitted_at AS evaluated_at
                    FROM exam_submissions s
                    JOIN examinations e ON e.id = s.exam_id
                    ORDER BY s.submitted_at DESC
                """).fetchall()
            rows = [[str(r[i]) for i in range(len(headers))] for r in db_rows]

        elif report_type == "programming":
            title = "Programming Submissions Report"
            headers = ["Exam", "Question", "Student", "Reg No", "Language", "Tests", "Marks", "GitHub Status", "Commit SHA", "Submitted At"]
            db_rows = conn.execute("""
                SELECT e.exam_name, pq.title, ps.student_name, ps.registration_number,
                       ps.language, (ps.test_passed || '/' || ps.test_total),
                       (ps.marks_obtained || '/' || ps.max_marks),
                       ps.github_status, SUBSTR(ps.github_commit_sha, 1, 7), ps.submitted_at
                FROM programming_submissions ps
                JOIN examinations e ON e.id = ps.exam_id
                JOIN programming_questions pq ON pq.id = ps.question_id
                ORDER BY ps.id DESC
            """).fetchall()
            rows = [[str(r[i]) for i in range(len(headers))] for r in db_rows]

        elif report_type == "alerts":
            title = "Surveillance Alerts Report"
            headers = ["ID", "Event", "Description", "Severity", "Review Status", "Timestamp"]
            db_rows = conn.execute("""
                SELECT id, event, description, severity, review_status, created_at
                FROM alerts ORDER BY id DESC
            """).fetchall()
            rows = [[str(r[i]) for i in range(len(headers))] for r in db_rows]

        else:  # projects
            title = "Project & Task Management Report"
            headers = ["Key", "Title", "Status", "Priority", "Assignee", "Deadline", "Updated At"]
            db_rows = conn.execute("""
                SELECT task_key, title, status, priority, assigned_to_name, deadline, updated_at
                FROM tasks ORDER BY id ASC
            """).fetchall()
            rows = [[str(r[i]) for i in range(len(headers))] for r in db_rows]

    ext = "pdf" if fmt == "pdf" else "csv"
    filename = f"proctorsecure_{report_type}_report.{ext}"

    if ext == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        writer.writerows(rows)
        payload = buf.getvalue().encode("utf-8")
        mime = "text/csv"
    else:
        pdf = FPDF(orientation="L", unit="mm", format="A4")
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 15)
        pdf.cell(0, 10, f"ProctorSecure - {title}", ln=True)
        pdf.set_font("Helvetica", "", 10)
        pdf.cell(0, 6, f"Total Records: {len(rows)}", ln=True)
        pdf.ln(3)

        col_w = max(20, int(275 / max(len(headers), 1)))
        pdf.set_font("Helvetica", "B", 8)
        for h in headers:
            pdf.cell(col_w, 7, h[:16], 1)
        pdf.ln()

        pdf.set_font("Helvetica", "", 7)
        for row in rows[:60]:
            for cell in row:
                pdf.cell(col_w, 6, str(cell)[:18], 1)
            pdf.ln()

        out = pdf.output(dest="S")
        payload = bytes(out) if isinstance(out, (bytes, bytearray)) else out.encode("latin-1")
        mime = "application/pdf"

    target_dir = dirs["examination_results"] if report_type == "results" else dirs["reports"]
    (target_dir / filename).write_bytes(payload)
    return payload, mime, filename
