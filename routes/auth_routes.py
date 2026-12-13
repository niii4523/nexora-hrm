"""
Authentication and session management routes for Nexora HRM.
"""

from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from werkzeug.security import check_password_hash
from database import get_connection
from modules.audit import log_audit
from modules.rbac import (
    ROLE_SUPER_ADMIN, ROLE_HR_HEAD, ROLE_JUNIOR_HR,
    ROLE_DEPT_MANAGER, ROLE_TEAM_LEAD, ROLE_EMPLOYEE, ROLE_FINANCE_ADMIN
)

auth_bp = Blueprint("auth", __name__)


def dashboard_for_role(role):
    if role in (ROLE_SUPER_ADMIN, ROLE_HR_HEAD, "hr"):
        return url_for("dashboards.hr_dashboard")
    elif role == ROLE_JUNIOR_HR:
        return url_for("dashboards.junior_hr_dashboard")
    elif role in (ROLE_DEPT_MANAGER, ROLE_TEAM_LEAD):
        return url_for("dashboards.dept_manager_dashboard")
    elif role == ROLE_FINANCE_ADMIN:
        return url_for("dashboards.finance_dashboard")
    return url_for("dashboards.employee_dashboard")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect(dashboard_for_role(session.get("role")))

    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")

        if not username or not password:
            flash("Username and password are required.", "danger")
            return render_template("login.html")

        conn = get_connection()
        user = conn.execute("""
            SELECT id, username, password_hash, role, employee_id, is_active
            FROM users
            WHERE username = ?
        """, (username,)).fetchone()

        if user is None or not check_password_hash(user["password_hash"], password):
            conn.close()
            log_audit(
                action="LOGIN_FAILED",
                module="auth",
                details=f"Failed login attempt for username '{username}'"
            )
            flash("Invalid username or password.", "danger")
            return render_template("login.html")

        if not user["is_active"]:
            conn.close()
            log_audit(
                action="LOGIN_BLOCKED",
                module="auth",
                user_id=user["id"],
                username=user["username"],
                details="Login attempt on deactivated account"
            )
            flash("Your account has been deactivated. Please contact your system administrator.", "danger")
            return render_template("login.html")

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("UPDATE users SET last_login = ? WHERE id = ?", (now, user["id"]))
        conn.commit()
        conn.close()

        session.clear()
        session["user_id"] = user["id"]
        session["username"] = user["username"]
        session["role"] = user["role"]
        session["employee_id"] = user["employee_id"]

        log_audit(
            action="LOGIN_SUCCESS",
            module="auth",
            user_id=user["id"],
            username=user["username"],
            details="User logged in successfully"
        )

        flash(f"Welcome back, {user['username']}!", "success")
        return redirect(dashboard_for_role(user["role"]))

    return render_template("login.html")


@auth_bp.route("/logout")
def logout():
    user_id = session.get("user_id")
    username = session.get("username")
    if user_id:
        log_audit(
            action="LOGOUT",
            module="auth",
            user_id=user_id,
            username=username,
            details="User logged out"
        )
    session.clear()
    flash("You have been securely logged out.", "info")
    return redirect(url_for("auth.login"))
