"""
Audit Logging System for Nexora HRM.
Maintains tamper-evident records of all critical actions and data changes.
"""

from datetime import datetime
from flask import request, session, has_request_context
from database import get_connection


def log_audit(action, module, record_id=None, details=None, prev_val=None, new_val=None, user_id=None, username=None):
    """
    Log an event into the audit_logs table.
    Captures user, action, module, record ID, IP address, previous and new values.
    Safe to call within or outside active HTTP request contexts.
    """
    ip_address = None
    if has_request_context():
        if user_id is None:
            user_id = session.get("user_id")
        if username is None:
            username = session.get("username", "system")
        try:
            ip_address = request.remote_addr
        except Exception:
            pass
    else:
        if username is None:
            username = "system"


    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_connection()
    try:
        conn.execute("""
            INSERT INTO audit_logs (
                user_id, username, action, module, record_id,
                details, previous_value, new_value, ip_address, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id,
            username,
            action,
            module,
            str(record_id) if record_id is not None else None,
            details,
            str(prev_val) if prev_val is not None else None,
            str(new_val) if new_val is not None else None,
            ip_address,
            now
        ))
        conn.commit()
    except Exception as e:
        print(f"Error writing audit log: {e}")
    finally:
        conn.close()


def query_audit_logs(limit=100, offset=0, module_filter=None, action_filter=None, user_filter=None, search=None):
    """
    Query audit logs with optional filters for the admin interface.
    """
    conn = get_connection()
    try:
        query = "SELECT * FROM audit_logs WHERE 1=1"
        params = []

        if module_filter:
            query += " AND module = ?"
            params.append(module_filter)

        if action_filter:
            query += " AND action = ?"
            params.append(action_filter)

        if user_filter:
            query += " AND username LIKE ?"
            params.append(f"%{user_filter}%")

        if search:
            query += " AND (details LIKE ? OR action LIKE ? OR module LIKE ?)"
            params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])

        query += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        records = conn.execute(query, params).fetchall()

        # Count total matching
        count_query = "SELECT COUNT(*) as count FROM audit_logs WHERE 1=1"
        count_params = []
        if module_filter:
            count_query += " AND module = ?"
            count_params.append(module_filter)
        if action_filter:
            count_query += " AND action = ?"
            count_params.append(action_filter)
        if user_filter:
            count_query += " AND username LIKE ?"
            count_params.append(f"%{user_filter}%")
        if search:
            count_query += " AND (details LIKE ? OR action LIKE ? OR module LIKE ?)"
            count_params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])

        total_count = conn.execute(count_query, count_params).fetchone()["count"]

        return records, total_count
    finally:
        conn.close()
