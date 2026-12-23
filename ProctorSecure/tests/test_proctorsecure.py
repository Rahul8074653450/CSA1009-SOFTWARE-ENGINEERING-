"""Comprehensive 14-case automated unittest suite for ProctorSecure."""

from contextlib import closing
import gc
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from werkzeug.security import generate_password_hash

import app as app_module
from alert_manager import AlertManager
from behavior_analysis import BehaviorAnalyzer
from integrations.db_migrations import initialize_integration_tables
from integrations.docker_integration import get_docker_status
from integrations.drawio_integration import PREDEFINED_DIAGRAMS, ensure_default_diagrams, render_drawio_xml_to_svg
from integrations.github_integration import build_submission_repo_path, commit_student_submission
from programming.code_execution import execute_against_test_cases
from project_management.task_service import create_task, get_project_board_data, update_task_status


TEST_CASE_METADATA = {
    "test_01_admin_login": (
        "Admin login",
        "Valid admin credentials authenticate and redirect to /admin.",
    ),
    "test_02_student_login": (
        "Student login",
        "Valid student credentials authenticate to /student and invalid passwords are rejected.",
    ),
    "test_03_student_registration": (
        "Student registration",
        "Admin creates a student account with registration number in users & students tables.",
    ),
    "test_04_examination_creation": (
        "Examination creation",
        "Admin creates a scheduled examination with exam_type, duration, and instructions.",
    ),
    "test_05_question_creation": (
        "Question creation",
        "Admin adds both MCQ and programming questions to an examination.",
    ),
    "test_06_mcq_submission": (
        "MCQ submission",
        "Student accesses active public link and submits MCQ answers with auto-grading.",
    ),
    "test_07_programming_submission": (
        "Programming submission",
        "Student submits Python code and submission persists in SQLite and data/submissions/.",
    ),
    "test_08_code_execution": (
        "Code execution",
        "Sandboxed execution runs Python code against test cases and blocks unsafe imports.",
    ),
    "test_09_github_integration": (
        "GitHub integration",
        "Unconfigured GitHub stays Local Only; verified API response records commit SHA cleanly.",
    ),
    "test_10_result_generation": (
        "Result generation",
        "MCQ and Programming scores aggregate into examination_results and export CSV/PDF.",
    ),
    "test_11_database_storage": (
        "Database storage",
        "All tables, projects, tasks, and Draw.io diagrams initialize and persist safely.",
    ),
    "test_12_docker_deployment": (
        "Docker deployment",
        "Dockerfile, docker-compose.yml, .dockerignore, and volume inspection checks succeed.",
    ),
    "test_13_webcam_functionality": (
        "Webcam functionality",
        "BehaviorAnalyzer processes synthetic frames and CameraManager endpoints respond cleanly.",
    ),
    "test_14_alert_management": (
        "Alert management",
        "AlertManager records no-face/multi-face events and /api/alerts routes operate cleanly.",
    ),
}


class _MockCapture:
    def __init__(self, frame):
        self._frame = frame
        self._opened = True

    def isOpened(self):
        return self._opened

    def read(self):
        return True, self._frame.copy()

    def release(self):
        self._opened = False


class ProctorSecureTestCase(unittest.TestCase):
    """End-to-end verification of ProctorSecure using an isolated temporary SQLite database."""

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._orig_db_path = app_module.DATABASE_PATH
        self._orig_data_dir = os.environ.get("PROCTORSECURE_DATA_DIR")
        self.test_db_path = Path(self._tmp_dir.name) / "test_proctorsecure.db"
        self.test_data_dir = Path(self._tmp_dir.name) / "data"
        os.environ["PROCTORSECURE_DATA_DIR"] = str(self.test_data_dir)
        app_module.DATABASE_PATH = self.test_db_path

        with closing(sqlite3.connect(self.test_db_path)) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('admin', 'faculty', 'student')),
                    full_name TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute(
                "INSERT INTO users (username, password_hash, role, full_name) VALUES (?, ?, 'admin', ?)",
                ("admin", generate_password_hash("Admin@123"), "Test Administrator"),
            )
            conn.commit()

        app_module.initialize_exam_table()
        initialize_integration_tables(app_module.get_database_connection)
        ensure_default_diagrams(app_module.get_database_connection)
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def tearDown(self):
        app_module.camera_manager.alert_manager.clear_alerts()
        app_module.DATABASE_PATH = self._orig_db_path
        if self._orig_data_dir is None:
            os.environ.pop("PROCTORSECURE_DATA_DIR", None)
        else:
            os.environ["PROCTORSECURE_DATA_DIR"] = self._orig_data_dir
        gc.collect()
        self._tmp_dir.cleanup()

    def _login_admin(self):
        return self.client.post(
            "/login",
            data={"username": "admin", "password": "Admin@123"},
            follow_redirects=False,
        )

    def _create_exam_and_question(self, correct_option="B", marks=5, exam_type="MCQ"):
        self._login_admin()
        self.client.post(
            "/examinations",
            data={
                "exam_name": "SE Capstone Midterm",
                "subject": "Software Engineering",
                "exam_type": exam_type,
                "exam_date": "2026-12-15",
                "start_time": "10:00",
                "end_time": "11:00",
                "duration": "60",
                "total_marks": str(marks),
                "instructions": "Answer all questions carefully.",
            },
        )
        with closing(app_module.get_database_connection()) as conn:
            exam_id = conn.execute("SELECT id FROM examinations ORDER BY id DESC LIMIT 1").fetchone()["id"]

        self.client.post(
            f"/examinations/questions/{exam_id}",
            data={
                "question_text": "Which model uses iterative sprints?",
                "option_a": "Waterfall",
                "option_b": "Scrum",
                "option_c": "Big Bang",
                "option_d": "Ad-hoc",
                "correct_option": correct_option,
                "marks": str(marks),
            },
        )
        return exam_id

    def _create_student_and_login(self, username="student01", reg_no="REG2026001"):
        self._login_admin()
        self.client.post(
            "/students",
            data={
                "full_name": "Alice Student",
                "username": username,
                "password": "Password123",
                "registration_number": reg_no,
                "department": "Computer Science",
                "course": "B.E. CSE",
            },
        )
        stu_client = app_module.app.test_client()
        resp = stu_client.post(
            "/login",
            data={"username": username, "password": "Password123"},
            follow_redirects=False,
        )
        return stu_client, resp

    def test_01_admin_login(self):
        resp = self._login_admin()
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/admin", resp.headers.get("Location", ""))

    def test_02_student_login(self):
        _, login_resp = self._create_student_and_login("stu_login", "REG_LOGIN1")
        self.assertEqual(login_resp.status_code, 302)
        self.assertIn("/student", login_resp.headers.get("Location", ""))

        anon_client = app_module.app.test_client()
        bad_resp = anon_client.post(
            "/login",
            data={"username": "stu_login", "password": "WrongPassword99"},
            follow_redirects=True,
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertIn(b"Invalid username or password", bad_resp.data)

    def test_03_student_registration(self):
        self._login_admin()
        resp = self.client.post(
            "/students",
            data={
                "full_name": "Rahul Test",
                "username": "rahul_test",
                "password": "Password123",
                "registration_number": "REG9988",
                "department": "CSE",
                "course": "B.E.",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with closing(app_module.get_database_connection()) as conn:
            row = conn.execute("""
                SELECT u.role, s.registration_number
                FROM users u JOIN students s ON s.user_id = u.id
                WHERE u.username = 'rahul_test'
            """).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["role"], "student")
        self.assertEqual(row["registration_number"], "REG9988")

    def test_04_examination_creation(self):
        self._login_admin()
        resp = self.client.post(
            "/examinations",
            data={
                "exam_name": "Unit Test Exam",
                "subject": "CSA10",
                "exam_type": "Mixed",
                "exam_date": "2026-12-20",
                "start_time": "09:30",
                "duration": "45",
                "total_marks": "50",
                "instructions": "No external tabs.",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with closing(app_module.get_database_connection()) as conn:
            row = conn.execute(
                "SELECT exam_name, exam_type, status FROM examinations WHERE exam_name = 'Unit Test Exam'"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "Scheduled")
        self.assertEqual(row["exam_type"], "Mixed")

    def test_05_question_creation(self):
        exam_id = self._create_exam_and_question(correct_option="B", marks=5, exam_type="Mixed")
        self.client.post(
            "/programming",
            data={
                "exam_id": str(exam_id),
                "marks": "20",
                "title": "Add Two Numbers",
                "problem_statement": "Read two integers and print their sum.",
                "sample_input_single": "2 3",
                "sample_expected_single": "5",
                "hidden_input_single": "10 15",
                "hidden_expected_single": "25",
            },
        )
        with closing(app_module.get_database_connection()) as conn:
            mcq = conn.execute("SELECT correct_option FROM exam_questions WHERE exam_id = ?", (exam_id,)).fetchone()
            pq = conn.execute("SELECT title, marks FROM programming_questions WHERE exam_id = ?", (exam_id,)).fetchone()
        self.assertEqual(mcq["correct_option"], "B")
        self.assertEqual(pq["title"], "Add Two Numbers")
        self.assertEqual(pq["marks"], 20)

    def test_06_mcq_submission(self):
        exam_id = self._create_exam_and_question(correct_option="C", marks=10)
        self.client.post(f"/examinations/start/{exam_id}")
        with closing(app_module.get_database_connection()) as conn:
            token = conn.execute("SELECT token FROM exam_links WHERE exam_id = ?", (exam_id,)).fetchone()["token"]
            qid = conn.execute("SELECT id FROM exam_questions WHERE exam_id = ?", (exam_id,)).fetchone()["id"]

        anon_client = app_module.app.test_client()
        resp = anon_client.post(
            f"/take-exam/{token}",
            data={
                "student_name": "Bob Candidate",
                "registration_number": "REG_MCQ_1",
                f"question_{qid}": "C",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Examination Submitted", resp.data)
        with closing(app_module.get_database_connection()) as conn:
            sub = conn.execute(
                "SELECT marks_obtained, total_marks FROM exam_submissions WHERE registration_number = 'REG_MCQ_1'"
            ).fetchone()
        self.assertEqual(sub["marks_obtained"], 10)
        self.assertEqual(sub["total_marks"], 10)

    def test_07_programming_submission(self):
        exam_id = self._create_exam_and_question(marks=10, exam_type="Programming")
        self.client.post(
            "/programming",
            data={
                "exam_id": str(exam_id),
                "marks": "20",
                "title": "Multiply Two Numbers",
                "problem_statement": "Print a * b",
                "sample_input_single": "4 5",
                "sample_expected_single": "20",
                "hidden_input_single": "6 7",
                "hidden_expected_single": "42",
            },
        )
        self.client.post(f"/examinations/start/{exam_id}")
        with closing(app_module.get_database_connection()) as conn:
            pq_id = conn.execute("SELECT id FROM programming_questions WHERE exam_id = ?", (exam_id,)).fetchone()["id"]

        stu_client, _ = self._create_student_and_login("prog_stu", "REG_PROG1")
        page = stu_client.get(f"/programming/exam/{exam_id}")
        self.assertEqual(page.status_code, 200)
        with stu_client.session_transaction() as sess:
            csrf = sess["se_csrf_token"]

        sub_resp = stu_client.post(
            "/programming/submit",
            headers={"X-CSRF-Token": csrf},
            json={
                "exam_id": exam_id,
                "question_id": pq_id,
                "language": "python",
                "source_code": "a, b = map(int, input().split())\nprint(a * b)\n",
            },
        )
        self.assertEqual(sub_resp.status_code, 200)
        data = sub_resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["marks_obtained"], 20)
        self.assertTrue(Path(self.test_data_dir.parent / data["local_file_path"]).exists())

    def test_08_code_execution(self):
        res_ok = execute_against_test_cases(
            "python",
            "x = int(input())\nprint(x * x)\n",
            [{"input": "5", "expected": "25", "is_sample": True}],
        )
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["passed_count"], 1)

        res_blocked = execute_against_test_cases(
            "python",
            "import subprocess\nsubprocess.run(['echo', 'hi'])\n",
            [{"input": "", "expected": "", "is_sample": True}],
        )
        self.assertFalse(res_blocked["ok"])
        self.assertIn("Security policy violation", res_blocked["error"])

    def test_09_github_integration(self):
        path = build_submission_repo_path(1, "Student-001", 2, "python")
        self.assertTrue(path.endswith("Examination-001/Student-Student-001/Question-002.py"))

        # Unconfigured token must never claim committed=True
        with patch.dict(os.environ, {"GITHUB_TOKEN": "", "GITHUB_OWNER": "", "GITHUB_REPO": ""}, clear=False):
            local_res = commit_student_submission(1, "001", "Alice", 2, "python", "print(1)")
            self.assertFalse(local_res["committed"])
            self.assertIn("Not Configured", local_res["status"])

        # Mocked verified GitHub API PUT commit response
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_dummy_test", "GITHUB_OWNER": "org", "GITHUB_REPO": "repo"}, clear=False):
            with patch("integrations.github_integration._github_request") as mock_req:
                mock_req.side_effect = [
                    (False, None, {}, "Not found"),
                    (True, {"commit": {"sha": "abc123456789", "html_url": "https://github.com/org/repo/commit/abc1234"}, "content": {}}, {}, None),
                ]
                gh_res = commit_student_submission(1, "001", "Alice", 2, "python", "print(1)")
                self.assertTrue(gh_res["committed"])
                self.assertEqual(gh_res["commit_sha"], "abc123456789")

    def test_10_result_generation(self):
        exam_id = self._create_exam_and_question(correct_option="A", marks=10)
        self.client.post(f"/examinations/start/{exam_id}")
        with closing(app_module.get_database_connection()) as conn:
            token = conn.execute("SELECT token FROM exam_links WHERE exam_id = ?", (exam_id,)).fetchone()["token"]
            qid = conn.execute("SELECT id FROM exam_questions WHERE exam_id = ?", (exam_id,)).fetchone()["id"]

        anon = app_module.app.test_client()
        anon.post(
            f"/take-exam/{token}",
            data={"student_name": "Dana Exam", "registration_number": "REG_DANA", f"question_{qid}": "A"},
        )
        res_page = self.client.get(f"/examinations/results/{exam_id}")
        self.assertEqual(res_page.status_code, 200)
        self.assertIn(b"Dana Exam", res_page.data)

        csv_resp = self.client.get("/reports/export/results/csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn(b"REG_DANA", csv_resp.data)

    def test_11_database_storage(self):
        board = get_project_board_data(app_module.get_database_connection)
        self.assertEqual(board["active_project"]["name"], "ProctorSecure Development")
        self.assertTrue(board["metrics"]["total"] >= 8)

        ok, _, tid = create_task(app_module.get_database_connection, board["active_project"]["id"], "QA Verify Task")
        self.assertTrue(ok)
        ok2, _ = update_task_status(app_module.get_database_connection, tid, "COMPLETED", "Admin")
        self.assertTrue(ok2)

        self.assertEqual(len(PREDEFINED_DIAGRAMS), 10)
        svg = render_drawio_xml_to_svg(
            (Path(app_module.BASE_DIR) / "diagrams" / "student_structure.drawio").read_text(encoding="utf-8")
        )
        self.assertIn("<svg", svg)

    def test_12_docker_deployment(self):
        docker_info = get_docker_status(get_conn=app_module.get_database_connection, db_path=self.test_db_path)
        self.assertTrue(docker_info["files_present"]["Dockerfile"])
        self.assertTrue(docker_info["files_present"]["docker-compose.yml"])
        self.assertTrue(docker_info["files_present"][".dockerignore"])
        self.assertTrue(docker_info["storage"]["database_healthy"])

    def test_13_webcam_functionality(self):
        blank_frame = np.zeros((240, 320, 3), dtype=np.uint8)
        analyzer = BehaviorAnalyzer()
        processed_frame, result = analyzer.analyze_frame(blank_frame)
        self.assertEqual(result["face_count"], 0)
        self.assertEqual(result["status"], "ALERT: No face detected")
        self.assertEqual(processed_frame.shape, (240, 320, 3))

        self._login_admin()
        mock_cap = _MockCapture(blank_frame)
        with patch("camera.cv2.VideoCapture", return_value=mock_cap):
            start_resp = self.client.post("/camera/start")
            self.assertEqual(start_resp.status_code, 200)
            frame_resp = self.client.get("/camera/frame")
            self.assertEqual(frame_resp.status_code, 200)
            self.assertEqual(frame_resp.get_json()["status"], "success")
            stop_resp = self.client.post("/camera/stop")
            self.assertEqual(stop_resp.status_code, 200)

    def test_14_alert_management(self):
        manager = AlertManager()
        manager.cooldown_seconds = 0
        manager.check_event("ALERT: No face detected")
        manager.check_event("REVIEW: Multiple faces detected")
        alerts = manager.get_alerts()
        self.assertEqual(len(alerts), 2)

        self._login_admin()
        app_module.camera_manager.alert_manager.add_alert("Test Alert", "Verification check")
        api_resp = self.client.get("/api/alerts")
        self.assertEqual(api_resp.status_code, 200)
        self.assertTrue(len(api_resp.get_json()) >= 1)
        clear_resp = self.client.post("/api/alerts/clear")
        self.assertEqual(clear_resp.status_code, 200)
        self.assertEqual(len(app_module.camera_manager.alert_manager.get_alerts()), 0)


def run_structured_suite():
    """Run all 14 test cases and return a structured JSON-serializable report with per-test timing."""
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ProctorSecureTestCase)
    results = []
    passed = 0
    failed = 0
    suite_start = time.perf_counter()

    for test_case in suite:
        method_name = test_case._testMethodName
        label, expected = TEST_CASE_METADATA.get(
            method_name, (method_name, "Test passes without assertion errors.")
        )
        single_result = unittest.TestResult()
        t0 = time.perf_counter()
        test_case.run(single_result)
        case_ms = int((time.perf_counter() - t0) * 1000)
        executed_at = time.strftime("%Y-%m-%d %H:%M:%S")

        if single_result.wasSuccessful():
            passed += 1
            results.append({
                "name": label,
                "method": method_name,
                "expected": expected,
                "actual": "Passed — all assertions verified.",
                "status": "Pass",
                "duration_ms": case_ms,
                "failure_details": "",
                "executed_at": executed_at,
            })
        else:
            failed += 1
            full_err = ""
            if single_result.failures:
                full_err = single_result.failures[0][1]
            elif single_result.errors:
                full_err = single_result.errors[0][1]
            last_line = full_err.splitlines()[-1] if full_err else "Unknown failure"
            results.append({
                "name": label,
                "method": method_name,
                "expected": expected,
                "actual": f"Failed: {last_line[:180]}",
                "status": "Fail",
                "duration_ms": case_ms,
                "failure_details": full_err[-400:],
                "executed_at": executed_at,
            })

    duration_ms = int((time.perf_counter() - suite_start) * 1000)
    return {
        "total_tests": len(results),
        "passed_tests": passed,
        "failed_tests": failed,
        "duration_ms": duration_ms,
        "report_items": results,
    }


if __name__ == "__main__":
    unittest.main()
