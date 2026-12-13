"""
Employee Management Routes for Nexora HRM.
Preserves existing CRUD functionality and extends with reporting managers, bank/PAN compliance fields,
and auto-onboarding integration.
"""

import re
from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from werkzeug.security import generate_password_hash
from database import get_connection
from modules.audit import log_audit
from modules.rbac import permission_required, can_user_do
from modules.lifecycle_service import initiate_employee_onboarding
from modules.payroll_service import save_salary_structure

employees_bp = Blueprint("employees_mgmt", __name__)

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_PATTERN = re.compile(r"^[0-9]{10}$")
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]{4,30}$")

DEPARTMENTS = [
    "Human Resources",
    "Computer Science",
    "Electronics",
    "Administration",
    "Accounts",
    "Library",
    "Marketing",
    "Operations",
]

EMPLOYEE_STATUSES = ["Active", "On Leave", "Resigned"]
EMPLOYMENT_TYPES = ["Full-Time", "Part-Time", "Contract", "Intern"]


def parse_date(value, field_name):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a valid date.")


@employees_bp.route("/employees")
@permission_required("employees", "view")
def employees():
    search = request.args.get("q", "").strip()
    dept_filter = request.args.get("department", "").strip()
    status_filter = request.args.get("status", "").strip()

    conn = get_connection()
    query = """
        SELECT e.*, m.first_name as manager_fname, m.last_name as manager_lname
        FROM employees e
        LEFT JOIN employees m ON m.id = e.reporting_manager_id
        WHERE 1=1
    """
    params = []

    if search:
        like = f"%{search}%"
        query += """ AND (e.first_name LIKE ? OR e.last_name LIKE ?
                     OR e.employee_code LIKE ? OR e.department LIKE ? OR e.email LIKE ?)"""
        params.extend([like, like, like, like, like])

    if dept_filter:
        query += " AND e.department = ?"
        params.append(dept_filter)

    if status_filter:
        query += " AND e.status = ?"
        params.append(status_filter)

    query += " ORDER BY e.employee_code"
    records = conn.execute(query, params).fetchall()
    conn.close()

    can_create = can_user_do("employees", "create")
    can_edit = can_user_do("employees", "edit")
    can_delete = can_user_do("employees", "delete")

    return render_template(
        "employees.html",
        employees=records,
        search=search,
        dept_filter=dept_filter,
        status_filter=status_filter,
        departments=DEPARTMENTS,
        statuses=EMPLOYEE_STATUSES,
        can_create=can_create,
        can_edit=can_edit,
        can_delete=can_delete
    )


@employees_bp.route("/employees/add", methods=["GET", "POST"])
@permission_required("employees", "create")
def add_employee():
    conn = get_connection()
    managers = conn.execute("SELECT id, first_name, last_name, designation FROM employees ORDER BY first_name").fetchall()

    if request.method == "POST":
        data = {
            "employee_code": request.form.get("employee_code", "").strip().upper(),
            "first_name": request.form.get("first_name", "").strip(),
            "last_name": request.form.get("last_name", "").strip(),
            "email": request.form.get("email", "").strip().lower(),
            "phone": request.form.get("phone", "").strip(),
            "department": request.form.get("department", "").strip(),
            "designation": request.form.get("designation", "").strip(),
            "date_of_joining": request.form.get("date_of_joining", "").strip(),
            "salary": request.form.get("salary", "").strip(),
            "status": request.form.get("status", "Active").strip(),
            "employment_type": request.form.get("employment_type", "Full-Time").strip(),
            "reporting_manager_id": request.form.get("reporting_manager_id", "").strip(),
            "pan_number": request.form.get("pan_number", "").strip().upper(),
            "bank_name": request.form.get("bank_name", "").strip(),
            "bank_account_number": request.form.get("bank_account_number", "").strip(),
            "bank_ifsc": request.form.get("bank_ifsc", "").strip().upper(),
            "uan_number": request.form.get("uan_number", "").strip(),
            "username": request.form.get("username", "").strip().lower(),
            "password": request.form.get("password", ""),
            "initiate_onboarding": request.form.get("initiate_onboarding", "on"),
        }

        errors = []
        for f in ["employee_code", "first_name", "last_name", "email", "phone", "department", "designation", "date_of_joining", "salary"]:
            if not data[f]:
                errors.append(f"{f.replace('_', ' ').title()} is required.")

        if data["email"] and not EMAIL_PATTERN.match(data["email"]):
            errors.append("Enter a valid email address.")
        if data["phone"] and not PHONE_PATTERN.match(data["phone"]):
            errors.append("Phone number must be exactly 10 digits.")

        try:
            salary_val = float(data["salary"])
            if salary_val <= 0:
                errors.append("Salary must be greater than zero.")
        except ValueError:
            errors.append("Salary must be a valid number.")

        if data["username"]:
            if not USERNAME_PATTERN.match(data["username"]):
                errors.append("Username must be 4-30 characters.")
            if not data["password"] or len(data["password"]) < 6:
                errors.append("Password must be at least 6 characters.")

        duplicate = conn.execute("""
            SELECT id FROM employees WHERE employee_code = ? OR email = ?
        """, (data["employee_code"], data["email"])).fetchone()
        if duplicate:
            errors.append("Employee code or email already exists.")

        if data["username"]:
            taken = conn.execute("SELECT id FROM users WHERE username = ?", (data["username"],)).fetchone()
            if taken:
                errors.append(f"Username '{data['username']}' is already taken.")

        if errors:
            conn.close()
            for err in errors:
                flash(err, "danger")
            return render_template(
                "employee_form.html",
                mode="add",
                form=data,
                managers=managers,
                departments=DEPARTMENTS,
                statuses=EMPLOYEE_STATUSES,
                employment_types=EMPLOYMENT_TYPES
            )

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mgr_id = int(data["reporting_manager_id"]) if data["reporting_manager_id"] else None

        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO employees (
                employee_code, first_name, last_name, email, phone,
                department, designation, date_of_joining, salary, status,
                employment_type, reporting_manager_id, pan_number, bank_name,
                bank_account_number, bank_ifsc, uan_number, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            data["employee_code"], data["first_name"], data["last_name"], data["email"],
            data["phone"], data["department"], data["designation"], data["date_of_joining"],
            float(data["salary"]), data["status"], data["employment_type"], mgr_id,
            data["pan_number"], data["bank_name"], data["bank_account_number"],
            data["bank_ifsc"], data["uan_number"], now
        ))
        employee_id = cursor.lastrowid

        # Create user account if credentials provided
        if data["username"] and data["password"]:
            cursor.execute("""
                INSERT INTO users (username, password_hash, role, employee_id, is_active, created_at)
                VALUES (?, ?, 'employee', ?, 1, ?)
            """, (data["username"], generate_password_hash(data["password"]), employee_id, now))

        conn.commit()
        conn.close()

        # Initialize salary structure
        save_salary_structure(employee_id, {
            "basic_salary": round(float(data["salary"]) * 0.50, 2),
            "hra": round(float(data["salary"]) * 0.25, 2),
            "conveyance": 2000.0,
            "special_allowance": round(max(0.0, float(data["salary"]) * 0.25 - 2000.0), 2),
        }, updated_by_user_id=session.get("user_id"))

        # Initialize Onboarding workflow if checked
        if data.get("initiate_onboarding"):
            initiate_employee_onboarding(employee_id, assigned_hr_id=session.get("user_id"))

        log_audit(
            action="EMPLOYEE_CREATE",
            module="employees",
            record_id=employee_id,
            details=f"Created employee {data['employee_code']} ({data['first_name']} {data['last_name']})",
            user_id=session.get("user_id")
        )

        flash(f"Employee {data['first_name']} {data['last_name']} added successfully.", "success")
        return redirect(url_for("employees_mgmt.employees"))

    conn.close()
    return render_template(
        "employee_form.html",
        mode="add",
        form={},
        managers=managers,
        departments=DEPARTMENTS,
        statuses=EMPLOYEE_STATUSES,
        employment_types=EMPLOYMENT_TYPES
    )


@employees_bp.route("/employees/<int:employee_id>/edit", methods=["GET", "POST"])
@permission_required("employees", "edit")
def edit_employee(employee_id):
    conn = get_connection()
    employee = conn.execute("SELECT * FROM employees WHERE id = ?", (employee_id,)).fetchone()
    if not employee:
        conn.close()
        flash("Employee not found.", "danger")
        return redirect(url_for("employees_mgmt.employees"))

    managers = conn.execute("SELECT id, first_name, last_name, designation FROM employees WHERE id != ? ORDER BY first_name", (employee_id,)).fetchall()

    if request.method == "POST":
        data = {
            "employee_code": request.form.get("employee_code", "").strip().upper(),
            "first_name": request.form.get("first_name", "").strip(),
            "last_name": request.form.get("last_name", "").strip(),
            "email": request.form.get("email", "").strip().lower(),
            "phone": request.form.get("phone", "").strip(),
            "department": request.form.get("department", "").strip(),
            "designation": request.form.get("designation", "").strip(),
            "date_of_joining": request.form.get("date_of_joining", "").strip(),
            "salary": request.form.get("salary", "").strip(),
            "status": request.form.get("status", "Active").strip(),
            "employment_type": request.form.get("employment_type", "Full-Time").strip(),
            "reporting_manager_id": request.form.get("reporting_manager_id", "").strip(),
            "pan_number": request.form.get("pan_number", "").strip().upper(),
            "bank_name": request.form.get("bank_name", "").strip(),
            "bank_account_number": request.form.get("bank_account_number", "").strip(),
            "bank_ifsc": request.form.get("bank_ifsc", "").strip().upper(),
            "uan_number": request.form.get("uan_number", "").strip(),
        }

        errors = []
        for f in ["employee_code", "first_name", "last_name", "email", "phone", "department", "designation", "date_of_joining", "salary"]:
            if not data[f]:
                errors.append(f"{f.replace('_', ' ').title()} is required.")

        duplicate = conn.execute("""
            SELECT id FROM employees
            WHERE (employee_code = ? OR email = ?) AND id != ?
        """, (data["employee_code"], data["email"], employee_id)).fetchone()
        if duplicate:
            errors.append("Employee code or email already in use by another record.")

        if errors:
            conn.close()
            for err in errors:
                flash(err, "danger")
            return render_template(
                "employee_form.html",
                mode="edit",
                form=data,
                employee_id=employee_id,
                managers=managers,
                departments=DEPARTMENTS,
                statuses=EMPLOYEE_STATUSES,
                employment_types=EMPLOYMENT_TYPES
            )

        mgr_id = int(data["reporting_manager_id"]) if data["reporting_manager_id"] else None

        conn.execute("""
            UPDATE employees
            SET employee_code = ?, first_name = ?, last_name = ?, email = ?,
                phone = ?, department = ?, designation = ?, date_of_joining = ?,
                salary = ?, status = ?, employment_type = ?, reporting_manager_id = ?,
                pan_number = ?, bank_name = ?, bank_account_number = ?,
                bank_ifsc = ?, uan_number = ?
            WHERE id = ?
        """, (
            data["employee_code"], data["first_name"], data["last_name"], data["email"],
            data["phone"], data["department"], data["designation"], data["date_of_joining"],
            float(data["salary"]), data["status"], data["employment_type"], mgr_id,
            data["pan_number"], data["bank_name"], data["bank_account_number"],
            data["bank_ifsc"], data["uan_number"], employee_id
        ))
        conn.commit()
        conn.close()

        log_audit(
            action="EMPLOYEE_UPDATE",
            module="employees",
            record_id=employee_id,
            details=f"Updated details for Employee {data['employee_code']}",
            user_id=session.get("user_id")
        )

        flash(f"Employee record {data['employee_code']} updated successfully.", "success")
        return redirect(url_for("employees_mgmt.employees"))

    form = dict(employee)
    conn.close()
    return render_template(
        "employee_form.html",
        mode="edit",
        form=form,
        employee_id=employee_id,
        managers=managers,
        departments=DEPARTMENTS,
        statuses=EMPLOYEE_STATUSES,
        employment_types=EMPLOYMENT_TYPES
    )


@employees_bp.route("/employees/<int:employee_id>/delete", methods=["POST"])
@permission_required("employees", "delete")
def delete_employee(employee_id):
    if employee_id == session.get("employee_id"):
        flash("You cannot delete your own employee record.", "danger")
        return redirect(url_for("employees_mgmt.employees"))

    conn = get_connection()
    emp = conn.execute("SELECT employee_code, first_name, last_name FROM employees WHERE id = ?", (employee_id,)).fetchone()
    if not emp:
        conn.close()
        flash("Employee not found.", "danger")
        return redirect(url_for("employees_mgmt.employees"))

    conn.execute("DELETE FROM employees WHERE id = ?", (employee_id,))
    conn.commit()
    conn.close()

    log_audit(
        action="EMPLOYEE_DELETE",
        module="employees",
        record_id=employee_id,
        details=f"Deleted employee record {emp['employee_code']} ({emp['first_name']} {emp['last_name']})",
        user_id=session.get("user_id")
    )

    flash("Employee record deleted.", "success")
    return redirect(url_for("employees_mgmt.employees"))


@employees_bp.route("/profile")
def profile():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    logged_emp_id = session.get("employee_id")
    target_id = request.args.get("id", type=int)

    # Restriction: employees can only view their own profile
    if session.get("role") == "employee":
        if target_id and target_id != logged_emp_id:
            flash("You can only view your own profile.", "danger")
            return redirect(url_for("employees_mgmt.profile"))
        target_id = logged_emp_id
    else:
        target_id = target_id or logged_emp_id

    if not target_id:
        flash("No employee record is linked to this account.", "warning")
        return redirect(url_for("dashboards.index"))

    conn = get_connection()
    employee = conn.execute("""
        SELECT e.*, m.first_name as mgr_fname, m.last_name as mgr_lname, m.employee_code as mgr_code
        FROM employees e
        LEFT JOIN employees m ON m.id = e.reporting_manager_id
        WHERE e.id = ?
    """, (target_id,)).fetchone()

    user_account = conn.execute("SELECT username, role, is_active FROM users WHERE employee_id = ?", (target_id,)).fetchone()
    docs = conn.execute("SELECT * FROM employee_documents WHERE employee_id = ? ORDER BY id DESC", (target_id,)).fetchall()
    conn.close()

    if not employee:
        flash("Employee profile not found.", "danger")
        return redirect(url_for("dashboards.index"))

    return render_template(
        "profile.html",
        employee=employee,
        user_account=user_account,
        documents=docs
    )
