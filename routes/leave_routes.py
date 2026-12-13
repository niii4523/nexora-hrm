"""
Leave Management, Balances, Approvals, and Holiday Calendar Routes for Nexora HRM.
"""

from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from database import get_connection
from modules.audit import log_audit
from modules.rbac import (
    permission_required, can_user_do,
    ROLE_SUPER_ADMIN, ROLE_HR_HEAD, ROLE_DEPT_MANAGER, ROLE_TEAM_LEAD
)
from modules.leave_service import (
    calculate_working_leave_days, get_employee_leave_balances,
    adjust_leave_balance, approve_leave_request, reject_leave_request
)

leave_bp = Blueprint("leave_mgmt", __name__)


def parse_date(value, field_name):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a valid date.")


@leave_bp.route("/leave-requests")
def leave_requests():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    role = session.get("role")
    employee_id = session.get("employee_id")
    status_filter = request.args.get("status", "").strip()
    conn = get_connection()

    can_review = can_user_do("leave", "approve")

    if role in (ROLE_SUPER_ADMIN, ROLE_HR_HEAD, "hr"):
        query = """
            SELECT lr.*, e.first_name, e.last_name, e.employee_code, e.department,
                   lt.name as leave_type_name, lt.code as leave_type_code
            FROM leave_requests lr
            JOIN employees e ON e.id = lr.employee_id
            LEFT JOIN leave_types lt ON lt.id = lr.leave_type_id OR lt.name = lr.leave_type
            WHERE 1=1
        """
        params = []
        if status_filter:
            query += " AND lr.status = ?"
            params.append(status_filter)
        query += " ORDER BY lr.applied_at DESC"
        records = conn.execute(query, params).fetchall()

    elif role in (ROLE_DEPT_MANAGER, ROLE_TEAM_LEAD):
        # View requests for their assigned department
        mgr_dept = ""
        if employee_id:
            emp = conn.execute("SELECT department FROM employees WHERE id = ?", (employee_id,)).fetchone()
            mgr_dept = emp["department"] if emp else ""

        query = """
            SELECT lr.*, e.first_name, e.last_name, e.employee_code, e.department,
                   lt.name as leave_type_name, lt.code as leave_type_code
            FROM leave_requests lr
            JOIN employees e ON e.id = lr.employee_id
            LEFT JOIN leave_types lt ON lt.id = lr.leave_type_id OR lt.name = lr.leave_type
            WHERE e.department = ?
        """
        params = [mgr_dept]
        if status_filter:
            query += " AND lr.status = ?"
            params.append(status_filter)
        query += " ORDER BY lr.applied_at DESC"
        records = conn.execute(query, params).fetchall()

    else:
        # Regular employee: view only own requests
        query = """
            SELECT lr.*, e.first_name, e.last_name, e.employee_code, e.department,
                   lt.name as leave_type_name, lt.code as leave_type_code
            FROM leave_requests lr
            JOIN employees e ON e.id = lr.employee_id
            LEFT JOIN leave_types lt ON lt.id = lr.leave_type_id OR lt.name = lr.leave_type
            WHERE lr.employee_id = ?
        """
        params = [employee_id]
        if status_filter:
            query += " AND lr.status = ?"
            params.append(status_filter)
        query += " ORDER BY lr.applied_at DESC"
        records = conn.execute(query, params).fetchall()

    conn.close()

    return render_template(
        "leave_requests.html",
        records=records,
        can_review=can_review,
        status_filter=status_filter
    )


@leave_bp.route("/leave-requests/apply", methods=["GET", "POST"])
def apply_leave():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    employee_id = session.get("employee_id")
    if not employee_id:
        flash("Your account is not linked to an employee profile.", "danger")
        return redirect(url_for("leave_mgmt.leave_requests"))

    conn = get_connection()
    leave_types = conn.execute("SELECT * FROM leave_types WHERE is_active = 1 ORDER BY id").fetchall()
    employee = conn.execute("SELECT department, location FROM employees WHERE id = ?", (employee_id,)).fetchone()
    balances = get_employee_leave_balances(employee_id)

    if request.method == "POST":
        leave_type_id = request.form.get("leave_type_id", type=int)
        leave_type_name = request.form.get("leave_type", "").strip()
        start_raw = request.form.get("start_date", "").strip()
        end_raw = request.form.get("end_date", "").strip()
        reason = request.form.get("reason", "").strip()
        is_half_day = 1 if request.form.get("is_half_day") in (1, "1", "on", True) else 0
        half_day_type = request.form.get("half_day_type", "FIRST_HALF")

        errors = []
        if not leave_type_id and not leave_type_name:
            errors.append("Please select a leave type.")

        if not reason or len(reason) < 5:
            errors.append("Please provide a detailed reason (at least 5 characters).")

        start_date = end_date = None
        try:
            start_date = parse_date(start_raw, "Start date")
            end_date = parse_date(end_raw, "End date") if not is_half_day else start_date
            if start_date < date.today():
                errors.append("Start date cannot be in the past.")
            if end_date < start_date:
                errors.append("End date cannot be earlier than start date.")
        except ValueError as exc:
            errors.append(str(exc))

        if errors:
            conn.close()
            for err in errors:
                flash(err, "danger")
            return render_template(
                "apply_leave.html",
                leave_types=leave_types,
                balances=balances
            )

        # Resolve selected leave type
        lt_obj = None
        if leave_type_id:
            lt_obj = conn.execute("SELECT * FROM leave_types WHERE id = ?", (leave_type_id,)).fetchone()
        if not lt_obj and leave_type_name:
            lt_obj = conn.execute("SELECT * FROM leave_types WHERE name = ?", (leave_type_name,)).fetchone()

        resolved_type_id = lt_obj["id"] if lt_obj else 1
        resolved_type_name = lt_obj["name"] if lt_obj else leave_type_name

        # Calculate working days excluding holidays & weekly offs
        emp_dept = employee["department"] if employee else None
        emp_loc = employee["location"] if employee else None
        days_count = calculate_working_leave_days(start_date, end_date, bool(is_half_day), emp_dept, emp_loc)

        # Prevent overlapping requests
        overlap = conn.execute("""
            SELECT id FROM leave_requests
            WHERE employee_id = ?
              AND status IN ('Pending', 'Approved')
              AND NOT (end_date < ? OR start_date > ?)
        """, (employee_id, start_date.isoformat(), end_date.isoformat())).fetchone()

        if overlap:
            conn.close()
            flash("You already have an existing pending or approved leave request overlapping those dates.", "danger")
            return render_template("apply_leave.html", leave_types=leave_types, balances=balances)

        # Check balance sufficiency
        year = start_date.year
        bal = conn.execute("""
            SELECT remaining FROM leave_balances
            WHERE employee_id = ? AND leave_type_id = ? AND year = ?
        """, (employee_id, resolved_type_id, year)).fetchone()

        rem_days = bal["remaining"] if bal else 0.0
        if lt_obj and lt_obj["is_paid"] and lt_obj["code"] != "LOP":
            if rem_days < days_count:
                conn.close()
                flash(f"Insufficient leave balance. You have {rem_days} days remaining, but requested {days_count} working days.", "danger")
                return render_template("apply_leave.html", leave_types=leave_types, balances=balances)

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO leave_requests (
                employee_id, leave_type, leave_type_id, start_date, end_date,
                reason, status, applied_at, is_half_day, half_day_type, days_count
            ) VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?, ?, ?, ?)
        """, (
            employee_id, resolved_type_name, resolved_type_id,
            start_date.isoformat(), end_date.isoformat(), reason,
            now, is_half_day, half_day_type if is_half_day else None, days_count
        ))
        conn.commit()
        conn.close()

        log_audit(
            action="LEAVE_APPLY",
            module="leave",
            record_id=employee_id,
            details=f"Applied for {days_count} days {resolved_type_name} ({start_date} to {end_date})",
            user_id=session.get("user_id")
        )

        flash(f"Leave request for {days_count} working day(s) submitted successfully.", "success")
        return redirect(url_for("leave_mgmt.leave_requests"))

    conn.close()
    return render_template(
        "apply_leave.html",
        leave_types=leave_types,
        balances=balances
    )


@leave_bp.route("/leave-requests/<int:request_id>/review", methods=["POST"])
@permission_required("leave", "approve")
def review_leave(request_id):
    action = request.form.get("action", "").strip()
    reason = request.form.get("rejection_reason", "").strip()

    if action == "Approved":
        success, msg = approve_leave_request(request_id, session.get("user_id"), role=session.get("role"))
        category = "success" if success else "danger"
    elif action == "Rejected":
        success, msg = reject_leave_request(request_id, session.get("user_id"), rejection_reason=reason)
        category = "info" if success else "danger"
    else:
        success = False
        msg = "Invalid review action."
        category = "danger"

    flash(msg, category)
    return redirect(url_for("leave_mgmt.leave_requests"))


# ================= LEAVE BALANCES & SETTINGS =================

@leave_bp.route("/leave/balances")
@permission_required("leave_settings", "view")
def leave_balances_view():
    emp_filter = request.args.get("employee_id", type=int)
    dept_filter = request.args.get("department", "").strip()
    year = request.args.get("year", date.today().year, type=int)

    conn = get_connection()
    employees = conn.execute("SELECT id, employee_code, first_name, last_name, department FROM employees ORDER BY first_name").fetchall()
    leave_types = conn.execute("SELECT * FROM leave_types ORDER BY id").fetchall()

    query = """
        SELECT lb.*, e.employee_code, e.first_name, e.last_name, e.department,
               lt.name as leave_name, lt.code as leave_code
        FROM leave_balances lb
        JOIN employees e ON e.id = lb.employee_id
        JOIN leave_types lt ON lt.id = lb.leave_type_id
        WHERE lb.year = ?
    """
    params = [year]

    if emp_filter:
        query += " AND lb.employee_id = ?"
        params.append(emp_filter)
    if dept_filter:
        query += " AND e.department = ?"
        params.append(dept_filter)

    query += " ORDER BY e.employee_code, lt.id"
    records = conn.execute(query, params).fetchall()

    recent_adjustments = conn.execute("""
        SELECT la.*, e.first_name, e.last_name, e.employee_code, lt.name as leave_name
        FROM leave_adjustments la
        JOIN employees e ON e.id = la.employee_id
        JOIN leave_types lt ON lt.id = la.leave_type_id
        ORDER BY la.id DESC
        LIMIT 10
    """).fetchall()

    conn.close()

    can_adjust = can_user_do("leave_settings", "edit")

    return render_template(
        "leave/leave_balances.html",
        records=records,
        employees=employees,
        leave_types=leave_types,
        recent_adjustments=recent_adjustments,
        selected_emp=emp_filter,
        selected_dept=dept_filter,
        year=year,
        can_adjust=can_adjust
    )


@leave_bp.route("/leave/adjust", methods=["POST"])
@permission_required("leave_settings", "edit")
def adjust_balance():
    employee_id = request.form.get("employee_id", type=int)
    leave_type_id = request.form.get("leave_type_id", type=int)
    days = request.form.get("days", type=float)
    adj_type = request.form.get("adjustment_type", "CREDIT").strip()
    reason = request.form.get("reason", "").strip()

    if not employee_id or not leave_type_id or days is None:
        flash("Employee, leave type, and number of days are required.", "danger")
        return redirect(url_for("leave_mgmt.leave_balances_view"))

    if not reason:
        flash("A justification reason must be recorded for every balance adjustment.", "danger")
        return redirect(url_for("leave_mgmt.leave_balances_view"))

    try:
        adjust_leave_balance(
            employee_id=employee_id,
            leave_type_id=leave_type_id,
            days=days,
            adjustment_type=adj_type,
            reason=reason,
            adjusted_by=session.get("user_id")
        )
        flash("Leave balance successfully adjusted and recorded in audit history.", "success")
    except Exception as e:
        flash(f"Error adjusting balance: {str(e)}", "danger")

    return redirect(url_for("leave_mgmt.leave_balances_view"))


@leave_bp.route("/leave/types", methods=["GET", "POST"])
@permission_required("leave_settings", "view")
def leave_types_config():
    conn = get_connection()
    if request.method == "POST":
        if not can_user_do("leave_settings", "edit"):
            flash("You do not have permission to edit leave policies.", "danger")
            conn.close()
            return redirect(url_for("leave_mgmt.leave_types_config"))

        code = request.form.get("code", "").strip().upper()
        name = request.form.get("name", "").strip()
        quota = request.form.get("annual_quota", 12.0, type=float)
        carry_fwd = request.form.get("carry_forward_limit", 0.0, type=float)
        is_paid = 1 if request.form.get("is_paid") in (1, "1", "on", True) else 0
        desc = request.form.get("description", "").strip()

        if not code or not name:
            flash("Code and Name are required.", "danger")
        else:
            conn.execute("""
                INSERT OR REPLACE INTO leave_types (code, name, annual_quota, carry_forward_limit, is_paid, is_active, description)
                VALUES (?, ?, ?, ?, ?, 1, ?)
            """, (code, name, quota, carry_fwd, is_paid, desc))
            conn.commit()
            log_audit(
                action="LEAVE_TYPE_CONFIG",
                module="leave_settings",
                record_id=code,
                details=f"Configured leave type {name} ({code}): Quota={quota}",
                user_id=session.get("user_id")
            )
            flash(f"Leave type '{name}' saved successfully.", "success")

    types = conn.execute("SELECT * FROM leave_types ORDER BY id").fetchall()
    conn.close()

    return render_template("leave/leave_types.html", types=types, can_edit=can_user_do("leave_settings", "edit"))


# ================= HOLIDAY CALENDAR MODULE =================

@leave_bp.route("/holidays", methods=["GET", "POST"])
def holidays():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    conn = get_connection()
    can_manage = can_user_do("holidays", "create")

    if request.method == "POST":
        if not can_manage:
            flash("Permission denied. You cannot modify the holiday calendar.", "danger")
            conn.close()
            return redirect(url_for("leave_mgmt.holidays"))

        name = request.form.get("name", "").strip()
        h_date = request.form.get("holiday_date", "").strip()
        h_type = request.form.get("holiday_type", "Public").strip()
        desc = request.form.get("description", "").strip()
        dept = request.form.get("department", "All").strip()
        loc = request.form.get("location", "All").strip()

        if not name or not h_date:
            flash("Holiday Name and Date are required.", "danger")
        else:
            exists = conn.execute("""
                SELECT 1 FROM holidays
                WHERE name = ? AND holiday_date = ? AND department = ? AND location = ?
                LIMIT 1
            """, (name, h_date, dept, loc)).fetchone()
            if exists:
                flash(f"Holiday '{name}' already exists for that date and scope.", "warning")
            else:
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT INTO holidays (name, holiday_date, holiday_type, description, department, location, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (name, h_date, h_type, desc, dept, loc, now))
                h_id = cursor.lastrowid
                conn.commit()

                log_audit(
                    action="HOLIDAY_CREATE",
                    module="holidays",
                    record_id=h_id,
                    details=f"Added holiday '{name}' on {h_date} ({h_type})",
                    user_id=session.get("user_id")
                )
                flash(f"Holiday '{name}' added to company calendar.", "success")

    year = request.args.get("year", date.today().year, type=int)
    holidays_list = conn.execute("""
        SELECT * FROM holidays
        WHERE is_active = 1 AND strftime('%Y', holiday_date) = ?
        ORDER BY holiday_date ASC, id ASC
    """, (str(year),)).fetchall()

    # If employee, also fetch their approved leaves for the calendar view
    user_leaves = []
    if session.get("employee_id"):
        user_leaves = conn.execute("""
            SELECT id, leave_type, start_date, end_date, days_count, status
            FROM leave_requests
            WHERE employee_id = ? AND status = 'Approved' AND strftime('%Y', start_date) = ?
            ORDER BY start_date ASC
        """, (session["employee_id"], str(year))).fetchall()

    conn.close()

    return render_template(
        "leave/holidays.html",
        holidays=holidays_list,
        user_leaves=user_leaves,
        year=year,
        can_manage=can_manage
    )


@leave_bp.route("/holidays/<int:holiday_id>/delete", methods=["POST"])
@permission_required("holidays", "delete")
def delete_holiday(holiday_id):
    conn = get_connection()
    h = conn.execute("SELECT name, holiday_date FROM holidays WHERE id = ?", (holiday_id,)).fetchone()
    if h:
        conn.execute("DELETE FROM holidays WHERE id = ?", (holiday_id,))
        conn.commit()
        log_audit(
            action="HOLIDAY_DELETE",
            module="holidays",
            record_id=holiday_id,
            details=f"Deleted holiday '{h['name']}' ({h['holiday_date']})",
            user_id=session.get("user_id")
        )
        flash(f"Holiday '{h['name']}' removed from calendar.", "success")
    conn.close()
    return redirect(url_for("leave_mgmt.holidays"))
