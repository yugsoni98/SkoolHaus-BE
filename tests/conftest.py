"""
conftest.py — Shared pytest fixtures for ClassHive test suite.

Strategy:
- SQLite in-memory database (per test session) — fast, zero-config, isolated.
- FastAPI dependency override to inject the test DB session.
- Environment patched before app import to avoid DATABASE_URL validation error.
- Fixtures are scoped appropriately:
    session-scoped  → tables created once per run
    function-scoped → each test gets a clean DB state via transaction rollback
"""

import os
import pytest
from datetime import date

# ── Must set env vars BEFORE importing the app ──────────────────────────────
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_classhive.db")
os.environ.setdefault("SECRET_KEY", "test-secret-key-do-not-use-in-production")
os.environ.setdefault("ACCESS_TOKEN_EXPIRE_MINUTES", "60")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient

from core.database import Base, get_db
from core.utils import hash_password

# SQLite in-memory engine — shared across the test session
TEST_DB_URL = "sqlite:///./test_classhive.db"
engine = create_engine(
    TEST_DB_URL,
    connect_args={"check_same_thread": False},
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


# ── Database fixtures ─────────────────────────────────────────────────────────

@pytest.fixture(scope="session", autouse=True)
def create_tables():
    """Create all tables once at the start of the test session."""
    # Import all models so Base.metadata is populated
    import auth.models       # noqa: F401
    import institute.models  # noqa: F401
    import users.models      # noqa: F401
    import academic_year.models  # noqa: F401
    import course.models     # noqa: F401
    import subject.models    # noqa: F401

    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)

    # Cleanup the SQLite file
    import pathlib
    db_file = pathlib.Path("test_classhive.db")
    if db_file.exists():
        db_file.unlink()


@pytest.fixture()
def db():
    """
    Function-scoped DB session.
    Wraps each test in a savepoint so all changes are rolled back after the test,
    giving perfect test isolation without recreating tables.
    """
    connection = engine.connect()
    transaction = connection.begin()
    session = TestingSessionLocal(bind=connection)

    yield session

    session.close()
    transaction.rollback()
    connection.close()


# ── App / client fixtures ─────────────────────────────────────────────────────

@pytest.fixture()
def client(db):
    """TestClient with the get_db dependency overridden to the test session."""
    from main import app

    def _override_get_db():
        try:
            yield db
        finally:
            pass  # rollback is handled by the `db` fixture

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


# ── Seed data helpers ─────────────────────────────────────────────────────────

@pytest.fixture()
def seed_modules(db):
    """Seed the modules and sub_modules tables with system defaults."""
    from institute.models import Modules, SubModules
    modules_data = [
        ("Institute Management", [("Add Institute",), ("View Institute",), ("Edit Institute",), ("Delete Institute",)]),
        ("Role Management",      [("Add Role",),       ("View Role",),       ("Edit Role",),       ("Delete Role",)]),
        ("Academic Year",        [("Add Academic Year",), ("View Academic Year",), ("Set Current Academic Year",)]),
        ("School Course",        [("Add Course",),  ("View Course",)]),
        ("Section",              [("Add Section",), ("View Section",)]),
        ("Subject",              [("Add Subject",), ("View Subject",)]),
    ]
    module_objs = []
    for name, subs in modules_data:
        m = Modules(name=name)
        db.add(m)
        db.flush()
        db.refresh(m)
        for (sname,) in subs:
            db.add(SubModules(module_id=m.id, name=sname))
        module_objs.append(m)
    db.commit()
    return module_objs


@pytest.fixture()
def superadmin(db):
    """Seed a Super Admin user (institute_id=0, role=1)."""
    from institute.models import Role
    from users.models import Users

    # Create the 4 default roles
    roles = [
        Role(id=1, name="Super Admin", institute_id=0, status=1, created_by=0, updated_by=0),
        Role(id=2, name="Admin",       institute_id=0, status=1, created_by=0, updated_by=0),
        Role(id=3, name="Student",     institute_id=0, status=1, created_by=0, updated_by=0),
        Role(id=4, name="Parent",      institute_id=0, status=1, created_by=0, updated_by=0),
    ]
    for r in roles:
        db.merge(r)
    db.flush()

    # Super admin lives at institute_id=0
    sa = Users(
        username="superadmin",
        email="superadmin@classhive.com",
        password=hash_password("SuperPass@1"),
        role=1,
        institute_id=0,
        academic_year=0,
        status=1,
        login_flag=1,
        created_by=0,
        updated_by=0,
    )
    db.add(sa)
    db.commit()
    db.refresh(sa)
    return sa


@pytest.fixture()
def superadmin_token(client, superadmin):
    """JWT token for the seeded superadmin."""
    resp = client.post("/auth/login", json={"username": "superadmin", "password": "SuperPass@1"})
    assert resp.status_code == 200, f"Superadmin login failed: {resp.text}"
    return resp.json()["token"]


@pytest.fixture()
def institute_payload(seed_modules):
    """Default payload for creating an institute."""
    module_ids = [m.id for m in seed_modules]
    return {
        "name": "Test Institute",
        "address": "123 Test Street",
        "phone_number": "9876543210",
        "email": "admin@testinstitute.edu",
        "module_ids": module_ids,
        "type": 0,
        "prefix": "TI",
        "website": "https://testinstitute.edu",
        "established_year": 2000,
    }


@pytest.fixture()
def institute(client, superadmin_token, institute_payload):
    """
    Creates an institute via the API and returns its DB record.
    Also returns the admin credentials for further fixtures.
    """
    resp = client.post(
        "/institute/add_institute",
        json=institute_payload,
        headers={"Authorization": f"Bearer {superadmin_token}"},
    )
    assert resp.status_code == 201, f"Institute creation failed: {resp.text}"

    from institute.models import Institute as InstituteModel
    inst = client.app.dependency_overrides[get_db]()
    # Fetch from DB directly via the fixture db
    return {"name": institute_payload["name"], "id": None}  # resolved per-test if needed


@pytest.fixture()
def admin_credentials(db, superadmin, seed_modules, client, superadmin_token, institute_payload):
    """
    Creates an institute and returns the auto-created admin credentials.
    Admin username is {first_word_of_name.lower()}{institute_id}.
    """
    resp = client.post(
        "/institute/add_institute",
        json=institute_payload,
        headers={"Authorization": f"Bearer {superadmin_token}"},
    )
    assert resp.status_code == 201, f"Institute creation failed: {resp.text}"

    from institute.models import Institute as InstituteModel
    inst = db.query(InstituteModel).filter(InstituteModel.name == institute_payload["name"]).first()
    assert inst is not None

    username = f"test{inst.id}"
    return {"username": username, "password": "admin123", "institute_id": inst.id}


@pytest.fixture()
def admin_token(client, admin_credentials):
    """JWT token for the auto-created institute admin."""
    resp = client.post("/auth/login", json={
        "username": admin_credentials["username"],
        "password": admin_credentials["password"],
    })
    assert resp.status_code == 200, f"Admin login failed: {resp.text}"
    return resp.json()["token"]


@pytest.fixture()
def academic_year_id(client, admin_token):
    """Creates an academic year and returns its ID."""
    resp = client.post(
        "/academic_year/add_academic_year",
        json={"id": None, "start_date": "2024-04-01", "end_date": "2025-03-31", "status": 1},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 200 or resp.status_code == 201
    return resp.json()["data"]["id"]


@pytest.fixture()
def course_id(client, admin_token, academic_year_id):
    """Creates a course and returns its ID."""
    resp = client.post(
        "/course/create",
        json={"id": None, "name": "Class 10", "status": 1},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 201, f"Course creation failed: {resp.text}"

    # Fetch ID from the list
    list_resp = client.post(
        "/course/get_course",
        json={"page": 1, "limit": 10},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    courses = list_resp.json().get("courses", [])
    return courses[0]["id"] if courses else None


@pytest.fixture()
def section_id(client, admin_token, course_id):
    """Creates a section and returns its ID."""
    resp = client.post(
        "/course/add_section",
        json={"id": None, "name": "A", "courses": [course_id], "capacity": 40, "status": 1},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 201, f"Section creation failed: {resp.text}"

    list_resp = client.post(
        "/course/get_section",
        json={"page": 1, "limit": 10},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    sections = list_resp.json().get("data", [])
    return sections[0]["id"] if sections else None


# ── Assertion helpers ─────────────────────────────────────────────────────────

def assert_ok(resp, expected_status=200):
    """Assert response is successful with optional status code check."""
    assert resp.status_code == expected_status, (
        f"Expected {expected_status}, got {resp.status_code}: {resp.text}"
    )
    return resp.json()


def assert_error(resp, expected_status):
    """Assert response is an error with the expected status code."""
    assert resp.status_code == expected_status, (
        f"Expected error {expected_status}, got {resp.status_code}: {resp.text}"
    )
    return resp.json()
