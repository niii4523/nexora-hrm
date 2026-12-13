"""
Analytics, Reporting, and Data Export Routes for Nexora HRM.
Integrates Chart.js visual analytics and CSV download endpoints.
"""

from datetime import date
from flask import Blueprint, render_template, request, session, redirect, url_for, flash, Response
from modules.rbac import permission_required, can_user_do
from modules.reports_service import (
    get_employee_analytics, get_attendance_analytics,
    get_leave_analytics, get_payroll_analytics, export_report_to_csv
)
from modules.audit import log_audit

reports_bp = Blueprint("reports_mgmt", __name__)


@reports_bp.route("/reports")
@permission_required("reports", "view")
def reports_dashboard():
    month = request.args.get("month", date.today().month, type=int)
    year = request.args.get("year", date.today().year, type=int)

    emp_data = get_employee_analytics()
    att_data = get_attendance_analytics(month=month, year=year)
    leave_data = get_leave_analytics(year=year)

    # Check payroll permission for salary metrics
    payroll_data = None
    has_payroll_access = can_user_do("payroll", "view")
    if has_payroll_access:
        payroll_data = get_payroll_analytics(year=year)

    can_export = can_user_do("reports", "export")

    return render_template(
        "reports/reports.html",
        emp_data=emp_data,
        att_data=att_data,
        leave_data=leave_data,
        payroll_data=payroll_data,
        has_payroll_access=has_payroll_access,
        can_export=can_export,
        month=month,
        year=year
    )


@reports_bp.route("/reports/export/<string:report_type>")
@permission_required("reports", "export")
def export_csv_report(report_type):
    if report_type not in ("employees", "attendance", "leave", "payroll"):
        flash("Invalid report export type.", "danger")
        return redirect(url_for("reports_mgmt.reports_dashboard"))

    if report_type == "payroll" and not can_user_do("payroll", "view"):
        flash("Unauthorized to export payroll reports.", "danger")
        return redirect(url_for("reports_mgmt.reports_dashboard"))

    csv_data = export_report_to_csv(report_type)
    log_audit(
        action=f"REPORT_EXPORT_{report_type.upper()}",
        module="reports",
        details=f"Exported {report_type} report to CSV",
        user_id=session.get("user_id")
    )

    filename = f"Nexora_{report_type.capitalize()}_Report_{date.today().isoformat()}.csv"
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )
