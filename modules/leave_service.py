"""
Leave Management Service for Nexora HRM.
Handles leave balances, working day calculations (excluding holidays and weekly offs),
approval workflows, and audit tracking.
"""

from datetime import date, datetime, timedelta
from database import get_connection
from modules.audit import log_audit


def get_company_setting(key, default=""):
    conn = get_connection()
    try:
        row = conn.execute("SELECT value FROM company_settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def get_holidays_in_range(start_d, end_d, department=None, location=None):
    """Return set of holiday date strings between start_d and end_d inclusive."""
    conn = get_connection()
    try:
        query = """
            SELECT holiday_date FROM holidays
            WHERE is_active = 1
              AND holiday_date >= ? AND holiday_date <= ?
        """
        params = [start_d.isoformat(), end_d.isoformat()]
        if department and department != "All":
            query += " AND (department = 'All' OR department = ?)"
            params.append(department)
        if location and location != "All":
            query += " AND (location = 'All' OR location = ?)"
            params.append(location)

        rows = conn.execute(query, params).fetchall()
        return {r["holiday_date"] for r in rows}
    finally:
        conn.close()


def calculate_working_leave_days(start_date, end_date, is_half_day=False, department=None, location=None):
    """
    Calculate the actual working leave days between start_date and end_date.
    Excludes configured weekly offs (e.g. Sunday or Saturday & Sunday)
    and holidays registered in the holidays table.
    """
    if is_half_day:
        return 0.5

    weekly_offs_setting = get_company_setting("weekly_offs", "Sunday").lower()
    off_days = [0] if "sunday" in weekly_offs_setting else [] # Python weekday(): Monday=0, Sunday=6
    # In Python: Monday is 0 and Sunday is 6.
    # Let's map clearly:
    # Monday=0, Tuesday=1, Wednesday=2, Thursday=3, Friday=4, Saturday=5, Sunday=6
    weekly_off_weekdays = set()
    if "sunday" in weekly_offs_setting:
        weekly_off_weekdays.add(6)
    if "saturday" in weekly_offs_setting:
        weekly_off_weekdays.add(5)

    holidays = get_holidays_in_range(start_date, end_date, department, location)

    working_days = 0
    curr = start_date
    while curr <= end_date:
        curr_str = curr.isoformat()
        if curr.weekday() not in weekly_off_weekdays and curr_str not in holidays:
            working_days += 1
        curr += timedelta(days=1)

    # If the range is entirely falling on weekend/holidays, return at least 0 (or 1 if calendar days count)
    return max(1.0, float(working_days)) if (end_date - start_date).days == 0 and working_days == 0 else float(working_days)


def get_employee_leave_balances(employee_id, year=None):
    """Get all leave balances for an employee for the given year."""
    if year is None:
        year = date.today().year

    conn = get_connection()
    try:
        # First ensure all active leave types exist in balances
        leave_types = conn.execute("SELECT id, annual_quota FROM leave_types WHERE is_active = 1").fetchall()
        for lt in leave_types:
            conn.execute("""
                INSERT OR IGNORE INTO leave_balances (
                    employee_id, leave_type_id, year, allocated, used, pending, remaining, carried_forward
                ) VALUES (?, ?, ?, ?, 0, 0, ?, 0)
            """, (employee_id, lt["id"], year, lt["annual_quota"], lt["annual_quota"]))
        conn.commit()

        # Query full balance records with leave type details
        balances = conn.execute("""
            SELECT lb.*, lt.code, lt.name as leave_type_name, lt.is_paid, lt.carry_forward_limit
            FROM leave_balances lb
            JOIN leave_types lt ON lt.id = lb.leave_type_id
            WHERE lb.employee_id = ? AND lb.year = ?
            ORDER BY lt.id
        """, (employee_id, year)).fetchall()
        return balances
    finally:
        conn.close()


def adjust_leave_balance(employee_id, leave_type_id, days, adjustment_type, reason, adjusted_by=None):
    """
    Adjust leave balance (CREDIT, DEBIT, CORRECTION, CARRY_FORWARD).
    Updates remaining and allocated/used balance and records in leave_adjustments and audit_logs.
    """
    year = date.today().year
    conn = get_connection()
    try:
        balance = conn.execute("""
            SELECT * FROM leave_balances
            WHERE employee_id = ? AND leave_type_id = ? AND year = ?
        """, (employee_id, leave_type_id, year)).fetchone()

        if not balance:
            # Create if missing
            lt = conn.execute("SELECT annual_quota FROM leave_types WHERE id = ?", (leave_type_id,)).fetchone()
            quota = lt["annual_quota"] if lt else 0
            conn.execute("""
                INSERT INTO leave_balances (employee_id, leave_type_id, year, allocated, used, pending, remaining, carried_forward)
                VALUES (?, ?, ?, ?, 0, 0, ?, 0)
            """, (employee_id, leave_type_id, year, quota, quota))
            balance = conn.execute("""
                SELECT * FROM leave_balances
                WHERE employee_id = ? AND leave_type_id = ? AND year = ?
            """, (employee_id, leave_type_id, year)).fetchone()

        prev_remaining = balance["remaining"]
        prev_allocated = balance["allocated"]
        days = float(days)

        if adjustment_type == "CREDIT":
            new_allocated = prev_allocated + days
            new_remaining = prev_remaining + days
        elif adjustment_type == "DEBIT":
            new_allocated = prev_allocated
            new_remaining = prev_remaining - days
        elif adjustment_type == "CORRECTION":
            new_allocated = prev_allocated
            new_remaining = days # Set explicitly
        elif adjustment_type == "CARRY_FORWARD":
            new_allocated = prev_allocated + days
            new_remaining = prev_remaining + days
        else:
            raise ValueError(f"Unknown adjustment type: {adjustment_type}")

        conn.execute("""
            UPDATE leave_balances
            SET allocated = ?, remaining = ?
            WHERE id = ?
        """, (new_allocated, new_remaining, balance["id"]))

        # Record adjustment
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("""
            INSERT INTO leave_adjustments (
                employee_id, leave_type_id, adjustment_type, days, reason, adjusted_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (employee_id, leave_type_id, adjustment_type, days, reason, adjusted_by, now))

        conn.commit()

        log_audit(
            action=f"LEAVE_ADJUST_{adjustment_type}",
            module="leave_settings",
            record_id=balance["id"],
            details=f"Adjusted {days} days for Employee ID {employee_id}. Reason: {reason}",
            prev_val=f"remaining={prev_remaining}",
            new_val=f"remaining={new_remaining}",
            user_id=adjusted_by
        )
        return True
    finally:
        conn.close()


def approve_leave_request(request_id, approver_user_id, role="hr_head"):
    """
    Approve a leave request atomically:
    - Verifies current status is Pending
    - Deducts calculated working days from employee's leave balance
    - Avoids double deduction
    - Updates status to Approved
    - Records leave adjustment and audit log
    """
    conn = get_connection()
    try:
        req = conn.execute("""
            SELECT lr.*, lt.code, lt.is_paid, e.first_name, e.last_name, e.department
            FROM leave_requests lr
            LEFT JOIN leave_types lt ON lt.id = lr.leave_type_id OR lt.name = lr.leave_type
            JOIN employees e ON e.id = lr.employee_id
            WHERE lr.id = ?
        """, (request_id,)).fetchone()

        if not req:
            return False, "Leave request not found."

        if req["status"] == "Approved":
            return False, "This leave request has already been approved."

        if req["status"] != "Pending":
            return False, f"Cannot approve request with status '{req['status']}'."

        employee_id = req["employee_id"]
        leave_type_id = req["leave_type_id"]
        if not leave_type_id:
            # Resolve by name
            lt = conn.execute("SELECT id FROM leave_types WHERE name = ?", (req["leave_type"],)).fetchone()
            leave_type_id = lt["id"] if lt else 1

        days_count = req["days_count"]
        if not days_count or days_count <= 0:
            start_d = datetime.strptime(req["start_date"], "%Y-%m-%d").date()
            end_d = datetime.strptime(req["end_date"], "%Y-%m-%d").date()
            days_count = calculate_working_leave_days(start_d, end_d, bool(req["is_half_day"]), req["department"])

        year = datetime.strptime(req["start_date"], "%Y-%m-%d").date().year

        # Find or create leave balance
        bal = conn.execute("""
            SELECT * FROM leave_balances
            WHERE employee_id = ? AND leave_type_id = ? AND year = ?
        """, (employee_id, leave_type_id, year)).fetchone()

        if not bal:
            lt_row = conn.execute("SELECT annual_quota FROM leave_types WHERE id = ?", (leave_type_id,)).fetchone()
            quota = lt_row["annual_quota"] if lt_row else 12.0
            conn.execute("""
                INSERT INTO leave_balances (employee_id, leave_type_id, year, allocated, used, pending, remaining, carried_forward)
                VALUES (?, ?, ?, ?, 0, 0, ?, 0)
            """, (employee_id, leave_type_id, year, quota, quota))
            bal = conn.execute("""
                SELECT * FROM leave_balances
                WHERE employee_id = ? AND leave_type_id = ? AND year = ?
            """, (employee_id, leave_type_id, year)).fetchone()

        # Check negative balance restriction
        lt_info = conn.execute("SELECT code, is_paid FROM leave_types WHERE id = ?", (leave_type_id,)).fetchone()
        is_unpaid = lt_info and (not lt_info["is_paid"] or lt_info["code"] == "LOP")
        if not is_unpaid and bal["remaining"] < days_count:
            # Policy check: cannot have negative balance unless unpaid
            return False, f"Insufficient leave balance. Remaining: {bal['remaining']} days, Requested: {days_count} days."

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # Atomic transaction: deduct balance and update request status
        new_used = bal["used"] + days_count
        new_remaining = bal["remaining"] - days_count

        conn.execute("""
            UPDATE leave_balances
            SET used = ?, remaining = ?
            WHERE id = ?
        """, (new_used, new_remaining, bal["id"]))

        conn.execute("""
            UPDATE leave_requests
            SET status = 'Approved', reviewed_at = ?, approver_id = ?, days_count = ?
            WHERE id = ?
        """, (now, approver_user_id, days_count, request_id))

        # Record adjustment
        conn.execute("""
            INSERT INTO leave_adjustments (
                employee_id, leave_type_id, adjustment_type, days, reason, adjusted_by, created_at
            ) VALUES (?, ?, 'DEBIT', ?, ?, ?, ?)
        """, (employee_id, leave_type_id, days_count, f"Approved Leave Request #{request_id}", approver_user_id, now))

        conn.commit()

        log_audit(
            action="LEAVE_APPROVE",
            module="leave",
            record_id=request_id,
            details=f"Approved leave #{request_id} for {req['first_name']} {req['last_name']} ({days_count} days)",
            prev_val="Pending",
            new_val="Approved",
            user_id=approver_user_id
        )

        return True, "Leave request approved successfully."
    except Exception as e:
        conn.rollback()
        return False, f"Database error during leave approval: {str(e)}"
    finally:
        conn.close()


def reject_leave_request(request_id, approver_user_id, rejection_reason=""):
    """
    Reject a leave request.
    Does NOT deduct any leave balance.
    Updates status to Rejected and records rejection reason.
    """
    conn = get_connection()
    try:
        req = conn.execute("SELECT * FROM leave_requests WHERE id = ?", (request_id,)).fetchone()
        if not req:
            return False, "Leave request not found."

        if req["status"] != "Pending":
            return False, f"Only pending leave requests can be rejected (Current: {req['status']})."

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("""
            UPDATE leave_requests
            SET status = 'Rejected', reviewed_at = ?, approver_id = ?, rejection_reason = ?
            WHERE id = ?
        """, (now, approver_user_id, rejection_reason, request_id))
        conn.commit()

        log_audit(
            action="LEAVE_REJECT",
            module="leave",
            record_id=request_id,
            details=f"Rejected leave #{request_id}. Reason: {rejection_reason}",
            prev_val="Pending",
            new_val="Rejected",
            user_id=approver_user_id
        )

        return True, "Leave request has been rejected."
    finally:
        conn.close()
