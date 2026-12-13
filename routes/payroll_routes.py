"""
Payroll Processing, Salary Structures, and PDF Payslip Routes for Nexora HRM.
"""

from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, send_file, Response
from database import get_connection
from modules.audit import log_audit
from modules.rbac import (
    permission_required, can_user_do,
    ROLE_SUPER_ADMIN, ROLE_HR_HEAD, ROLE_FINANCE_ADMIN
)
from modules.payroll_service import (
    get_salary_structure, save_salary_structure,
    process_employee_payroll, finalize_payroll_run,
    generate_pdf_payslip
)
from modules.reports_service import export_report_to_csv

payroll_bp = Blueprint("payroll_mgmt", __name__)


@payroll_bp.route("/payroll")
@permission_required("payroll", "view")
def payroll_dashboard():
    month = request.args.get("month", date.today().month, type=int)
    year = request.args.get("year", date.today().year, type=int)
    dept_filter = request.args.get("department", "").strip()

    conn = get_connection()
    departments = conn.execute("SELECT DISTINCT department FROM employees WHERE department != ''").fetchall()

    query = """
        SELECT pr.*, e.employee_code, e.first_name, e.last_name, e.department, e.designation
        FROM payroll_records pr
        JOIN employees e ON e.id = pr.employee_id
        WHERE pr.month = ? AND pr.year = ?
    """
    params = [month, year]
    if dept_filter:
        query += " AND e.department = ?"
        params.append(dept_filter)

    query += " ORDER BY e.employee_code"
    records = conn.execute(query, params).fetchall()

    # Get active employees who do NOT yet have payroll for this month
    unprocessed_query = """
        SELECT e.id, e.employee_code, e.first_name, e.last_name, e.department, e.salary
        FROM employees e
        WHERE e.status = 'Active'
          AND e.id NOT IN (
              SELECT employee_id FROM payroll_records WHERE month = ? AND year = ?
          )
    """
    unprocessed = conn.execute(unprocessed_query, (month, year)).fetchall()

    # Summary metrics for current selection
    summary = {
        "count": len(records),
        "total_gross": sum(r["gross_salary"] for r in records),
        "total_deductions": sum(r["total_deductions"] for r in records),
        "total_net": sum(r["net_salary"] for r in records),
        "finalized_count": sum(1 for r in records if r["status"] == "Finalized"),
    }

    conn.close()

    can_create = can_user_do("payroll", "create")
    can_approve = can_user_do("payroll", "approve")
    can_export = can_user_do("payroll", "export")

    return render_template(
        "payroll/payroll_dashboard.html",
        records=records,
        unprocessed=unprocessed,
        summary=summary,
        month=month,
        year=year,
        departments=departments,
        selected_dept=dept_filter,
        can_create=can_create,
        can_approve=can_approve,
        can_export=can_export
    )


@payroll_bp.route("/payroll/generate", methods=["POST"])
@permission_required("payroll", "create")
def generate_payroll():
    month = request.form.get("month", date.today().month, type=int)
    year = request.form.get("year", date.today().year, type=int)
    employee_id = request.form.get("employee_id", "").strip()
    bonus = request.form.get("bonus", 0.0, type=float)
    incentives = request.form.get("incentives", 0.0, type=float)
    overtime = request.form.get("overtime", 0.0, type=float)
    notes = request.form.get("notes", "").strip()

    conn = get_connection()
    if employee_id == "all":
        # Process for all eligible active employees who don't have finalized payroll
        employees = conn.execute("SELECT id FROM employees WHERE status = 'Active'").fetchall()
        count = 0
        for emp in employees:
            success, _ = process_employee_payroll(
                emp["id"], month, year, bonus=0.0, incentives=0.0, overtime=0.0,
                notes="Batch payroll computation", user_id=session.get("user_id")
            )
            if success:
                count += 1
        conn.close()
        flash(f"Computed payroll for {count} employee(s) for period {month:02d}/{year}.", "success")
    else:
        emp_pk = int(employee_id)
        success, msg = process_employee_payroll(
            emp_pk, month, year, bonus=bonus, incentives=incentives, overtime=overtime,
            notes=notes, user_id=session.get("user_id")
        )
        conn.close()
        flash(msg, "success" if success else "danger")

    return redirect(url_for("payroll_mgmt.payroll_dashboard", month=month, year=year))


@payroll_bp.route("/payroll/<int:payroll_id>/finalize", methods=["POST"])
@permission_required("payroll", "approve")
def finalize_payroll(payroll_id):
    payment_date = request.form.get("payment_date", date.today().isoformat()).strip()
    success, msg = finalize_payroll_run(payroll_id, session.get("user_id"), payment_date=payment_date)
    flash(msg, "success" if success else "danger")
    return redirect(request.referrer or url_for("payroll_mgmt.payroll_dashboard"))


@payroll_bp.route("/payroll/salary-structures")
@permission_required("salary", "view")
def list_salary_structures():
    conn = get_connection()
    employees = conn.execute("""
        SELECT e.id, e.employee_code, e.first_name, e.last_name, e.department, e.designation, e.salary,
               ss.basic_salary, ss.hra, ss.conveyance, ss.special_allowance, ss.effective_from, ss.updated_at
        FROM employees e
        LEFT JOIN salary_structures ss ON ss.employee_id = e.id
        WHERE e.status = 'Active'
        ORDER BY e.employee_code
    """).fetchall()
    conn.close()

    can_edit = can_user_do("salary", "edit")
    return render_template("payroll/salary_structures.html", employees=employees, can_edit=can_edit)


@payroll_bp.route("/payroll/salary-structures/<int:employee_id>", methods=["GET", "POST"])
@permission_required("salary", "view")
def edit_salary_structure(employee_id):
    ss = get_salary_structure(employee_id)
    can_edit = can_user_do("salary", "edit")

    if request.method == "POST":
        if not can_edit:
            flash("You do not have permission to modify salary structures.", "danger")
            return redirect(url_for("payroll_mgmt.list_salary_structures"))

        save_salary_structure(employee_id, request.form, updated_by_user_id=session.get("user_id"))
        flash(f"Salary structure for {ss['first_name']} {ss['last_name']} updated successfully.", "success")
        return redirect(url_for("payroll_mgmt.list_salary_structures"))

    return render_template("payroll/salary_structure_form.html", ss=ss, can_edit=can_edit)


@payroll_bp.route("/payslip/<int:payroll_id>/pdf")
def download_payslip_pdf(payroll_id):
    """
    Download official PDF payslip.
    Security Check:
    - If user is employee, must be linked to the record's employee_id.
    - Otherwise, user must have 'payroll:view' permission.
    """
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    conn = get_connection()
    rec = conn.execute("SELECT id, employee_id, month, year FROM payroll_records WHERE id = ?", (payroll_id,)).fetchone()
    conn.close()

    if not rec:
        flash("Payslip record not found.", "danger")
        return redirect(url_for("dashboards.index"))

    # Security IDOR Guard
    if session.get("role") == "employee":
        if rec["employee_id"] != session.get("employee_id"):
            flash("Unauthorized access. You may only download your own payslip.", "danger")
            log_audit(
                action="UNAUTHORIZED_PAYSLIP_ACCESS",
                module="payroll",
                record_id=payroll_id,
                details=f"Employee tried to access payslip #{payroll_id} of another user",
                user_id=session.get("user_id")
            )
            return redirect(url_for("payroll_mgmt.employee_payslips"))
    else:
        if not can_user_do("payroll", "view"):
            flash("You do not have permission to access employee payslips.", "danger")
            return redirect(url_for("dashboards.index"))

    pdf_buffer = generate_pdf_payslip(payroll_id)
    if not pdf_buffer:
        flash("Failed to generate PDF payslip.", "danger")
        return redirect(url_for("payroll_mgmt.payroll_dashboard"))

    log_audit(
        action="PAYSLIP_DOWNLOAD_PDF",
        module="payroll",
        record_id=payroll_id,
        details=f"Downloaded PDF payslip for period {rec['month']:02d}/{rec['year']}",
        user_id=session.get("user_id")
    )

    filename = f"Nexora_Payslip_{rec['month']:02d}_{rec['year']}_EMP{rec['employee_id']}.pdf"
    return send_file(
        pdf_buffer,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=filename
    )


@payroll_bp.route("/payroll/export")
@permission_required("payroll", "export")
def export_payroll_csv():
    csv_data = export_report_to_csv("payroll")
    log_audit(
        action="PAYROLL_EXPORT_CSV",
        module="payroll",
        details="Exported payroll records to CSV",
        user_id=session.get("user_id")
    )
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment;filename=Nexora_Payroll_Export_{date.today().isoformat()}.csv"}
    )


@payroll_bp.route("/employee/payslips")
def employee_payslips():
    """Self-service view for employees to see all their past payslips."""
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    employee_id = session.get("employee_id")
    if not employee_id:
        flash("No employee record is linked to this account.", "warning")
        return redirect(url_for("dashboards.index"))

    conn = get_connection()
    records = conn.execute("""
        SELECT * FROM payroll_records
        WHERE employee_id = ?
        ORDER BY year DESC, month DESC
    """, (employee_id,)).fetchall()
    conn.close()

    return render_template("payroll/employee_payslips.html", records=records)
