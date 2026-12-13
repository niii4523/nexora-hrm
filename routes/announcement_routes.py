"""
Announcement Routes for Nexora HRM.
Handles creation, editing, deletion, targeting, file attachments, and read receipts.
"""

import os
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, send_file
from database import get_connection
from modules.rbac import permission_required, can_user_do
from modules.announcement_service import (
    save_announcement, delete_announcement,
    get_user_announcements, mark_announcement_as_read,
    ANNOUNCEMENT_FOLDER
)

announcements_bp = Blueprint("announcements_mgmt", __name__)


@announcements_bp.route("/announcements")
def list_announcements():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    role = session.get("role")
    user_id = session.get("user_id")
    conn = get_connection()

    can_manage = can_user_do("announcements", "create")

    if can_manage:
        records = conn.execute("""
            SELECT a.*, u.username as creator_name
            FROM announcements a
            LEFT JOIN users u ON u.id = a.created_by
            ORDER BY a.publish_date DESC, a.id DESC
        """).fetchall()
    else:
        # Employee view: filter according to targeted audience
        emp = None
        if session.get("employee_id"):
            emp = conn.execute("SELECT department FROM employees WHERE id = ?", (session["employee_id"],)).fetchone()
        records = get_user_announcements(
            user_id,
            department=emp["department"] if emp else None,
            role=role,
            limit=50
        )

    departments = conn.execute("SELECT DISTINCT department FROM employees WHERE department != ''").fetchall()
    roles = conn.execute("SELECT slug, name FROM roles ORDER BY id").fetchall()
    conn.close()

    return render_template(
        "announcements/announcements.html",
        announcements=records,
        can_manage=can_manage,
        departments=departments,
        roles=roles
    )


@announcements_bp.route("/announcements/create", methods=["POST"])
@permission_required("announcements", "create")
def create_announcement():
    file_item = request.files.get("attachment")
    success, msg = save_announcement(
        data=request.form,
        file_storage=file_item,
        user_id=session.get("user_id")
    )
    flash(msg, "success" if success else "danger")
    return redirect(url_for("announcements_mgmt.list_announcements"))


@announcements_bp.route("/announcements/<int:announcement_id>/edit", methods=["POST"])
@permission_required("announcements", "edit")
def edit_announcement(announcement_id):
    file_item = request.files.get("attachment")
    success, msg = save_announcement(
        data=request.form,
        file_storage=file_item,
        user_id=session.get("user_id"),
        announcement_id=announcement_id
    )
    flash(msg, "success" if success else "danger")
    return redirect(url_for("announcements_mgmt.list_announcements"))


@announcements_bp.route("/announcements/<int:announcement_id>/delete", methods=["POST"])
@permission_required("announcements", "delete")
def remove_announcement(announcement_id):
    success, msg = delete_announcement(announcement_id, user_id=session.get("user_id"))
    flash(msg, "success" if success else "danger")
    return redirect(url_for("announcements_mgmt.list_announcements"))


@announcements_bp.route("/announcements/<int:announcement_id>/read", methods=["POST"])
def read_announcement(announcement_id):
    if "user_id" in session:
        mark_announcement_as_read(announcement_id, session["user_id"])
    return redirect(request.referrer or url_for("announcements_mgmt.list_announcements"))


@announcements_bp.route("/announcements/attachment/<int:announcement_id>")
def download_attachment(announcement_id):
    if "user_id" not in session:
        return redirect(url_for("auth.login"))

    conn = get_connection()
    ann = conn.execute("SELECT attachment_path, attachment_name FROM announcements WHERE id = ?", (announcement_id,)).fetchone()
    conn.close()

    if not ann or not ann["attachment_path"]:
        flash("No attachment found.", "warning")
        return redirect(url_for("announcements_mgmt.list_announcements"))

    safe_path = os.path.join(ANNOUNCEMENT_FOLDER, ann["attachment_path"])
    if not os.path.exists(safe_path):
        flash("File no longer available on storage.", "danger")
        return redirect(url_for("announcements_mgmt.list_announcements"))

    return send_file(safe_path, as_attachment=True, download_name=ann["attachment_name"] or "attachment")
