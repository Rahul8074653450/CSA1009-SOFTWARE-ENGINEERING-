"""Automated Python unittest runner, structured metrics, and report export."""

import csv
import io
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List

from fpdf import FPDF

from integrations.db_migrations import ensure_data_directories, save_test_run

BASE_DIR = Path(__file__).resolve().parent.parent
TEST_SUITE_PATH = BASE_DIR / "tests" / "test_proctorsecure.py"


def run_application_tests(get_conn: Callable[[], sqlite3.Connection]) -> Dict[str, Any]:
    """Execute the ProctorSecure unittest suite in an isolated process and persist results."""
    start = time.perf_counter()

    inline_runner = (
        "import json, sys; "
        "sys.path.insert(0, r'" + str(BASE_DIR).replace("'", "\\'") + "'); "
        "from tests.test_proctorsecure import run_structured_suite; "
        "print(json.dumps(run_structured_suite()))"
    )

    try:
        proc = subprocess.run(
            [sys.executable, "-c", inline_runner],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=90,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        duration_ms = int((time.perf_counter() - start) * 1000)
        report_items = [{
            "name": "Test Suite Timeout",
            "expected": "Complete within 90 seconds",
            "actual": "Timed out after 90 seconds",
            "status": "Fail",
            "duration_ms": duration_ms,
            "failure_details": "Process exceeded 90s timeout.",
            "executed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }]
        save_test_run(get_conn, 1, 0, 1, duration_ms, "Failed", report_items)
        return {
            "total_tests": 1,
            "passed_tests": 0,
            "failed_tests": 1,
            "duration_ms": duration_ms,
            "status": "Failed",
            "report_items": report_items,
        }

    duration_ms = int((time.perf_counter() - start) * 1000)
    stdout = (proc.stdout or "").strip()

    if proc.returncode != 0 or not stdout:
        err_msg = (proc.stderr or stdout or "Test runner exited with an error.")[:500]
        report_items = [{
            "name": "Test Runner Execution",
            "expected": "Execute unittest suite cleanly",
            "actual": err_msg,
            "status": "Fail",
            "duration_ms": duration_ms,
            "failure_details": err_msg,
            "executed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }]
        save_test_run(get_conn, 1, 0, 1, duration_ms, "Failed", report_items)
        return {
            "total_tests": 1,
            "passed_tests": 0,
            "failed_tests": 1,
            "duration_ms": duration_ms,
            "status": "Failed",
            "report_items": report_items,
        }

    last_line = stdout.splitlines()[-1]
    data = json.loads(last_line)
    total = int(data.get("total_tests", 0))
    passed = int(data.get("passed_tests", 0))
    failed = int(data.get("failed_tests", 0))
    measured_ms = int(data.get("duration_ms", duration_ms))
    overall_status = "Passed" if failed == 0 and total > 0 else "Failed"
    items: List[Dict[str, Any]] = data.get("report_items", [])

    run_id = save_test_run(
        get_conn,
        total_tests=total,
        passed_tests=passed,
        failed_tests=failed,
        duration_ms=measured_ms,
        status=overall_status,
        report_items=items,
    )

    # Save report artifact in data/reports/
    dirs = ensure_data_directories()
    (dirs["reports"] / f"qa_test_report_{run_id}.json").write_text(
        json.dumps({
            "run_id": run_id,
            "status": overall_status,
            "total_tests": total,
            "passed_tests": passed,
            "failed_tests": failed,
            "duration_ms": measured_ms,
            "report_items": items,
        }, indent=2),
        encoding="utf-8",
    )

    return {
        "id": run_id,
        "total_tests": total,
        "passed_tests": passed,
        "failed_tests": failed,
        "duration_ms": measured_ms,
        "status": overall_status,
        "report_items": items,
    }


def export_test_report_csv(run_data: Dict[str, Any]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["#", "Test Name", "Status", "Duration (ms)", "Expected", "Actual", "Failure Details", "Executed At"])
    for idx, item in enumerate(run_data.get("report_items", []), start=1):
        writer.writerow([
            idx,
            item.get("name", ""),
            item.get("status", ""),
            item.get("duration_ms", 0),
            item.get("expected", ""),
            item.get("actual", ""),
            item.get("failure_details", ""),
            item.get("executed_at", ""),
        ])
    return buf.getvalue().encode("utf-8")


def export_test_report_pdf(run_data: Dict[str, Any]) -> bytes:
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(0, 10, "ProctorSecure - Automated Software Testing & QA Report", ln=True)
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(
        0, 7,
        f"Run ID: {run_data.get('id', 'Latest')} | Status: {run_data.get('status')} | "
        f"Passed: {run_data.get('passed_tests')}/{run_data.get('total_tests')} | "
        f"Duration: {run_data.get('duration_ms')} ms | Run At: {run_data.get('run_at', '')}",
        ln=True,
    )
    pdf.ln(4)

    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(10, 8, "#", 1)
    pdf.cell(55, 8, "Test Case", 1)
    pdf.cell(20, 8, "Status", 1)
    pdf.cell(22, 8, "Time(ms)", 1)
    pdf.cell(90, 8, "Expected", 1)
    pdf.cell(80, 8, "Actual", 1, ln=True)

    pdf.set_font("Helvetica", "", 8)
    for idx, item in enumerate(run_data.get("report_items", []), start=1):
        pdf.cell(10, 7, str(idx), 1)
        pdf.cell(55, 7, str(item.get("name", ""))[:32], 1)
        pdf.cell(20, 7, str(item.get("status", "")), 1)
        pdf.cell(22, 7, str(item.get("duration_ms", 0)), 1)
        pdf.cell(90, 7, str(item.get("expected", ""))[:52], 1)
        pdf.cell(80, 7, str(item.get("actual", ""))[:46], 1, ln=True)

    out = pdf.output(dest="S")
    return bytes(out) if isinstance(out, (bytes, bytearray)) else out.encode("latin-1")
