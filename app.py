"""
Centralized Human Resource Management System (Nexora HRM)
Enterprise Multi-Module HRM Platform with Dynamic RBAC, Leave Balances,
Payroll with PDF Payslips, Lifecycle Management (Onboarding/Offboarding),
and Analytics Reports.
"""

import os
from datetime import date, datetime
from flask import Flask, flash, redirect, render_template, session, url_for, request

from database import get_connection, init_db
from modules.rbac import can_user_do, ROLE_SUPER_ADMIN, ROLE_HR_HEAD, ROLE_JUNIOR_HR, ROLE_DEPT_MANAGER, ROLE_FINANCE_ADMIN
from modules.announcement_service import get_user_announcements

# Import Route Blueprints
from routes.auth_routes import auth_bp
from routes.dashboard_routes import dashboards_bp
from routes.user_routes import users_bp
from routes.employee_routes import employees_bp
from routes.attendance_routes import attendance_bp
from routes.leave_routes import leave_bp
from routes.payroll_routes import payroll_bp
from routes.document_routes import documents_bp
from routes.lifecycle_routes import lifecycle_bp
from routes.announcement_routes import announcements_bp
from routes.report_routes import reports_bp

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "nexora-hrm-enterprise-secret-key-2026")

# Security Session Configuration
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=16 * 1024 * 1024  # 16 MB max upload
)

# Run database schema migrations and ensure initial seeding
init_db()

# Register Blueprints
app.register_blueprint(auth_bp)
app.register_blueprint(dashboards_bp)
app.register_blueprint(users_bp)
app.register_blueprint(employees_bp)
app.register_blueprint(attendance_bp)
app.register_blueprint(leave_bp)
app.register_blueprint(payroll_bp)
app.register_blueprint(documents_bp)
app.register_blueprint(lifecycle_bp)
app.register_blueprint(announcements_bp)
app.register_blueprint(reports_bp)


def current_user():
    """Retrieve the currently logged-in user and linked employee profile."""
    if "user_id" not in session:
        return None
    conn = get_connection()
    try:
        user = conn.execute("""
            SELECT u.id, u.username, u.role, u.employee_id, u.is_active,
                   e.first_name, e.last_name, e.employee_code, e.department,
                   e.designation, e.salary, e.location
            FROM users u
            LEFT JOIN employees e ON e.id = u.employee_id
            WHERE u.id = ?
        """, (session["user_id"],)).fetchone()

        # If user was deactivated in the database while logged in, clear session
        if user and not user["is_active"]:
            session.clear()
            return None

        return user
    finally:
        conn.close()


def get_unread_announcements_count():
    """Count unread targeted announcements for the notification badge."""
    if "user_id" not in session:
        return 0
    u_id = session.get("user_id")
    emp_id = session.get("employee_id")
    role = session.get("role")

    conn = get_connection()
    try:
        emp_dept = None
        if emp_id:
            row = conn.execute("SELECT department FROM employees WHERE id = ?", (emp_id,)).fetchone()
            if row:
                emp_dept = row["department"]

        query = """
            SELECT COUNT(*) as c
            FROM announcements a
            WHERE a.is_published = 1
              AND (
                  a.target_audience = 'All'
                  OR (a.target_audience = 'Department' AND a.target_department = ?)
                  OR (a.target_audience = 'Role' AND a.target_role = ?)
              )
              AND a.id NOT IN (
                  SELECT announcement_id FROM announcement_reads WHERE user_id = ?
              )
        """
        row = conn.execute(query, (emp_dept or "", role or "", u_id)).fetchone()
        return row["c"] if row else 0
    finally:
        conn.close()


@app.context_processor
def inject_globals():
    """Global template variables and helper functions."""
    curr = current_user()
    company_name = "Nexora HRM"
    conn = get_connection()
    try:
        row = conn.execute("SELECT value FROM company_settings WHERE key = 'company_name'").fetchone()
        if row and row["value"]:
            company_name = row["value"]
    except Exception:
        pass
    finally:
        conn.close()

    return {
        "current_user": curr,
        "company_name": company_name,
        "can": can_user_do,
        "unread_announcements_count": get_unread_announcements_count(),
        "today_date": date.today().isoformat(),
        "now_year": date.today().year,
        "role_super_admin": ROLE_SUPER_ADMIN,
        "role_hr_head": ROLE_HR_HEAD,
        "role_junior_hr": ROLE_JUNIOR_HR,
        "role_dept_manager": ROLE_DEPT_MANAGER,
        "role_finance_admin": ROLE_FINANCE_ADMIN,
    }


# ================= BACKWARD COMPATIBILITY ALIASES =================
# Ensures legacy url_for('route_name') calls from existing templates or bookmarks continue working flawlessly!

@app.route("/index_alias")
def index_alias():
    return redirect(url_for("dashboards.index"))

app.add_url_rule("/login_alias", endpoint="login", view_func=lambda: redirect(url_for("auth.login")))
app.add_url_rule("/logout_alias", endpoint="logout", view_func=lambda: redirect(url_for("auth.logout")))
app.add_url_rule("/hr_dashboard_alias", endpoint="hr_dashboard", view_func=lambda: redirect(url_for("dashboards.hr_dashboard")))
app.add_url_rule("/employee_dashboard_alias", endpoint="employee_dashboard", view_func=lambda: redirect(url_for("dashboards.employee_dashboard")))
app.add_url_rule("/employees_alias", endpoint="employees", view_func=lambda: redirect(url_for("employees_mgmt.employees")))
app.add_url_rule("/attendance_alias", endpoint="attendance", view_func=lambda: redirect(url_for("attendance_mgmt.attendance")))
app.add_url_rule("/leave_requests_alias", endpoint="leave_requests", view_func=lambda: redirect(url_for("leave_mgmt.leave_requests")))
app.add_url_rule("/profile_alias", endpoint="profile", view_func=lambda: redirect(url_for("employees_mgmt.profile")))


@app.errorhandler(403)
def forbidden_error(_error):
    flash("Access denied: You do not have the required permissions to access this resource.", "danger")
    return redirect(url_for("dashboards.index"))


@app.errorhandler(404)
def not_found_error(_error):
    flash("The page or resource you requested could not be found.", "warning")
    return redirect(url_for("dashboards.index"))


@app.errorhandler(500)
def internal_error(error):
    flash("An unexpected internal error occurred. Our engineering team has been notified.", "danger")
    return redirect(url_for("dashboards.index"))


if __name__ == "__main__":
    init_db()
    # Production-ready configuration: debug disabled by default
    debug_mode = os.environ.get("FLASK_DEBUG", "false").lower() in ("true", "1")
    app.run(host="0.0.0.0", port=5000, debug=debug_mode)
