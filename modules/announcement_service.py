"""
Announcement Management Service for Nexora HRM.
Handles targeted corporate announcements, file attachments, and employee read/unread receipts.
"""

import os
import uuid
from datetime import date, datetime
from werkzeug.utils import secure_filename
from database import get_connection
from modules.audit import log_audit

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANNOUNCEMENT_FOLDER = os.path.join(BASE_DIR, "uploads", "announcements")
os.makedirs(ANNOUNCEMENT_FOLDER, exist_ok=True)


def get_user_announcements(user_id, department=None, role=None, limit=20):
    """
    Fetch published announcements targeted to the current user (All, their department, or their role).
    Includes a boolean flag `is_read` indicating if user has read it.
    """
    conn = get_connection()
    try:
        query = """
            SELECT a.*,
                   CASE WHEN ar.id IS NOT NULL THEN 1 ELSE 0 END AS is_read,
                   u.username as creator_name
            FROM announcements a
            LEFT JOIN users u ON u.id = a.created_by
            LEFT JOIN announcement_reads ar ON ar.announcement_id = a.id AND ar.user_id = ?
            WHERE a.is_published = 1
              AND (
                  a.target_audience = 'All'
                  OR (a.target_audience = 'Department' AND a.target_department = ?)
                  OR (a.target_audience = 'Role' AND a.target_role = ?)
              )
            ORDER BY a.publish_date DESC, a.id DESC
            LIMIT ?
        """
        records = conn.execute(query, (user_id, department or "", role or "", limit)).fetchall()
        return records
    finally:
        conn.close()


def mark_announcement_as_read(announcement_id, user_id):
    """Record an employee's read receipt for an announcement."""
    conn = get_connection()
    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("""
            INSERT OR IGNORE INTO announcement_reads (announcement_id, user_id, read_at)
            VALUES (?, ?, ?)
        """, (announcement_id, user_id, now))
        conn.commit()
        return True
    finally:
        conn.close()


def save_announcement(data, file_storage=None, user_id=None, announcement_id=None):
    """Create or update an announcement with optional attachment."""
    title = data.get("title", "").strip()
    content = data.get("content", "").strip()
    category = data.get("category", "General").strip()
    target_audience = data.get("target_audience", "All").strip()
    target_dept = data.get("target_department", "").strip() if target_audience == "Department" else None
    target_role = data.get("target_role", "").strip() if target_audience == "Role" else None
    publish_date = data.get("publish_date", date.today().isoformat()).strip()
    is_published = 1 if data.get("is_published") in (1, "1", "on", True) else 0

    if not title or not content:
        return False, "Announcement title and content are required."

    attachment_path = None
    attachment_name = None

    if file_storage and file_storage.filename:
        filename = secure_filename(file_storage.filename)
        ext = filename.rsplit(".", 1)[1].lower() if "." in filename else ""
        unique_name = f"ann_{uuid.uuid4().hex[:8]}.{ext}"
        target_path = os.path.join(ANNOUNCEMENT_FOLDER, unique_name)
        file_storage.save(target_path)
        attachment_path = unique_name
        attachment_name = filename

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if announcement_id:
            # Update existing
            if attachment_path:
                cursor.execute("""
                    UPDATE announcements
                    SET title = ?, content = ?, category = ?, target_audience = ?,
                        target_department = ?, target_role = ?, publish_date = ?,
                        is_published = ?, attachment_path = ?, attachment_name = ?
                    WHERE id = ?
                """, (title, content, category, target_audience, target_dept, target_role,
                      publish_date, is_published, attachment_path, attachment_name, announcement_id))
            else:
                cursor.execute("""
                    UPDATE announcements
                    SET title = ?, content = ?, category = ?, target_audience = ?,
                        target_department = ?, target_role = ?, publish_date = ?,
                        is_published = ?
                    WHERE id = ?
                """, (title, content, category, target_audience, target_dept, target_role,
                      publish_date, is_published, announcement_id))
            rec_id = announcement_id
            action = "ANNOUNCEMENT_UPDATE"
        else:
            # Create new
            cursor.execute("""
                INSERT INTO announcements (
                    title, content, category, target_audience, target_department,
                    target_role, publish_date, is_published, attachment_path,
                    attachment_name, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (title, content, category, target_audience, target_dept, target_role,
                  publish_date, is_published, attachment_path, attachment_name, user_id, now))
            rec_id = cursor.lastrowid
            action = "ANNOUNCEMENT_CREATE"

        conn.commit()
        log_audit(
            action=action,
            module="announcements",
            record_id=rec_id,
            details=f"Announcement '{title}' targeted to {target_audience}",
            user_id=user_id
        )
        return True, "Announcement saved successfully."
    finally:
        conn.close()


def delete_announcement(announcement_id, user_id=None):
    """Delete an announcement and its attached file with audit logging."""
    conn = get_connection()
    try:
        ann = conn.execute("SELECT * FROM announcements WHERE id = ?", (announcement_id,)).fetchone()
        if not ann:
            return False, "Announcement not found."

        if ann["attachment_path"]:
            fpath = os.path.join(ANNOUNCEMENT_FOLDER, ann["attachment_path"])
            if os.path.exists(fpath):
                try:
                    os.remove(fpath)
                except Exception:
                    pass

        conn.execute("DELETE FROM announcements WHERE id = ?", (announcement_id,))
        conn.commit()

        log_audit(
            action="ANNOUNCEMENT_DELETE",
            module="announcements",
            record_id=announcement_id,
            details=f"Deleted announcement '{ann['title']}'",
            user_id=user_id
        )
        return True, "Announcement deleted successfully."
    finally:
        conn.close()
