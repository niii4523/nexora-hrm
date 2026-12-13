"""
Attendance Management Routes for Nexora HRM.
Preserves Check-in and Check-out functionality and adds HR manual attendance adjustments with audit tracking.
"""

from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from database import get_connection
from modules.audit import log_audit
from modules.rbac import permission_required, can_user_do, ROLE_SUPER_ADMIN, ROLE_HR_HEAD

attendance_bp = Blueprint("attendance_mgmt", __name__)


@attendance_bp.route("/attendance")
def attendance():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    role = session.get("role")
    employee_id = session.get("employee_id")
    date_filter = request.args.get("date", "").strip()
    dept_filter = request.args.get("department", "").strip()

    conn = get_connection()
    today_str = date.today().isoformat()
    departments = conn.execute("SELECT DISTINCT department FROM employees WHERE department != ''").fetchall()

    can_view_all = can_user_do("attendance", "view") and role not in ("employee",)

    if can_view_all:
        query = """
            SELECT a.*, e.first_name, e.last_name, e.employee_code, e.department
            FROM attendance a
            JOIN employees e ON e.id = a.employee_id
            WHERE 1=1
        """
        params = []
        if date_filter:
            query += " AND a.attendance_date = ?"
            params.append(date_filter)
        if dept_filter:
            query += " AND e.department = ?"
            params.append(dept_filter)

        query += " ORDER BY a.attendance_date DESC, a.check_in DESC"
        records = conn.execute(query, params).fetchall()
        today_record = None
        if employee_id:
            today_record = conn.execute("""
                SELECT * FROM attendance WHERE employee_id = ? AND attendance_date = ?
            """, (employee_id, today_str)).fetchone()
    else:
        # Employee view: only own attendance
        records = conn.execute("""
            SELECT a.*, e.first_name, e.last_name, e.employee_code, e.department
            FROM attendance a
            JOIN employees e ON e.id = a.employee_id
            WHERE a.employee_id = ?
            ORDER BY a.attendance_date DESC
        """, (employee_id,)).fetchall()

        today_record = conn.execute("""
            SELECT * FROM attendance
            WHERE employee_id = ? AND attendance_date = ?
        """, (employee_id, today_str)).fetchone()

    conn.close()

    can_edit = can_user_do("attendance", "edit")

    return render_template(
        "attendance.html",
        records=records,
        today_record=today_record,
        can_view_all=can_view_all,
        can_edit=can_edit,
        date_filter=date_filter,
        dept_filter=dept_filter,
        departments=departments
    )


@attendance_bp.route("/attendance/check-in", methods=["POST"])
def check_in():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    employee_id = session.get("employee_id")
    if not employee_id:
        flash("Your user account is not linked to an employee record.", "danger")
        return redirect(url_for("dashboards.index"))

    today = date.today().isoformat()
    now_time = datetime.now().strftime("%H:%M:%S")

    conn = get_connection()
    existing = conn.execute("""
        SELECT * FROM attendance WHERE employee_id = ? AND attendance_date = ?
    """, (employee_id, today)).fetchone()

    if existing and existing["check_in"]:
        conn.close()
        flash("You have already checked in for today.", "warning")
        return redirect(url_for("attendance_mgmt.attendance"))

    if existing:
        conn.execute("""
            UPDATE attendance SET check_in = ?, status = 'Present' WHERE id = ?
        """, (now_time, existing["id"]))
    else:
        conn.execute("""
            INSERT INTO attendance (employee_id, attendance_date, check_in, status)
            VALUES (?, ?, ?, 'Present')
        """, (employee_id, today, now_time))

    conn.commit()
    conn.close()

    log_audit(
        action="ATTENDANCE_CHECK_IN",
        module="attendance",
        record_id=employee_id,
        details=f"Employee checked in at {now_time}",
        user_id=session.get("user_id")
    )
    flash(f"Successfully checked in at {now_time}.", "success")
    return redirect(url_for("attendance_mgmt.attendance"))


@attendance_bp.route("/attendance/check-out", methods=["POST"])
def check_out():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    employee_id = session.get("employee_id")
    if not employee_id:
        flash("Your user account is not linked to an employee record.", "danger")
        return redirect(url_for("dashboards.index"))

    today = date.today().isoformat()
    now_time = datetime.now().strftime("%H:%M:%S")

    conn = get_connection()
    existing = conn.execute("""
        SELECT * FROM attendance WHERE employee_id = ? AND attendance_date = ?
    """, (employee_id, today)).fetchone()

    if not existing or not existing["check_in"]:
        conn.close()
        flash("Please check in before checking out.", "warning")
        return redirect(url_for("attendance_mgmt.attendance"))

    if existing["check_out"]:
        conn.close()
        flash("You have already checked out today.", "warning")
        return redirect(url_for("attendance_mgmt.attendance"))

    conn.execute("UPDATE attendance SET check_out = ? WHERE id = ?", (now_time, existing["id"]))
    conn.commit()
    conn.close()

    log_audit(
        action="ATTENDANCE_CHECK_OUT",
        module="attendance",
        record_id=employee_id,
        details=f"Employee checked out at {now_time}",
        user_id=session.get("user_id")
    )
    flash(f"Successfully checked out at {now_time}.", "success")
    return redirect(url_for("attendance_mgmt.attendance"))


@attendance_bp.route("/attendance/modify", methods=["POST"])
@permission_required("attendance", "edit")
def modify_attendance():
    """Administrative override or manual attendance marking with audit logging."""
    employee_id = request.form.get("employee_id", type=int)
    att_date = request.form.get("attendance_date", "").strip()
    check_in_time = request.form.get("check_in", "").strip() or None
    check_out_time = request.form.get("check_out", "").strip() or None
    status = request.form.get("status", "Present").strip()
    reason = request.form.get("reason", "").strip()

    if not employee_id or not att_date:
        flash("Employee and Attendance date are required.", "danger")
        return redirect(url_for("attendance_mgmt.attendance"))

    conn = get_connection()
    existing = conn.execute("""
        SELECT * FROM attendance WHERE employee_id = ? AND attendance_date = ?
    """, (employee_id, att_date)).fetchone()

    if existing:
        prev_val = f"in={existing['check_in']}, out={existing['check_out']}, status={existing['status']}"
        conn.execute("""
            UPDATE attendance
            SET check_in = ?, check_out = ?, status = ?
            WHERE id = ?
        """, (check_in_time, check_out_time, status, existing["id"]))
        rec_id = existing["id"]
    else:
        prev_val = "None"
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO attendance (employee_id, attendance_date, check_in, check_out, status)
            VALUES (?, ?, ?, ?, ?)
        """, (employee_id, att_date, check_in_time, check_out_time, status))
        rec_id = cursor.lastrowid

    conn.commit()
    conn.close()

    new_val = f"in={check_in_time}, out={check_out_time}, status={status}"
    log_audit(
        action="ATTENDANCE_MANUAL_MODIFICATION",
        module="attendance",
        record_id=rec_id,
        details=f"Manual attendance modification for Employee ID {employee_id} on {att_date}. Reason: {reason}",
        prev_val=prev_val,
        new_val=new_val,
        user_id=session.get("user_id")
    )

    flash("Attendance record updated successfully.", "success")
    return redirect(url_for("attendance_mgmt.attendance"))
