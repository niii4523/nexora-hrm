"""
Onboarding and Offboarding Lifecycle Routes for Nexora HRM.
"""

from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from database import get_connection
from modules.audit import log_audit
from modules.rbac import permission_required, can_user_do, ROLE_SUPER_ADMIN, ROLE_HR_HEAD, ROLE_JUNIOR_HR
from modules.lifecycle_service import (
    initiate_employee_onboarding, update_onboarding_task_status,
    submit_resignation, review_offboarding_approvals, complete_offboarding_clearance
)

lifecycle_bp = Blueprint("lifecycle_mgmt", __name__)


# ================= ONBOARDING =================

@lifecycle_bp.route("/onboarding")
@permission_required("onboarding", "view")
def onboarding_dashboard():
    conn = get_connection()
    status_filter = request.args.get("status", "").strip()

    query = """
        SELECT obr.*, e.employee_code, e.first_name, e.last_name, e.department, e.designation, e.date_of_joining,
               u.username as assigned_hr_username
        FROM onboarding_records obr
        JOIN employees e ON e.id = obr.employee_id
        LEFT JOIN users u ON u.id = obr.assigned_hr_id
        WHERE 1=1
    """
    params = []
    if status_filter:
        query += " AND obr.status = ?"
        params.append(status_filter)

    query += " ORDER BY obr.id DESC"
    records = conn.execute(query, params).fetchall()

    # Employees without active onboarding record
    uninitiated = conn.execute("""
        SELECT id, employee_code, first_name, last_name, department, date_of_joining
        FROM employees
        WHERE id NOT IN (SELECT employee_id FROM onboarding_records)
        ORDER BY id DESC
    """).fetchall()

    hr_users = conn.execute("""
        SELECT id, username, role FROM users
        WHERE role IN ('super_admin', 'hr_head', 'junior_hr', 'hr') AND is_active = 1
    """).fetchall()

    conn.close()

    can_create = can_user_do("onboarding", "create")
    can_edit = can_user_do("onboarding", "edit")

    return render_template(
        "lifecycle/onboarding_dashboard.html",
        records=records,
        uninitiated=uninitiated,
        hr_users=hr_users,
        status_filter=status_filter,
        can_create=can_create,
        can_edit=can_edit
    )


@lifecycle_bp.route("/onboarding/<int:onboarding_id>")
@permission_required("onboarding", "view")
def onboarding_detail(onboarding_id):
    conn = get_connection()
    record = conn.execute("""
        SELECT obr.*, e.employee_code, e.first_name, e.last_name, e.department, e.designation,
               e.email, e.phone, e.date_of_joining, u.username as assigned_hr_name
        FROM onboarding_records obr
        JOIN employees e ON e.id = obr.employee_id
        LEFT JOIN users u ON u.id = obr.assigned_hr_id
        WHERE obr.id = ?
    """, (onboarding_id,)).fetchone()

    if not record:
        conn.close()
        flash("Onboarding record not found.", "danger")
        return redirect(url_for("lifecycle_mgmt.onboarding_dashboard"))

    tasks = conn.execute("""
        SELECT ot.*, u.username as assigned_to_name
        FROM onboarding_tasks ot
        LEFT JOIN users u ON u.id = ot.assigned_to_user_id
        WHERE ot.onboarding_id = ?
        ORDER BY ot.sort_order ASC, ot.id ASC
    """, (onboarding_id,)).fetchall()

    hr_users = conn.execute("""
        SELECT id, username, role FROM users
        WHERE role IN ('super_admin', 'hr_head', 'junior_hr', 'hr') AND is_active = 1
    """).fetchall()

    conn.close()

    can_edit = can_user_do("onboarding", "edit")
    return render_template(
        "lifecycle/onboarding_detail.html",
        record=record,
        tasks=tasks,
        hr_users=hr_users,
        can_edit=can_edit
    )


@lifecycle_bp.route("/onboarding/initiate/<int:employee_id>", methods=["POST"])
@permission_required("onboarding", "create")
def initiate_onboarding(employee_id):
    assigned_hr_id = request.form.get("assigned_hr_id", type=int) or session.get("user_id")
    target_date = request.form.get("target_date", "").strip() or None

    onboarding_id = initiate_employee_onboarding(employee_id, assigned_hr_id=assigned_hr_id, target_date=target_date)
    flash("Onboarding workflow initiated with full checklist.", "success")
    return redirect(url_for("lifecycle_mgmt.onboarding_detail", onboarding_id=onboarding_id))


@lifecycle_bp.route("/onboarding/task/<int:task_id>/toggle", methods=["POST"])
@permission_required("onboarding", "edit")
def toggle_task(task_id):
    is_completed = request.form.get("is_completed", type=int)
    update_onboarding_task_status(task_id, is_completed, user_id=session.get("user_id"))
    return redirect(request.referrer or url_for("lifecycle_mgmt.onboarding_dashboard"))


# ================= OFFBOARDING =================

@lifecycle_bp.route("/offboarding")
@permission_required("offboarding", "view")
def offboarding_dashboard():
    conn = get_connection()
    role = session.get("role")
    emp_id = session.get("employee_id")

    status_filter = request.args.get("status", "").strip()

    query = """
        SELECT ofr.*, e.employee_code, e.first_name, e.last_name, e.department, e.designation, e.salary
        FROM offboarding_records ofr
        JOIN employees e ON e.id = ofr.employee_id
        WHERE 1=1
    """
    params = []
    if status_filter:
        query += " AND ofr.status = ?"
        params.append(status_filter)

    query += " ORDER BY ofr.id DESC"
    records = conn.execute(query, params).fetchall()

    # List of active employees who could be offboarded
    active_employees = conn.execute("""
        SELECT id, employee_code, first_name, last_name, department
        FROM employees
        WHERE status = 'Active' AND id NOT IN (SELECT employee_id FROM offboarding_records)
        ORDER BY first_name
    """).fetchall()

    conn.close()

    can_approve = can_user_do("offboarding", "approve")
    can_create = can_user_do("offboarding", "create")

    return render_template(
        "lifecycle/offboarding_dashboard.html",
        records=records,
        active_employees=active_employees,
        status_filter=status_filter,
        can_approve=can_approve,
        can_create=can_create
    )


@lifecycle_bp.route("/offboarding/resignation", methods=["POST"])
def submit_resignation_route():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    role = session.get("role")
    target_emp_id = request.form.get("employee_id", type=int)

    if role == "employee":
        target_emp_id = session.get("employee_id")
    else:
        if not can_user_do("offboarding", "create"):
            flash("Permission denied.", "danger")
            return redirect(url_for("lifecycle_mgmt.offboarding_dashboard"))

    reason = request.form.get("reason", "").strip()
    notice_days = request.form.get("notice_period_days", 30, type=int)
    res_date = request.form.get("resignation_date", date.today().isoformat()).strip()

    if not reason:
        flash("Resignation reason is required.", "danger")
        return redirect(request.referrer or url_for("lifecycle_mgmt.offboarding_dashboard"))

    success, msg = submit_resignation(
        employee_id=target_emp_id,
        reason=reason,
        notice_period_days=notice_days,
        resignation_date=res_date,
        user_id=session.get("user_id")
    )
    flash(msg, "success" if success else "danger")
    return redirect(request.referrer or url_for("lifecycle_mgmt.offboarding_dashboard"))


@lifecycle_bp.route("/offboarding/<int:offboarding_id>/review", methods=["POST"])
@permission_required("offboarding", "approve")
def review_offboarding(offboarding_id):
    action = request.form.get("action", "").strip()
    remarks = request.form.get("remarks", "").strip()
    role = session.get("role")

    success, msg = review_offboarding_approvals(offboarding_id, role, action, remarks=remarks, user_id=session.get("user_id"))
    flash(msg, "success" if success else "danger")
    return redirect(url_for("lifecycle_mgmt.offboarding_dashboard"))


@lifecycle_bp.route("/offboarding/<int:offboarding_id>/clearance", methods=["POST"])
@permission_required("offboarding", "edit")
def finalize_clearance(offboarding_id):
    exit_notes = request.form.get("exit_interview_notes", "").strip()
    kt_done = 1 if request.form.get("kt_completed") in (1, "1", "on", True) else 0
    assets_done = 1 if request.form.get("assets_returned") in (1, "1", "on", True) else 0
    dues_done = 1 if request.form.get("dues_cleared") in (1, "1", "on", True) else 0
    deactivate_acc = 1 if request.form.get("account_deactivated") in (1, "1", "on", True) else 0

    success, msg = complete_offboarding_clearance(
        offboarding_id=offboarding_id,
        exit_notes=exit_notes,
        kt_done=kt_done,
        assets_done=assets_done,
        dues_done=dues_done,
        deactivate_account=deactivate_acc,
        user_id=session.get("user_id")
    )
    flash(msg, "success" if success else "danger")
    return redirect(url_for("lifecycle_mgmt.offboarding_dashboard"))
