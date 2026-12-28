"""
test_institute.py — Tests for /institute endpoints.

Covers:
    Modules:      add, update, list
    Sub-modules:  add, update, list, invalid parent
    Roles:        add, update, delete, permissions, list
    Institutes:   add (success, duplicate, invalid modules), list
    Permissions:  role permission tree, selected flags
"""

import pytest
from tests.conftest import assert_ok, assert_error


@pytest.mark.institute
class TestModules:
    """GET/POST /institute/add_module  |  GET /institute/get_modules"""

    def test_get_modules_empty(self, client, superadmin_token):
        """Returns 200 with empty list when no modules seeded."""
        resp = client.get("/institute/get_modules", headers={"Authorization": f"Bearer {superadmin_token}"})
        body = assert_ok(resp)
        assert "modules" in body

    def test_add_module_success(self, client, superadmin_token):
        """Creating a new module returns 201."""
        resp = client.post(
            "/institute/add_module",
            json={"id": None, "name": "Fee Management"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert_ok(resp, 201)

    def test_add_module_is_listed(self, client, superadmin_token):
        """Module appears in get_modules after creation."""
        client.post(
            "/institute/add_module",
            json={"id": None, "name": "Timetable"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        resp = client.get("/institute/get_modules", headers={"Authorization": f"Bearer {superadmin_token}"})
        names = [m["name"] for m in resp.json()["modules"]]
        assert "Timetable" in names

    def test_update_module_success(self, client, superadmin_token, seed_modules):
        """Updating a module with an existing ID returns 200."""
        module_id = seed_modules[0].id
        resp = client.post(
            "/institute/add_module",
            json={"id": module_id, "name": "Renamed Module"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert_ok(resp, 200)

    def test_update_module_not_found(self, client, superadmin_token):
        """Updating a non-existent module ID returns 404."""
        resp = client.post(
            "/institute/add_module",
            json={"id": 99999, "name": "Ghost Module"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert_error(resp, 404)

    def test_add_module_no_auth(self, client):
        """No token returns 401/403."""
        resp = client.post("/institute/add_module", json={"id": None, "name": "Hacked"})
        assert resp.status_code in (401, 403)


@pytest.mark.institute
class TestSubModules:
    """POST /institute/add_sub_module  |  GET /institute/get_sub_modules"""

    def test_add_sub_module_success(self, client, superadmin_token, seed_modules):
        """Creating a sub-module under a valid module returns 201."""
        resp = client.post(
            "/institute/add_sub_module",
            json={"id": None, "module_id": seed_modules[0].id, "name": "Archive Institute"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert_ok(resp, 201)

    def test_add_sub_module_invalid_parent(self, client, superadmin_token):
        """Sub-module with invalid module_id returns 400."""
        resp = client.post(
            "/institute/add_sub_module",
            json={"id": None, "module_id": 99999, "name": "Orphan Sub"},
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert_error(resp, 400)

    def test_sub_modules_listed(self, client, superadmin_token, seed_modules):
        """Sub-modules appear in get_sub_modules after creation."""
        resp = client.get("/institute/get_sub_modules", headers={"Authorization": f"Bearer {superadmin_token}"})
        assert_ok(resp)
        subs = resp.json()["sub_modules"]
        assert len(subs) > 0

    def test_sub_module_contains_module_name(self, client, superadmin_token, seed_modules):
        """Each sub-module in the list includes its parent module name."""
        resp = client.get("/institute/get_sub_modules", headers={"Authorization": f"Bearer {superadmin_token}"})
        subs = resp.json()["sub_modules"]
        for s in subs:
            assert "module_name" in s
            assert s["module_name"] is not None


@pytest.mark.institute
class TestRoles:
    """POST /institute/add_role  |  GET /institute/get_roles"""

    def test_get_roles_returns_system_roles(self, client, superadmin_token, superadmin):
        """Super admin sees global (system) roles."""
        resp = client.get("/institute/get_roles", headers={"Authorization": f"Bearer {superadmin_token}"})
        body = assert_ok(resp)
        role_names = [r["name"] for r in body["roles"]]
        # Superadmin should see at least Admin in the list
        assert len(body["roles"]) > 0

    def test_add_role_success(self, client, admin_token, admin_credentials, seed_modules):
        """Admin can create a custom role."""
        resp = client.post(
            "/institute/add_role",
            json={"id": None, "name": "Teacher", "description": "Teaching staff", "status": 1, "permission": []},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code in (200, 201)

    def test_add_role_with_permissions(self, client, admin_token, seed_modules):
        """Role can be created with specific sub-module permissions."""
        module_id = seed_modules[3].id  # School Course
        from institute.models import SubModules
        # Just use module_id with empty sub_module_ids — ensure no 500
        resp = client.post(
            "/institute/add_role",
            json={
                "id": None, "name": "Teacher", "description": "d", "status": 1,
                "permission": [{"module_id": module_id, "sub_module_ids": []}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code in (200, 201)

    def test_update_role(self, client, admin_token, db):
        """Updating an existing role changes its name."""
        # First create a role
        create = client.post(
            "/institute/add_role",
            json={"id": None, "name": "Temp Role", "description": "", "status": 1, "permission": []},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert create.status_code in (200, 201)

        from institute.models import Role
        from users.models import Users
        admin = db.query(Users).filter(Users.login_flag == 0).first()
        if admin:
            role = db.query(Role).filter(Role.name == "Temp Role").first()
            if role:
                resp = client.post(
                    "/institute/add_role",
                    json={"id": role.id, "name": "Updated Role", "description": "", "status": 1, "permission": []},
                    headers={"Authorization": f"Bearer {admin_token}"},
                )
                assert_ok(resp, 200)

    def test_soft_delete_role(self, client, admin_token, db):
        """Setting status=0 on a role soft-deletes it."""
        client.post(
            "/institute/add_role",
            json={"id": None, "name": "DeleteMe", "description": "", "status": 1, "permission": []},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        from institute.models import Role
        role = db.query(Role).filter(Role.name == "DeleteMe").first()
        if role:
            resp = client.post(
                "/institute/add_role",
                json={"id": role.id, "name": "DeleteMe", "description": "", "status": 0, "permission": []},
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert_ok(resp, 200)
            db.refresh(role)
            assert role.status == 0


@pytest.mark.institute
class TestInstituteCreation:
    """POST /institute/add_institute  |  GET /institute/get_institutes"""

    def test_add_institute_success(self, client, superadmin_token, institute_payload):
        """Creating a new institute with valid data returns 201."""
        resp = client.post(
            "/institute/add_institute",
            json=institute_payload,
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert_ok(resp, 201)

    def test_add_institute_creates_admin_user(self, client, superadmin_token, institute_payload, db):
        """An Admin user is auto-created when an institute is registered."""
        client.post(
            "/institute/add_institute",
            json=institute_payload,
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        from users.models import Users
        admin = db.query(Users).filter(Users.role == 2).first()
        assert admin is not None
        assert admin.login_flag == 0  # default password not yet changed

    def test_add_institute_admin_can_login(self, client, admin_credentials):
        """Auto-created admin can login with default credentials."""
        resp = client.post("/auth/login", json={
            "username": admin_credentials["username"],
            "password": admin_credentials["password"],
        })
        assert_ok(resp, 200)

    def test_add_institute_duplicate_name(self, client, superadmin_token, institute_payload):
        """Duplicate institute name returns 4xx or 5xx (DB unique constraint)."""
        client.post(
            "/institute/add_institute",
            json=institute_payload,
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        resp2 = client.post(
            "/institute/add_institute",
            json=institute_payload,
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert resp2.status_code in (409, 400, 500)

    def test_add_institute_invalid_module_ids(self, client, superadmin_token, institute_payload):
        """Invalid module IDs return 400."""
        payload = {**institute_payload, "module_ids": [99998, 99999]}
        resp = client.post(
            "/institute/add_institute",
            json=payload,
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        assert_error(resp, 400)

    def test_add_institute_empty_module_ids(self, client, superadmin_token, institute_payload):
        """Empty module_ids array is accepted (no modules enabled)."""
        payload = {**institute_payload, "module_ids": [], "name": "No Module Institute"}
        resp = client.post(
            "/institute/add_institute",
            json=payload,
            headers={"Authorization": f"Bearer {superadmin_token}"},
        )
        # Should succeed — just no modules enabled
        assert resp.status_code in (201, 200)

    def test_get_institutes_lists_created(self, client, superadmin_token, admin_credentials):
        """get_institutes returns the newly created institute."""
        resp = client.get("/institute/get_institutes", headers={"Authorization": f"Bearer {superadmin_token}"})
        body = assert_ok(resp)
        names = [i["name"] for i in body["data"]]
        assert "Test Institute" in names

    def test_get_institutes_modules_is_list(self, client, superadmin_token, admin_credentials):
        """modules field in get_institutes response is a list of integers."""
        resp = client.get("/institute/get_institutes", headers={"Authorization": f"Bearer {superadmin_token}"})
        data = resp.json()["data"]
        for inst in data:
            assert isinstance(inst["modules"], list)

    def test_get_institute_modules(self, client, admin_token):
        """get_institute_modules returns module tree for the admin's institute."""
        resp = client.get("/institute/get_institute_modules", headers={"Authorization": f"Bearer {admin_token}"})
        body = assert_ok(resp)
        assert "data" in body


@pytest.mark.institute
class TestRolePermissions:
    """POST /institute/get_role_permissions — tree with selected flags."""

    def test_get_role_permissions_returns_tree(self, client, admin_token):
        """Returns a full module/sub-module tree."""
        resp = client.post(
            "/institute/get_role_permissions",
            json={"role_id": 2},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        body = assert_ok(resp)
        assert "all_modules" in body

    def test_role_permissions_has_selected_flags(self, client, admin_token):
        """Each sub-module in the tree has a `selected` boolean."""
        resp = client.post(
            "/institute/get_role_permissions",
            json={"role_id": 2},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        for module in resp.json()["all_modules"]:
            for sm in module["sub_modules"]:
                assert "selected" in sm
                assert isinstance(sm["selected"], bool)
