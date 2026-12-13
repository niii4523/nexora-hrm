"""
Analytics and Reporting Service for Nexora HRM.
Provides aggregate metrics and data series for Employee stats, Attendance, Leave,
Payroll expenditures, and Lifecycle Attrition with CSV export capabilities.
"""

import io
import csv
from datetime import date, datetime, timedelta
from database import get_connection


def get_employee_analytics():
    """Aggregate statistics for employees and departmental distributions."""
    conn = get_connection()
    try:
        total = conn.execute("SELECT COUNT(*) AS c FROM employees").fetchone()["c"]
        active = conn.execute("SELECT COUNT(*) AS c FROM employees WHERE status = 'Active'").fetchone()["c"]
        resigned = conn.execute("SELECT COUNT(*) AS c FROM employees WHERE status = 'Resigned'").fetchone()["c"]
        on_leave = conn.execute("SELECT COUNT(*) AS c FROM employees WHERE status = 'On Leave'").fetchone()["c"]

        # Joiners this year
        curr_year = date.today().year
        new_joiners = conn.execute("""
            SELECT COUNT(*) AS c FROM employees
            WHERE strftime('%Y', date_of_joining) = ?
        """, (str(curr_year),)).fetchone()["c"]

        # Department distribution
        dept_rows = conn.execute("""
            SELECT department, COUNT(*) AS count
            FROM employees
            GROUP BY department
            ORDER BY count DESC
        """).fetchall()

        # Employment type distribution
        type_rows = conn.execute("""
            SELECT employment_type, COUNT(*) AS count
            FROM employees
            GROUP BY employment_type
        """).fetchall()

        return {
            "total": total,
            "active": active,
            "resigned": resigned,
            "on_leave": on_leave,
            "new_joiners": new_joiners,
            "departments": [dict(r) for r in dept_rows],
            "employment_types": [dict(r) for r in type_rows],
        }
    finally:
        conn.close()


def get_attendance_analytics(month=None, year=None):
    """Aggregate metrics and daily breakdown for attendance."""
    if month is None:
        month = date.today().month
    if year is None:
        year = date.today().year

    month_str = f"{year:04d}-{month:02d}"
    today_str = date.today().isoformat()

    conn = get_connection()
    try:
        active_emp_count = conn.execute("SELECT COUNT(*) AS c FROM employees WHERE status = 'Active'").fetchone()["c"]
        
        # Today's attendance
        today_present = conn.execute("""
            SELECT COUNT(*) AS c FROM attendance
            WHERE attendance_date = ? AND check_in IS NOT NULL
        """, (today_str,)).fetchone()["c"]

        # Late arrivals today (after 09:30 AM)
        today_late = conn.execute("""
            SELECT COUNT(*) AS c FROM attendance
            WHERE attendance_date = ? AND check_in > '09:30:00'
        """, (today_str,)).fetchone()["c"]

        # Attendance rate this month
        month_records = conn.execute("""
            SELECT attendance_date, COUNT(*) as present_count
            FROM attendance
            WHERE attendance_date LIKE ? AND check_in IS NOT NULL
            GROUP BY attendance_date
            ORDER BY attendance_date ASC
        """, (f"{month_str}%",)).fetchall()

        attendance_rate = 0.0
        if active_emp_count > 0 and len(month_records) > 0:
            total_possible = active_emp_count * len(month_records)
            total_present = sum(r["present_count"] for r in month_records)
            attendance_rate = round((total_present / total_possible) * 100.0, 1) if total_possible > 0 else 0.0

        return {
            "active_employees": active_emp_count,
            "today_present": today_present,
            "today_absent": max(0, active_emp_count - today_present),
            "today_late": today_late,
            "attendance_rate": attendance_rate,
            "daily_trends": [dict(r) for r in month_records],
        }
    finally:
        conn.close()


def get_leave_analytics(year=None):
    """Aggregate statistics for leave requests, approvals, and type usage."""
    if year is None:
        year = date.today().year

    conn = get_connection()
    try:
        year_str = str(year)
        total_requests = conn.execute("""
            SELECT COUNT(*) AS c FROM leave_requests
            WHERE strftime('%Y', start_date) = ?
        """, (year_str,)).fetchone()["c"]

        approved_count = conn.execute("""
            SELECT COUNT(*) AS c FROM leave_requests
            WHERE strftime('%Y', start_date) = ? AND status = 'Approved'
        """, (year_str,)).fetchone()["c"]

        pending_count = conn.execute("""
            SELECT COUNT(*) AS c FROM leave_requests
            WHERE strftime('%Y', start_date) = ? AND status = 'Pending'
        """, (year_str,)).fetchone()["c"]

        rejected_count = conn.execute("""
            SELECT COUNT(*) AS c FROM leave_requests
            WHERE strftime('%Y', start_date) = ? AND status = 'Rejected'
        """, (year_str,)).fetchone()["c"]

        # Type breakdown
        type_breakdown = conn.execute("""
            SELECT leave_type, COUNT(*) as count, SUM(COALESCE(days_count, 1)) as total_days
            FROM leave_requests
            WHERE strftime('%Y', start_date) = ? AND status = 'Approved'
            GROUP BY leave_type
        """, (year_str,)).fetchall()

        # Department-wise leave usage
        dept_usage = conn.execute("""
            SELECT e.department, COUNT(*) as request_count, SUM(COALESCE(lr.days_count, 1)) as days_taken
            FROM leave_requests lr
            JOIN employees e ON e.id = lr.employee_id
            WHERE strftime('%Y', lr.start_date) = ? AND lr.status = 'Approved'
            GROUP BY e.department
            ORDER BY days_taken DESC
        """, (year_str,)).fetchall()

        return {
            "total_requests": total_requests,
            "approved": approved_count,
            "pending": pending_count,
            "rejected": rejected_count,
            "by_type": [dict(r) for r in type_breakdown],
            "by_department": [dict(r) for r in dept_usage],
        }
    finally:
        conn.close()


def get_payroll_analytics(year=None):
    """Aggregate payroll expenditures and monthly disbursement trends."""
    if year is None:
        year = date.today().year

    conn = get_connection()
    try:
        totals = conn.execute("""
            SELECT
                SUM(gross_salary) as total_gross,
                SUM(total_deductions) as total_deductions,
                SUM(net_salary) as total_net_disbursed,
                COUNT(*) as records_count
            FROM payroll_records
            WHERE year = ?
        """, (year,)).fetchone()

        # Monthly breakdown
        monthly = conn.execute("""
            SELECT
                month,
                SUM(gross_salary) as gross,
                SUM(total_deductions) as deductions,
                SUM(net_salary) as net,
                COUNT(*) as employee_count
            FROM payroll_records
            WHERE year = ?
            GROUP BY month
            ORDER BY month ASC
        """, (year,)).fetchall()

        # Department payroll expenditure
        dept_pay = conn.execute("""
            SELECT
                e.department,
                SUM(pr.gross_salary) as gross_expense,
                SUM(pr.net_salary) as net_expense,
                COUNT(DISTINCT e.id) as emp_count
            FROM payroll_records pr
            JOIN employees e ON e.id = pr.employee_id
            WHERE pr.year = ?
            GROUP BY e.department
            ORDER BY gross_expense DESC
        """, (year,)).fetchall()

        return {
            "total_gross": totals["total_gross"] or 0.0,
            "total_deductions": totals["total_deductions"] or 0.0,
            "total_net": totals["total_net_disbursed"] or 0.0,
            "total_records": totals["records_count"] or 0,
            "monthly_trends": [dict(r) for r in monthly],
            "dept_expenditure": [dict(r) for r in dept_pay],
        }
    finally:
        conn.close()


def export_report_to_csv(report_type, params=None):
    """
    Generate CSV data string for downloading report tables.
    """
    params = params or {}
    conn = get_connection()
    try:
        output = io.StringIO()
        writer = csv.writer(output)

        if report_type == "employees":
            writer.writerow(["Employee Code", "First Name", "Last Name", "Email", "Phone", "Department", "Designation", "Joining Date", "Salary", "Status", "Employment Type"])
            rows = conn.execute("""
                SELECT employee_code, first_name, last_name, email, phone, department, designation, date_of_joining, salary, status, employment_type
                FROM employees ORDER BY employee_code
            """).fetchall()
            for r in rows:
                writer.writerow(list(r))

        elif report_type == "attendance":
            writer.writerow(["Date", "Employee Code", "Employee Name", "Department", "Check In", "Check Out", "Status"])
            rows = conn.execute("""
                SELECT a.attendance_date, e.employee_code, e.first_name || ' ' || e.last_name, e.department, a.check_in, a.check_out, a.status
                FROM attendance a
                JOIN employees e ON e.id = a.employee_id
                ORDER BY a.attendance_date DESC, e.employee_code
            """).fetchall()
            for r in rows:
                writer.writerow(list(r))

        elif report_type == "leave":
            writer.writerow(["Request ID", "Employee Code", "Employee Name", "Department", "Leave Type", "Start Date", "End Date", "Days", "Status", "Applied At"])
            rows = conn.execute("""
                SELECT lr.id, e.employee_code, e.first_name || ' ' || e.last_name, e.department, lr.leave_type, lr.start_date, lr.end_date, lr.days_count, lr.status, lr.applied_at
                FROM leave_requests lr
                JOIN employees e ON e.id = lr.employee_id
                ORDER BY lr.applied_at DESC
            """).fetchall()
            for r in rows:
                writer.writerow(list(r))

        elif report_type == "payroll":
            writer.writerow(["Payroll ID", "Month/Year", "Employee Code", "Employee Name", "Department", "Gross Salary", "Total Deductions", "Net Salary", "Status", "Payment Date"])
            rows = conn.execute("""
                SELECT pr.id, pr.month || '/' || pr.year, e.employee_code, e.first_name || ' ' || e.last_name, e.department, pr.gross_salary, pr.total_deductions, pr.net_salary, pr.status, pr.payment_date
                FROM payroll_records pr
                JOIN employees e ON e.id = pr.employee_id
                ORDER BY pr.year DESC, pr.month DESC, e.employee_code
            """).fetchall()
            for r in rows:
                writer.writerow(list(r))

        return output.getvalue()
    finally:
        conn.close()
