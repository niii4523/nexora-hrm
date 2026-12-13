"""
Employee Lifecycle Management Service for Nexora HRM.
Covers Document Management (secure uploads/downloads, validation, path-traversal prevention),
Onboarding (task workflows, progress percentage, assignment), and
Offboarding (resignation, approvals, clearance checklists, exit records).
"""

import os
import uuid
from datetime import date, datetime
from werkzeug.utils import secure_filename
from database import get_connection
from modules.audit import log_audit

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
DOCUMENT_FOLDER = os.path.join(UPLOAD_FOLDER, "documents")
ANNOUNCEMENT_FOLDER = os.path.join(UPLOAD_FOLDER, "announcements")

os.makedirs(DOCUMENT_FOLDER, exist_ok=True)
os.makedirs(ANNOUNCEMENT_FOLDER, exist_ok=True)

ALLOWED_DOC_EXTENSIONS = {"pdf", "doc", "docx", "png", "jpg", "jpeg", "txt", "zip"}
MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB

DOCUMENT_CATEGORIES = [
    "Resume",
    "Offer Letter",
    "Appointment Letter",
    "Employment Contract",
    "Identity Document",
    "Educational Certificate",
    "Signed Agreement",
    "Company Policy",
    "Experience Letter",
    "Relieving Letter",
    "Asset Handover Receipt",
    "Other",
]

STANDARD_ONBOARDING_TASKS = [
    ("Submit Personal Profile & Emergency Contacts", "Employee fills out all personal, contact, and family information", "Profile"),
    ("Upload Resume & Educational Credentials", "Upload highest degree certificate, marksheets, and updated CV", "Documents"),
    ("Submit Identity Proof (Aadhaar / Passport / Voter ID)", "Verify government issued ID documentation", "Verification"),
    ("Provide Bank Account & PAN Information", "Submit cancelled cheque or passbook copy and PAN card copy for payroll", "Payroll"),
    ("Sign & Return Offer Letter", "Candidate signs digital or physical copy of offer of employment", "Compliance"),
    ("Issue Official Appointment Letter", "HR issues signed company appointment letter and employee ID card", "HR"),
    ("Assign Department & Reporting Manager", "Designate operational department, supervisor, and work desk", "Admin"),
    ("IT Asset Allocation (Laptop / Accessories / Pass)", "Provision system hardware, access badge, and security tokens", "IT"),
    ("Configure Email & HRM System Access", "Generate enterprise email credentials and Nexora HRM access account", "IT"),
    ("Review & Acknowledge Company Code of Conduct", "Read through employee handbook and sign policy acknowledgment", "Compliance"),
    ("Complete Welcome Orientation & Manager Intro", "Introduction meeting with department manager and team colleagues", "Orientation"),
]


def is_allowed_file(filename, allowed_extensions=ALLOWED_DOC_EXTENSIONS):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in allowed_extensions


def save_uploaded_document(file_storage, employee_id, doc_name, category, description="", is_confidential=0, uploaded_by=None):
    """
    Safely stores an uploaded file preventing directory traversal and name collisions.
    Validates extension and size.
    """
    if not file_storage or not file_storage.filename:
        return False, "No file selected."

    original_filename = secure_filename(file_storage.filename)
    if not is_allowed_file(original_filename):
        return False, f"File format not allowed. Permitted formats: {', '.join(sorted(ALLOWED_DOC_EXTENSIONS))}."

    # Validate file size
    file_storage.seek(0, os.SEEK_END)
    file_size = file_storage.tell()
    file_storage.seek(0)

    if file_size > MAX_FILE_SIZE_BYTES:
        return False, f"File size ({file_size / (1024*1024):.1f} MB) exceeds maximum permitted limit (10 MB)."

    ext = original_filename.rsplit(".", 1)[1].lower()
    unique_filename = f"emp_{employee_id}_{uuid.uuid4().hex[:10]}.{ext}"
    safe_target_path = os.path.join(DOCUMENT_FOLDER, unique_filename)

    if hasattr(file_storage, "save"):
        file_storage.save(safe_target_path)
    else:
        with open(safe_target_path, "wb") as f:
            f.write(file_storage.read())
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO employee_documents (
                employee_id, document_name, document_category, file_path,
                original_filename, file_size, file_type, description,
                uploaded_by, uploaded_at, is_confidential
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            employee_id,
            doc_name.strip() or original_filename,
            category,
            unique_filename,
            original_filename,
            file_size,
            ext,
            description.strip(),
            uploaded_by,
            now,
            1 if is_confidential else 0
        ))
        doc_id = cursor.lastrowid
        conn.commit()

        log_audit(
            action="DOCUMENT_UPLOAD",
            module="documents",
            record_id=doc_id,
            details=f"Uploaded '{doc_name}' ({original_filename}) for Employee ID {employee_id}",
            user_id=uploaded_by
        )
        return True, "Document uploaded successfully."
    except Exception as e:
        conn.rollback()
        return False, f"Database error during document save: {str(e)}"
    finally:
        conn.close()


def get_document_file_path(doc_id):
    """
    Get safe file path on disk for an authorized document.
    """
    conn = get_connection()
    try:
        doc = conn.execute("SELECT * FROM employee_documents WHERE id = ?", (doc_id,)).fetchone()
        if not doc:
            return None, None, None

        safe_path = os.path.join(DOCUMENT_FOLDER, doc["file_path"])
        # Path traversal guard
        if not os.path.abspath(safe_path).startswith(os.path.abspath(DOCUMENT_FOLDER)):
            return None, None, None

        if not os.path.exists(safe_path):
            return None, None, None

        return safe_path, doc["original_filename"], dict(doc)
    finally:
        conn.close()


def delete_document(doc_id, user_id=None):
    """Delete a document safely with file cleanup and audit logging."""
    conn = get_connection()
    try:
        doc = conn.execute("SELECT * FROM employee_documents WHERE id = ?", (doc_id,)).fetchone()
        if not doc:
            return False, "Document not found."

        file_path = os.path.join(DOCUMENT_FOLDER, doc["file_path"])
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass

        conn.execute("DELETE FROM employee_documents WHERE id = ?", (doc_id,))
        conn.commit()

        log_audit(
            action="DOCUMENT_DELETE",
            module="documents",
            record_id=doc_id,
            details=f"Deleted document '{doc['document_name']}' ({doc['original_filename']}) of Employee ID {doc['employee_id']}",
            user_id=user_id
        )
        return True, "Document removed successfully."
    finally:
        conn.close()


# ================= ONBOARDING MANAGEMENT =================

def initiate_employee_onboarding(employee_id, assigned_hr_id=None, target_date=None):
    """Create onboarding record and initialize standard 11 checklist tasks."""
    conn = get_connection()
    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        target = target_date or (date.today() + datetime.resolution).strftime("%Y-%m-%d")

        existing = conn.execute("SELECT id FROM onboarding_records WHERE employee_id = ?", (employee_id,)).fetchone()
        if existing:
            return existing["id"]

        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO onboarding_records (
                employee_id, target_date, status, progress_percent, assigned_hr_id, created_at
            ) VALUES (?, ?, 'In Progress', 0.0, ?, ?)
        """, (employee_id, target, assigned_hr_id, now))
        onboarding_id = cursor.lastrowid

        # Insert checklist tasks
        task_rows = []
        for idx, (title, desc, cat) in enumerate(STANDARD_ONBOARDING_TASKS):
            task_rows.append((
                onboarding_id, title, desc, cat, target, 0, None, assigned_hr_id, idx + 1
            ))

        cursor.executemany("""
            INSERT INTO onboarding_tasks (
                onboarding_id, task_name, description, category, due_date,
                is_completed, completed_at, assigned_to_user_id, sort_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, task_rows)

        conn.commit()
        log_audit(
            action="ONBOARDING_INITIATED",
            module="onboarding",
            record_id=onboarding_id,
            details=f"Initiated onboarding checklist for Employee ID {employee_id}",
            user_id=assigned_hr_id
        )
        return onboarding_id
    finally:
        conn.close()


def update_onboarding_task_status(task_id, is_completed, user_id=None):
    """Toggle or set onboarding task completion and re-calculate onboarding progress %."""
    conn = get_connection()
    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        completed_val = 1 if is_completed else 0
        completed_at = now if completed_val else None

        conn.execute("""
            UPDATE onboarding_tasks
            SET is_completed = ?, completed_at = ?
            WHERE id = ?
        """, (completed_val, completed_at, task_id))

        task = conn.execute("SELECT onboarding_id, task_name FROM onboarding_tasks WHERE id = ?", (task_id,)).fetchone()
        if not task:
            return False, "Task not found."

        onboarding_id = task["onboarding_id"]

        # Calculate progress percent
        counts = conn.execute("""
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN is_completed = 1 THEN 1 ELSE 0 END) as done
            FROM onboarding_tasks
            WHERE onboarding_id = ?
        """, (onboarding_id,)).fetchone()

        total = counts["total"] or 1
        done = counts["done"] or 0
        progress = round((done / total) * 100.0, 1)

        new_status = "Completed" if progress >= 100.0 else "In Progress"
        completed_time = now if new_status == "Completed" else None

        conn.execute("""
            UPDATE onboarding_records
            SET progress_percent = ?, status = ?, completed_at = ?
            WHERE id = ?
        """, (progress, new_status, completed_time, onboarding_id))

        conn.commit()

        log_audit(
            action="ONBOARDING_TASK_UPDATE",
            module="onboarding",
            record_id=task_id,
            details=f"Task '{task['task_name']}' set to {'Completed' if completed_val else 'Pending'} ({progress}% overall)",
            user_id=user_id
        )
        return True, "Task updated."
    finally:
        conn.close()


# ================= OFFBOARDING MANAGEMENT =================

def submit_resignation(employee_id, reason, notice_period_days=30, resignation_date=None, user_id=None):
    """Record resignation request and set calculated last working day."""
    conn = get_connection()
    try:
        res_date = resignation_date or date.today().isoformat()
        res_d = datetime.strptime(res_date, "%Y-%m-%d").date()
        lwd = (res_d + datetime.resolution * notice_period_days).isoformat()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        existing = conn.execute("SELECT id FROM offboarding_records WHERE employee_id = ?", (employee_id,)).fetchone()
        if existing:
            return False, "An offboarding process is already active for this employee."

        conn.execute("""
            INSERT INTO offboarding_records (
                employee_id, resignation_date, last_working_day, notice_period_days,
                reason, status, manager_approval, hr_approval, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'Submitted', 'Pending', 'Pending', ?, ?)
        """, (employee_id, res_date, lwd, notice_period_days, reason, now, now))

        # Update employee status to 'Resigned'
        conn.execute("UPDATE employees SET resignation_date = ?, status = 'Resigned' WHERE id = ?", (res_date, employee_id))
        conn.commit()

        log_audit(
            action="RESIGNATION_SUBMITTED",
            module="offboarding",
            record_id=employee_id,
            details=f"Resignation submitted for Employee ID {employee_id}. LWD: {lwd}",
            user_id=user_id
        )
        return True, "Resignation request submitted successfully."
    finally:
        conn.close()


def review_offboarding_approvals(offboarding_id, role, action, remarks="", user_id=None):
    """Process Manager or HR approval/rejection for exit request."""
    conn = get_connection()
    try:
        rec = conn.execute("SELECT * FROM offboarding_records WHERE id = ?", (offboarding_id,)).fetchone()
        if not rec:
            return False, "Offboarding record not found."

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if role in ("dept_manager", "team_lead"):
            conn.execute("""
                UPDATE offboarding_records
                SET manager_approval = ?, manager_remarks = ?, updated_at = ?
                WHERE id = ?
            """, (action, remarks, now, offboarding_id))
        else: # HR or Super Admin
            new_status = "HR Approved" if action == "Approved" else "Rejected"
            conn.execute("""
                UPDATE offboarding_records
                SET hr_approval = ?, hr_remarks = ?, status = ?, updated_at = ?
                WHERE id = ?
            """, (action, remarks, new_status, now, offboarding_id))

        conn.commit()
        log_audit(
            action=f"OFFBOARDING_{action.upper()}",
            module="offboarding",
            record_id=offboarding_id,
            details=f"{role.title()} marked offboarding #{offboarding_id} as {action}. Remarks: {remarks}",
            user_id=user_id
        )
        return True, f"Offboarding request {action.lower()} successfully."
    finally:
        conn.close()


def complete_offboarding_clearance(offboarding_id, exit_notes="", kt_done=1, assets_done=1, dues_done=1, deactivate_account=1, user_id=None):
    """
    Finalize offboarding: asset return, KT, dues, issue letters, deactivate account.
    Marks employee status as Inactive without deleting any historical employment data.
    """
    conn = get_connection()
    try:
        rec = conn.execute("SELECT * FROM offboarding_records WHERE id = ?", (offboarding_id,)).fetchone()
        if not rec:
            return False, "Offboarding record not found."

        emp_id = rec["employee_id"]
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        conn.execute("""
            UPDATE offboarding_records
            SET exit_interview_conducted = 1,
                exit_interview_notes = ?,
                kt_completed = ?,
                assets_returned = ?,
                dues_cleared = ?,
                account_deactivated = ?,
                experience_letter_issued = 1,
                relieving_letter_issued = 1,
                status = 'Completed',
                updated_at = ?
            WHERE id = ?
        """, (exit_notes, kt_done, assets_done, dues_done, deactivate_account, now, offboarding_id))

        # Mark employee status as Inactive and set exit date
        conn.execute("""
            UPDATE employees
            SET status = 'Resigned', exit_date = ?
            WHERE id = ?
        """, (date.today().isoformat(), emp_id))

        # Deactivate user login account if chosen
        if deactivate_account:
            conn.execute("UPDATE users SET is_active = 0 WHERE employee_id = ?", (emp_id,))

        conn.commit()

        log_audit(
            action="OFFBOARDING_COMPLETED",
            module="offboarding",
            record_id=offboarding_id,
            details=f"Completed full offboarding clearance for Employee ID {emp_id}. Letters issued; Account deactivated: {bool(deactivate_account)}",
            user_id=user_id
        )
        return True, "Employee offboarding finalized successfully. Employment records preserved."
    finally:
        conn.close()
