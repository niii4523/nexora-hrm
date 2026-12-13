"""
User Management, Dynamic RBAC Permissions, and Audit Logs routes for Nexora HRM.
"""

from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from werkzeug.security import generate_password_hash
from database import get_connection
from modules.audit import log_audit, query_audit_logs
from modules.rbac import (
    permission_required, admin_required, can_user_do,
    ROLES_LIST, MODULES_LIST, ACTIONS_LIST,
    ROLE_SUPER_ADMIN, ROLE_HR_HEAD
)

users_bp = Blueprint("users_mgmt", __name__)


# ================= USER MANAGEMENT =================

@users_bp.route("/users")
@permission_required("users", "view")
def list_users():
    role_filter = request.args.get("role", "").strip()
    status_filter = request.args.get("status", "").strip()
    search = request.args.get("q", "").strip()

    conn = get_connection()
    query = """
        SELECT u.id, u.username, u.role, u.is_active, u.created_at, u.last_login,
               e.first_name, e.last_name, e.employee_code, e.department, e.designation
        FROM users u
        LEFT JOIN employees e ON e.id = u.employee_id
        WHERE 1=1
    """
    params = []

    if role_filter:
        query += " AND u.role = ?"
        params.append(role_filter)

    if status_filter:
        query += " AND u.is_active = ?"
        params.append(1 if status_filter == "active" else 0)

    if search:
        like = f"%{search}%"
        query += " AND (u.username LIKE ? OR e.first_name LIKE ? OR e.last_name LIKE ? OR e.employee_code LIKE ?)"
        params.extend([like, like, like, like])

    query += " ORDER BY u.id DESC"
    users = conn.execute(query, params).fetchall()
    roles = conn.execute("SELECT * FROM roles ORDER BY id").fetchall()
    conn.close()

    return render_template(
        "users/user_list.html",
        users=users,
        roles=roles,
        selected_role=role_filter,
        selected_status=status_filter,
        search=search
    )


@users_bp.route("/users/create", methods=["GET", "POST"])
@permission_required("users", "create")
def create_user():
    conn = get_connection()
    employees_unlinked = conn.execute("""
        SELECT e.id, e.employee_code, e.first_name, e.last_name, e.department
        FROM employees e
        LEFT JOIN users u ON u.employee_id = e.id
        WHERE u.id IS NULL
        ORDER BY e.first_name
    """).fetchall()
    roles = conn.execute("SELECT * FROM roles ORDER BY id").fetchall()
    departments = conn.execute("SELECT DISTINCT department FROM employees WHERE department != ''").fetchall()
    all_managers = conn.execute("SELECT id, first_name, last_name, designation FROM employees ORDER BY first_name").fetchall()

    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        role = request.form.get("role", "").strip()
        employee_id = request.form.get("employee_id", "").strip()
        is_active = 1 if request.form.get("is_active") in (1, "1", "on", True) else 0

        errors = []
        if not username or len(username) < 3:
            errors.append("Username must be at least 3 characters.")
        if not password or len(password) < 6:
            errors.append("Password must be at least 6 characters.")
        if not role:
            errors.append("Please select a role.")

        existing_user = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if existing_user:
            errors.append(f"Username '{username}' is already taken.")

        emp_id_val = int(employee_id) if employee_id else None
        if emp_id_val:
            linked_user = conn.execute("SELECT id FROM users WHERE employee_id = ?", (emp_id_val,)).fetchone()
            if linked_user:
                errors.append("The selected employee is already linked to another account.")

        if errors:
            conn.close()
            for err in errors:
                flash(err, "danger")
            return render_template(
                "users/user_form.html",
                mode="create",
                roles=roles,
                employees=employees_unlinked,
                form=request.form
            )

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO users (username, password_hash, role, employee_id, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (username, generate_password_hash(password), role, emp_id_val, is_active, now))
        new_user_id = cursor.lastrowid
        conn.commit()
        conn.close()

        log_audit(
            action="USER_CREATE",
            module="users",
            record_id=new_user_id,
            details=f"Created user '{username}' with role '{role}' (Active: {is_active})",
            user_id=session.get("user_id")
        )
        flash(f"User account '{username}' created successfully.", "success")
        return redirect(url_for("users_mgmt.list_users"))

    conn.close()
    return render_template(
        "users/user_form.html",
        mode="create",
        roles=roles,
        employees=employees_unlinked,
        form={}
    )


@users_bp.route("/users/<int:user_id>/edit", methods=["GET", "POST"])
@permission_required("users", "edit")
def edit_user(user_id):
    conn = get_connection()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        conn.close()
        flash("User not found.", "danger")
        return redirect(url_for("users_mgmt.list_users"))

    roles = conn.execute("SELECT * FROM roles ORDER BY id").fetchall()
    all_employees = conn.execute("SELECT id, employee_code, first_name, last_name, department FROM employees ORDER BY first_name").fetchall()
    managers = conn.execute("SELECT id, first_name, last_name, designation FROM employees WHERE id != ? ORDER BY first_name", (user["employee_id"] or 0,)).fetchall()

    if request.method == "POST":
        role = request.form.get("role", "").strip()
        employee_id = request.form.get("employee_id", "").strip()
        is_active = 1 if request.form.get("is_active") in (1, "1", "on", True) else 0
        reporting_manager_id = request.form.get("reporting_manager_id", "").strip()

        emp_id_val = int(employee_id) if employee_id else None
        mgr_id_val = int(reporting_manager_id) if reporting_manager_id else None

        # Prevent changing own super_admin role if only 1 admin
        if user_id == session.get("user_id") and user["role"] == ROLE_SUPER_ADMIN and role != ROLE_SUPER_ADMIN:
            flash("You cannot revoke your own Super Admin role.", "danger")
            conn.close()
            return redirect(url_for("users_mgmt.list_users"))

        prev_role = user["role"]
        prev_active = user["is_active"]

        conn.execute("""
            UPDATE users
            SET role = ?, employee_id = ?, is_active = ?
            WHERE id = ?
        """, (role, emp_id_val, is_active, user_id))

        if emp_id_val:
            conn.execute("""
                UPDATE employees
                SET reporting_manager_id = ?
                WHERE id = ?
            """, (mgr_id_val, emp_id_val))

        conn.commit()
        conn.close()

        log_audit(
            action="USER_UPDATE",
            module="users",
            record_id=user_id,
            details=f"Updated user '{user['username']}'. Role: {role}, Active: {is_active}",
            prev_val=f"role={prev_role}, active={prev_active}",
            new_val=f"role={role}, active={is_active}",
            user_id=session.get("user_id")
        )
        flash(f"User '{user['username']}' updated successfully.", "success")
        return redirect(url_for("users_mgmt.list_users"))

    linked_emp = None
    if user["employee_id"]:
        linked_emp = conn.execute("SELECT * FROM employees WHERE id = ?", (user["employee_id"],)).fetchone()

    conn.close()
    return render_template(
        "users/user_form.html",
        mode="edit",
        user=user,
        roles=roles,
        employees=all_employees,
        managers=managers,
        linked_emp=linked_emp
    )


@users_bp.route("/users/<int:user_id>/toggle-status", methods=["POST"])
@permission_required("users", "edit")
def toggle_user_status(user_id):
    if user_id == session.get("user_id"):
        flash("You cannot deactivate your own account.", "danger")
        return redirect(url_for("users_mgmt.list_users"))

    conn = get_connection()
    user = conn.execute("SELECT id, username, is_active FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        conn.close()
        flash("User not found.", "danger")
        return redirect(url_for("users_mgmt.list_users"))

    new_status = 0 if user["is_active"] else 1
    conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_status, user_id))
    conn.commit()
    conn.close()

    status_label = "activated" if new_status else "deactivated"
    log_audit(
        action="USER_STATUS_TOGGLE",
        module="users",
        record_id=user_id,
        details=f"User '{user['username']}' {status_label}",
        prev_val=str(user["is_active"]),
        new_val=str(new_status),
        user_id=session.get("user_id")
    )
    flash(f"Account '{user['username']}' has been {status_label}.", "success")
    return redirect(url_for("users_mgmt.list_users"))


@users_bp.route("/users/<int:user_id>/reset-password", methods=["POST"])
@permission_required("users", "edit")
def reset_password(user_id):
    new_password = request.form.get("new_password", "").strip()
    if not new_password or len(new_password) < 6:
        flash("New password must be at least 6 characters long.", "danger")
        return redirect(url_for("users_mgmt.list_users"))

    conn = get_connection()
    user = conn.execute("SELECT id, username FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        conn.close()
        flash("User not found.", "danger")
        return redirect(url_for("users_mgmt.list_users"))

    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(new_password), user_id))
    conn.commit()
    conn.close()

    log_audit(
        action="USER_PASSWORD_RESET",
        module="users",
        record_id=user_id,
        details=f"Administrative password reset for user '{user['username']}'",
        user_id=session.get("user_id")
    )
    flash(f"Password for user '{user['username']}' has been reset successfully.", "success")
    return redirect(url_for("users_mgmt.list_users"))


# ================= DYNAMIC RBAC PERMISSIONS MATRIX =================

@users_bp.route("/permissions", methods=["GET", "POST"])
@permission_required("permissions", "view")
def permissions_matrix():
    conn = get_connection()
    roles = conn.execute("SELECT * FROM roles ORDER BY id").fetchall()
    all_users = conn.execute("SELECT id, username, role FROM users ORDER BY username").fetchall()

    target_type = request.args.get("type", "role") # 'role' or 'user'
    target_id = request.args.get("id", "hr_head")

    if request.method == "POST":
        if not can_user_do("permissions", "edit"):
            flash("You do not have permission to modify access controls.", "danger")
            conn.close()
            return redirect(url_for("users_mgmt.permissions_matrix"))

        post_target_type = request.form.get("target_type", "role")
        post_target_id = request.form.get("target_id", "")

        if post_target_type == "role":
            # Clear and replace role permissions
            conn.execute("DELETE FROM role_permissions WHERE role_slug = ?", (post_target_id,))
            new_perms = []
            for m_key, _ in MODULES_LIST:
                for act in ACTIONS_LIST:
                    field_name = f"perm_{m_key}_{act}"
                    if request.form.get(field_name):
                        new_perms.append((post_target_id, m_key, act))

            conn.executemany("""
                INSERT INTO role_permissions (role_slug, module, action)
                VALUES (?, ?, ?)
            """, new_perms)
            conn.commit()

            log_audit(
                action="ROLE_PERMISSIONS_UPDATE",
                module="permissions",
                record_id=post_target_id,
                details=f"Updated permissions matrix for role '{post_target_id}' ({len(new_perms)} permissions granted)",
                user_id=session.get("user_id")
            )
            flash(f"Permissions for role '{post_target_id}' updated successfully.", "success")
            conn.close()
            return redirect(url_for("users_mgmt.permissions_matrix", type="role", id=post_target_id))

        elif post_target_type == "user":
            user_pk = int(post_target_id)
            conn.execute("DELETE FROM user_permissions WHERE user_id = ?", (user_pk,))
            user_overrides = []
            for m_key, _ in MODULES_LIST:
                for act in ACTIONS_LIST:
                    field_name = f"perm_{m_key}_{act}"
                    val = request.form.get(field_name)
                    if val == "grant":
                        user_overrides.append((user_pk, m_key, act, 1))
                    elif val == "revoke":
                        user_overrides.append((user_pk, m_key, act, 0))

            conn.executemany("""
                INSERT INTO user_permissions (user_id, module, action, granted)
                VALUES (?, ?, ?, ?)
            """, user_overrides)
            conn.commit()

            log_audit(
                action="USER_PERMISSIONS_OVERRIDE",
                module="permissions",
                record_id=user_pk,
                details=f"Updated custom permission overrides for User ID {user_pk}",
                user_id=session.get("user_id")
            )
            flash(f"Custom user permissions updated successfully.", "success")
            conn.close()
            return redirect(url_for("users_mgmt.permissions_matrix", type="user", id=user_pk))

    # Fetch current active permissions for target
    active_permissions = set()
    user_revoked = set()

    if target_type == "role":
        rows = conn.execute("""
            SELECT module, action FROM role_permissions WHERE role_slug = ?
        """, (target_id,)).fetchall()
        for r in rows:
            active_permissions.add((r["module"], r["action"]))
    else: # user target
        user_pk = int(target_id) if target_id.isdigit() else 1
        user_row = conn.execute("SELECT role FROM users WHERE id = ?", (user_pk,)).fetchone()
        u_role = user_row["role"] if user_row else "employee"

        # Inherited from role
        role_rows = conn.execute("SELECT module, action FROM role_permissions WHERE role_slug = ?", (u_role,)).fetchall()
        for r in role_rows:
            active_permissions.add((r["module"], r["action"]))

        # Overrides
        custom_rows = conn.execute("SELECT module, action, granted FROM user_permissions WHERE user_id = ?", (user_pk,)).fetchall()
        for r in custom_rows:
            if r["granted"] == 1:
                active_permissions.add((r["module"], r["action"]))
            else:
                user_revoked.add((r["module"], r["action"]))

    conn.close()

    return render_template(
        "users/permissions_matrix.html",
        roles=roles,
        users=all_users,
        modules=MODULES_LIST,
        actions=ACTIONS_LIST,
        target_type=target_type,
        target_id=target_id,
        active_permissions=active_permissions,
        user_revoked=user_revoked
    )


# ================= AUDIT LOGS MODULE =================

@users_bp.route("/audit-logs")
@permission_required("audit_logs", "view")
def view_audit_logs():
    module_filter = request.args.get("module", "").strip()
    action_filter = request.args.get("action", "").strip()
    user_filter = request.args.get("user", "").strip()
    search = request.args.get("q", "").strip()
    page = request.args.get("page", 1, type=int)
    limit = 50
    offset = (page - 1) * limit

    records, total_count = query_audit_logs(
        limit=limit,
        offset=offset,
        module_filter=module_filter,
        action_filter=action_filter,
        user_filter=user_filter,
        search=search
    )

    total_pages = (total_count + limit - 1) // limit

    return render_template(
        "users/audit_logs.html",
        records=records,
        total_count=total_count,
        page=page,
        total_pages=total_pages,
        module_filter=module_filter,
        action_filter=action_filter,
        user_filter=user_filter,
        search=search,
        modules=MODULES_LIST
    )
