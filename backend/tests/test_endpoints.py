import pytest
from datetime import date, timedelta
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database.connection import Base, get_db
from app.database.models import User, Course, Enrollment, CourseCatalog
from app.auth.utils import hash_password, create_access_token

# Setup SQLite test database
SQLALCHEMY_DATABASE_URL = "sqlite:///./test.db"
engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False})
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Dependency override
def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()

app.dependency_overrides[get_db] = override_get_db

@pytest.fixture(autouse=True)
def setup_db():
    # Start clean: a previous interrupted run can leave rows in test.db (UNIQUE users.email errors).
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    
    # Pre-populate test teacher and student
    teacher = User(
        email="teacher@test.com",
        hashed_password=hash_password("password123"),
        full_name="Dr. Ashfaq",
        role="teacher",
        is_verified=True
    )
    student = User(
        email="student@test.com",
        hashed_password=hash_password("password123"),
        full_name="Kashif student",
        role="student",
        is_verified=True
    )
    db.add(teacher)
    db.add(student)
    db.commit()
    
    yield
    
    Base.metadata.drop_all(bind=engine)


def test_register_user(monkeypatch):
    # Never touch the real Supabase project from a unit test (it 422s on a repeat email).
    monkeypatch.setattr("app.auth.routes.is_supabase_auth_configured", lambda: False)
    client = TestClient(app)
    response = client.post(
        "/api/auth/register",
        json={
            "email": "newuser.fyp.test@gmail.com",
            "password": "Pass1234!",
            "full_name": "Test User",
            "role": "student"
        }
    )
    assert response.status_code == 201
    assert response.json()["email"] == "newuser.fyp.test@gmail.com"


def test_login_user():
    client = TestClient(app)
    response = client.post(
        "/api/auth/login",
        json={
            "email": "student@test.com",
            "password": "password123"
        }
    )
    assert response.status_code == 200
    assert "access_token" in response.json()
    assert response.json()["role"] == "student"


def test_course_creation():
    client = TestClient(app)
    db = TestingSessionLocal()
    catalog_entry = CourseCatalog(name="Calculus & Analytical Geometry", code="CAL-101")
    db.add(catalog_entry)
    db.commit()
    db.refresh(catalog_entry)

    # Generate teacher JWT
    token = create_access_token({"sub": "teacher@test.com", "role": "teacher", "user_id": 1})
    headers = {"Authorization": f"Bearer {token}"}
    
    response = client.post(
        "/api/courses",
        json={
            "catalog_id": catalog_entry.id,
            "semester": "Spring 2026",
            "description": "Fundamental course covering limits derivatives and integration concepts for engineering students.",
            # Relative to today so the "must not be in the past" rule never ages the test out.
            "enrollment_start": str(date.today() + timedelta(days=1)),
            "enrollment_end": str(date.today() + timedelta(days=15)),
            "start_date": str(date.today() + timedelta(days=15)),
            "end_date": str(date.today() + timedelta(days=120)),
            "max_students": 30
        },
        headers=headers
    )
    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Calculus & Analytical Geometry"
    assert len(data["enrollment_code"]) == 8


def test_enrollment_validation():
    client = TestClient(app)
    db = TestingSessionLocal()
    
    # 1. Create a prerequisite course (Applied Physics)
    prereq_course = Course(
        name="Applied Physics",
        code="PHY-101",
        semester="Spring 2026",
        enrollment_code="PHY12345",
        max_students=2,
        status="Open",
        teacher_id=1
    )
    db.add(prereq_course)
    db.commit()
    db.refresh(prereq_course)

    # 2. Create target course (Digital Logic Design) requiring Applied Physics
    target_course = Course(
        name="Digital Logic Design",
        code="DLD-201",
        semester="Fall 2026",
        enrollment_code="DLD12345",
        max_students=2,
        status="Open",
        prerequisite_course_id=prereq_course.id,
        teacher_id=1
    )
    db.add(target_course)
    db.commit()
    db.refresh(target_course)

    # Student token
    student_token = create_access_token({"sub": "student@test.com", "role": "student", "user_id": 2})
    headers = {"Authorization": f"Bearer {student_token}"}

    # Try to enroll in DLD without completing Physics prerequisite
    response = client.post(
        "/api/enrollment/join",
        json={"enrollment_code": "DLD12345"},
        headers=headers
    )
    assert response.status_code == 400
    assert "complete" in response.json()["detail"].lower()

    # Complete Physics prerequisite
    enrollment = Enrollment(
        student_id=2,
        course_id=prereq_course.id,
        status="Completed",
        progress=100.0
    )
    db.add(enrollment)
    db.commit()

    # Try enrolling again after completion
    response = client.post(
        "/api/enrollment/join",
        json={"enrollment_code": "DLD12345"},
        headers=headers
    )
    assert response.status_code == 200
    assert response.json()["status"] == "Active"
