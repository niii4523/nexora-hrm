"""
SQLite setup, schema, and demonstration data for the HRM system.
"""

import os
import sqlite3
from datetime import date, datetime, timedelta

from werkzeug.security import generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE_PATH = os.path.join(BASE_DIR, "hrm.db")


def get_connection():
    """Return a SQLite connection with row access by column name."""
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db():
    """Create tables if they do not exist, then insert demo data once."""
    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS employees (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_code TEXT UNIQUE NOT NULL,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            phone TEXT NOT NULL,
            department TEXT NOT NULL,
            designation TEXT NOT NULL,
            date_of_joining TEXT NOT NULL,
            salary REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'Active',
            created_at TEXT NOT NULL
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('hr', 'employee')),
            employee_id INTEGER UNIQUE,
            created_at TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            attendance_date TEXT NOT NULL,
            check_in TEXT,
            check_out TEXT,
            status TEXT NOT NULL DEFAULT 'Present',
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE,
            UNIQUE(employee_id, attendance_date)
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS leave_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            leave_type TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            applied_at TEXT NOT NULL,
            reviewed_at TEXT,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
        """
    )

    connection.commit()
    _seed_demo_data(connection)
    connection.close()

    # Apply Nexora HRM schema migrations and extensions
    try:
        from modules.db_migration import run_migrations
        run_migrations()
    except Exception as e:
        print(f"Migration note: {e}")



def _seed_demo_data(connection):
    """Insert fictional employees, users, attendance, and leave records."""
    existing = connection.execute("SELECT COUNT(*) AS count FROM users").fetchone()
    if existing["count"] > 0:
        return

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today = date.today()

    employees = [
        (
            "HR-1001",
            "Priya",
            "Sharma",
            "priya.sharma@nexora.edu",
            "9876500001",
            "Human Resources",
            "HR Administrator",
            "2021-04-12",
            72000.0,
            "Active",
            now,
        ),
        (
            "EMP-2001",
            "Rahul",
            "Mehta",
            "rahul.mehta@nexora.edu",
            "9876500002",
            "Computer Science",
            "Assistant Professor",
            "2022-07-01",
            58000.0,
            "Active",
            now,
        ),
        (
            "EMP-2002",
            "Ananya",
            "Iyer",
            "ananya.iyer@nexora.edu",
            "9876500003",
            "Electronics",
            "Lab Instructor",
            "2023-01-16",
            42000.0,
            "Active",
            now,
        ),
        (
            "EMP-2003",
            "Vikram",
            "Patel",
            "vikram.patel@nexora.edu",
            "9876500004",
            "Administration",
            "Office Coordinator",
            "2020-11-03",
            39000.0,
            "Active",
            now,
        ),
        (
            "EMP-2004",
            "Sneha",
            "Reddy",
            "sneha.reddy@nexora.edu",
            "9876500005",
            "Computer Science",
            "Software Developer",
            "2024-02-20",
            51000.0,
            "On Leave",
            now,
        ),
    ]

    cursor = connection.cursor()
    cursor.executemany(
        """
        INSERT INTO employees (
            employee_code, first_name, last_name, email, phone,
            department, designation, date_of_joining, salary, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        employees,
    )

    rows = cursor.execute("SELECT id, employee_code FROM employees").fetchall()
    id_by_code = {row["employee_code"]: row["id"] for row in rows}

    users = [
        (
            "hradmin",
            generate_password_hash("HrAdmin@123"),
            "hr",
            id_by_code["HR-1001"],
            now,
        ),
        (
            "rahul",
            generate_password_hash("Employee@123"),
            "employee",
            id_by_code["EMP-2001"],
            now,
        ),
        (
            "ananya",
            generate_password_hash("Employee@123"),
            "employee",
            id_by_code["EMP-2002"],
            now,
        ),
        (
            "vikram",
            generate_password_hash("Employee@123"),
            "employee",
            id_by_code["EMP-2003"],
            now,
        ),
        (
            "sneha",
            generate_password_hash("Employee@123"),
            "employee",
            id_by_code["EMP-2004"],
            now,
        ),
    ]
    cursor.executemany(
        """
        INSERT INTO users (username, password_hash, role, employee_id, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        users,
    )

    attendance_rows = []
    for code, offset, check_in, check_out in [
        ("EMP-2001", 1, "09:05:00", "17:12:00"),
        ("EMP-2001", 0, "09:01:00", None),
        ("EMP-2002", 1, "09:18:00", "17:05:00"),
        ("EMP-2003", 1, "08:55:00", "17:30:00"),
        ("EMP-2003", 0, "09:10:00", None),
        ("HR-1001", 1, "09:00:00", "17:00:00"),
    ]:
        attendance_rows.append(
            (
                id_by_code[code],
                (today - timedelta(days=offset)).isoformat(),
                check_in,
                check_out,
                "Present",
            )
        )

    cursor.executemany(
        """
        INSERT INTO attendance (
            employee_id, attendance_date, check_in, check_out, status
        ) VALUES (?, ?, ?, ?, ?)
        """,
        attendance_rows,
    )

    leave_rows = [
        (
            id_by_code["EMP-2001"],
            "Casual Leave",
            (today + timedelta(days=5)).isoformat(),
            (today + timedelta(days=6)).isoformat(),
            "Family function in hometown.",
            "Pending",
            now,
            None,
        ),
        (
            id_by_code["EMP-2004"],
            "Sick Leave",
            (today - timedelta(days=2)).isoformat(),
            (today + timedelta(days=3)).isoformat(),
            "Medical rest advised by physician.",
            "Approved",
            now,
            now,
        ),
        (
            id_by_code["EMP-2002"],
            "Earned Leave",
            (today + timedelta(days=12)).isoformat(),
            (today + timedelta(days=14)).isoformat(),
            "Travel for academic conference.",
            "Rejected",
            now,
            now,
        ),
    ]
    cursor.executemany(
        """
        INSERT INTO leave_requests (
            employee_id, leave_type, start_date, end_date, reason,
            status, applied_at, reviewed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        leave_rows,
    )

    connection.commit()