"""
Document Management Repository routes for Nexora HRM.
Handles secure file uploads, validation, path traversal defense, and authorized downloads.
"""

from flask import Blueprint, render_template, request, redirect, url_for, flash, session, send_file
from database import get_connection
from modules.audit import log_audit
from modules.rbac import permission_required, can_user_do
from modules.lifecycle_service import (
    DOCUMENT_CATEGORIES, save_uploaded_document,
    get_document_file_path, delete_document
)

documents_bp = Blueprint("documents_mgmt", __name__)


@documents_bp.route("/documents")
def document_repository():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    role = session.get("role")
    employee_id = session.get("employee_id")
    category_filter = request.args.get("category", "").strip()
    emp_filter = request.args.get("employee_id", type=int)
    search = request.args.get("q", "").strip()

    conn = get_connection()
    employees = conn.execute("SELECT id, employee_code, first_name, last_name, department FROM employees ORDER BY first_name").fetchall()

    can_view_all = can_user_do("documents", "view") and role not in ("employee",)

    query = """
        SELECT d.*, e.employee_code, e.first_name, e.last_name, e.department,
               u.username as uploader_username
        FROM employee_documents d
        JOIN employees e ON e.id = d.employee_id
        LEFT JOIN users u ON u.id = d.uploaded_by
        WHERE 1=1
    """
    params = []

    if not can_view_all:
        # Regular employee: only view their own documents
        query += " AND d.employee_id = ?"
        params.append(employee_id or 0)
    else:
        if emp_filter:
            query += " AND d.employee_id = ?"
            params.append(emp_filter)

    if category_filter:
        query += " AND d.document_category = ?"
        params.append(category_filter)

    if search:
        like = f"%{search}%"
        query += " AND (d.document_name LIKE ? OR d.description LIKE ? OR e.first_name LIKE ? OR e.employee_code LIKE ?)"
        params.extend([like, like, like, like])

    query += " ORDER BY d.id DESC"
    documents = conn.execute(query, params).fetchall()
    conn.close()

    can_upload = can_user_do("documents", "create")
    can_delete = can_user_do("documents", "delete")

    return render_template(
        "lifecycle/documents.html",
        documents=documents,
        categories=DOCUMENT_CATEGORIES,
        employees=employees,
        selected_category=category_filter,
        selected_emp=emp_filter,
        search=search,
        can_upload=can_upload,
        can_delete=can_delete,
        can_view_all=can_view_all
    )


@documents_bp.route("/documents/upload", methods=["POST"])
def upload_document():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    role = session.get("role")
    employee_id = request.form.get("employee_id", type=int)

    # If employee, can only upload for themselves
    if role == "employee":
        employee_id = session.get("employee_id")
    else:
        if not can_user_do("documents", "create"):
            flash("Permission denied. You cannot upload documents.", "danger")
            return redirect(url_for("documents_mgmt.document_repository"))

    if not employee_id:
        flash("Target employee is required.", "danger")
        return redirect(url_for("documents_mgmt.document_repository"))

    doc_name = request.form.get("document_name", "").strip()
    category = request.form.get("document_category", "Other").strip()
    desc = request.form.get("description", "").strip()
    is_confidential = 1 if request.form.get("is_confidential") in (1, "1", "on", True) else 0

    file_item = request.files.get("file")
    success, msg = save_uploaded_document(
        file_storage=file_item,
        employee_id=employee_id,
        doc_name=doc_name,
        category=category,
        description=desc,
        is_confidential=is_confidential,
        uploaded_by=session.get("user_id")
    )

    flash(msg, "success" if success else "danger")
    return redirect(request.referrer or url_for("documents_mgmt.document_repository"))


@documents_bp.route("/documents/<int:doc_id>/download")
def download_document(doc_id):
    """
    Secure file download with permission checks and directory traversal guard.
    """
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    safe_path, orig_name, doc_meta = get_document_file_path(doc_id)
    if not safe_path or not doc_meta:
        flash("Document not found or unavailable on storage.", "danger")
        return redirect(url_for("documents_mgmt.document_repository"))

    # Security IDOR check:
    if session.get("role") == "employee":
        if doc_meta["employee_id"] != session.get("employee_id"):
            flash("Unauthorized access. You may only download your own documents.", "danger")
            log_audit(
                action="UNAUTHORIZED_DOCUMENT_ACCESS",
                module="documents",
                record_id=doc_id,
                details="Employee attempted to download document belonging to another user",
                user_id=session.get("user_id")
            )
            return redirect(url_for("documents_mgmt.document_repository"))
    else:
        if not can_user_do("documents", "view"):
            flash("Permission denied. You cannot view this document.", "danger")
            return redirect(url_for("dashboards.index"))

    log_audit(
        action="DOCUMENT_DOWNLOAD",
        module="documents",
        record_id=doc_id,
        details=f"Downloaded document '{doc_meta['document_name']}' ({orig_name})",
        user_id=session.get("user_id")
    )

    return send_file(safe_path, as_attachment=True, download_name=orig_name)


@documents_bp.route("/documents/<int:doc_id>/delete", methods=["POST"])
@permission_required("documents", "delete")
def remove_document(doc_id):
    success, msg = delete_document(doc_id, user_id=session.get("user_id"))
    flash(msg, "success" if success else "danger")
    return redirect(request.referrer or url_for("documents_mgmt.document_repository"))
