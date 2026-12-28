"""
test_subject.py — Tests for /subject endpoint.

Covers:
    - Add mandatory subject (type 0/1): all courses, no sections needed
    - Add optional/elective subject (type 2/3): specific sections required
    - Invalid subject_type
    - Invalid course IDs
    - Invalid section for a course
    - Missing required fields
"""

import pytest
from tests.conftest import assert_ok, assert_error


@pytest.mark.subject
class TestAddSubject:
    """POST /subject/add_subjects/ — all scenarios."""

    def test_add_mandatory_subject_success(self, client, admin_token, course_id):
        """Mandatory subject (type=0) created for a course without sections."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "name": "Mathematics",
                "code": "MATH101",
                "subject_type": 0,
                "course": [{"course_id": course_id, "sections": []}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 201)

    def test_add_mandatory_type_1_subject(self, client, admin_token, course_id):
        """Subject type=1 (mandatory for course) is also created successfully."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "name": "Science",
                "code": "SCI101",
                "subject_type": 1,
                "course": [{"course_id": course_id, "sections": []}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 201)

    def test_add_optional_subject_success(self, client, admin_token, course_id, section_id):
        """Optional subject (type=2) requires specific section IDs."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "name": "Music",
                "code": "MUS001",
                "subject_type": 2,
                "course": [{"course_id": course_id, "sections": [section_id]}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 201)

    def test_add_elective_subject_success(self, client, admin_token, course_id, section_id):
        """Elective subject (type=3) targets specific sections."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "name": "Art",
                "code": "ART001",
                "subject_type": 3,
                "course": [{"course_id": course_id, "sections": [section_id]}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_ok(resp, 201)

    def test_add_mandatory_subject_multiple_courses(self, client, admin_token, academic_year_id):
        """Mandatory subject can be added to multiple courses at once."""
        c1 = client.post("/course/create", json={"id": None, "name": "Class 7", "status": 1},
                         headers={"Authorization": f"Bearer {admin_token}"})
        c2 = client.post("/course/create", json={"id": None, "name": "Class 8", "status": 1},
                         headers={"Authorization": f"Bearer {admin_token}"})
        courses = client.post("/course/get_course", json={"page": 1, "limit": 20},
                              headers={"Authorization": f"Bearer {admin_token}"}).json()["courses"]
        ids = [c["id"] for c in courses[:2]]
        if len(ids) >= 2:
            resp = client.post(
                "/subject/add_subjects/",
                json={
                    "name": "English",
                    "code": "ENG001",
                    "subject_type": 0,
                    "course": [
                        {"course_id": ids[0], "sections": []},
                        {"course_id": ids[1], "sections": []},
                    ],
                },
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert_ok(resp, 201)

    @pytest.mark.parametrize("subject_type", [-1, 4, 10, 999])
    def test_invalid_subject_type(self, client, admin_token, course_id, subject_type):
        """Invalid subject_type values return 400."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "name": "Bad Subject",
                "code": "BAD001",
                "subject_type": subject_type,
                "course": [{"course_id": course_id, "sections": []}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 400)

    def test_invalid_course_id(self, client, admin_token):
        """Non-existent course ID returns 400."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "name": "History",
                "code": "HIS001",
                "subject_type": 0,
                "course": [{"course_id": 99999, "sections": []}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 400)

    def test_invalid_section_for_course(self, client, admin_token, course_id):
        """Section ID that doesn't belong to the course returns 400."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "name": "Physics",
                "code": "PHY001",
                "subject_type": 2,
                "course": [{"course_id": course_id, "sections": [99999]}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 400)

    def test_subject_code_uppercased(self, client, admin_token, course_id, db):
        """Subject codes are stored in uppercase."""
        client.post(
            "/subject/add_subjects/",
            json={
                "name": "Chemistry",
                "code": "chem001",
                "subject_type": 0,
                "course": [{"course_id": course_id, "sections": []}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        from subject.models import Subject
        s = db.query(Subject).filter(Subject.code == "CHEM001").first()
        assert s is not None

    def test_subject_name_capitalized(self, client, admin_token, course_id, db):
        """Subject names are capitalized (first letter)."""
        client.post(
            "/subject/add_subjects/",
            json={
                "name": "biology",
                "code": "BIO001",
                "subject_type": 0,
                "course": [{"course_id": course_id, "sections": []}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        from subject.models import Subject
        s = db.query(Subject).filter(Subject.name == "Biology").first()
        assert s is not None

    def test_create_subject_no_auth(self, client, course_id):
        """No auth header returns 401/403."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "name": "Hacked",
                "code": "HACK0",
                "subject_type": 0,
                "course": [{"course_id": course_id, "sections": []}],
            },
        )
        assert resp.status_code in (401, 403)

    def test_missing_name(self, client, admin_token, course_id):
        """Missing name field returns 422."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "code": "NONAME",
                "subject_type": 0,
                "course": [{"course_id": course_id, "sections": []}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert_error(resp, 422)

    def test_optional_subject_skips_empty_sections(self, client, admin_token, course_id):
        """Optional subject with empty sections list skips silently (no DB rows)."""
        resp = client.post(
            "/subject/add_subjects/",
            json={
                "name": "Dance",
                "code": "DNC001",
                "subject_type": 2,
                "course": [{"course_id": course_id, "sections": []}],
            },
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        # Should succeed (201) — no rows added but not an error
        assert resp.status_code in (200, 201)
