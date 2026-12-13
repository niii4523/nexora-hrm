"""
Safe, incremental database migration and schema upgrade system for Nexora HRM.
Preserves existing data, users, employees, attendance, and leave requests.
"""

import os
import sqlite3
from datetime import date, datetime
from werkzeug.security import generate_password_hash

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATABASE_PATH = os.path.join(BASE_DIR, "hrm.db")


def get_db():
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def column_exists(cursor, table_name, column_name):
    cursor.execute(f"PRAGMA table_info({table_name})")
    cols = [row[1] for row in cursor.fetchall()]
    return column_name in cols


def add_column_if_missing(cursor, table, col_def):
    col_name = col_def.split()[0]
    if not column_exists(cursor, table, col_name):
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {col_def}")


def run_migrations():
    conn = get_db()
    cursor = conn.cursor()

    # 1. Check if users table needs migration (remove old CHECK constraint)
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'")
    row = cursor.fetchone()
    if row and "CHECK(role IN ('hr', 'employee'))" in row[0]:
        # Perform safe SQLite table recreation
        cursor.execute("PRAGMA foreign_keys = OFF")
        cursor.execute("""
            CREATE TABLE users_temp (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'employee',
                employee_id INTEGER UNIQUE,
                is_active INTEGER NOT NULL DEFAULT 1,
                last_login TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
            )
        """)
        cursor.execute("""
            INSERT INTO users_temp (id, username, password_hash, role, employee_id, created_at)
            SELECT id, username, password_hash, 
                   CASE WHEN role = 'hr' THEN 'super_admin' ELSE role END,
                   employee_id, created_at
            FROM users
        """)
        cursor.execute("DROP TABLE users")
        cursor.execute("ALTER TABLE users_temp RENAME TO users")
        cursor.execute("PRAGMA foreign_keys = ON")
        conn.commit()

    # Ensure users has is_active and last_login
    add_column_if_missing(cursor, "users", "is_active INTEGER NOT NULL DEFAULT 1")
    add_column_if_missing(cursor, "users", "last_login TEXT")

    # 2. Add columns to employees table if missing
    add_column_if_missing(cursor, "employees", "reporting_manager_id INTEGER REFERENCES employees(id)")
    add_column_if_missing(cursor, "employees", "pan_number TEXT")
    add_column_if_missing(cursor, "employees", "bank_name TEXT")
    add_column_if_missing(cursor, "employees", "bank_account_number TEXT")
    add_column_if_missing(cursor, "employees", "bank_ifsc TEXT")
    add_column_if_missing(cursor, "employees", "uan_number TEXT")
    add_column_if_missing(cursor, "employees", "esi_number TEXT")
    add_column_if_missing(cursor, "employees", "location TEXT DEFAULT 'Headquarters'")
    add_column_if_missing(cursor, "employees", "employment_type TEXT DEFAULT 'Full-Time'")
    add_column_if_missing(cursor, "employees", "resignation_date TEXT")
    add_column_if_missing(cursor, "employees", "exit_date TEXT")

    # 3. Create Roles table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS roles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            created_at TEXT NOT NULL
        )
    """)

    # 4. Create Role Permissions table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS role_permissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role_slug TEXT NOT NULL,
            module TEXT NOT NULL,
            action TEXT NOT NULL,
            UNIQUE(role_slug, module, action)
        )
    """)

    # 5. Create User Custom Permissions table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_permissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            module TEXT NOT NULL,
            action TEXT NOT NULL,
            granted INTEGER NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            UNIQUE(user_id, module, action)
        )
    """)

    # 6. Create Audit Logs table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            action TEXT NOT NULL,
            module TEXT NOT NULL,
            record_id TEXT,
            details TEXT,
            previous_value TEXT,
            new_value TEXT,
            ip_address TEXT,
            created_at TEXT NOT NULL
        )
    """)

    # 7. Create Leave Types table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS leave_types (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            annual_quota REAL NOT NULL DEFAULT 12,
            carry_forward_limit REAL NOT NULL DEFAULT 0,
            is_paid INTEGER NOT NULL DEFAULT 1,
            is_active INTEGER NOT NULL DEFAULT 1,
            description TEXT
        )
    """)

    # 8. Create Leave Balances table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS leave_balances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            leave_type_id INTEGER NOT NULL,
            year INTEGER NOT NULL,
            allocated REAL NOT NULL DEFAULT 0,
            used REAL NOT NULL DEFAULT 0,
            pending REAL NOT NULL DEFAULT 0,
            remaining REAL NOT NULL DEFAULT 0,
            carried_forward REAL NOT NULL DEFAULT 0,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE,
            FOREIGN KEY (leave_type_id) REFERENCES leave_types(id) ON DELETE CASCADE,
            UNIQUE(employee_id, leave_type_id, year)
        )
    """)

    # 9. Create Leave Adjustments table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS leave_adjustments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            leave_type_id INTEGER NOT NULL,
            adjustment_type TEXT NOT NULL,
            days REAL NOT NULL,
            reason TEXT NOT NULL,
            adjusted_by INTEGER,
            created_at TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
    """)

    # 10. Update leave_requests table with new columns
    add_column_if_missing(cursor, "leave_requests", "leave_type_id INTEGER REFERENCES leave_types(id)")
    add_column_if_missing(cursor, "leave_requests", "is_half_day INTEGER DEFAULT 0")
    add_column_if_missing(cursor, "leave_requests", "half_day_type TEXT")
    add_column_if_missing(cursor, "leave_requests", "days_count REAL DEFAULT 1")
    add_column_if_missing(cursor, "leave_requests", "approver_id INTEGER REFERENCES users(id)")
    add_column_if_missing(cursor, "leave_requests", "rejection_reason TEXT")
    add_column_if_missing(cursor, "leave_requests", "approval_step TEXT DEFAULT 'Approved'")

    # 11. Create Holidays table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS holidays (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            holiday_date TEXT NOT NULL,
            holiday_type TEXT NOT NULL DEFAULT 'Public',
            description TEXT,
            department TEXT DEFAULT 'All',
            location TEXT DEFAULT 'All',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
    """)
    cursor.execute("""
        DELETE FROM holidays
        WHERE id NOT IN (
            SELECT MIN(id)
            FROM holidays
            GROUP BY name, holiday_date, department, location
        )
    """)
    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_holidays_unique
        ON holidays(name, holiday_date, department, location)
    """)

    # 12. Create Salary Structures table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS salary_structures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER UNIQUE NOT NULL,
            basic_salary REAL NOT NULL DEFAULT 0,
            hra REAL NOT NULL DEFAULT 0,
            conveyance REAL NOT NULL DEFAULT 0,
            special_allowance REAL NOT NULL DEFAULT 0,
            other_earnings REAL NOT NULL DEFAULT 0,
            pf_applicable INTEGER NOT NULL DEFAULT 1,
            pf_rate REAL NOT NULL DEFAULT 12.0,
            esi_applicable INTEGER NOT NULL DEFAULT 0,
            esi_rate REAL NOT NULL DEFAULT 0.75,
            professional_tax REAL NOT NULL DEFAULT 200.0,
            tds REAL NOT NULL DEFAULT 0,
            other_deductions REAL NOT NULL DEFAULT 0,
            effective_from TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
    """)

    # 13. Create Payroll Records table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS payroll_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            month INTEGER NOT NULL,
            year INTEGER NOT NULL,
            working_days INTEGER NOT NULL DEFAULT 30,
            paid_days REAL NOT NULL DEFAULT 30,
            loss_of_pay_days REAL NOT NULL DEFAULT 0,
            basic_salary REAL NOT NULL DEFAULT 0,
            hra REAL NOT NULL DEFAULT 0,
            conveyance REAL NOT NULL DEFAULT 0,
            special_allowance REAL NOT NULL DEFAULT 0,
            bonus REAL NOT NULL DEFAULT 0,
            incentives REAL NOT NULL DEFAULT 0,
            overtime_pay REAL NOT NULL DEFAULT 0,
            gross_salary REAL NOT NULL DEFAULT 0,
            pf_deduction REAL NOT NULL DEFAULT 0,
            esi_deduction REAL NOT NULL DEFAULT 0,
            prof_tax_deduction REAL NOT NULL DEFAULT 0,
            tds_deduction REAL NOT NULL DEFAULT 0,
            other_deductions REAL NOT NULL DEFAULT 0,
            lop_deduction REAL NOT NULL DEFAULT 0,
            total_deductions REAL NOT NULL DEFAULT 0,
            net_salary REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Draft',
            payment_date TEXT,
            notes TEXT,
            created_by INTEGER,
            finalized_by INTEGER,
            finalized_at TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE,
            UNIQUE(employee_id, month, year)
        )
    """)

    # 14. Create Employee Documents table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS employee_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            document_name TEXT NOT NULL,
            document_category TEXT NOT NULL,
            file_path TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            file_size INTEGER,
            file_type TEXT,
            description TEXT,
            uploaded_by INTEGER,
            uploaded_at TEXT NOT NULL,
            is_confidential INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
    """)

    # 15. Create Onboarding Records & Tasks
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS onboarding_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER UNIQUE NOT NULL,
            target_date TEXT,
            status TEXT NOT NULL DEFAULT 'In Progress',
            progress_percent REAL NOT NULL DEFAULT 0,
            assigned_hr_id INTEGER,
            completed_at TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS onboarding_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            onboarding_id INTEGER NOT NULL,
            task_name TEXT NOT NULL,
            description TEXT,
            category TEXT,
            due_date TEXT,
            is_completed INTEGER NOT NULL DEFAULT 0,
            completed_at TEXT,
            assigned_to_user_id INTEGER,
            sort_order INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (onboarding_id) REFERENCES onboarding_records(id) ON DELETE CASCADE
        )
    """)

    # 16. Create Offboarding Records
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS offboarding_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER UNIQUE NOT NULL,
            resignation_date TEXT NOT NULL,
            last_working_day TEXT NOT NULL,
            notice_period_days INTEGER NOT NULL DEFAULT 30,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Submitted',
            manager_approval TEXT DEFAULT 'Pending',
            manager_remarks TEXT,
            hr_approval TEXT DEFAULT 'Pending',
            hr_remarks TEXT,
            exit_interview_conducted INTEGER DEFAULT 0,
            exit_interview_notes TEXT,
            kt_completed INTEGER DEFAULT 0,
            assets_returned INTEGER DEFAULT 0,
            dues_cleared INTEGER DEFAULT 0,
            account_deactivated INTEGER DEFAULT 0,
            experience_letter_issued INTEGER DEFAULT 0,
            relieving_letter_issued INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
    """)

    # 17. Create Announcements and Reads
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            category TEXT DEFAULT 'General',
            target_audience TEXT NOT NULL DEFAULT 'All',
            target_department TEXT,
            target_role TEXT,
            attachment_path TEXT,
            attachment_name TEXT,
            is_published INTEGER NOT NULL DEFAULT 1,
            publish_date TEXT NOT NULL,
            expires_at TEXT,
            created_by INTEGER,
            created_at TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS announcement_reads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            announcement_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            read_at TEXT NOT NULL,
            FOREIGN KEY (announcement_id) REFERENCES announcements(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            UNIQUE(announcement_id, user_id)
        )
    """)

    # 18. Create Asset Allocations table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS asset_allocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id INTEGER NOT NULL,
            asset_name TEXT NOT NULL,
            asset_code TEXT,
            allocated_date TEXT NOT NULL,
            returned_date TEXT,
            status TEXT NOT NULL DEFAULT 'Allocated',
            notes TEXT,
            FOREIGN KEY (employee_id) REFERENCES employees(id) ON DELETE CASCADE
        )
    """)

    # 19. Create Company Settings table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS company_settings (
            key TEXT PRIMARY KEY,
            value TEXT,
            description TEXT
        )
    """)

    conn.commit()

    # Seed Default Reference Data
    _seed_defaults(conn)
    conn.close()


def _seed_defaults(conn):
    cursor = conn.cursor()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    current_year = date.today().year

    # 1. Seed Roles
    roles_data = [
        ("super_admin", "Super Admin", "Complete unrestricted system control and configuration", now),
        ("hr_head", "HR Head / Senior HR", "Full authority over HR operations, approvals, and personnel management", now),
        ("junior_hr", "Junior HR", "Assigned recruitment, onboarding tasks, employee profiles, attendance", now),
        ("dept_manager", "Department Manager", "Department team management, attendance monitoring, and leave reviews", now),
        ("team_lead", "Team Lead", "Team guidance, attendance monitoring, and first-level leave recommendation", now),
        ("employee", "Employee", "Self-service portal for personal profile, leaves, attendance, and documents", now),
        ("finance_admin", "Finance / Payroll Admin", "Payroll processing, salary configuration, payslips, and financial reports", now),
    ]
    cursor.executemany("""
        INSERT OR IGNORE INTO roles (slug, name, description, created_at)
        VALUES (?, ?, ?, ?)
    """, roles_data)

    # 2. Seed Default Leave Types
    leave_types = [
        ("CL", "Casual Leave", 12.0, 0.0, 1, 1, "Casual time off for personal matters"),
        ("SL", "Sick Leave", 10.0, 0.0, 1, 1, "Medical time off for illness or treatment"),
        ("EL", "Earned Leave / Privilege Leave", 15.0, 5.0, 1, 1, "Annual accrued vacation leave with carry-forward"),
        ("ML", "Maternity Leave", 180.0, 0.0, 1, 1, "Paid maternity leave for female employees"),
        ("PL", "Paternity Leave", 15.0, 0.0, 1, 1, "Paid paternity leave for male employees"),
        ("LOP", "Unpaid Leave / Loss of Pay", 0.0, 0.0, 0, 1, "Unpaid leave resulting in deduction from payroll"),
        ("COMP", "Compensatory Off", 0.0, 0.0, 1, 1, "Compensatory time off earned by working extra on holidays"),
    ]
    cursor.executemany("""
        INSERT OR IGNORE INTO leave_types (code, name, annual_quota, carry_forward_limit, is_paid, is_active, description)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, leave_types)

    # Map existing leave_requests to leave_type_id if null
    cursor.execute("""
        UPDATE leave_requests
        SET leave_type_id = (SELECT id FROM leave_types WHERE name = leave_requests.leave_type LIMIT 1)
        WHERE leave_type_id IS NULL
    """)

    # 3. Seed Default Permissions for Roles
    # Modules: employees, attendance, leave, leave_settings, payroll, salary, documents, onboarding, offboarding, announcements, reports, users, permissions, audit_logs, holidays
    # Actions: view, create, edit, delete, approve, reject, export
    all_modules = [
        "employees", "attendance", "leave", "leave_settings", "payroll",
        "salary", "documents", "onboarding", "offboarding", "announcements",
        "reports", "users", "permissions", "audit_logs", "holidays"
    ]
    all_actions = ["view", "create", "edit", "delete", "approve", "reject", "export"]

    role_perms = []

    # Super Admin gets everything
    for m in all_modules:
        for a in all_actions:
            role_perms.append(("super_admin", m, a))

    # HR Head gets all HR modules, user management, and view/approve payroll
    hr_head_modules = {
        "employees": all_actions,
        "attendance": all_actions,
        "leave": all_actions,
        "leave_settings": all_actions,
        "payroll": ["view", "approve", "export"],
        "salary": ["view"],
        "documents": all_actions,
        "onboarding": all_actions,
        "offboarding": all_actions,
        "announcements": all_actions,
        "reports": all_actions,
        "users": ["view", "create", "edit"],
        "permissions": ["view", "edit"],
        "audit_logs": ["view", "export"],
        "holidays": all_actions,
    }
    for m, actions in hr_head_modules.items():
        for a in actions:
            role_perms.append(("hr_head", m, a))

    # Junior HR: recruitment, onboarding, employee view, attendance view, leave view
    junior_hr_modules = {
        "employees": ["view"],
        "attendance": ["view", "edit"],
        "leave": ["view"],
        "documents": ["view", "create"],
        "onboarding": ["view", "create", "edit"],
        "offboarding": ["view"],
        "announcements": ["view", "create"],
        "reports": ["view"],
        "holidays": ["view"],
    }
    for m, actions in junior_hr_modules.items():
        for a in actions:
            role_perms.append(("junior_hr", m, a))

    # Department Manager: team attendance, team leave approval, department employees
    dept_mgr_modules = {
        "employees": ["view"],
        "attendance": ["view"],
        "leave": ["view", "approve", "reject"],
        "documents": ["view"],
        "onboarding": ["view"],
        "offboarding": ["view", "approve"],
        "announcements": ["view"],
        "reports": ["view"],
        "holidays": ["view"],
    }
    for m, actions in dept_mgr_modules.items():
        for a in actions:
            role_perms.append(("dept_manager", m, a))

    # Team Lead: view team, attendance, recommend leaves
    team_lead_modules = {
        "employees": ["view"],
        "attendance": ["view"],
        "leave": ["view", "approve", "reject"],
        "announcements": ["view"],
        "holidays": ["view"],
    }
    for m, actions in team_lead_modules.items():
        for a in actions:
            role_perms.append(("team_lead", m, a))

    # Finance Admin: payroll, salary, financial reports
    finance_modules = {
        "payroll": all_actions,
        "salary": all_actions,
        "reports": ["view", "export"],
        "employees": ["view"],
        "attendance": ["view"],
        "leave": ["view"],
        "announcements": ["view"],
        "holidays": ["view"],
    }
    for m, actions in finance_modules.items():
        for a in actions:
            role_perms.append(("finance_admin", m, a))

    # Employee: self-service
    employee_modules = {
        "attendance": ["view", "create"],
        "leave": ["view", "create"],
        "documents": ["view"],
        "announcements": ["view"],
        "holidays": ["view"],
        "payroll": ["view"], # only own payslips
    }
    for m, actions in employee_modules.items():
        for a in actions:
            role_perms.append(("employee", m, a))

    cursor.executemany("""
        INSERT OR IGNORE INTO role_permissions (role_slug, module, action)
        VALUES (?, ?, ?)
    """, role_perms)

    # 4. Initialize Leave Balances for Existing Employees
    employees = cursor.execute("SELECT id FROM employees").fetchall()
    leave_types_db = cursor.execute("SELECT id, annual_quota FROM leave_types").fetchall()

    for emp in employees:
        for lt in leave_types_db:
            cursor.execute("""
                INSERT OR IGNORE INTO leave_balances (
                    employee_id, leave_type_id, year, allocated, used, pending, remaining, carried_forward
                ) VALUES (?, ?, ?, ?, 0, 0, ?, 0)
            """, (emp["id"], lt["id"], current_year, lt["annual_quota"], lt["annual_quota"]))

    # 5. Initialize Salary Structures for Existing Employees
    for emp in employees:
        # Check if already has salary structure
        existing_ss = cursor.execute("SELECT id FROM salary_structures WHERE employee_id = ?", (emp["id"],)).fetchone()
        if not existing_ss:
            emp_info = cursor.execute("SELECT salary FROM employees WHERE id = ?", (emp["id"],)).fetchone()
            total_salary = float(emp_info["salary"]) if emp_info and emp_info["salary"] else 50000.0
            basic = round(total_salary * 0.50, 2)
            hra = round(total_salary * 0.25, 2)
            conveyance = 2000.0
            special = round(total_salary - basic - hra - conveyance, 2)
            if special < 0:
                special = 0.0

            cursor.execute("""
                INSERT INTO salary_structures (
                    employee_id, basic_salary, hra, conveyance, special_allowance,
                    other_earnings, pf_applicable, pf_rate, esi_applicable, esi_rate,
                    professional_tax, tds, other_deductions, effective_from, updated_at
                ) VALUES (?, ?, ?, ?, ?, 0.0, 1, 12.0, 0, 0.75, 200.0, 500.0, 0.0, ?, ?)
            """, (emp["id"], basic, hra, conveyance, special, f"{current_year}-01-01", now))

    # 6. Seed Demo Accounts for Each Role if not present
    # Check if admin user exists
    admin_user = cursor.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()
    if not admin_user:
        cursor.execute("""
            INSERT INTO users (username, password_hash, role, employee_id, is_active, created_at)
            VALUES ('admin', ?, 'super_admin', NULL, 1, ?)
        """, (generate_password_hash("Admin@123"), now))

    # Ensure existing hradmin is super_admin or hr_head
    cursor.execute("UPDATE users SET role = 'super_admin' WHERE username = 'hradmin'")

    # Create additional demo users for testing if needed
    demo_roles_to_create = [
        ("junior_hr", "JuniorHr@123", "junior_hr", "HR-1002", "Kavita", "Deshmukh", "Human Resources", "Junior HR Officer", 38000.0),
        ("dept_mgr", "DeptMgr@123", "dept_manager", "EMP-2005", "Arun", "Kumar", "Computer Science", "Head of Department", 85000.0),
        ("team_lead", "TeamLead@123", "team_lead", "EMP-2006", "Pooja", "Nair", "Computer Science", "Senior Tech Lead", 68000.0),
        ("finance", "Finance@123", "finance_admin", "FIN-3001", "Manish", "Verma", "Accounts", "Payroll & Accounts Specialist", 62000.0),
    ]

    for username, pwd, role, ecode, fname, lname, dept, desig, sal in demo_roles_to_create:
        u = cursor.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if not u:
            # Create employee record
            cursor.execute("""
                INSERT OR IGNORE INTO employees (
                    employee_code, first_name, last_name, email, phone,
                    department, designation, date_of_joining, salary, status, created_at
                ) VALUES (?, ?, ?, ?, '9876500099', ?, ?, '2023-05-10', ?, 'Active', ?)
            """, (ecode, fname, lname, f"{username}@nexora.edu", dept, desig, sal, now))
            
            emp_row = cursor.execute("SELECT id FROM employees WHERE employee_code = ?", (ecode,)).fetchone()
            emp_id = emp_row["id"] if emp_row else None

            cursor.execute("""
                INSERT INTO users (username, password_hash, role, employee_id, is_active, created_at)
                VALUES (?, ?, ?, ?, 1, ?)
            """, (username, generate_password_hash(pwd), role, emp_id, now))

            # Initialize leave balances & salary structure
            if emp_id:
                for lt in leave_types_db:
                    cursor.execute("""
                        INSERT OR IGNORE INTO leave_balances (
                            employee_id, leave_type_id, year, allocated, used, pending, remaining, carried_forward
                        ) VALUES (?, ?, ?, ?, 0, 0, ?, 0)
                    """, (emp_id, lt["id"], current_year, lt["annual_quota"], lt["annual_quota"]))

                basic = round(sal * 0.50, 2)
                hra = round(sal * 0.25, 2)
                conveyance = 2000.0
                special = round(sal - basic - hra - conveyance, 2)
                cursor.execute("""
                    INSERT OR IGNORE INTO salary_structures (
                        employee_id, basic_salary, hra, conveyance, special_allowance,
                        other_earnings, pf_applicable, pf_rate, esi_applicable, esi_rate,
                        professional_tax, tds, other_deductions, effective_from, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 0.0, 1, 12.0, 0, 0.75, 200.0, 500.0, 0.0, ?, ?)
                """, (emp_id, basic, hra, conveyance, special, f"{current_year}-01-01", now))

    # 7. Seed Sample Holidays
    sample_holidays = [
        ("Republic Day", f"{current_year}-01-26", "Public", "National celebration of the Constitution of India"),
        ("Holi Festival", f"{current_year}-03-25", "Company", "Festival of colors and spring renewal"),
        ("Independence Day", f"{current_year}-08-15", "Public", "National Independence Day holiday"),
        ("Gandhi Jayanti", f"{current_year}-10-02", "Public", "Mahatma Gandhi birthday celebration"),
        ("Diwali / Deepavali", f"{current_year}-11-01", "Public", "Festival of lights national holiday"),
        ("Christmas Day", f"{current_year}-12-25", "Public", "Christmas celebration"),
    ]
    for holiday in sample_holidays:
        exists = cursor.execute("""
            SELECT 1 FROM holidays
            WHERE name = ? AND holiday_date = ?
            LIMIT 1
        """, (holiday[0], holiday[1])).fetchone()
        if not exists:
            cursor.execute("""
                INSERT INTO holidays (name, holiday_date, holiday_type, description, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (holiday[0], holiday[1], holiday[2], holiday[3], now))

    # 8. Seed Company Settings
    company_defaults = [
        ("company_name", "Nexora Technologies Pvt. Ltd.", "Official registered company name"),
        ("company_email", "hr@nexoratech.io", "Official HR communication email"),
        ("company_phone", "+91 (80) 4567-8900", "Corporate contact phone"),
        ("company_address", "Tower 4, Tech Innovation Hub, Whitefield, Bengaluru 560066, India", "Corporate office address"),
        ("weekly_offs", "Sunday", "Configured weekly off days (Sunday or Saturday,Sunday)"),
        ("payroll_currency", "INR (₹)", "Currency symbol for payroll and payslips"),
    ]
    cursor.executemany("""
        INSERT OR IGNORE INTO company_settings (key, value, description)
        VALUES (?, ?, ?)
    """, company_defaults)

    # 9. Seed Sample Announcements
    sample_announcements = [
        (
            "Welcome to the Upgraded Nexora HRM Platform",
            "We are thrilled to launch the brand new Nexora HRM 2.0 platform! Employees can now manage leave balances, download official PDF payslips, access personal documents, and stay up to date with corporate announcements.",
            "General",
            "All",
            None,
            None,
            1,
            f"{current_year}-01-10",
            now,
        ),
        (
            "Annual Performance & Goal Setting Cycle",
            "All department managers and team leads are requested to review team OKRs and submit quarterly appraisal inputs before the end of this month.",
            "HR Notification",
            "All",
            None,
            None,
            1,
            f"{current_year}-02-01",
            now,
        ),
        (
            "Upcoming Statutory Holiday Notice",
            "Please note that the corporate office will remain closed for all personnel on the upcoming gazetted holidays. View the Holiday Calendar tab for complete yearly scheduling.",
            "Holiday Notice",
            "All",
            None,
            None,
            1,
            f"{current_year}-03-01",
            now,
        )
    ]
    for announcement in sample_announcements:
        exists = cursor.execute("""
            SELECT 1 FROM announcements
            WHERE title = ? AND publish_date = ?
            LIMIT 1
        """, (announcement[0], announcement[7])).fetchone()
        if not exists:
            cursor.execute("""
                INSERT INTO announcements (
                    title, content, category, target_audience, target_department,
                    target_role, is_published, publish_date, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, announcement)

    # 10. Audit log for migration
    cursor.execute("""
        INSERT INTO audit_logs (username, action, module, record_id, details, created_at)
        VALUES ('system', 'SYSTEM_MIGRATION', 'system', '0', 'Applied Nexora HRM schema migrations and seeded defaults', ?)
    """, (now,))

    conn.commit()


if __name__ == "__main__":
    print("Running Nexora HRM migrations...")
    run_migrations()
    print("Migrations completed successfully.")
