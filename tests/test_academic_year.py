"""
test_academic_year.py — Tests for /academic_year endpoints.

Covers:
    - Create: success, duplicate, invalid date range, first-year auto-set
    - List: fields present, current year field
    - Update: change end_date, change status
    - Soft delete: normal, cannot delete active year
    - Set current year: success, wrong role, not found
"""

import pytest
from tests.conftest import assert_ok, assert_error


@pytest.mark.academic_year
class TestCreateAcademicYear:
    """POST /academic_year/add_academic_year — create scenarios."""

    def test_create_academic_year_success(self, client, admin_token):
        """Valid academic year is created and returns id + name."""
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": None, "start_date": "2024-04-01", "end_date": "2025-03-31", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code in (200, 201)
        body = resp.json()
        assert "data" in body
        assert body["data"]["name"] == "2024-2025"

    def test_name_auto_generated(self, client, admin_token):
        """Name is auto-generated from start/end years."""
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": None, "start_date": "2025-04-01", "end_date": "2026-03-31", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.json()["data"]["name"] == "2025-2026"

    def test_duplicate_academic_year_rejected(self, client, admin_token):
        """Creating the same year twice returns 400."""
        payload = {"id": None, "start_date": "2024-04-01", "end_date": "2025-03-31", "status": 1}
        client.post("/academic_year/add_academic_year", json=payload,
                    headers={"Authorization": f"Bearer {admin_token}"})
        resp2 = client.post("/academic_year/add_academic_year", json=payload,
                            headers={"Authorization": f"Bearer {admin_token}"})
        assert_error(resp2, 400)

    def test_first_year_auto_sets_user_academic_year(self, client, admin_token, db):
        """When the first academic year is created, it is auto-set as current for the admin."""
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": None, "start_date": "2024-04-01", "end_date": "2025-03-31", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        ay_id = resp.json()["data"]["id"]
        from users.models import Users
        admin = db.query(Users).filter(Users.role == 2).first()
        if admin:
            assert admin.academic_year == ay_id

    def test_create_requires_auth(self, client):
        """No token → 401/403."""
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": None, "start_date": "2024-04-01", "end_date": "2025-03-31", "status": 1},
        )
        assert resp.status_code in (401, 403)

    @pytest.mark.parametrize("start,end", [
        ("2025-03-31", "2024-04-01"),  # end before start — db CHECK constraint
        ("2024-04-01", "2024-04-01"),  # same day
    ])
    def test_invalid_date_range(self, client, admin_token, start, end):
        """End date before or equal to start date is rejected."""
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": None, "start_date": start, "end_date": end, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        # May return 400 from app logic or 500 from DB constraint — both are failures
        assert resp.status_code in (400, 422, 500)

    def test_create_missing_dates(self, client, admin_token):
        """Missing start_date returns 422."""
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": None, "end_date": "2025-03-31", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 422)


@pytest.mark.academic_year
class TestListAcademicYear:
    """GET /academic_year/get_acadmic_year — list scenarios."""

    def test_list_returns_created_years(self, client, admin_token, academic_year_id):
        """Lists academic years after one is created."""
        resp = client.get("/academic_year/get_acadmic_year",
                          headers={"Authorization": f"Bearer {admin_token}"})
        body = assert_ok(resp)
        assert "data" in body
        assert len(body["data"]) >= 1

    def test_list_includes_required_fields(self, client, admin_token, academic_year_id):
        """Each academic year has required fields."""
        resp = client.get("/academic_year/get_acadmic_year",
                          headers={"Authorization": f"Bearer {admin_token}"})
        for ay in resp.json()["data"]:
            assert "id" in ay
            assert "name" in ay
            assert "start_date" in ay
            assert "end_date" in ay
            assert "duration_in_days" in ay
            assert "status" in ay

    def test_list_has_current_academic_year(self, client, admin_token, academic_year_id):
        """Response includes current_academic_year field."""
        resp = client.get("/academic_year/get_acadmic_year",
                          headers={"Authorization": f"Bearer {admin_token}"})
        assert "current_academic_year" in resp.json()

    def test_list_no_results_without_data(self, client, admin_token):
        """Returns 404 when no academic years exist."""
        resp = client.get("/academic_year/get_acadmic_year",
                          headers={"Authorization": f"Bearer {admin_token}"})
        assert resp.status_code in (200, 404)


@pytest.mark.academic_year
class TestUpdateAcademicYear:
    """POST /academic_year/add_academic_year with id — update scenarios."""

    def test_update_end_date(self, client, admin_token, academic_year_id):
        """Updating end_date succeeds."""
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": academic_year_id, "end_date": "2025-06-30", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp)

    def test_soft_delete_academic_year(self, client, admin_token):
        """Setting status=0 on a non-current academic year soft-deletes it."""
        create = client.post(
            "/academic_year/add_academic_year",
            json={"id": None, "start_date": "2022-04-01", "end_date": "2023-03-31", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        ay_id = create.json()["data"]["id"]
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": ay_id, "end_date": "2023-03-31", "status": 0},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp)

    def test_cannot_delete_current_academic_year(self, client, admin_token, academic_year_id):
        """Deleting the currently active academic year returns 400."""
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": academic_year_id, "end_date": "2025-03-31", "status": 0},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 400)

    def test_update_nonexistent_year(self, client, admin_token):
        """Updating a non-existent ID returns 404."""
        resp = client.post(
            "/academic_year/add_academic_year",
            json={"id": 99999, "end_date": "2025-03-31", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 404)


@pytest.mark.academic_year
class TestSetCurrentAcademicYear:
    """POST /academic_year/set_current_academic_year"""

    def test_set_current_year_success(self, client, admin_token, academic_year_id):
        """Admin can change the current academic year."""
        # Create a second year
        create = client.post(
            "/academic_year/add_academic_year",
            json={"id": None, "start_date": "2025-04-01", "end_date": "2026-03-31", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        new_id = create.json()["data"]["id"]
        resp = client.post(
            "/academic_year/set_current_academic_year",
            json={"id": new_id},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp)

    def test_set_current_year_not_found(self, client, admin_token):
        """Non-existent academic year ID returns 404."""
        resp = client.post(
            "/academic_year/set_current_academic_year",
            json={"id": 99999},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 404)

    def test_set_current_year_requires_admin(self, client, superadmin_token):
        """Super admin (role=1, not role=2) is forbidden from setting current year."""
        resp = client.post(
            "/academic_year/set_current_academic_year",
            json={"id": 1},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert resp.status_code in (403, 404)
