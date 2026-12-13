"""
Comprehensive End-to-End Test Suite for Nexora HRM System Upgrade.
Verifies all 5 modules across all roles, routes, calculations, and security guards.
"""

import io
import unittest
from datetime import date, datetime, timedelta

from app import app
from database import get_connection, init_db
from modules.rbac import can_user_do


class NexoraHRMComprehensiveTestSuite(unittest.TestCase):

    def setUp(self):
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        self.client = app.test_client()

    # ================= 1. AUTHENTICATION & SESSIONS =================

    def test_01_all_roles_login_credentials(self):
        """Verify valid login for all 7 system roles."""
        role_creds = [
            ("admin", "Admin@123", "/hr/dashboard"),
            ("hradmin", "HrAdmin@123", "/hr/dashboard"),
            ("junior_hr", "JuniorHr@123", "/junior-hr/dashboard"),
            ("dept_mgr", "DeptMgr@123", "/dept-manager/dashboard"),
            ("team_lead", "TeamLead@123", "/dept-manager/dashboard"),
            ("finance", "Finance@123", "/finance/dashboard"),
            ("rahul", "Employee@123", "/employee/dashboard"),
        ]
        for u, p, target in role_creds:
            self.client.get("/logout") # Start with clean session
            resp = self.client.post("/login", data={"username": u, "password": p}, follow_redirects=False)
            self.assertEqual(resp.status_code, 302, f"Failed login for role user {u}")
            self.assertIn(target, resp.location)

    def test_02_invalid_login_rejected(self):
        """Verify invalid passwords or usernames are rejected."""
        resp = self.client.post("/login", data={"username": "admin", "password": "WrongPassword"}, follow_redirects=True)
        self.assertIn(b"Invalid username or password", resp.data)

    def test_03_logout(self):
        """Verify logout clears session securely."""
        self.client.post("/login", data={"username": "admin", "password": "Admin@123"})
        resp = self.client.get("/logout", follow_redirects=True)
        self.assertIn(b"You have been securely logged out", resp.data)

    # ================= 2. USER & RBAC MANAGEMENT =================

    def test_04_create_and_manage_user(self):
        """Test Super Admin user creation, status toggling, and password reset."""
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "admin"
            sess["role"] = "super_admin"

        # Create a new test user
        resp = self.client.post("/users/create", data={
            "username": "test_hr_user",
            "password": "Password@123",
            "role": "junior_hr",
            "is_active": "1"
        }, follow_redirects=True)
        self.assertIn(b"created successfully", resp.data)

        conn = get_connection()
        created = conn.execute("SELECT id, is_active FROM users WHERE username = 'test_hr_user'").fetchone()
        self.assertIsNotNone(created)
        uid = created["id"]
        self.assertEqual(created["is_active"], 1)

        # Toggle status (deactivate)
        self.client.post(f"/users/{uid}/toggle-status", follow_redirects=True)
        deact = conn.execute("SELECT is_active FROM users WHERE id = ?", (uid,)).fetchone()
        self.assertEqual(deact["is_active"], 0)

        # Reset password
        self.client.post(f"/users/{uid}/reset-password", data={"new_password": "NewSecret@123"}, follow_redirects=True)

        # Clean up
        conn.execute("DELETE FROM users WHERE id = ?", (uid,))
        conn.commit()
        conn.close()

    def test_05_dynamic_permissions_matrix(self):
        """Test dynamic permission modification via permissions matrix route."""
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "admin"
            sess["role"] = "super_admin"

        # Grant Junior HR export permission for documents
        resp = self.client.post("/permissions", data={
            "target_type": "role",
            "target_id": "junior_hr",
            "perm_documents_view": "1",
            "perm_documents_export": "1",
            "perm_employees_view": "1",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        # Verify Junior HR now has documents:export
        self.assertTrue(can_user_do("documents", "export", user_id=7, role="junior_hr"))

    # ================= 3. LEAVE & HOLIDAY MANAGEMENT =================

    def test_06_employee_apply_leave_and_review(self):
        """Test employee applying for leave via route and HR approval."""
        with self.client.session_transaction() as sess:
            sess["user_id"] = 2
            sess["username"] = "rahul"
            sess["role"] = "employee"
            sess["employee_id"] = 2

        # Future dates for leave
        start = (date.today() + timedelta(days=40)).isoformat()
        end = (date.today() + timedelta(days=41)).isoformat()
        leave_year = date.fromisoformat(start).year
        conn = get_connection()
        previous_balance = conn.execute("""
            SELECT allocated, used, pending, remaining, carried_forward
            FROM leave_balances
            WHERE employee_id = 2 AND leave_type_id = 1 AND year = ?
        """, (leave_year,)).fetchone()
        if previous_balance:
            conn.execute("""
                UPDATE leave_balances
                SET allocated = 12, used = 0, pending = 0, remaining = 12, carried_forward = 0
                WHERE employee_id = 2 AND leave_type_id = 1 AND year = ?
            """, (leave_year,))
        else:
            conn.execute("""
                INSERT INTO leave_balances (
                    employee_id, leave_type_id, year, allocated, used, pending, remaining, carried_forward
                ) VALUES (2, 1, ?, 12, 0, 0, 12, 0)
            """, (leave_year,))
        conn.commit()
        conn.close()

        resp = self.client.post("/leave-requests/apply", data={
            "leave_type_id": 1,
            "start_date": start,
            "end_date": end,
            "reason": "Attending annual technology conference in city."
        }, follow_redirects=True)
        self.assertIn(b"Leave request for", resp.data)

        # Find the request
        conn = get_connection()
        req = conn.execute("""
            SELECT id FROM leave_requests
            WHERE employee_id = 2 AND start_date = ? AND status = 'Pending'
        """, (start,)).fetchone()
        self.assertIsNotNone(req)
        req_id = req["id"]
        conn.close()

        # Review and Approve as HR Admin
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "admin"
            sess["role"] = "super_admin"

        rev_resp = self.client.post(f"/leave-requests/{req_id}/review", data={
            "action": "Approved"
        }, follow_redirects=True)
        self.assertIn(b"Leave request approved successfully", rev_resp.data)

        # Cleanup test leave
        conn = get_connection()
        conn.execute("DELETE FROM leave_requests WHERE id = ?", (req_id,))
        if previous_balance:
            conn.execute("""
                UPDATE leave_balances
                SET allocated = ?, used = ?, pending = ?, remaining = ?, carried_forward = ?
                WHERE employee_id = 2 AND leave_type_id = 1 AND year = ?
            """, (*tuple(previous_balance), leave_year))
        else:
            conn.execute("""
                DELETE FROM leave_balances
                WHERE employee_id = 2 AND leave_type_id = 1 AND year = ?
            """, (leave_year,))
        conn.commit()
        conn.close()

    def test_07_holiday_calendar_crud(self):
        """Test adding and deleting holiday in holiday calendar."""
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "admin"
            sess["role"] = "super_admin"

        # Add holiday
        resp = self.client.post("/holidays", data={
            "name": "Founders Day Holiday",
            "holiday_date": "2026-12-18",
            "holiday_type": "Company",
            "department": "All",
            "location": "All",
            "description": "Annual foundation celebration day."
        }, follow_redirects=True)
        self.assertIn(b"added to company calendar", resp.data)

        duplicate_resp = self.client.post("/holidays", data={
            "name": "Founders Day Holiday",
            "holiday_date": "2026-12-18",
            "holiday_type": "Company",
            "department": "All",
            "location": "All",
            "description": "Annual foundation celebration day."
        }, follow_redirects=True)
        self.assertIn(b"already exists for that date and scope", duplicate_resp.data)

        conn = get_connection()
        matching = conn.execute("""
            SELECT id FROM holidays
            WHERE name = 'Founders Day Holiday' AND holiday_date = '2026-12-18'
        """).fetchall()
        self.assertEqual(len(matching), 1)
        h = matching[0]
        self.assertIsNotNone(h)
        hid = h["id"]

        # Delete holiday
        del_resp = self.client.post(f"/holidays/{hid}/delete", follow_redirects=True)
        self.assertIn(b"removed from calendar", del_resp.data)
        conn.close()

    # ================= 4. PAYROLL & PAYSLIPS =================

    def test_08_payroll_processing_and_pdf_download(self):
        """Test processing payroll, finalizing run, and downloading ReportLab PDF payslip."""
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "admin"
            sess["role"] = "super_admin"

        # Ensure clean state for test period
        conn = get_connection()
        conn.execute("DELETE FROM payroll_records WHERE employee_id = 2 AND month = 11 AND year = 2026")
        conn.commit()
        conn.close()

        # Compute payroll for employee 2 for month 11
        resp = self.client.post("/payroll/generate", data={
            "month": 11,
            "year": 2026,
            "employee_id": "2",
            "bonus": "500",
            "notes": "Testing payroll"
        }, follow_redirects=True)
        self.assertIn(b"Draft payroll computed successfully", resp.data)

        conn = get_connection()
        rec = conn.execute("SELECT id FROM payroll_records WHERE employee_id = 2 AND month = 11 AND year = 2026").fetchone()
        self.assertIsNotNone(rec)
        pid = rec["id"]
        conn.close()

        # Finalize payroll
        fin_resp = self.client.post(f"/payroll/{pid}/finalize", data={"payment_date": "2026-11-30"}, follow_redirects=True)
        self.assertIn(b"finalized successfully", fin_resp.data)

        # Download PDF payslip via route
        pdf_resp = self.client.get(f"/payslip/{pid}/pdf")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp.mimetype, "application/pdf")
        self.assertTrue(pdf_resp.data.startswith(b"%PDF"))

    # ================= 5. DOCUMENTS & LIFECYCLE =================

    def test_09_document_upload_and_download_route(self):
        """Test document upload and secure download via HTTP routes."""
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "admin"
            sess["role"] = "super_admin"

        doc_data = {
            "employee_id": "2",
            "document_name": "Offer_Letter_Rahul.pdf",
            "document_category": "Offer Letter",
            "description": "Signed offer of employment",
            "file": (io.BytesIO(b"Dummy signed offer letter content."), "Offer_Letter_Rahul.pdf")
        }
        resp = self.client.post("/documents/upload", data=doc_data, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn(b"Document uploaded successfully", resp.data)

        conn = get_connection()
        doc = conn.execute("SELECT id FROM employee_documents WHERE document_name = 'Offer_Letter_Rahul.pdf'").fetchone()
        self.assertIsNotNone(doc)
        doc_id = doc["id"]
        conn.close()

        # Download document
        dl_resp = self.client.get(f"/documents/{doc_id}/download")
        self.assertEqual(dl_resp.status_code, 200)
        self.assertEqual(dl_resp.data, b"Dummy signed offer letter content.")

        # Delete document
        del_resp = self.client.post(f"/documents/{doc_id}/delete", follow_redirects=True)
        self.assertIn(b"Document removed successfully", del_resp.data)

    def test_10_onboarding_and_offboarding_routes(self):
        """Test onboarding task toggling and resignation offboarding lifecycle."""
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "admin"
            sess["role"] = "super_admin"

        # Submit resignation for employee 4
        resp = self.client.post("/offboarding/resignation", data={
            "employee_id": 4,
            "resignation_date": "2026-11-20",
            "notice_period_days": 30,
            "reason": "Relocating overseas for higher education."
        }, follow_redirects=True)
        self.assertIn(b"Resignation request submitted successfully", resp.data)

        conn = get_connection()
        ofr = conn.execute("SELECT id FROM offboarding_records WHERE employee_id = 4").fetchone()
        self.assertIsNotNone(ofr)
        ofr_id = ofr["id"]

        # Review approval
        rev_resp = self.client.post(f"/offboarding/{ofr_id}/review", data={
            "action": "Approved",
            "remarks": "Notice period approved."
        }, follow_redirects=True)
        self.assertIn(b"Offboarding request approved successfully", rev_resp.data)

        # Complete final clearance
        clr_resp = self.client.post(f"/offboarding/{ofr_id}/clearance", data={
            "kt_completed": "1",
            "assets_returned": "1",
            "dues_cleared": "1",
            "account_deactivated": "1",
            "exit_interview_notes": "All assets cleared and handed over."
        }, follow_redirects=True)
        self.assertIn(b"Employee offboarding finalized successfully", clr_resp.data)

        # Verify employee is marked 'Resigned', NOT deleted!
        emp = conn.execute("SELECT status FROM employees WHERE id = 4").fetchone()
        self.assertEqual(emp["status"], "Resigned")

        # Cleanup offboarding record for test idempotency
        conn.execute("DELETE FROM offboarding_records WHERE id = ?", (ofr_id,))
        conn.execute("UPDATE employees SET status = 'Active', resignation_date = NULL WHERE id = 4")
        conn.execute("UPDATE users SET is_active = 1 WHERE employee_id = 4")
        conn.commit()
        conn.close()

    # ================= 6. ANNOUNCEMENTS & REPORTS =================

    def test_11_announcement_crud_and_read_status(self):
        """Test announcement broadcast, targeting, and read receipts."""
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "admin"
            sess["role"] = "super_admin"

        # Create announcement
        resp = self.client.post("/announcements/create", data={
            "title": "Townhall Meeting Next Week",
            "content": "All hands company townhall meeting scheduled for Friday 3 PM.",
            "category": "Internal Event",
            "target_audience": "All",
            "publish_date": date.today().isoformat()
        }, follow_redirects=True)
        self.assertIn(b"Announcement saved successfully", resp.data)

        conn = get_connection()
        ann = conn.execute("SELECT id FROM announcements WHERE title = 'Townhall Meeting Next Week'").fetchone()
        self.assertIsNotNone(ann)
        ann_id = ann["id"]

        # Mark as read for employee
        with self.client.session_transaction() as sess:
            sess["user_id"] = 2
            sess["username"] = "rahul"
            sess["role"] = "employee"

        read_resp = self.client.post(f"/announcements/{ann_id}/read", follow_redirects=True)
        self.assertEqual(read_resp.status_code, 200)

        # Clean up
        conn.execute("DELETE FROM announcements WHERE id = ?", (ann_id,))
        conn.commit()
        conn.close()

    def test_12_reports_dashboard_and_csv(self):
        """Test reports dashboard and CSV downloads."""
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["username"] = "admin"
            sess["role"] = "super_admin"

        resp = self.client.get("/reports")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Workforce Analytics", resp.data)

        # Test CSV export routes
        for rtype in ["employees", "attendance", "leave", "payroll"]:
            csv_resp = self.client.get(f"/reports/export/{rtype}")
            self.assertEqual(csv_resp.status_code, 200)
            self.assertEqual(csv_resp.mimetype, "text/csv")


if __name__ == "__main__":
    init_db()
    unittest.main()
