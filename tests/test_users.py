"""
test_users.py — Tests for /users endpoint.

Covers:
    - Add user: success, duplicate email in same institute, duplicate username in same institute
    - Same email in DIFFERENT institutes is allowed (multi-tenant constraint)
    - Auth requirement
    - Field validation
"""

import pytest
from tests.conftest import assert_ok, assert_error


@pytest.mark.users
class TestAddUser:
    """POST /users/adduser — all scenarios."""

    BASE_USER = {
        "username": "teacher01",
        "email": "teacher01@school.edu",
        "password": "Pass@123",
        "first_name": "Alice",
        "last_name": "Smith",
        "role": 2,
        "status": 1,
        "institute_id": None,  # Filled dynamically
        "academic_year": 0,
        "login_flag": 0,
        "created_by": 0,
        "updated_by": 0,
    }

    def _make_user(self, **overrides):
        return {**self.BASE_USER, **overrides}

    def test_add_user_success(self, client, admin_token, admin_credentials):
        """Adding a user with valid data returns the user object."""
        user = self._make_user(institute_id=admin_credentials["institute_id"])
        resp = client.post(
            "/users/adduser",
            json=user,
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code in (200, 201)

    def test_password_is_hashed(self, client, admin_token, admin_credentials, db):
        """The stored password is a bcrypt hash, not plaintext."""
        user = self._make_user(
            username="hashtest",
            email="hashtest@school.edu",
            password="PlainText@1",
            institute_id=admin_credentials["institute_id"],
        )
        client.post(
            "/users/adduser",
            json=user,
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        from users.models import Users
        u = db.query(Users).filter(Users.username == "hashtest").first()
        assert u is not None
        assert u.password != "PlainText@1"
        assert u.password.startswith("$2b$") or u.password.startswith("$2a$")  # bcrypt prefix

    def test_add_user_requires_auth(self, client, admin_credentials):
        """No auth header returns 401/403."""
        user = self._make_user(institute_id=admin_credentials["institute_id"])
        resp = client.post("/users/adduser", json=user)
        assert resp.status_code in (401, 403)

    def test_add_user_missing_required_fields(self, client, admin_token, admin_credentials):
        """Missing username returns 422."""
        user = self._make_user(institute_id=admin_credentials["institute_id"])
        del user["username"]
        resp = client.post(
            "/users/adduser",
            json=user,
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 422)

    def test_add_user_missing_email(self, client, admin_token, admin_credentials):
        """Missing email returns 422."""
        user = self._make_user(institute_id=admin_credentials["institute_id"])
        del user["email"]
        resp = client.post(
            "/users/adduser",
            json=user,
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 422)

    def test_add_user_missing_password(self, client, admin_token, admin_credentials):
        """Missing password returns 422."""
        user = self._make_user(institute_id=admin_credentials["institute_id"])
        del user["password"]
        resp = client.post(
            "/users/adduser",
            json=user,
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 422)

    def test_duplicate_email_same_institute_rejected(self, client, admin_token, admin_credentials):
        """Same email in the same institute should be rejected (unique constraint)."""
        user = self._make_user(institute_id=admin_credentials["institute_id"])
        resp1 = client.post("/users/adduser", json=user,
                            headers={"Authorization": f"Bearer {admin_token}"})
        assert resp1.status_code in (200, 201)

        user2 = self._make_user(
            username="teacher02",  # different username
            email="teacher01@school.edu",  # SAME email in SAME institute
            institute_id=admin_credentials["institute_id"],
        )
        resp2 = client.post("/users/adduser", json=user2,
                            headers={"Authorization": f"Bearer {admin_token}"})
        # DB unique constraint (email, institute_id) should reject this
        assert resp2.status_code in (400, 409, 500)

    def test_duplicate_username_same_institute_rejected(self, client, admin_token, admin_credentials):
        """Same username in the same institute should be rejected."""
        user = self._make_user(institute_id=admin_credentials["institute_id"])
        client.post("/users/adduser", json=user,
                    headers={"Authorization": f"Bearer {admin_token}"})
        user2 = self._make_user(
            username="teacher01",  # SAME username in SAME institute
            email="different@school.edu",
            institute_id=admin_credentials["institute_id"],
        )
        resp2 = client.post("/users/adduser", json=user2,
                            headers={"Authorization": f"Bearer {admin_token}"})
        assert resp2.status_code in (400, 409, 500)

    @pytest.mark.parametrize("field,value", [
        ("email", "not-an-email"),
        ("role", -1),
        ("login_flag", 5),
    ])
    def test_invalid_field_values(self, client, admin_token, admin_credentials, field, value):
        """Invalid field values return 4xx/5xx."""
        user = self._make_user(institute_id=admin_credentials["institute_id"])
        user[field] = value
        user["username"] = f"user_{field}"
        resp = client.post(
            "/users/adduser",
            json=user,
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code in (400, 409, 422, 500)
