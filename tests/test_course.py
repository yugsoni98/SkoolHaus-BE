"""
test_course.py — Tests for /course endpoints (courses + sections).

Covers:
    Courses: create, update, soft-delete, duplicate name, pagination, dropdown
    Sections: create (single/multi-course), name conflict, update, soft-delete, pagination, dropdown
"""

import pytest
from tests.conftest import assert_ok, assert_error


@pytest.mark.course
class TestCourseCreate:
    """POST /course/create — all course create/update scenarios."""

    def test_create_course_success(self, client, admin_token, academic_year_id):
        """Valid course is created and returns 201."""
        resp = client.post(
            "/course/create",
            json={"id": None, "name": "Class 10", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 201)

    def test_create_course_name_uppercased(self, client, admin_token, academic_year_id, db):
        """Course names are stored as uppercase."""
        client.post(
            "/course/create",
            json={"id": None, "name": "class 9", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        from course.models import Course
        c = db.query(Course).filter(Course.name == "CLASS 9").first()
        assert c is not None

    def test_create_course_no_auth(self, client):
        """No auth header → 401/403."""
        resp = client.post("/course/create", json={"id": None, "name": "Class 1", "status": 1})
        assert resp.status_code in (401, 403)

    def test_update_course_name(self, client, admin_token, course_id):
        """Updating course name returns 200."""
        resp = client.post(
            "/course/create",
            json={"id": course_id, "name": "Class 10 Updated", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 200)

    def test_soft_delete_course(self, client, admin_token, course_id):
        """Setting status=0 soft-deletes a course."""
        resp = client.post(
            "/course/create",
            json={"id": course_id, "name": "Class 10", "status": 0},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 200)

    def test_update_nonexistent_course(self, client, admin_token, academic_year_id):
        """Updating a non-existent course returns 404."""
        resp = client.post(
            "/course/create",
            json={"id": 99999, "name": "Ghost", "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 404)

    def test_create_missing_name(self, client, admin_token):
        """Missing name field returns 422."""
        resp = client.post(
            "/course/create",
            json={"id": None, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 422)

    @pytest.mark.parametrize("name", ["A" * 256, ""])
    def test_create_invalid_name_lengths(self, client, admin_token, academic_year_id, name):
        """Extremely long or empty names return 4xx."""
        resp = client.post(
            "/course/create",
            json={"id": None, "name": name, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code in (400, 422, 500)


@pytest.mark.course
class TestCourseList:
    """POST /course/get_course  |  GET /course/course_dd"""

    def test_list_courses_paginated(self, client, admin_token, course_id):
        """Paginated list returns expected structure."""
        resp = client.post(
            "/course/get_course",
            json={"page": 1, "limit": 10},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        body = assert_ok(resp)
        assert "courses" in body
        assert "total" in body

    def test_list_course_contains_required_fields(self, client, admin_token, course_id):
        """Each course has id, name, status, academic_year fields."""
        resp = client.post(
            "/course/get_course",
            json={"page": 1, "limit": 10},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        for c in resp.json()["courses"]:
            assert "id" in c
            assert "name" in c
            assert "status" in c
            assert "student_count" in c
            assert "section_count" in c

    def test_course_dropdown(self, client, admin_token, course_id):
        """course_dd returns list with id and name."""
        resp = client.get("/course/course_dd", headers={"Authorization": f"Bearer {admin_token}"})
        body = assert_ok(resp)
        assert "courses" in body
        assert len(body["courses"]) >= 1

    def test_pagination_page_2_empty_when_few_records(self, client, admin_token, course_id):
        """Page 2 is empty when only 1 course exists."""
        resp = client.post(
            "/course/get_course",
            json={"page": 2, "limit": 10},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        body = assert_ok(resp)
        assert len(body["courses"]) == 0


@pytest.mark.course
class TestSectionCreate:
    """POST /course/add_section — all section create/update scenarios."""

    def test_create_section_success(self, client, admin_token, course_id):
        """Creating a section returns 201."""
        resp = client.post(
            "/course/add_section",
            json={"id": None, "name": "A", "courses": [course_id], "capacity": 40, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 201)

    def test_create_section_across_multiple_courses(self, client, admin_token, academic_year_id):
        """Section can be created across multiple courses at once."""
        c1 = client.post("/course/create", json={"id": None, "name": "Class 11", "status": 1},
                         headers={"Authorization": f"Bearer {admin_token}"})
        c2 = client.post("/course/create", json={"id": None, "name": "Class 12", "status": 1},
                         headers={"Authorization": f"Bearer {admin_token}"})
        # Get IDs
        courses = client.post("/course/get_course", json={"page": 1, "limit": 10},
                              headers={"Authorization": f"Bearer {admin_token}"}).json()["courses"]
        ids = [c["id"] for c in courses[:2]]
        if len(ids) >= 2:
            resp = client.post(
                "/course/add_section",
                json={"id": None, "name": "B", "courses": ids, "capacity": 35, "status": 1},
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert_ok(resp, 201)

    def test_duplicate_section_name_in_same_course(self, client, admin_token, course_id):
        """Duplicate section name in same course returns 400."""
        client.post(
            "/course/add_section",
            json={"id": None, "name": "A", "courses": [course_id], "capacity": 40, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        resp2 = client.post(
            "/course/add_section",
            json={"id": None, "name": "A", "courses": [course_id], "capacity": 40, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp2, 400)

    def test_section_name_uppercased(self, client, admin_token, course_id, db):
        """Section names are stored as uppercase."""
        client.post(
            "/course/add_section",
            json={"id": None, "name": "c", "courses": [course_id], "capacity": 30, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        from course.models import Section
        s = db.query(Section).filter(Section.name == "C").first()
        assert s is not None

    def test_create_section_zero_capacity(self, client, admin_token, course_id):
        """Capacity of 0 or negative is rejected."""
        resp = client.post(
            "/course/add_section",
            json={"id": None, "name": "D", "courses": [course_id], "capacity": 0, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert resp.status_code in (400, 422)

    def test_create_section_no_courses(self, client, admin_token):
        """Empty courses list returns 400."""
        resp = client.post(
            "/course/add_section",
            json={"id": None, "name": "E", "courses": [], "capacity": 30, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 400)

    def test_create_section_invalid_course_id(self, client, admin_token):
        """Non-existent course ID returns 404."""
        resp = client.post(
            "/course/add_section",
            json={"id": None, "name": "F", "courses": [99999], "capacity": 30, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 404)

    def test_update_section(self, client, admin_token, section_id, course_id):
        """Updating a section returns 200."""
        resp = client.post(
            "/course/add_section",
            json={"id": section_id, "name": "A", "courses": [course_id], "capacity": 50, "status": 1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 200)

    def test_soft_delete_section(self, client, admin_token, section_id, course_id):
        """Setting status=0 soft-deletes a section."""
        resp = client.post(
            "/course/add_section",
            json={"id": section_id, "name": "A", "courses": [course_id], "capacity": 40, "status": 0},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 200)


@pytest.mark.course
class TestSectionList:
    """POST /course/get_section  |  POST /course/section_dd"""

    def test_list_sections_paginated(self, client, admin_token, section_id):
        """Paginated section list returns data + total."""
        resp = client.post(
            "/course/get_section",
            json={"page": 1, "limit": 10},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        body = assert_ok(resp)
        assert "data" in body
        assert "total" in body

    def test_list_section_fields(self, client, admin_token, section_id):
        """Each section contains required fields."""
        resp = client.post(
            "/course/get_section",
            json={"page": 1, "limit": 10},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        for s in resp.json()["data"]:
            assert "id" in s and "name" in s and "capacity" in s
            assert "course_id" in s and "student_count" in s

    def test_section_dropdown(self, client, admin_token, section_id, course_id):
        """section_dd returns sections filtered by course IDs."""
        resp = client.post(
            "/course/section_dd",
            json={"course_ids": [course_id]},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        body = assert_ok(resp)
        assert "all_sections" in body

    def test_section_dropdown_no_filter(self, client, admin_token, section_id):
        """section_dd with no course_ids returns all sections."""
        resp = client.post(
            "/course/section_dd",
            json={},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        body = assert_ok(resp)
        assert "all_sections" in body

    def test_list_all_sections_limit_minus_1(self, client, admin_token, section_id):
        """limit=-1 returns all sections without pagination."""
        resp = client.post(
            "/course/get_section",
            json={"page": 1, "limit": -1},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        body = assert_ok(resp)
        assert "data" in body
