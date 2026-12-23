import sqlite3
from pathlib import Path
from werkzeug.security import generate_password_hash

# Locate the database file
BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "proctorsecure.db"


def initialize_database():

    connection = sqlite3.connect(DATABASE_PATH)

    cursor = connection.cursor()

    # Create the users table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin', 'student')),
            full_name TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Create the examinations table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS exams (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_name TEXT NOT NULL,
            description TEXT,
            duration_minutes INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'DRAFT'
                CHECK(status IN (
                    'DRAFT',
                    'READY',
                    'WAITING',
                    'IN_PROGRESS',
                    'COMPLETED',
                    'CLOSED'
                )),
            created_by INTEGER NOT NULL,
            started_at TIMESTAMP,
            FOREIGN KEY (created_by) REFERENCES users(id)
        )
    """)

    # Create the MCQ questions table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            question_text TEXT NOT NULL,
            option_a TEXT NOT NULL,
            option_b TEXT NOT NULL,
            option_c TEXT NOT NULL,
            option_d TEXT NOT NULL,
            correct_option TEXT NOT NULL
                CHECK(correct_option IN ('A', 'B', 'C', 'D')),
            marks INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (exam_id) REFERENCES exams(id)
        )
    """)

    # Create the exam assignments table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS exam_assignments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            UNIQUE(exam_id, student_id),
            FOREIGN KEY (exam_id) REFERENCES exams(id),
            FOREIGN KEY (student_id) REFERENCES users(id)
        )
    """)

    # Create the student exam attempts table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS exam_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            student_id INTEGER NOT NULL,
            started_at TIMESTAMP,
            submitted_at TIMESTAMP,
            status TEXT NOT NULL DEFAULT 'NOT_STARTED',
            score INTEGER,
            result_released INTEGER NOT NULL DEFAULT 0,
            UNIQUE(exam_id, student_id),
            FOREIGN KEY (exam_id) REFERENCES exams(id),
            FOREIGN KEY (student_id) REFERENCES users(id)
        )
    """)

    # Create the student answers table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS student_answers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempt_id INTEGER NOT NULL,
            question_id INTEGER NOT NULL,
            selected_option TEXT
                CHECK(
                    selected_option IS NULL OR
                    selected_option IN ('A', 'B', 'C', 'D')
                ),
            UNIQUE(attempt_id, question_id),
            FOREIGN KEY (attempt_id) REFERENCES exam_attempts(id),
            FOREIGN KEY (question_id) REFERENCES questions(id)
        )
    """)

    # Create a default admin only if one does not already exist
    cursor.execute(
        "SELECT id FROM users WHERE username = ?",
        ("admin",)
    )

    if cursor.fetchone() is None:

        password_hash = generate_password_hash("Admin@123")

        cursor.execute("""
            INSERT INTO users (
                username,
                password_hash,
                role,
                full_name
            )
            VALUES (?, ?, ?, ?)
        """, (
            "admin",
            password_hash,
            "admin",
            "ProctorSecure Administrator"
        ))

    connection.commit()
    connection.close()

    print("ProctorSecure database initialized successfully.")
    print("Default admin username: admin")
    print("Default admin password: Admin@123")


if __name__ == "__main__":
    initialize_database()

