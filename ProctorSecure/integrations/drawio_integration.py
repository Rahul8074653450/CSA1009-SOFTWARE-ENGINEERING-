"""Diagrams.net (Draw.io) software architecture, student structure & UML diagram integration."""

import html
import io
import re
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from fpdf import FPDF
from PIL import Image, ImageDraw

from integrations.db_migrations import get_all_diagrams_metadata, upsert_diagram_metadata

BASE_DIR = Path(__file__).resolve().parent.parent
DIAGRAMS_DIR = BASE_DIR / "diagrams"

PREDEFINED_DIAGRAMS: List[Dict[str, Any]] = [
    {
        "key": "student_structure",
        "title": "Student Structure Diagram",
        "diagram_type": "Hierarchy & ER",
        "filename": "student_structure.drawio",
        "description": (
            "Organizational hierarchy (Admin -> Faculty -> Create Exam/Add Questions/Evaluate/Monitor; "
            "Admin -> Students) and Student Relationship Structure (Name, Reg No, Department, Course, Exam, Submission, Result)."
        ),
        "spec_lines": [
            "Admin -> Faculty (Create Exam, Add Questions, Evaluate Results, Monitor Students)",
            "Admin -> Students (Student 001, Student 002, Student 003...)",
            "Student Profile -> Registration No, Department, Course -> Examination -> Submission -> Result",
        ],
    },
    {
        "key": "admin_faculty_structure",
        "title": "Admin and Faculty Structure Diagram",
        "diagram_type": "Role Hierarchy",
        "filename": "admin_faculty_structure.drawio",
        "description": (
            "Role-based governance across System Administrator (users, integrations, Docker, QA, settings) "
            "and Faculty (exams, programming evaluation, surveillance, tasks, reports)."
        ),
        "spec_lines": [
            "Administrator: Manage Users/Faculty, Configure GitHub/Docker, Run Automated QA, System Reports",
            "Faculty: Create Exams, Manage MCQ/Programming Questions, Review Code & GitHub Versions, Evaluate Results",
        ],
    },
    {
        "key": "exam_workflow",
        "title": "Examination Workflow Diagram",
        "diagram_type": "Process Workflow",
        "filename": "exam_workflow.drawio",
        "description": (
            "Smart examination lifecycle covering MCQ & Programming exam creation, enrollment, unique links, "
            "timed attempt, sandboxed code execution, GitHub commit, and result publication."
        ),
        "spec_lines": [
            "Create Exam (MCQ/Programming) -> Enroll Students -> Start & Generate Token Link",
            "Student Login/Link -> Timed Exam + Code Editor -> Submit -> Auto-Grade / Sandbox + GitHub -> Results",
        ],
    },
    {
        "key": "system_architecture",
        "title": "ProctorSecure System Architecture Diagram",
        "diagram_type": "System Architecture",
        "filename": "system_architecture.drawio",
        "description": (
            "Layered architecture: Glassmorphism UI -> Flask Core & RBAC -> Exam/Programming/Project/QA Services -> "
            "SQLite, OpenCV Surveillance, Docker Sandbox, GitHub REST API, and Draw.io Store."
        ),
        "spec_lines": [
            "Presentation Layer (HTML/CSS/JS + Code Editor + Webcam UI)",
            "Application Layer (Flask Routes, RBAC, CSRF, Sandboxed Runner, Task Board)",
            "Persistence & External (SQLite data/, GitHub API, Docker Volumes, OpenCV, Draw.io)",
        ],
    },
    {
        "key": "use_case_diagram",
        "title": "UML Use Case Diagram",
        "diagram_type": "UML Use Case",
        "filename": "use_case_diagram.drawio",
        "description": (
            "Actors: Administrator, Faculty, Student. Captures authentication, exam & programming management, "
            "webcam surveillance, GitHub submission versioning, task board, and QA testing."
        ),
        "spec_lines": [
            "Actors: Administrator | Faculty | Student",
            "Faculty/Admin: Manage Exams, Programming Questions, Evaluate Code, Live Surveillance, Kanban Tasks, QA Tests",
            "Student: Dashboard, Take MCQ/Programming Exam, Run Sample Tests, Submit Code, View Results",
        ],
    },
    {
        "key": "class_diagram",
        "title": "UML Class Diagram",
        "diagram_type": "UML Class",
        "filename": "class_diagram.drawio",
        "description": (
            "Core domain classes and service modules: User, StudentProfile, FacultyProfile, Examination, "
            "ProgrammingQuestion, ProgrammingSubmission, BehaviorAnalyzer, AlertManager, TaskService, GitHubService."
        ),
        "spec_lines": [
            "User (1) -- (0..1) StudentProfile / FacultyProfile",
            "Examination (1) --< Question / ProgrammingQuestion (N)",
            "CameraManager -> BehaviorAnalyzer + AlertManager | SubmissionService -> CodeExecution + GitHubService",
        ],
    },
    {
        "key": "activity_diagram",
        "title": "UML Activity Diagram",
        "diagram_type": "UML Activity",
        "filename": "activity_diagram.drawio",
        "description": (
            "End-to-end activity flow from Admin/Faculty setup through Student MCQ/Programming attempt, "
            "sandboxed test evaluation, GitHub commit, and final grade release."
        ),
        "spec_lines": [
            "Start -> Login -> Create Exam & Questions -> Start Exam -> Student Opens Exam",
            "-> Answer MCQ / Write Code -> Run Sample Tests -> Submit -> Sandbox + GitHub Commit -> Results -> End",
        ],
    },
    {
        "key": "database_er_diagram",
        "title": "Database ER Diagram",
        "diagram_type": "Entity-Relationship",
        "filename": "database_er_diagram.drawio",
        "description": (
            "Complete SQLite ER schema across users, students, faculty, examinations, exam_questions, "
            "programming_questions, exam_submissions, programming_submissions, test_case_results, examination_results, projects, tasks, github_commits, alerts."
        ),
        "spec_lines": [
            "users -- students | faculty | exam_student_enrollments",
            "examinations -- exam_questions | programming_questions | exam_links | exam_submissions | examination_results",
            "programming_submissions -- test_case_results | github_commits || projects -- tasks -- task_comments",
        ],
    },
    {
        "key": "data_flow_diagram",
        "title": "Data Flow Diagram (DFD)",
        "diagram_type": "Data Flow",
        "filename": "data_flow_diagram.drawio",
        "description": (
            "Level-1 DFD showing data movement between Admin/Faculty/Student/Webcam and processes "
            "(Auth, Exam & Sandbox Engine, Surveillance, Project Board, GitHub Sync) into SQLite & Docker volumes."
        ),
        "spec_lines": [
            "Entities: Admin, Faculty, Student, Webcam, GitHub API",
            "Processes: 1.0 Auth/RBAC | 2.0 Exam & Code Sandbox | 3.0 OpenCV Proctoring | 4.0 Tasks & Reports",
            "Data Stores: D1 proctorsecure.db | D2 data/submissions & reports | D3 diagrams/",
        ],
    },
    {
        "key": "docker_deployment",
        "title": "Docker Deployment Architecture Diagram",
        "diagram_type": "Deployment",
        "filename": "docker_deployment.drawio",
        "description": (
            "Containerized deployment topology: Browser Clients -> Port 5000 -> proctorsecure-app Container "
            "(Flask + OpenCV + Python/Java Sandbox) -> Persistent Volumes (database/, data/, diagrams/)."
        ),
        "spec_lines": [
            "Clients (Browser / Public Exam Link) -> HTTP :5000 -> proctorsecure-app Container",
            "Container Runtime: Flask + OpenCV + Python 3 + OpenJDK + Restricted Code Sandbox",
            "Persistent Volumes: ./database:/app/database | ./data:/app/data | ./diagrams:/app/diagrams",
        ],
    },
]


def _mx_cell(cell_id: str, value: str, style: str, x: int, y: int, w: int, h: int, parent: str = "1") -> str:
    escaped_val = html.escape(value, quote=True)
    return (
        f'<mxCell id="{cell_id}" value="{escaped_val}" style="{style}" '
        f'vertex="1" parent="{parent}">'
        f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/>'
        f"</mxCell>"
    )


def _mx_edge(cell_id: str, source: str, target: str, value: str = "", style: str = "edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;strokeColor=#1678c8;") -> str:
    escaped_val = html.escape(value, quote=True)
    return (
        f'<mxCell id="{cell_id}" value="{escaped_val}" style="{style}" '
        f'edge="1" parent="1" source="{source}" target="{target}">'
        f'<mxGeometry relative="1" as="geometry"/>'
        f"</mxCell>"
    )


def _wrap_mxfile(diagram_name: str, cells: List[str]) -> str:
    body = "\n        ".join(cells)
    return (
        f'<mxfile host="app.diagrams.net" modified="2026-11-26T00:00:00.000Z" '
        f'agent="ProctorSecure-SE-Platform" version="24.7.17">\n'
        f'  <diagram name="{html.escape(diagram_name, quote=True)}" id="{html.escape(diagram_name.lower().replace(" ", "_"), quote=True)}">\n'
        f'    <mxGraphModel dx="1200" dy="800" grid="1" gridSize="10" guides="1" tooltips="1" '
        f'connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="1169" pageHeight="827">\n'
        f'      <root>\n'
        f'        <mxCell id="0"/>\n'
        f'        <mxCell id="1" parent="0"/>\n'
        f'        {body}\n'
        f'      </root>\n'
        f'    </mxGraphModel>\n'
        f'  </diagram>\n'
        f'</mxfile>\n'
    )


def build_default_drawio_xml(diagram_key: str) -> str:
    box = "rounded=1;whiteSpace=wrap;html=1;fillColor=#e7f5ff;strokeColor=#1678c8;fontColor=#173b60;fontStyle=1;"
    green_box = "rounded=1;whiteSpace=wrap;html=1;fillColor=#e2f8ee;strokeColor=#139463;fontColor=#124e36;fontStyle=1;"
    amber_box = "rounded=1;whiteSpace=wrap;html=1;fillColor=#fff4dd;strokeColor=#d98218;fontColor=#6e4206;fontStyle=1;"
    ellipse = "ellipse;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#2796e9;fontColor=#173b60;"
    actor = "shape=umlActor;verticalLabelPosition=bottom;verticalAlign=top;html=1;fillColor=#d9f2ff;strokeColor=#1678c8;fontColor=#173b60;fontStyle=1;"
    db = "shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;backgroundOutline=1;size=14;fillColor=#e0f8ed;strokeColor=#159b68;fontColor=#173b60;fontStyle=1;"

    if diagram_key == "student_structure":
        cells = [
            _mx_cell("adm", "Admin", box, 390, 30, 180, 50),
            _mx_cell("fac", "Faculty", green_box, 140, 130, 180, 50),
            _mx_cell("stu", "Students", amber_box, 640, 130, 180, 50),
            _mx_edge("e_af", "adm", "fac"),
            _mx_edge("e_as", "adm", "stu"),
            _mx_cell("f1", "Create Examination", box, 40, 235, 170, 44),
            _mx_cell("f2", "Add Questions", box, 40, 295, 170, 44),
            _mx_cell("f3", "Evaluate Results", box, 230, 235, 170, 44),
            _mx_cell("f4", "Monitor Students", box, 230, 295, 170, 44),
            _mx_edge("ef1", "fac", "f1"),
            _mx_edge("ef2", "fac", "f2"),
            _mx_edge("ef3", "fac", "f3"),
            _mx_edge("ef4", "fac", "f4"),
            _mx_cell("s1", "Student 001", box, 530, 235, 130, 44),
            _mx_cell("s2", "Student 002", box, 675, 235, 130, 44),
            _mx_cell("s3", "Student 003", box, 820, 235, 130, 44),
            _mx_edge("es1", "stu", "s1"),
            _mx_edge("es2", "stu", "s2"),
            _mx_edge("es3", "stu", "s3"),
            _mx_cell("rel", "Student Relationship Record:\nName | Registration Number | Department | Course", green_box, 200, 400, 560, 62),
            _mx_cell("rexam", "Examination\n(MCQ / Programming)", box, 170, 510, 190, 56),
            _mx_cell("rsub", "Submission\n(Answers / GitHub Commit)", box, 400, 510, 210, 56),
            _mx_cell("rres", "Result\n(Marks & Status)", amber_box, 650, 510, 180, 56),
            _mx_edge("er_s", "s2", "rel"),
            _mx_edge("er_1", "rel", "rexam"),
            _mx_edge("er_2", "rexam", "rsub"),
            _mx_edge("er_3", "rsub", "rres"),
        ]
        return _wrap_mxfile("Student Structure Diagram", cells)

    if diagram_key == "admin_faculty_structure":
        cells = [
            _mx_cell("root", "ProctorSecure Governance", box, 370, 30, 240, 54),
            _mx_cell("admin", "System Administrator", green_box, 130, 135, 230, 54),
            _mx_cell("faculty", "Faculty / Invigilator", amber_box, 610, 135, 230, 54),
            _mx_edge("ag1", "root", "admin"),
            _mx_edge("ag2", "root", "faculty"),
            _mx_cell("a1", "Manage Students & Faculty Accounts", box, 70, 240, 300, 46),
            _mx_cell("a2", "Configure GitHub, Jira & Docker Settings", box, 70, 305, 300, 46),
            _mx_cell("a3", "Run Automated QA & System Reports", box, 70, 370, 300, 46),
            _mx_cell("a4", "Manage System Architecture Diagrams", box, 70, 435, 300, 46),
            _mx_cell("f1", "Create & Schedule MCQ/Programming Exams", box, 560, 240, 310, 46),
            _mx_cell("f2", "Review Code & GitHub Submission History", box, 560, 305, 310, 46),
            _mx_cell("f3", "Live Webcam Surveillance & Alert Review", box, 560, 370, 310, 46),
            _mx_cell("f4", "Evaluate Marks & Manage Kanban Tasks", box, 560, 435, 310, 46),
            _mx_edge("ea1", "admin", "a1"),
            _mx_edge("ea2", "admin", "a2"),
            _mx_edge("ea3", "admin", "a3"),
            _mx_edge("ea4", "admin", "a4"),
            _mx_edge("ef1", "faculty", "f1"),
            _mx_edge("ef2", "faculty", "f2"),
            _mx_edge("ef3", "faculty", "f3"),
            _mx_edge("ef4", "faculty", "f4"),
        ]
        return _wrap_mxfile("Admin and Faculty Structure", cells)

    if diagram_key == "exam_workflow":
        cells = [
            _mx_cell("w1", "1. Faculty Creates Exam\n(MCQ / Programming / Mixed)", box, 60, 70, 220, 62),
            _mx_cell("w2", "2. Add Questions & Test Cases\n+ Enroll Students", box, 350, 70, 230, 62),
            _mx_cell("w3", "3. Start Exam & Generate\nUnique Access Link", green_box, 650, 70, 220, 62),
            _mx_cell("w4", "4. Student Opens Link / Dashboard\n& Starts Timer", box, 650, 200, 220, 62),
            _mx_cell("w5", "5. Answer MCQs or Write\nPython/Java in Code Editor", box, 350, 200, 230, 62),
            _mx_cell("w6", "6. Run Against Sample Tests\n(Sandboxed Execution)", amber_box, 60, 200, 220, 62),
            _mx_cell("w7", "7. Final Submission\nSaved in SQLite + data/", box, 60, 340, 220, 62),
            _mx_cell("w8", "8. Commit Source to GitHub\n(ProctorSecure-Submissions)", box, 350, 340, 230, 62),
            _mx_cell("w9", "9. Faculty Review & Results\nPublished to Student", green_box, 650, 340, 220, 62),
            _mx_edge("ew1", "w1", "w2"),
            _mx_edge("ew2", "w2", "w3"),
            _mx_edge("ew3", "w3", "w4"),
            _mx_edge("ew4", "w4", "w5"),
            _mx_edge("ew5", "w5", "w6"),
            _mx_edge("ew6", "w6", "w7"),
            _mx_edge("ew7", "w7", "w8"),
            _mx_edge("ew8", "w8", "w9"),
        ]
        return _wrap_mxfile("Examination Workflow Diagram", cells)

    if diagram_key == "class_diagram":
        cells = [
            _mx_cell("c_user", "User\n+ id: int\n+ username: str\n+ role: admin|faculty|student\n+ full_name: str", box, 60, 50, 220, 125),
            _mx_cell("c_stu", "StudentProfile\n+ registration_number: str\n+ department: str\n+ course: str", box, 60, 235, 220, 105),
            _mx_cell("c_exam", "Examination\n+ id: int\n+ exam_name: str\n+ exam_type: str\n+ duration: int\n+ start() / end()", green_box, 350, 50, 230, 130),
            _mx_cell("c_pq", "ProgrammingQuestion\n+ title: str\n+ sample_test_cases\n+ hidden_test_cases\n+ marks: int", box, 350, 235, 230, 115),
            _mx_cell("c_psub", "ProgrammingSubmission\n+ language: python|java\n+ source_code: str\n+ github_commit_sha: str\n+ marks_obtained: int", amber_box, 650, 50, 240, 130),
            _mx_cell("c_cam", "CameraManager\n+ analyzer: BehaviorAnalyzer\n+ alert_manager: AlertManager\n+ get_frame()", box, 650, 235, 240, 115),
            _mx_edge("ec1", "c_user", "c_stu", "1..1"),
            _mx_edge("ec2", "c_exam", "c_pq", "1..N"),
            _mx_edge("ec3", "c_pq", "c_psub", "1..N"),
            _mx_edge("ec4", "c_user", "c_exam", "manages"),
        ]
        return _wrap_mxfile("UML Class Diagram", cells)

    if diagram_key == "docker_deployment":
        cells = [
            _mx_cell("clients", "Web Browsers (Admin, Faculty, Students)\nLAN / Public URL :5000", box, 290, 30, 380, 62),
            _mx_cell("container", "Docker Container: proctorsecure-app\n(Flask + RBAC + Code Sandbox + OpenCV + OpenJDK)", green_box, 230, 145, 500, 95),
            _mx_cell("vol1", "Persistent Volume\n./database -> /app/database\n(proctorsecure.db)", db, 80, 310, 230, 100),
            _mx_cell("vol2", "Persistent Volume\n./data -> /app/data\n(submissions, results, reports, logs)", db, 365, 310, 240, 100),
            _mx_cell("vol3", "Persistent Volume\n./diagrams -> /app/diagrams\n(.drawio, .svg, .png, .pdf)", db, 660, 310, 230, 100),
            _mx_cell("ext", "External Integrations (HTTPS)\nGitHub REST API | Diagrams.net", amber_box, 310, 465, 340, 64),
            _mx_edge("ed1", "clients", "container", "HTTP/JSON"),
            _mx_edge("ed2", "container", "vol1"),
            _mx_edge("ed3", "container", "vol2"),
            _mx_edge("ed4", "container", "vol3"),
            _mx_edge("ed5", "container", "ext"),
        ]
        return _wrap_mxfile("Docker Deployment Architecture", cells)

    if diagram_key == "use_case_diagram":
        cells = [
            _mx_cell("sys", "ProctorSecure Integrated Examination & SE Platform", "rounded=1;whiteSpace=wrap;html=1;verticalAlign=top;fillColor=#f8fcff;strokeColor=#75b9e8;fontStyle=1;fontSize=14;", 210, 25, 560, 620),
            _mx_cell("admin", "Admin / Faculty", actor, 55, 190, 45, 90),
            _mx_cell("student", "Student", actor, 845, 250, 45, 90),
        ]
        admin_ucs = [
            "Login & Role Control",
            "Manage Students & Faculty",
            "Create MCQ & Programming Exams",
            "Evaluate Code & GitHub Versions",
            "Live Surveillance & Alerts",
            "Kanban Tasks, Docker & QA Tests",
        ]
        student_ucs = [
            "Login / Open Exam Link",
            "Attempt Timed MCQ Exam",
            "Write & Run Python/Java Code",
            "Submit & Commit to GitHub",
            "View History & Released Results",
        ]
        for idx, label in enumerate(admin_ucs, start=1):
            cid = f"auc_{idx}"
            cells.append(_mx_cell(cid, label, ellipse, 245, 70 + (idx - 1) * 90, 225, 54))
            cells.append(_mx_edge(f"ea_{idx}", "admin", cid, style="endArrow=none;html=1;strokeColor=#1678c8;"))
        for idx, label in enumerate(student_ucs, start=1):
            cid = f"suc_{idx}"
            cells.append(_mx_cell(cid, label, ellipse, 520, 100 + (idx - 1) * 98, 225, 54))
            cells.append(_mx_edge(f"es_{idx}", "student", cid, style="endArrow=none;html=1;strokeColor=#159b68;"))
        return _wrap_mxfile("Use Case Diagram", cells)

    if diagram_key == "system_architecture":
        cells = [
            _mx_cell("actors", "Admin, Faculty & Students", box, 330, 30, 290, 56),
            _mx_cell("frontend", "Presentation Layer (HTML, CSS, JS)\nSky-Blue Glassmorphism UI + Code Editor + Webcam", box, 275, 130, 400, 68),
            _mx_cell("backend", "Application Layer (Python Flask + RBAC + CSRF)\nExams | Programming Sandbox | Tasks | QA | Reports", green_box, 260, 240, 430, 74),
            _mx_cell("sqlite", "SQLite Database\n(proctorsecure.db)", db, 110, 380, 190, 86),
            _mx_cell("opencv", "OpenCV Engine\n(Surveillance & Alerts)", box, 370, 385, 210, 74),
            _mx_cell("ext", "GitHub API + Docker Volumes\n+ Draw.io XML Store", amber_box, 640, 385, 240, 74),
            _mx_cell("records", "Persistent data/ Storage\n(submissions, results, reports, logs)", box, 280, 515, 390, 60),
            _mx_edge("e1", "actors", "frontend"),
            _mx_edge("e2", "frontend", "backend"),
            _mx_edge("e3", "backend", "sqlite"),
            _mx_edge("e4", "backend", "opencv"),
            _mx_edge("e5", "backend", "ext"),
            _mx_edge("e6", "sqlite", "records"),
        ]
        return _wrap_mxfile("System Architecture", cells)

    if diagram_key == "activity_diagram":
        steps = [
            "Start", "Faculty/Admin Login", "Create Exam & Questions",
            "Start Exam & Generate Link", "Student Opens Exam", "Answer MCQ / Write Code",
            "Run Sample Tests", "Submit Final Answers", "Sandbox Eval & GitHub Commit",
            "Faculty Review & Publish", "Save Results & Logs", "End",
        ]
        cells = []
        for idx, label in enumerate(steps):
            col = idx % 2
            row = idx // 2
            x = 170 if col == 0 else 510
            y = 35 + row * 92
            style = "ellipse;whiteSpace=wrap;html=1;fillColor=#1678c8;strokeColor=#1678c8;fontColor=#ffffff;fontStyle=1;" if label in ("Start", "End") else box
            cells.append(_mx_cell(f"step_{idx}", label, style, x, y, 225, 52))
            if idx > 0:
                cells.append(_mx_edge(f"ae_{idx}", f"step_{idx - 1}", f"step_{idx}"))
        return _wrap_mxfile("Activity Diagram", cells)

    if diagram_key == "database_er_diagram":
        cells = [
            _mx_cell("users", "users\n- id (PK)\n- username\n- role (admin|faculty|student)\n- full_name", box, 40, 40, 210, 120),
            _mx_cell("students", "students & faculty\n- user_id (FK)\n- registration_number\n- department / course", box, 40, 210, 210, 110),
            _mx_cell("exams", "examinations\n- id (PK)\n- exam_name / exam_type\n- duration / status", green_box, 320, 40, 220, 120),
            _mx_cell("questions", "exam_questions &\nprogramming_questions\n- exam_id (FK)\n- test_cases / marks", box, 320, 210, 220, 120),
            _mx_cell("subs", "exam_submissions &\nprogramming_submissions\n- exam_id (FK)\n- github_commit_sha", amber_box, 610, 40, 240, 125),
            _mx_cell("results", "examination_results &\ntest_case_results\n- total_marks_obtained", db, 610, 215, 240, 115),
            _mx_cell("pm", "projects & tasks &\ntask_comments\n- status / priority", box, 170, 390, 250, 115),
            _mx_cell("ops", "alerts & github_commits &\ntesting_history & activity_logs", box, 490, 390, 290, 115),
            _mx_edge("er1", "users", "students", "1:1"),
            _mx_edge("er2", "exams", "questions", "1:N"),
            _mx_edge("er3", "exams", "subs", "1:N"),
            _mx_edge("er4", "subs", "results", "1:N"),
            _mx_edge("er5", "users", "pm", "assigns"),
        ]
        return _wrap_mxfile("Database ER Diagram", cells)

    # data_flow_diagram
    cells = [
        _mx_cell("e_admin", "Admin & Faculty", box, 50, 90, 170, 56),
        _mx_cell("e_student", "Student", box, 50, 300, 170, 56),
        _mx_cell("p1", "1.0 Auth, RBAC &\nExam Setup", ellipse, 290, 75, 195, 86),
        _mx_cell("p2", "2.0 Exam Delivery &\nCode Sandbox", ellipse, 290, 285, 195, 86),
        _mx_cell("p3", "3.0 OpenCV Webcam\n& Alert Engine", ellipse, 570, 75, 195, 86),
        _mx_cell("d1", "D1: SQLite\nproctorsecure.db", db, 580, 280, 175, 95),
        _mx_cell("d2", "D2: GitHub Repo &\ndata/ Storage", amber_box, 300, 430, 240, 64),
        _mx_edge("df1", "e_admin", "p1", "Exams & Tasks"),
        _mx_edge("df2", "p1", "d1", "Store Metadata"),
        _mx_edge("df3", "e_student", "p2", "Answers & Code"),
        _mx_edge("df4", "p2", "d1", "Scores & Results"),
        _mx_edge("df5", "p2", "d2", "Commits & Files"),
        _mx_edge("df6", "p3", "d1", "Surveillance Alerts"),
    ]
    return _wrap_mxfile("Data Flow Diagram", cells)


def render_drawio_xml_to_svg(xml_text: str) -> str:
    """Convert a .drawio mxfile XML into a clean inline SVG preview for in-app viewing & export."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="200"><text x="20" y="40">Invalid Draw.io XML</text></svg>'

    vertices: Dict[str, Dict[str, Any]] = {}
    edges: List[Dict[str, str]] = []
    max_x, max_y = 920, 580

    for cell in root.iter("mxCell"):
        cid = cell.attrib.get("id", "")
        if cell.attrib.get("vertex") == "1":
            geom = cell.find("mxGeometry")
            if geom is not None:
                x = int(float(geom.attrib.get("x", 0)))
                y = int(float(geom.attrib.get("y", 0)))
                w = int(float(geom.attrib.get("width", 140)))
                h = int(float(geom.attrib.get("height", 50)))
                style = cell.attrib.get("style", "")
                val = html.unescape(cell.attrib.get("value", "")).replace("<br>", "\n")
                vertices[cid] = {
                    "x": x, "y": y, "w": w, "h": h,
                    "style": style, "value": val,
                }
                max_x = max(max_x, x + w + 40)
                max_y = max(max_y, y + h + 40)
        elif cell.attrib.get("edge") == "1":
            edges.append({
                "source": cell.attrib.get("source", ""),
                "target": cell.attrib.get("target", ""),
                "value": html.unescape(cell.attrib.get("value", "")),
                "style": cell.attrib.get("style", ""),
            })

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {max_x} {max_y}" width="100%" style="background:#f9fcff;border-radius:14px;">',
        '<defs><marker id="ps-arrow" markerWidth="10" markerHeight="7" refX="9" refY="3.5" orient="auto">'
        '<polygon points="0 0, 10 3.5, 0 7" fill="#1678c8"/></marker></defs>',
    ]

    # Draw edges first
    for edge in edges:
        src = vertices.get(edge["source"])
        dst = vertices.get(edge["target"])
        if not src or not dst:
            continue
        x1 = src["x"] + src["w"] / 2
        y1 = src["y"] + src["h"] / 2
        x2 = dst["x"] + dst["w"] / 2
        y2 = dst["y"] + dst["h"] / 2
        stroke = "#159b68" if "#159b68" in edge["style"] else "#1678c8"
        parts.append(
            f'<line x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" y2="{y2:.0f}" '
            f'stroke="{stroke}" stroke-width="2" marker-end="url(#ps-arrow)" opacity="0.82"/>'
        )
        if edge["value"]:
            mx = (x1 + x2) / 2
            my = (y1 + y2) / 2 - 6
            parts.append(
                f'<text x="{mx:.0f}" y="{my:.0f}" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" '
                f'font-size="11" font-weight="700" fill="#1b4d7a">{html.escape(edge["value"])}</text>'
            )

    # Draw vertices
    for v in vertices.values():
        style = v["style"]
        fill = "#e7f5ff"
        stroke = "#1678c8"
        text_color = "#173b60"
        m_fill = re.search(r"fillColor=(#[0-9a-fA-F]{6})", style)
        m_stroke = re.search(r"strokeColor=(#[0-9a-fA-F]{6})", style)
        m_font = re.search(r"fontColor=(#[0-9a-fA-F]{6})", style)
        if m_fill:
            fill = m_fill.group(1)
        if m_stroke:
            stroke = m_stroke.group(1)
        if m_font:
            text_color = m_font.group(1)

        x, y, w, h = v["x"], v["y"], v["w"], v["h"]
        if "ellipse" in style:
            parts.append(
                f'<ellipse cx="{x + w/2:.0f}" cy="{y + h/2:.0f}" rx="{w/2:.0f}" ry="{h/2:.0f}" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
            )
        else:
            parts.append(
                f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" ry="10" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
            )

        lines = [ln.strip() for ln in v["value"].splitlines() if ln.strip()] or [""]
        line_height = 16
        if "verticalAlign=top" in style:
            start_y = y + 22
        else:
            total_text_h = len(lines) * line_height
            start_y = y + (h - total_text_h) / 2 + 12

        for idx, line in enumerate(lines[:6]):
            parts.append(
                f'<text x="{x + w/2:.0f}" y="{start_y + idx * line_height:.0f}" '
                f'text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" '
                f'font-size="12" font-weight="{"700" if idx == 0 else "500"}" fill="{text_color}">'
                f'{html.escape(line[:48])}</text>'
            )

    parts.append("</svg>")
    return "\n".join(parts)


def export_diagram_png_bytes(diagram_key: str) -> Optional[bytes]:
    """Render a .drawio XML file cleanly to PNG bytes using Pillow."""
    ok, xml_text, _ = get_diagram_xml(diagram_key)
    if not ok:
        return None
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None

    vertices: Dict[str, Dict[str, Any]] = {}
    edges: List[Tuple[str, str]] = []
    max_x, max_y = 980, 620
    for cell in root.iter("mxCell"):
        cid = cell.attrib.get("id", "")
        if cell.attrib.get("vertex") == "1":
            geom = cell.find("mxGeometry")
            if geom is not None:
                x = int(float(geom.attrib.get("x", 0)))
                y = int(float(geom.attrib.get("y", 0)))
                w = int(float(geom.attrib.get("width", 140)))
                h = int(float(geom.attrib.get("height", 50)))
                vertices[cid] = {
                    "x": x, "y": y, "w": w, "h": h,
                    "style": cell.attrib.get("style", ""),
                    "value": html.unescape(cell.attrib.get("value", "")),
                }
                max_x = max(max_x, x + w + 50)
                max_y = max(max_y, y + h + 50)
        elif cell.attrib.get("edge") == "1":
            edges.append((cell.attrib.get("source", ""), cell.attrib.get("target", "")))

    img = Image.new("RGB", (max_x, max_y), "#f8fcff")
    draw = ImageDraw.Draw(img)

    for src_id, dst_id in edges:
        src = vertices.get(src_id)
        dst = vertices.get(dst_id)
        if src and dst:
            draw.line(
                [(src["x"] + src["w"] // 2, src["y"] + src["h"] // 2),
                 (dst["x"] + dst["w"] // 2, dst["y"] + dst["h"] // 2)],
                fill="#1678c8",
                width=2,
            )

    for v in vertices.values():
        x, y, w, h = v["x"], v["y"], v["w"], v["h"]
        fill = "#e7f5ff"
        if "#e2f8ee" in v["style"] or "#e0f8ed" in v["style"]:
            fill = "#e2f8ee"
        elif "#fff4dd" in v["style"]:
            fill = "#fff4dd"
        draw.rounded_rectangle([x, y, x + w, y + h], radius=10, fill=fill, outline="#1678c8", width=2)
        lines = [ln.strip() for ln in v["value"].splitlines() if ln.strip()]
        for idx, line in enumerate(lines[:4]):
            draw.text((x + 10, y + 10 + idx * 14), line[:44], fill="#173b60")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    target = DIAGRAMS_DIR / f"{diagram_key}.png"
    target.write_bytes(buf.getvalue())
    return buf.getvalue()


def export_diagram_pdf_bytes(diagram_key: str) -> Optional[bytes]:
    """Export a diagram PNG inside a titled PDF document using fpdf2."""
    png_bytes = export_diagram_png_bytes(diagram_key)
    if not png_bytes:
        return None
    spec_map = {s["key"]: s for s in PREDEFINED_DIAGRAMS}
    spec = spec_map.get(diagram_key, {"title": diagram_key, "description": ""})

    png_path = DIAGRAMS_DIR / f"{diagram_key}.png"
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, f"ProctorSecure - {spec['title']}", ln=True)
    pdf.set_font("Helvetica", "", 10)
    pdf.multi_cell(0, 6, spec.get("description", ""))
    pdf.ln(3)
    pdf.image(str(png_path), x=10, y=34, w=275)
    out = pdf.output(dest="S")
    pdf_bytes = bytes(out) if isinstance(out, (bytes, bytearray)) else out.encode("latin-1")
    (DIAGRAMS_DIR / f"{diagram_key}.pdf").write_bytes(pdf_bytes)
    return pdf_bytes


def ensure_default_diagrams(get_conn: Callable[[], sqlite3.Connection]) -> None:
    """Create the diagrams/ folder and seed all 10 .drawio files if they do not exist yet."""
    DIAGRAMS_DIR.mkdir(parents=True, exist_ok=True)
    for spec in PREDEFINED_DIAGRAMS:
        target = DIAGRAMS_DIR / spec["filename"]
        if not target.exists():
            target.write_text(build_default_drawio_xml(spec["key"]), encoding="utf-8")
        upsert_diagram_metadata(
            get_conn,
            diagram_key=spec["key"],
            title=spec["title"],
            diagram_type=spec["diagram_type"],
            description=spec["description"],
            file_path=f"diagrams/{spec['filename']}",
        )


def list_diagrams_with_files(get_conn: Callable[[], sqlite3.Connection]) -> Dict[str, Any]:
    ensure_default_diagrams(get_conn)
    meta_rows = {row["diagram_key"]: row for row in get_all_diagrams_metadata(get_conn)}
    spec_map = {s["key"]: s for s in PREDEFINED_DIAGRAMS}

    items: List[Dict[str, Any]] = []
    for key, spec in spec_map.items():
        meta = meta_rows.get(key, {})
        fpath = DIAGRAMS_DIR / spec["filename"]
        svg_path = DIAGRAMS_DIR / f"{key}.svg"
        png_path = DIAGRAMS_DIR / f"{key}.png"
        pdf_path = DIAGRAMS_DIR / f"{key}.pdf"
        items.append({
            "key": key,
            "title": spec["title"],
            "diagram_type": spec["diagram_type"],
            "description": spec["description"],
            "spec_lines": spec["spec_lines"],
            "filename": spec["filename"],
            "file_path": f"diagrams/{spec['filename']}",
            "exists": fpath.exists(),
            "size_bytes": fpath.stat().st_size if fpath.exists() else 0,
            "has_svg": svg_path.exists(),
            "has_png": png_path.exists(),
            "has_pdf": pdf_path.exists(),
            "updated_at": meta.get("updated_at", ""),
        })

    known_filenames = {s["filename"] for s in PREDEFINED_DIAGRAMS}
    for key in spec_map:
        known_filenames.update({f"{key}.svg", f"{key}.png", f"{key}.pdf"})

    extra_files = []
    if DIAGRAMS_DIR.exists():
        for entry in sorted(DIAGRAMS_DIR.iterdir()):
            if entry.is_file() and entry.name not in known_filenames:
                extra_files.append({
                    "name": entry.name,
                    "size_bytes": entry.stat().st_size,
                    "ext": entry.suffix.lower(),
                })

    return {"diagrams": items, "extra_files": extra_files}


def get_diagram_xml(diagram_key: str) -> Tuple[bool, str, str]:
    spec_map = {s["key"]: s for s in PREDEFINED_DIAGRAMS}
    if diagram_key not in spec_map:
        return False, "", "Unknown diagram key."
    DIAGRAMS_DIR.mkdir(parents=True, exist_ok=True)
    fpath = DIAGRAMS_DIR / spec_map[diagram_key]["filename"]
    if not fpath.exists():
        fpath.write_text(build_default_drawio_xml(diagram_key), encoding="utf-8")
    return True, fpath.read_text(encoding="utf-8"), ""


def save_diagram_xml(
    get_conn: Callable[[], sqlite3.Connection],
    diagram_key: str,
    xml_content: str,
    svg_content: str = "",
) -> Tuple[bool, str]:
    spec_map = {s["key"]: s for s in PREDEFINED_DIAGRAMS}
    if diagram_key not in spec_map:
        return False, "Unknown diagram identifier."
    clean_xml = (xml_content or "").strip()
    if "<mxfile" not in clean_xml and "<mxGraphModel" not in clean_xml:
        return False, "Invalid Draw.io XML payload."

    DIAGRAMS_DIR.mkdir(parents=True, exist_ok=True)
    spec = spec_map[diagram_key]
    fpath = DIAGRAMS_DIR / spec["filename"]
    fpath.write_text(clean_xml, encoding="utf-8")

    svg_to_save = svg_content if (svg_content and "<svg" in svg_content) else render_drawio_xml_to_svg(clean_xml)
    (DIAGRAMS_DIR / f"{diagram_key}.svg").write_text(svg_to_save, encoding="utf-8")

    upsert_diagram_metadata(
        get_conn,
        diagram_key=diagram_key,
        title=spec["title"],
        diagram_type=spec["diagram_type"],
        description=spec["description"],
        file_path=f"diagrams/{spec['filename']}",
    )
    return True, f"Saved {spec['filename']} to diagrams/ folder."


def save_uploaded_diagram_file(filename: str, raw_bytes: bytes) -> Tuple[bool, str]:
    clean_name = Path(filename or "").name
    if not re.match(r"^[A-Za-z0-9._-]+$", clean_name):
        return False, "Filename may only contain letters, numbers, dots, underscores, and hyphens."
    ext = Path(clean_name).suffix.lower()
    if ext not in (".drawio", ".xml", ".svg", ".png", ".pdf"):
        return False, "Only .drawio, .xml, .svg, .png, and .pdf exported diagram files are permitted."
    if not raw_bytes or len(raw_bytes) > 5 * 1024 * 1024:
        return False, "Diagram file must be non-empty and under 5 MB."

    DIAGRAMS_DIR.mkdir(parents=True, exist_ok=True)
    target = (DIAGRAMS_DIR / clean_name).resolve()
    if target.parent != DIAGRAMS_DIR.resolve():
        return False, "Invalid diagram destination path."
    target.write_bytes(raw_bytes)
    return True, f"Exported diagram '{clean_name}' saved to diagrams/."
