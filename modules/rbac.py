"""
Role-Based Access Control (RBAC) and Dynamic Permission Management for Nexora HRM.
"""

from functools import wraps
from flask import session, flash, redirect, url_for, abort, request
from database import get_connection

# Role Constants
ROLE_SUPER_ADMIN = "super_admin"
ROLE_HR_HEAD = "hr_head"
ROLE_JUNIOR_HR = "junior_hr"
ROLE_DEPT_MANAGER = "dept_manager"
ROLE_TEAM_LEAD = "team_lead"
ROLE_EMPLOYEE = "employee"
ROLE_FINANCE_ADMIN = "finance_admin"

ROLES_LIST = [
    (ROLE_SUPER_ADMIN, "Super Admin"),
    (ROLE_HR_HEAD, "HR Head / Senior HR"),
    (ROLE_JUNIOR_HR, "Junior HR"),
    (ROLE_DEPT_MANAGER, "Department Manager"),
    (ROLE_TEAM_LEAD, "Team Lead"),
    (ROLE_EMPLOYEE, "Employee"),
    (ROLE_FINANCE_ADMIN, "Finance / Payroll Admin"),
]

MODULES_LIST = [
    ("employees", "Employee Records"),
    ("attendance", "Attendance Management"),
    ("leave", "Leave Requests & Approvals"),
    ("leave_settings", "Leave Types & Balances"),
    ("payroll", "Payroll Processing & Payslips"),
    ("salary", "Salary Structure & Compensation"),
    ("documents", "Document Repository"),
    ("onboarding", "Employee Onboarding"),
    ("offboarding", "Employee Offboarding & Exit"),
    ("announcements", "Company Announcements"),
    ("reports", "Analytics & Reports"),
    ("users", "User Account Management"),
    ("permissions", "Roles & Permissions Management"),
    ("audit_logs", "Audit Trail & System Logs"),
    ("holidays", "Holiday Calendar"),
]

ACTIONS_LIST = ["view", "create", "edit", "delete", "approve", "reject", "export"]


def get_current_user_id():
    return session.get("user_id")


def get_current_user_role():
    return session.get("role")


def can_user_do(module, action, user_id=None, role=None):
    """
    Check if a user has permission to perform `action` on `module`.
    Evaluates:
    1. Custom user overrides in user_permissions (grant=1 or revoke=0)
    2. Super admin role -> full access
    3. Role permissions in role_permissions table
    """
    if user_id is None:
        user_id = session.get("user_id")
    if role is None:
        role = session.get("role")

    if not user_id or not role:
        return False

    # Super Admin has unrestricted access to all modules and actions
    if role in (ROLE_SUPER_ADMIN, "hr"):
        return True

    conn = get_connection()
    try:
        # 1. Check custom user permission overrides first
        custom = conn.execute("""
            SELECT granted FROM user_permissions
            WHERE user_id = ? AND module = ? AND action = ?
        """, (user_id, module, action)).fetchone()

        if custom is not None:
            return bool(custom["granted"])

        # 2. Check role permissions table
        role_perm = conn.execute("""
            SELECT id FROM role_permissions
            WHERE role_slug = ? AND module = ? AND action = ?
        """, (role, module, action)).fetchone()

        return role_perm is not None
    finally:
        conn.close()


def permission_required(module, action):
    """Decorator to enforce permission checks on routes."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if "user_id" not in session:
                flash("Please log in to continue.", "warning")
                return redirect(url_for("auth.login"))
            
            # Check user active status
            conn = get_connection()
            user = conn.execute("SELECT is_active FROM users WHERE id = ?", (session["user_id"],)).fetchone()
            conn.close()
            if not user or not user["is_active"]:
                session.clear()
                flash("Your account has been deactivated. Please contact an administrator.", "danger")
                return redirect(url_for("auth.login"))

            if not can_user_do(module, action):
                flash(f"Access denied. You do not have '{action}' permission for the {module} module.", "danger")
                # Redirect to appropriate dashboard
                role = session.get("role")
                if role in (ROLE_SUPER_ADMIN, ROLE_HR_HEAD, "hr"):
                    return redirect(url_for("dashboards.hr_dashboard"))
                elif role == ROLE_JUNIOR_HR:
                    return redirect(url_for("dashboards.junior_hr_dashboard"))
                elif role == ROLE_DEPT_MANAGER:
                    return redirect(url_for("dashboards.dept_manager_dashboard"))
                elif role == ROLE_FINANCE_ADMIN:
                    return redirect(url_for("dashboards.finance_dashboard"))
                return redirect(url_for("dashboards.employee_dashboard"))
            
            return view(*args, **kwargs)
        return wrapped
    return decorator


def role_required(*allowed_roles):
    """Decorator for strict role-based access if needed."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if "user_id" not in session:
                flash("Please log in to continue.", "warning")
                return redirect(url_for("auth.login"))
            
            role = session.get("role")
            if role != ROLE_SUPER_ADMIN and role not in allowed_roles:
                flash("You do not have authorization to view this page.", "danger")
                return redirect(url_for("dashboards.index"))
            return view(*args, **kwargs)
        return wrapped
    return decorator


def admin_required(view):
    """Decorator for Super Admin or HR Head only."""
    return role_required(ROLE_SUPER_ADMIN, ROLE_HR_HEAD, "hr")(view)
