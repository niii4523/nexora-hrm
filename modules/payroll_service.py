"""
Payroll Processing and Payslip Generation Service for Nexora HRM.
Handles salary structure management, monthly payroll runs with Loss-of-Pay calculations,
and professional PDF payslip generation via ReportLab.
"""

import io
import calendar
from datetime import date, datetime
from database import get_connection
from modules.audit import log_audit

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether, HRFlowable
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch


def get_salary_structure(employee_id):
    """Fetch employee's configured salary structure or return sensible defaults."""
    conn = get_connection()
    try:
        ss = conn.execute("""
            SELECT ss.*, e.first_name, e.last_name, e.employee_code, e.department, e.designation, e.salary as base_salary
            FROM employees e
            LEFT JOIN salary_structures ss ON ss.employee_id = e.id
            WHERE e.id = ?
        """, (employee_id,)).fetchone()

        if ss and ss["basic_salary"] is not None:
            return dict(ss)

        # Generate default distribution based on base salary
        base_salary = float(ss["base_salary"]) if ss and ss["base_salary"] else 50000.0
        basic = round(base_salary * 0.50, 2)
        hra = round(base_salary * 0.25, 2)
        conveyance = 2000.0
        special = round(max(0.0, base_salary - basic - hra - conveyance), 2)

        return {
            "employee_id": employee_id,
            "basic_salary": basic,
            "hra": hra,
            "conveyance": conveyance,
            "special_allowance": special,
            "other_earnings": 0.0,
            "pf_applicable": 1,
            "pf_rate": 12.0,
            "esi_applicable": 0,
            "esi_rate": 0.75,
            "professional_tax": 200.0,
            "tds": 500.0,
            "other_deductions": 0.0,
            "first_name": ss["first_name"] if ss else "",
            "last_name": ss["last_name"] if ss else "",
            "employee_code": ss["employee_code"] if ss else "",
            "department": ss["department"] if ss else "",
            "designation": ss["designation"] if ss else "",
            "base_salary": base_salary
        }
    finally:
        conn.close()


def save_salary_structure(employee_id, data, updated_by_user_id=None):
    """Save or update employee's salary structure."""
    conn = get_connection()
    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        effective_from = data.get("effective_from", date.today().strftime("%Y-%m-01"))

        existing = conn.execute("SELECT * FROM salary_structures WHERE employee_id = ?", (employee_id,)).fetchone()

        basic = float(data.get("basic_salary", 0))
        hra = float(data.get("hra", 0))
        conveyance = float(data.get("conveyance", 0))
        special = float(data.get("special_allowance", 0))
        other_earnings = float(data.get("other_earnings", 0))

        pf_app = 1 if data.get("pf_applicable") in (1, "1", "on", True) else 0
        pf_rate = float(data.get("pf_rate", 12.0))
        esi_app = 1 if data.get("esi_applicable") in (1, "1", "on", True) else 0
        esi_rate = float(data.get("esi_rate", 0.75))
        prof_tax = float(data.get("professional_tax", 200.0))
        tds = float(data.get("tds", 0.0))
        other_deductions = float(data.get("other_deductions", 0.0))

        if existing:
            conn.execute("""
                UPDATE salary_structures
                SET basic_salary = ?, hra = ?, conveyance = ?, special_allowance = ?,
                    other_earnings = ?, pf_applicable = ?, pf_rate = ?, esi_applicable = ?,
                    esi_rate = ?, professional_tax = ?, tds = ?, other_deductions = ?,
                    effective_from = ?, updated_at = ?
                WHERE employee_id = ?
            """, (
                basic, hra, conveyance, special, other_earnings,
                pf_app, pf_rate, esi_app, esi_rate, prof_tax, tds,
                other_deductions, effective_from, now, employee_id
            ))
        else:
            conn.execute("""
                INSERT INTO salary_structures (
                    employee_id, basic_salary, hra, conveyance, special_allowance,
                    other_earnings, pf_applicable, pf_rate, esi_applicable, esi_rate,
                    professional_tax, tds, other_deductions, effective_from, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                employee_id, basic, hra, conveyance, special, other_earnings,
                pf_app, pf_rate, esi_app, esi_rate, prof_tax, tds,
                other_deductions, effective_from, now
            ))

        # Update total salary in employees table to keep in sync
        total_salary = basic + hra + conveyance + special + other_earnings
        conn.execute("UPDATE employees SET salary = ? WHERE id = ?", (total_salary, employee_id))
        conn.commit()

        log_audit(
            action="SALARY_STRUCTURE_UPDATE",
            module="salary",
            record_id=employee_id,
            details=f"Updated salary structure for Employee ID {employee_id}. Basic: {basic}, Total: {total_salary}",
            user_id=updated_by_user_id
        )
        return True
    finally:
        conn.close()


def calculate_unpaid_leave_days(employee_id, month, year):
    """
    Calculate number of unpaid leave days / loss-of-pay days for the employee in the given month.
    Looks at approved leaves where leave type is Unpaid / LOP.
    """
    conn = get_connection()
    try:
        # Start and end of the specified month
        num_days = calendar.monthrange(year, month)[1]
        start_month = f"{year:04d}-{month:02d}-01"
        end_month = f"{year:04d}-{month:02d}-{num_days:02d}"

        rows = conn.execute("""
            SELECT lr.days_count, lr.start_date, lr.end_date, lt.code, lt.is_paid
            FROM leave_requests lr
            JOIN leave_types lt ON lt.id = lr.leave_type_id OR lt.name = lr.leave_type
            WHERE lr.employee_id = ?
              AND lr.status = 'Approved'
              AND (lt.is_paid = 0 OR lt.code = 'LOP')
              AND NOT (lr.end_date < ? OR lr.start_date > ?)
        """, (employee_id, start_month, end_month)).fetchall()

        unpaid_days = sum(float(r["days_count"] or 1.0) for r in rows)
        return unpaid_days
    finally:
        conn.close()


def process_employee_payroll(employee_id, month, year, bonus=0.0, incentives=0.0, overtime=0.0, notes="", user_id=None):
    """
    Calculate and generate a draft/pending payroll record for an employee for month/year.
    Enforces prevention of duplicate records.
    """
    conn = get_connection()
    try:
        # Prevent duplicate generation
        existing = conn.execute("""
            SELECT id, status FROM payroll_records
            WHERE employee_id = ? AND month = ? AND year = ?
        """, (employee_id, month, year)).fetchone()

        if existing:
            if existing["status"] == "Finalized":
                return False, f"Payroll for {month:02d}/{year} is already Finalized. Adjustments require an authorized revision."
            # If draft, allow recalculation
            conn.execute("DELETE FROM payroll_records WHERE id = ?", (existing["id"],))

        ss = get_salary_structure(employee_id)
        num_days = calendar.monthrange(year, month)[1]
        working_days = num_days

        unpaid_days = calculate_unpaid_leave_days(employee_id, month, year)
        paid_days = max(0.0, float(working_days) - unpaid_days)

        basic = float(ss["basic_salary"])
        hra = float(ss["hra"])
        conveyance = float(ss["conveyance"])
        special = float(ss["special_allowance"])
        other_earnings = float(ss["other_earnings"])
        bonus = float(bonus)
        incentives = float(incentives)
        overtime = float(overtime)

        gross_salary = basic + hra + conveyance + special + other_earnings + bonus + incentives + overtime

        # Calculate Loss of Pay (LOP) deduction
        per_day_pay = gross_salary / num_days if num_days > 0 else 0
        lop_deduction = round(per_day_pay * unpaid_days, 2)

        # Statutory deductions
        pf_deduction = round((basic * ss["pf_rate"] / 100.0), 2) if ss["pf_applicable"] else 0.0
        esi_deduction = round((gross_salary * ss["esi_rate"] / 100.0), 2) if ss["esi_applicable"] else 0.0
        prof_tax = float(ss["professional_tax"])
        tds = float(ss["tds"])
        other_deductions = float(ss["other_deductions"])

        total_deductions = pf_deduction + esi_deduction + prof_tax + tds + other_deductions + lop_deduction
        net_salary = max(0.0, round(gross_salary - total_deductions, 2))

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        conn.execute("""
            INSERT INTO payroll_records (
                employee_id, month, year, working_days, paid_days, loss_of_pay_days,
                basic_salary, hra, conveyance, special_allowance, bonus, incentives,
                overtime_pay, gross_salary, pf_deduction, esi_deduction, prof_tax_deduction,
                tds_deduction, other_deductions, lop_deduction, total_deductions,
                net_salary, status, notes, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Draft', ?, ?, ?)
        """, (
            employee_id, month, year, working_days, paid_days, unpaid_days,
            basic, hra, conveyance, special, bonus, incentives,
            overtime, gross_salary, pf_deduction, esi_deduction, prof_tax,
            tds, other_deductions, lop_deduction, total_deductions,
            net_salary, notes, user_id, now
        ))
        conn.commit()

        log_audit(
            action="PAYROLL_GENERATE_DRAFT",
            module="payroll",
            record_id=employee_id,
            details=f"Draft payroll computed for Employee ID {employee_id} ({month:02d}/{year}): Gross={gross_salary}, Net={net_salary}",
            user_id=user_id
        )

        return True, "Draft payroll computed successfully."
    except Exception as e:
        conn.rollback()
        return False, f"Failed to compute payroll: {str(e)}"
    finally:
        conn.close()


def finalize_payroll_run(payroll_id, finalized_by_user_id, payment_date=None):
    """Finalize an approved payroll record to lock it from unauthorized modifications."""
    conn = get_connection()
    try:
        rec = conn.execute("SELECT * FROM payroll_records WHERE id = ?", (payroll_id,)).fetchone()
        if not rec:
            return False, "Payroll record not found."

        if rec["status"] == "Finalized":
            return False, "Payroll record is already finalized."

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        pay_date = payment_date or date.today().isoformat()

        conn.execute("""
            UPDATE payroll_records
            SET status = 'Finalized', finalized_by = ?, finalized_at = ?, payment_date = ?
            WHERE id = ?
        """, (finalized_by_user_id, now, pay_date, payroll_id))
        conn.commit()

        log_audit(
            action="PAYROLL_FINALIZE",
            module="payroll",
            record_id=payroll_id,
            details=f"Finalized payroll ID {payroll_id} for Employee ID {rec['employee_id']} ({rec['month']:02d}/{rec['year']}). Net Pay: ₹{rec['net_salary']}",
            prev_val="Draft/Approved",
            new_val="Finalized",
            user_id=finalized_by_user_id
        )
        return True, "Payroll record finalized successfully."
    finally:
        conn.close()


def generate_pdf_payslip(payroll_id):
    """
    Generate an executive, professional PDF payslip using ReportLab.
    Returns in-memory BytesIO object ready for streaming.
    """
    conn = get_connection()
    try:
        rec = conn.execute("""
            SELECT pr.*, e.employee_code, e.first_name, e.last_name, e.email,
                   e.department, e.designation, e.date_of_joining, e.pan_number,
                   e.bank_name, e.bank_account_number, e.bank_ifsc, e.uan_number,
                   cs_name.value as company_name, cs_addr.value as company_address,
                   cs_email.value as company_email, cs_phone.value as company_phone
            FROM payroll_records pr
            JOIN employees e ON e.id = pr.employee_id
            LEFT JOIN company_settings cs_name ON cs_name.key = 'company_name'
            LEFT JOIN company_settings cs_addr ON cs_addr.key = 'company_address'
            LEFT JOIN company_settings cs_email ON cs_email.key = 'company_email'
            LEFT JOIN company_settings cs_phone ON cs_phone.key = 'company_phone'
            WHERE pr.id = ?
        """, (payroll_id,)).fetchone()

        if not rec:
            return None

        # Build in-memory PDF
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=36,
            rightMargin=36,
            topMargin=36,
            bottomMargin=36
        )

        styles = getSampleStyleSheet()

        brand_color = colors.HexColor("#0f4c5c")
        brand_dark = colors.HexColor("#0a3641")
        border_color = colors.HexColor("#d5dedf")
        bg_header = colors.HexColor("#f0f5f6")
        text_dark = colors.HexColor("#1e293b")
        text_muted = colors.HexColor("#64748b")

        title_style = ParagraphStyle(
            "DocTitle",
            parent=styles["Heading1"],
            fontSize=18,
            leading=22,
            textColor=brand_color,
            fontName="Helvetica-Bold",
            alignment=1
        )
        company_sub = ParagraphStyle(
            "CompanySub",
            parent=styles["Normal"],
            fontSize=8.5,
            leading=12,
            textColor=text_muted,
            alignment=1
        )
        badge_style = ParagraphStyle(
            "BadgeStyle",
            parent=styles["Normal"],
            fontSize=11,
            leading=14,
            textColor=colors.white,
            fontName="Helvetica-Bold",
            alignment=1
        )
        section_style = ParagraphStyle(
            "SectionH",
            parent=styles["Normal"],
            fontSize=10,
            leading=14,
            textColor=brand_color,
            fontName="Helvetica-Bold"
        )
        cell_bold = ParagraphStyle(
            "CellB",
            parent=styles["Normal"],
            fontSize=8.5,
            leading=11,
            textColor=text_dark,
            fontName="Helvetica-Bold"
        )
        cell_reg = ParagraphStyle(
            "CellR",
            parent=styles["Normal"],
            fontSize=8.5,
            leading=11,
            textColor=text_dark
        )
        cell_right = ParagraphStyle(
            "CellRight",
            parent=styles["Normal"],
            fontSize=8.5,
            leading=11,
            textColor=text_dark,
            alignment=2
        )
        cell_right_bold = ParagraphStyle(
            "CellRightB",
            parent=styles["Normal"],
            fontSize=9,
            leading=12,
            textColor=brand_dark,
            fontName="Helvetica-Bold",
            alignment=2
        )

        elements = []

        # 1. Company Header
        company_name = rec["company_name"] or "Nexora Technologies Pvt. Ltd."
        company_address = rec["company_address"] or "Corporate Office, Whitefield, Bengaluru - 560066"
        company_contact = f"Email: {rec['company_email'] or 'hr@nexoratech.io'} | Phone: {rec['company_phone'] or '+91 80 4567 8900'}"

        elements.append(Paragraph(company_name, title_style))
        elements.append(Paragraph(company_address, company_sub))
        elements.append(Paragraph(company_contact, company_sub))
        elements.append(Spacer(1, 10))

        # 2. Payslip Banner Bar
        month_name = calendar.month_name[rec["month"]]
        banner_text = f"PAYSLIP FOR THE MONTH OF {month_name.upper()} {rec['year']}"
        banner_table = Table([[Paragraph(banner_text, badge_style)]], colWidths=[522])
        banner_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), brand_color),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ]))
        elements.append(banner_table)
        elements.append(Spacer(1, 12))

        # 3. Employee & Job Details Grid (4 columns)
        emp_name = f"{rec['first_name']} {rec['last_name']}"
        emp_details_data = [
            [
                Paragraph("<b>Employee Code:</b>", cell_reg), Paragraph(rec["employee_code"] or "N/A", cell_bold),
                Paragraph("<b>Department:</b>", cell_reg), Paragraph(rec["department"] or "General", cell_reg)
            ],
            [
                Paragraph("<b>Employee Name:</b>", cell_reg), Paragraph(emp_name, cell_bold),
                Paragraph("<b>Designation:</b>", cell_reg), Paragraph(rec["designation"] or "N/A", cell_reg)
            ],
            [
                Paragraph("<b>Date of Joining:</b>", cell_reg), Paragraph(rec["date_of_joining"] or "N/A", cell_reg),
                Paragraph("<b>PAN Number:</b>", cell_reg), Paragraph(rec["pan_number"] or "N/A", cell_reg)
            ],
            [
                Paragraph("<b>Bank Name:</b>", cell_reg), Paragraph(rec["bank_name"] or "HDFC Bank", cell_reg),
                Paragraph("<b>Bank Account:</b>", cell_reg), Paragraph(rec["bank_account_number"] or "N/A", cell_reg)
            ],
            [
                Paragraph("<b>Bank IFSC:</b>", cell_reg), Paragraph(rec["bank_ifsc"] or "N/A", cell_reg),
                Paragraph("<b>UAN Number:</b>", cell_reg), Paragraph(rec["uan_number"] or "N/A", cell_reg)
            ],
            [
                Paragraph("<b>Total Working Days:</b>", cell_reg), Paragraph(str(rec["working_days"]), cell_bold),
                Paragraph("<b>Paid Days:</b>", cell_reg), Paragraph(f"{rec['paid_days']:.1f}", cell_bold)
            ],
            [
                Paragraph("<b>Loss of Pay (Days):</b>", cell_reg), Paragraph(f"{rec['loss_of_pay_days']:.1f}", cell_reg),
                Paragraph("<b>Payment Date:</b>", cell_reg), Paragraph(rec["payment_date"] or "Pending", cell_reg)
            ]
        ]

        emp_table = Table(emp_details_data, colWidths=[120, 141, 120, 141])
        emp_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fbfcfd")),
            ("BOX", (0, 0), (-1, -1), 0.75, border_color),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#edf2f4")),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]))
        elements.append(emp_table)
        elements.append(Spacer(1, 14))

        # 4. Earnings & Deductions Tables (Side by Side)
        earnings_rows = [
            ("Basic Salary", rec["basic_salary"]),
            ("House Rent Allowance (HRA)", rec["hra"]),
            ("Conveyance Allowance", rec["conveyance"]),
            ("Special Allowance", rec["special_allowance"]),
            ("Bonus", rec["bonus"]),
            ("Incentives / Rewards", rec["incentives"]),
            ("Overtime Pay", rec["overtime_pay"]),
        ]

        deductions_rows = [
            ("Provident Fund (PF)", rec["pf_deduction"]),
            ("Employee State Insurance (ESI)", rec["esi_deduction"]),
            ("Professional Tax (PT)", rec["prof_tax_deduction"]),
            ("Tax Deducted at Source (TDS)", rec["tds_deduction"]),
            ("Loss of Pay (Unpaid Leave)", rec["lop_deduction"]),
            ("Other Statutory Deductions", rec["other_deductions"]),
            ("", 0.0), # align row height
        ]

        financial_table_data = [
            [
                Paragraph("<b>EARNINGS COMPONENT</b>", section_style),
                Paragraph("<b>AMOUNT (₹)</b>", cell_right_bold),
                Paragraph("<b>DEDUCTIONS COMPONENT</b>", section_style),
                Paragraph("<b>AMOUNT (₹)</b>", cell_right_bold)
            ]
        ]

        for i in range(len(earnings_rows)):
            earn_label, earn_amt = earnings_rows[i]
            ded_label, ded_amt = deductions_rows[i]

            earn_p = Paragraph(earn_label, cell_reg) if earn_label else Paragraph("", cell_reg)
            earn_v = Paragraph(f"₹ {earn_amt:,.2f}", cell_right) if earn_label else Paragraph("", cell_right)

            ded_p = Paragraph(ded_label, cell_reg) if ded_label else Paragraph("", cell_reg)
            ded_v = Paragraph(f"₹ {ded_amt:,.2f}", cell_right) if ded_label else Paragraph("", cell_right)

            financial_table_data.append([earn_p, earn_v, ded_p, ded_v])

        # Summary Totals Row
        financial_table_data.append([
            Paragraph("<b>TOTAL GROSS EARNINGS:</b>", cell_bold),
            Paragraph(f"<b>₹ {rec['gross_salary']:,.2f}</b>", cell_right_bold),
            Paragraph("<b>TOTAL DEDUCTIONS:</b>", cell_bold),
            Paragraph(f"<b>₹ {rec['total_deductions']:,.2f}</b>", cell_right_bold),
        ])

        fin_table = Table(financial_table_data, colWidths=[170, 91, 170, 91])
        fin_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (1, 0), bg_header),
            ("BACKGROUND", (2, 0), (3, 0), bg_header),
            ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f7fafb")),
            ("BOX", (0, 0), (-1, -1), 0.75, border_color),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#edf2f4")),
            ("LINEBELOW", (0, 0), (-1, 0), 1, brand_color),
            ("LINEABOVE", (0, -1), (-1, -1), 1, brand_color),
            ("TOPPADDING", (0, 0), (-1, -1), 4.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]))
        elements.append(fin_table)
        elements.append(Spacer(1, 12))

        # 5. Net Salary Highlight Card
        net_text = f"NET TAKE-HOME PAY:  ₹ {rec['net_salary']:,.2f}"
        net_table = Table([
            [Paragraph(f"<b>{net_text}</b>", ParagraphStyle("NetPay", parent=styles["Heading2"], fontSize=13, textColor=brand_color, alignment=1))]
        ], colWidths=[522])
        net_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#e6f2f4")),
            ("BOX", (0, 0), (-1, -1), 1, brand_color),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ]))
        elements.append(net_table)
        elements.append(Spacer(1, 25))

        # 6. Signatures and Confidentiality Note
        sig_data = [
            [
                Paragraph("<b>Employer Signature:</b><br/><br/><br/>_______________________<br/>Authorized Signatory<br/>Nexora HRM System", cell_reg),
                Paragraph("<b>Employee Acknowledgment:</b><br/><br/><br/>_______________________<br/>Signature of Employee<br/>Date: _________________", cell_reg)
            ]
        ]
        sig_table = Table(sig_data, colWidths=[261, 261])
        sig_table.setStyle(TableStyle([
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ]))
        elements.append(sig_table)
        elements.append(Spacer(1, 20))

        disclaimer = Paragraph(
            "<i>Note: This is a system-generated payslip authorized under Nexora HRM enterprise payroll management. All salary information is strictly confidential.</i>",
            ParagraphStyle("Disc", parent=styles["Normal"], fontSize=7.5, leading=10, textColor=text_muted, alignment=1)
        )
        elements.append(disclaimer)

        doc.build(elements)
        buffer.seek(0)
        return buffer
    finally:
        conn.close()
