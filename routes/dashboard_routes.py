"""
Role-Tailored Dashboards for Nexora HRM.
Routes for Super Admin, HR Head, Junior HR, Department Manager, Finance Admin, and Employee.
"""

from datetime import date, datetime
from flask import Blueprint, render_template, redirect, url_for, session, flash
from database import get_connection
from modules.rbac import (
    permission_required, can_user_do,
    ROLE_SUPER_ADMIN, ROLE_HR_HEAD, ROLE_JUNIOR_HR,
    ROLE_DEPT_MANAGER, ROLE_TEAM_LEAD, ROLE_EMPLOYEE, ROLE_FINANCE_ADMIN
)
from modules.leave_service import get_employee_leave_balances
from modules.announcement_service import get_user_announcements

dashboards_bp = Blueprint("dashboards", __name__)


def get_dashboard_redirect():
    role = session.get("role")
    if role in (ROLE_SUPER_ADMIN, ROLE_HR_HEAD, "hr"):
        return redirect(url_for("dashboards.hr_dashboard"))
    elif role == ROLE_JUNIOR_HR:
        return redirect(url_for("dashboards.junior_hr_dashboard"))
    elif role in (ROLE_DEPT_MANAGER, ROLE_TEAM_LEAD):
        return redirect(url_for("dashboards.dept_manager_dashboard"))
    elif role == ROLE_FINANCE_ADMIN:
        return redirect(url_for("dashboards.finance_dashboard"))
    return redirect(url_for("dashboards.employee_dashboard"))


@dashboards_bp.route("/")
def index():
    if "user_id" in session:
        return get_dashboard_redirect()
    return redirect(url_for("auth.login"))


@dashboards_bp.route("/hr/dashboard")
def hr_dashboard():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    role = session.get("role")
    if role not in (ROLE_SUPER_ADMIN, ROLE_HR_HEAD, "hr"):
        flash("You are redirected to your role's dashboard.", "info")
        return get_dashboard_redirect()

    conn = get_connection()
    today_str = date.today().isoformat()
    curr_month = date.today().month
    curr_year = date.today().year

    stats = {
        "employees": conn.execute("SELECT COUNT(*) AS c FROM employees").fetchone()["c"],
        "active": conn.execute("SELECT COUNT(*) AS c FROM employees WHERE status = 'Active'").fetchone()["c"],
        "present_today": conn.execute("SELECT COUNT(*) AS c FROM attendance WHERE attendance_date = ? AND check_in IS NOT NULL", (today_str,)).fetchone()["c"],
        "pending_leaves": conn.execute("SELECT COUNT(*) AS c FROM leave_requests WHERE status = 'Pending'").fetchone()["c"],
        "on_leave_today": conn.execute("""
            SELECT COUNT(*) AS c FROM leave_requests
            WHERE status = 'Approved' AND ? BETWEEN start_date AND end_date
        """, (today_str,)).fetchone()["c"],
        "pending_onboarding": conn.execute("SELECT COUNT(*) AS c FROM onboarding_records WHERE status = 'In Progress'").fetchone()["c"],
    }

    # Financial stats if authorized
    has_finance_view = can_user_do("payroll", "view")
    payroll_stat = None
    if has_finance_view:
        payroll_stat = conn.execute("""
            SELECT SUM(gross_salary) as total_gross, SUM(net_salary) as total_net, COUNT(*) as count
            FROM payroll_records
            WHERE month = ? AND year = ?
        """, (curr_month, curr_year)).fetchone()

    recent_employees = conn.execute("""
        SELECT id, employee_code, first_name, last_name, department, designation, status, date_of_joining
        FROM employees
        ORDER BY id DESC
        LIMIT 5
    """).fetchall()

    pending_leaves = conn.execute("""
        SELECT lr.id, lr.leave_type, lr.start_date, lr.end_date, lr.days_count, lr.reason,
               e.first_name, e.last_name, e.employee_code, e.department
        FROM leave_requests lr
        JOIN employees e ON e.id = lr.employee_id
        WHERE lr.status = 'Pending'
        ORDER BY lr.applied_at DESC
        LIMIT 5
    """).fetchall()

    upcoming_holidays = conn.execute("""
        SELECT * FROM holidays
        WHERE is_active = 1 AND holiday_date >= ?
        ORDER BY holiday_date ASC
        LIMIT 4
    """, (today_str,)).fetchall()

    recent_announcements = conn.execute("""
        SELECT * FROM announcements
        WHERE is_published = 1
        ORDER BY publish_date DESC, id DESC
        LIMIT 3
    """).fetchall()

    recent_audits = conn.execute("""
        SELECT * FROM audit_logs
        ORDER BY id DESC
        LIMIT 5
    """).fetchall()

    conn.close()

    return render_template(
        "hr_dashboard.html",
        stats=stats,
        recent_employees=recent_employees,
        pending_leaves=pending_leaves,
        upcoming_holidays=upcoming_holidays,
        recent_announcements=recent_announcements,
        recent_audits=recent_audits,
        payroll_stat=payroll_stat,
        has_finance_view=has_finance_view
    )


@dashboards_bp.route("/junior-hr/dashboard")
def junior_hr_dashboard():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    user_id = session.get("user_id")
    conn = get_connection()
    today_str = date.today().isoformat()

    # Assigned onboarding tasks for this junior HR
    assigned_tasks = conn.execute("""
        SELECT ot.*, e.first_name, e.last_name, e.employee_code, e.department, obr.progress_percent
        FROM onboarding_tasks ot
        JOIN onboarding_records obr ON obr.id = ot.onboarding_id
        JOIN employees e ON e.id = obr.employee_id
        WHERE ot.assigned_to_user_id = ? AND ot.is_completed = 0
        ORDER BY ot.due_date ASC
        LIMIT 10
    """, (user_id,)).fetchall()

    # Quick overview of employees
    emp_count = conn.execute("SELECT COUNT(*) AS c FROM employees WHERE status = 'Active'").fetchone()["c"]

    # Pending onboarding
    onboarding_in_progress = conn.execute("""
        SELECT obr.*, e.first_name, e.last_name, e.employee_code, e.department
        FROM onboarding_records obr
        JOIN employees e ON e.id = obr.employee_id
        WHERE obr.status = 'In Progress'
        ORDER BY obr.id DESC
        LIMIT 5
    """).fetchall()

    # Upcoming holidays
    upcoming_holidays = conn.execute("""
        SELECT * FROM holidays
        WHERE is_active = 1 AND holiday_date >= ?
        ORDER BY holiday_date ASC
        LIMIT 4
    """, (today_str,)).fetchall()

    # Announcements
    announcements = get_user_announcements(user_id, limit=5)

    conn.close()

    return render_template(
        "junior_hr_dashboard.html",
        assigned_tasks=assigned_tasks,
        emp_count=emp_count,
        onboarding_in_progress=onboarding_in_progress,
        upcoming_holidays=upcoming_holidays,
        announcements=announcements
    )


@dashboards_bp.route("/dept-manager/dashboard")
def dept_manager_dashboard():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    emp_id = session.get("employee_id")
    conn = get_connection()
    today_str = date.today().isoformat()

    # Get department of this manager
    mgr_dept = None
    if emp_id:
        emp_row = conn.execute("SELECT department FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if emp_row:
            mgr_dept = emp_row["department"]

    dept_stats = {
        "department": mgr_dept or "All Departments",
        "team_size": 0,
        "team_present": 0,
        "team_pending_leaves": 0,
    }

    dept_employees = []
    dept_pending_leaves = []

    if mgr_dept:
        dept_stats["team_size"] = conn.execute("""
            SELECT COUNT(*) AS c FROM employees WHERE department = ? AND status = 'Active'
        """, (mgr_dept,)).fetchone()["c"]

        dept_stats["team_present"] = conn.execute("""
            SELECT COUNT(*) AS c FROM attendance a
            JOIN employees e ON e.id = a.employee_id
            WHERE e.department = ? AND a.attendance_date = ? AND a.check_in IS NOT NULL
        """, (mgr_dept, today_str)).fetchone()["c"]

        dept_pending_leaves = conn.execute("""
            SELECT lr.*, e.first_name, e.last_name, e.employee_code
            FROM leave_requests lr
            JOIN employees e ON e.id = lr.employee_id
            WHERE e.department = ? AND lr.status = 'Pending'
            ORDER BY lr.applied_at DESC
        """, (mgr_dept,)).fetchall()
        dept_stats["team_pending_leaves"] = len(dept_pending_leaves)

        dept_employees = conn.execute("""
            SELECT * FROM employees WHERE department = ? AND status = 'Active'
            ORDER BY first_name
        """, (mgr_dept,)).fetchall()

    upcoming_holidays = conn.execute("""
        SELECT * FROM holidays WHERE is_active = 1 AND holiday_date >= ?
        ORDER BY holiday_date ASC LIMIT 4
    """, (today_str,)).fetchall()

    announcements = get_user_announcements(session["user_id"], department=mgr_dept, limit=4)
    conn.close()

    return render_template(
        "dept_manager_dashboard.html",
        dept_stats=dept_stats,
        dept_pending_leaves=dept_pending_leaves,
        dept_employees=dept_employees,
        upcoming_holidays=upcoming_holidays,
        announcements=announcements
    )


@dashboards_bp.route("/finance/dashboard")
def finance_dashboard():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    curr_month = date.today().month
    curr_year = date.today().year
    conn = get_connection()

    payroll_stats = conn.execute("""
        SELECT
            COUNT(*) as processed_count,
            SUM(CASE WHEN status = 'Finalized' THEN 1 ELSE 0 END) as finalized_count,
            SUM(CASE WHEN status = 'Draft' THEN 1 ELSE 0 END) as draft_count,
            SUM(gross_salary) as total_gross,
            SUM(total_deductions) as total_deductions,
            SUM(net_salary) as total_net
        FROM payroll_records
        WHERE month = ? AND year = ?
    """, (curr_month, curr_year)).fetchone()

    total_active_emps = conn.execute("SELECT COUNT(*) as c FROM employees WHERE status = 'Active'").fetchone()["c"]

    recent_payrolls = conn.execute("""
        SELECT pr.*, e.employee_code, e.first_name, e.last_name, e.department
        FROM payroll_records pr
        JOIN employees e ON e.id = pr.employee_id
        ORDER BY pr.id DESC
        LIMIT 8
    """).fetchall()

    conn.close()

    return render_template(
        "finance_dashboard.html",
        payroll_stats=payroll_stats,
        total_active_emps=total_active_emps,
        recent_payrolls=recent_payrolls,
        curr_month=curr_month,
        curr_year=curr_year
    )


@dashboards_bp.route("/employee/dashboard")
def employee_dashboard():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    employee_id = session.get("employee_id")
    user_id = session.get("user_id")
    today = date.today().isoformat()
    conn = get_connection()

    employee = None
    if employee_id:
        employee = conn.execute("SELECT * FROM employees WHERE id = ?", (employee_id,)).fetchone()

    today_attendance = None
    recent_attendance = []
    leave_counts = {"pending": 0, "approved": 0, "rejected": 0}
    leave_balances = []
    recent_leaves = []
    recent_payslips = []
    onboarding_tasks = []
    doc_count = 0

    if employee_id:
        today_attendance = conn.execute("""
            SELECT * FROM attendance
            WHERE employee_id = ? AND attendance_date = ?
        """, (employee_id, today)).fetchone()

        recent_attendance = conn.execute("""
            SELECT * FROM attendance
            WHERE employee_id = ?
            ORDER BY attendance_date DESC
            LIMIT 5
        """, (employee_id,)).fetchall()

        leave_counts_row = conn.execute("""
            SELECT
                SUM(CASE WHEN status = 'Pending' THEN 1 ELSE 0 END) AS pending,
                SUM(CASE WHEN status = 'Approved' THEN 1 ELSE 0 END) AS approved,
                SUM(CASE WHEN status = 'Rejected' THEN 1 ELSE 0 END) AS rejected
            FROM leave_requests
            WHERE employee_id = ?
        """, (employee_id,)).fetchone()
        if leave_counts_row:
            leave_counts = {
                "pending": leave_counts_row["pending"] or 0,
                "approved": leave_counts_row["approved"] or 0,
                "rejected": leave_counts_row["rejected"] or 0,
            }

        # Leave Balances
        leave_balances = get_employee_leave_balances(employee_id)

        recent_leaves = conn.execute("""
            SELECT * FROM leave_requests
            WHERE employee_id = ?
            ORDER BY applied_at DESC
            LIMIT 4
        """, (employee_id,)).fetchall()

        recent_payslips = conn.execute("""
            SELECT * FROM payroll_records
            WHERE employee_id = ?
            ORDER BY year DESC, month DESC
            LIMIT 3
        """, (employee_id,)).fetchall()

        # Onboarding checklist if in progress
        onboarding_rec = conn.execute("""
            SELECT id, progress_percent, status FROM onboarding_records
            WHERE employee_id = ?
        """, (employee_id,)).fetchone()

        if onboarding_rec and onboarding_rec["status"] == "In Progress":
            onboarding_tasks = conn.execute("""
                SELECT * FROM onboarding_tasks
                WHERE onboarding_id = ?
                ORDER BY sort_order ASC
            """, (onboarding_rec["id"],)).fetchall()

        doc_count = conn.execute("SELECT COUNT(*) as c FROM employee_documents WHERE employee_id = ?", (employee_id,)).fetchone()["c"]

    # Upcoming holidays
    upcoming_holidays = conn.execute("""
        SELECT * FROM holidays
        WHERE is_active = 1 AND holiday_date >= ?
        ORDER BY holiday_date ASC
        LIMIT 4
    """, (today,)).fetchall()

    # Announcements
    announcements = get_user_announcements(
        user_id,
        department=employee["department"] if employee else None,
        role=session.get("role"),
        limit=5
    )

    conn.close()

    return render_template(
        "employee_dashboard.html",
        employee=employee,
        today_attendance=today_attendance,
        recent_attendance=recent_attendance,
        leave_counts=leave_counts,
        leave_balances=leave_balances,
        recent_leaves=recent_leaves,
        recent_payslips=recent_payslips,
        onboarding_tasks=onboarding_tasks,
        doc_count=doc_count,
        upcoming_holidays=upcoming_holidays,
        announcements=announcements
    )
