# Course endpoints: catalog management (admin/coordinators), course CRUD for teachers,
# admin overrides, enrollment-code lookup/regeneration and course-coordinator assignment.
import secrets
import string
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import or_
from sqlalchemy.orm import Session
from typing import List, Optional
from pydantic import BaseModel
from app.database.connection import get_db
from app.database.models import Course, User, CourseCatalog, CourseCoordinatorAssignment
from app.courses.schemas import (
    CourseCreate, CourseResponse, CourseUpdate,
    CourseCatalogCreate, CourseCatalogUpdate, CourseCatalogResponse,
    AdminCourseUpdate, CourseLookupResponse,
)
from app.auth.routes import (
    get_current_teacher, get_current_user,
    get_current_program_coordinator, get_current_course_manager,
    ProgramScope, resolve_program_ids, resolve_catalog_ids,
)
from app.courses.access import assert_course_access, coordinator_covers_course
from app.courses.outline_template import build_hec_outline_template
from app.courses.services import delete_course_cascade
from app.core.rate_limit import enforce_rate_limit

router = APIRouter(prefix="/courses", tags=["Courses"])

# Public and unauthenticated (see lookup_course_by_code below), so the only
# available key is the caller's IP - generous enough for the real use case
# (a student mistyping a code a few times) while useless for scripting through
# the enrollment-code keyspace.
# Max public lookups per IP within the window below.
LOOKUP_RATE_LIMIT = 20
LOOKUP_RATE_LIMIT_WINDOW_SECONDS = 300


def _assert_program_in_scope(scope: ProgramScope, program_id):
    """403 if the caller is a scoped Program Coordinator and program_id isn't one of
    theirs. Admins have program_ids=None (unrestricted)."""
    if scope.program_ids is not None and program_id not in scope.program_ids:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a coordinator for this program."
        )

def generate_unique_code(db: Session) -> str:
    """Generates a unique 8-character alphanumeric enrollment code. This code is
    effectively a bearer credential - anyone who has it can join the course (see
    enrollment/services.py join_course_service) - so it's generated with `secrets`
    (CSPRNG), not the `random` module's Mersenne Twister, which is predictable
    enough from a handful of outputs to make future codes guessable."""
    characters = string.ascii_uppercase + string.digits
    while True:
        code = "".join(secrets.choice(characters) for _ in range(8))
        # Ensure it doesn't already exist
        exists = db.query(Course).filter(Course.enrollment_code == code).first()
        if not exists:
            return code


# Fetches a catalog entry or raises a 400 error if the ID does not exist.
def _get_catalog_entry_or_404(db: Session, catalog_id: int) -> CourseCatalog:
    entry = db.query(CourseCatalog).filter(CourseCatalog.id == catalog_id).first()
    if not entry:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Course catalog entry with ID {catalog_id} does not exist."
        )
    return entry


def _derive_prerequisite_course_id(db: Session, catalog_entry: CourseCatalog):
    """Best-effort lookup: finds any existing Course instance built from the catalog
    entry's prerequisite catalog mapping. NOTE: this is a simplification - if multiple
    course instances exist for the prerequisite catalog entry (e.g. across semesters),
    the first match is used arbitrarily, and if none exist yet the prerequisite is left
    null (it is not retroactively backfilled onto this course later)."""
    if not catalog_entry.prerequisite_catalog_id:
        return None
    prereq_course = (
        db.query(Course)
        .filter(Course.catalog_id == catalog_entry.prerequisite_catalog_id)
        .first()
    )
    return prereq_course.id if prereq_course else None


def _escape_like(text: str) -> str:
    """So a search for "50%" or "a_b" matches literally instead of acting as a wildcard."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _filter_courses(query, q: Optional[str], semester: Optional[str], status: Optional[str]):
    """Optional name/code search plus exact semester and status filters; all-None changes nothing."""
    if q and q.strip():
        like = f"%{_escape_like(q.strip())}%"
        query = query.filter(or_(Course.name.ilike(like, escape="\\"), Course.code.ilike(like, escape="\\")))
    if semester and semester.strip():
        query = query.filter(Course.semester == semester.strip())
    if status and status.strip():
        query = query.filter(Course.status == status.strip())
    return query


def _page(query, limit: Optional[int], offset: int):
    """limit=None keeps the old "return everything" behaviour."""
    if offset:
        query = query.offset(offset)
    if limit:
        query = query.limit(limit)
    return query.all()


# --- Course Catalog: public/authenticated read-only listing (for teacher dropdown) ---

# GET /courses/catalog - any logged-in user; feeds the teacher's course-creation dropdown.
# UI→API: TeacherDashboard.tsx · fetchCatalog() → courseService.getCatalog
@router.get("/catalog", response_model=List[CourseCatalogResponse])
def list_catalog(
    q: Optional[str] = Query(None, max_length=100, description="Search by name or code"),
    limit: Optional[int] = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """Read-only listing of the predefined course catalog, for the teacher-facing dropdown. With no query
    parameters it returns everything (as before); `q`, `limit` and `offset` keep it fast on a large catalog."""
    query = db.query(CourseCatalog)
    if q and q.strip():
        like = f"%{_escape_like(q.strip())}%"
        query = query.filter(or_(CourseCatalog.name.ilike(like, escape="\\"), CourseCatalog.code.ilike(like, escape="\\")))
    return _page(query.order_by(CourseCatalog.name.asc()), limit, offset)


# --- Admin: Course Catalog management ---

# GET /courses/admin/catalog - lists catalog entries, limited to the coordinator's own programs.
# UI→API: AdminDashboard.tsx · fetchRequests() → programCoordinatorService.listCatalog
# UI→API: ProgramCoordinatorDashboard.tsx · fetchAll() → programCoordinatorService.listCatalog
@router.get("/admin/catalog", response_model=List[CourseCatalogResponse])
def admin_list_catalog(db: Session = Depends(get_db), scope: ProgramScope = Depends(get_current_program_coordinator)):
    query = db.query(CourseCatalog)
    if scope.program_ids is not None:
        query = query.filter(CourseCatalog.program_id.in_(scope.program_ids))
    return query.all()


# POST /courses/admin/catalog - adds a catalog entry after checking program scope and prerequisite.
# UI→API: ProgramCoordinatorDashboard.tsx · "Course Name" button (handleCreateCatalogEntry) → programCoordinatorService.createCatalogEntry
@router.post("/admin/catalog", response_model=CourseCatalogResponse, status_code=status.HTTP_201_CREATED)
def admin_create_catalog_entry(
    entry_in: CourseCatalogCreate,
    db: Session = Depends(get_db),
    scope: ProgramScope = Depends(get_current_program_coordinator)
):
    _assert_program_in_scope(scope, entry_in.program_id)
    if entry_in.prerequisite_catalog_id:
        _get_catalog_entry_or_404(db, entry_in.prerequisite_catalog_id)

    new_entry = CourseCatalog(
        name=entry_in.name,
        code=entry_in.code,
        program_id=entry_in.program_id,
        prerequisite_catalog_id=entry_in.prerequisite_catalog_id,
    )
    db.add(new_entry)
    db.commit()
    db.refresh(new_entry)
    return new_entry


# PUT /courses/admin/catalog/{id} - partially updates an entry (no self-prerequisite allowed).
# UI→API: ProgramCoordinatorDashboard.tsx · "Save" button (saveEdit) → programCoordinatorService.updateCatalogEntry
@router.put("/admin/catalog/{id}", response_model=CourseCatalogResponse)
def admin_update_catalog_entry(
    id: int,
    entry_in: CourseCatalogUpdate,
    db: Session = Depends(get_db),
    scope: ProgramScope = Depends(get_current_program_coordinator)
):
    entry = _get_catalog_entry_or_404(db, id)
    _assert_program_in_scope(scope, entry.program_id)

    update_data = entry_in.model_dump(exclude_unset=True)
    if "program_id" in update_data and update_data["program_id"] is not None:
        _assert_program_in_scope(scope, update_data["program_id"])
    if "prerequisite_catalog_id" in update_data and update_data["prerequisite_catalog_id"]:
        if update_data["prerequisite_catalog_id"] == id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A catalog entry cannot be its own prerequisite.")
        _get_catalog_entry_or_404(db, update_data["prerequisite_catalog_id"])

    for field, value in update_data.items():
        setattr(entry, field, value)

    db.commit()
    db.refresh(entry)
    return entry


# DELETE /courses/admin/catalog/{id} - removes an entry within the caller's program scope.
# UI→API: ProgramCoordinatorDashboard.tsx · "Delete" button (deleteCatalogEntry) → programCoordinatorService.deleteCatalogEntry
@router.delete("/admin/catalog/{id}", status_code=status.HTTP_204_NO_CONTENT)
def admin_delete_catalog_entry(
    id: int,
    db: Session = Depends(get_db),
    scope: ProgramScope = Depends(get_current_program_coordinator)
):
    entry = _get_catalog_entry_or_404(db, id)
    _assert_program_in_scope(scope, entry.program_id)
    db.delete(entry)
    db.commit()
    return None


# --- Course instances ---

# POST /courses - a teacher creates a course from a catalog entry; name/code/prerequisite are
# derived from the catalog and a unique enrollment code is generated.
# UI→API: TeacherDashboard.tsx · "Error &&" button (handleCreateCourse) → courseService.create
@router.post("", response_model=CourseResponse, status_code=status.HTTP_201_CREATED)
def create_course(
    course_in: CourseCreate,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    catalog_entry = _get_catalog_entry_or_404(db, course_in.catalog_id)

    code = generate_unique_code(db)
    prerequisite_course_id = _derive_prerequisite_course_id(db, catalog_entry)

    new_course = Course(
        name=catalog_entry.name,
        code=catalog_entry.code,
        semester=course_in.semester,
        enrollment_code=code,
        max_students=course_in.max_students,
        status="Open",  # Default to Open so students can enroll immediately
        catalog_id=catalog_entry.id,
        description=course_in.description,
        enrollment_start=course_in.enrollment_start,
        enrollment_end=course_in.enrollment_end,
        start_date=course_in.start_date,
        end_date=course_in.end_date,
        prerequisite_course_id=prerequisite_course_id,
        teacher_id=current_teacher.id
    )
    db.add(new_course)
    db.commit()
    db.refresh(new_course)
    return new_course


# GET /courses/teacher/my-courses - courses owned by the logged-in teacher.
# UI→API: AnalyticsDashboard.tsx · rateBarClass() → courseService.getTeacherCourses
# UI→API: AppShell.tsx · handleClickOutside() → courseService.getTeacherCourses
# UI→API: AssistantPage.tsx · load() → courseService.getTeacherCourses
# UI→API: ContentStudioPage.tsx · load() → courseService.getTeacherCourses
@router.get("/teacher/my-courses", response_model=List[CourseResponse])
def get_teacher_courses(
    q: Optional[str] = Query(None, max_length=100, description="Search by name or code"),
    semester: Optional[str] = Query(None, max_length=50),
    status_filter: Optional[str] = Query(None, alias="status", max_length=30),
    limit: Optional[int] = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Retrieve courses created by the authenticated teacher. Optional search/semester/status filters and
    limit/offset; with none of them the full list is returned, as before."""
    query = db.query(Course).filter(Course.teacher_id == current_teacher.id)
    return _page(_filter_courses(query, q, semester, status_filter).order_by(Course.id.desc()), limit, offset)


# GET /courses/all - every course (any logged-in user).
# UI→API: AnalyticsDashboard.tsx · rateBarClass() → courseService.getAll
# UI→API: AssistantPage.tsx · load() → courseService.getAll
# UI→API: ContentStudioPage.tsx · load() → courseService.getAll
# UI→API: CourseCoordinatorDashboard.tsx · fetchCourses() → courseService.getAll
@router.get("/all", response_model=List[CourseResponse])
def get_all_courses(
    q: Optional[str] = Query(None, max_length=100, description="Search by name or code"),
    semester: Optional[str] = Query(None, max_length=50),
    status_filter: Optional[str] = Query(None, alias="status", max_length=30),
    limit: Optional[int] = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """Retrieve all courses (accessible by any logged in user). A dedicated Course/
    Program Coordinator account only gets the courses it is assigned to, so its
    dashboard doesn't list (or offer graph actions on) everyone else's courses."""
    courses = _filter_courses(db.query(Course), q, semester, status_filter).order_by(Course.id.desc()).all()
    is_coordinator = (
        current_user.role.lower() in ("course_coordinator", "program_coordinator")
        or current_user.is_course_coordinator
        or current_user.is_program_coordinator
    )
    if is_coordinator and current_user.role.lower() != "admin":
        # A coordinator who also teaches keeps their own sections alongside the assigned ones.
        courses = [
            c for c in courses
            if c.teacher_id == current_user.id or coordinator_covers_course(db, c, current_user)
        ]
    return courses[offset:offset + limit] if limit else courses[offset:]


# GET /courses/lookup/{code} - public, rate-limited preview of a course by enrollment code.
# UI→API: EnrollmentCodeForm.tsx · handleBlur() → courseService.lookupByCode
# UI→API: JoinCourse.tsx · (module level)() → courseService.lookupByCode
@router.get("/lookup/{enrollment_code}", response_model=CourseLookupResponse)
def lookup_course_by_code(
    enrollment_code: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """Read-only, no-side-effect, PUBLIC lookup (no auth) - used both by the student
    enrollment form and by the /join/:code landing page, which a logged-out visitor
    can land on straight from a shared join link before they've signed in. Only
    exposes name/code - nothing else."""
    client_ip = request.client.host if request.client else "unknown"
    enforce_rate_limit("course-lookup", client_ip, LOOKUP_RATE_LIMIT, LOOKUP_RATE_LIMIT_WINDOW_SECONDS)
    code = enrollment_code.strip().upper()
    course = db.query(Course).filter(Course.enrollment_code == code).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")
    return CourseLookupResponse(name=course.name, code=course.code)


# GET /courses/{id} - course details, only for users with access (teacher/enrolled/oversight).
# UI→API: CourseDetail.tsx · "Try Again" button (fetchData) → courseService.getDetails
# UI→API: CourseSchedule.tsx · load() → courseService.getDetails
# UI→API: KnowledgeGraph.tsx · loadGraphData() → courseService.getDetails
# UI→API: QuestionBank.tsx · load() → courseService.getDetails
@router.get("/{id}", response_model=CourseResponse)
def get_course_details(
    id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    course = db.query(Course).filter(Course.id == id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found"
        )
    assert_course_access(db, course, current_user)
    return course


# GET /courses/{id}/outline-template - a Word course-outline template in the HEC / NCEAC
# layout (CLOs with Bloom's level + PLO, weekly plan, assessment scheme), pre-filled with
# what is known about this course. Teachers and oversight roles only - not students.
# UI→API: CourseDetail.tsx · "Download template" button (handleDownloadOutlineTemplate) → courseService.downloadOutlineTemplate
@router.get("/{id}/outline-template")
def download_outline_template(
    id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    course = db.query(Course).filter(Course.id == id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    if current_user.role.lower() == "student":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Outline templates are for teaching staff.")
    assert_course_access(db, course, current_user)

    catalog = course.catalog_entry
    prerequisite = None
    if catalog and catalog.prerequisite:
        prerequisite = f"{catalog.prerequisite.code} - {catalog.prerequisite.name}"
    teacher = db.query(User).filter(User.id == course.teacher_id).first()
    docx_bytes = build_hec_outline_template(
        course_name=course.name,
        course_code=course.code,
        semester=course.semester,
        instructor=teacher.full_name if teacher else None,
        program_name=catalog.program.name if catalog and catalog.program else None,
        prerequisite=prerequisite,
    )
    safe_code = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (course.code or "Course"))
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{safe_code}_Course_Outline_Template.docx"'},
    )


# PUT /courses/{id} - the owning teacher edits their course; changing the catalog re-derives name/code/prerequisite.
# UI→API: CourseDetail.tsx · "Enroll" button (handleSaveEnrollment) → courseService.update
# UI→API: CourseDetail.tsx · "Join link" button (handleCopyJoinLink) → courseService.update
# UI→API: TeacherDashboard.tsx · "Overlapping avatar" button (handleSetThemeColor) → courseService.update
@router.put("/{id}", response_model=CourseResponse)
def update_course(
    id: int,
    course_in: CourseUpdate,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    course = db.query(Course).filter(Course.id == id, Course.teacher_id == current_teacher.id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found or you do not have permission to edit it"
        )

    update_data = course_in.model_dump(exclude_unset=True)

    if "catalog_id" in update_data:
        catalog_entry = _get_catalog_entry_or_404(db, update_data["catalog_id"])
        course.catalog_id = catalog_entry.id
        course.name = catalog_entry.name
        course.code = catalog_entry.code
        course.prerequisite_course_id = _derive_prerequisite_course_id(db, catalog_entry)
        update_data.pop("catalog_id")

    for field, value in update_data.items():
        setattr(course, field, value)

    db.commit()
    db.refresh(course)
    return course


# DELETE /courses/{id} - the owning teacher deletes the course and all dependent rows.
@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_course(
    id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    course = db.query(Course).filter(Course.id == id, Course.teacher_id == current_teacher.id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found or you do not have permission to delete it"
        )
    delete_course_cascade(db, course)
    return None


@router.post("/{id}/generate-code", response_model=CourseResponse)
def regenerate_enrollment_code(
    id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher)
):
    """Regenerate a new enrollment code for a course."""
    course = db.query(Course).filter(Course.id == id, Course.teacher_id == current_teacher.id).first()
    if not course:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found or you do not have permission to edit it"
        )

    course.enrollment_code = generate_unique_code(db)
    db.commit()
    db.refresh(course)
    return course


# --- Admin: full control over any course instance ---

# PUT /courses/admin/{id} - admin/coordinator update with scope checks; see docstring.
# UI→API: CourseCoordinatorDashboard.tsx · "Save" button (saveEdit) → courseCoordinatorService.updateCourse
# UI→API: ProgramCoordinatorDashboard.tsx · updateCoursePrerequisite() → programCoordinatorService.updateCourse
@router.put("/admin/{id}", response_model=CourseResponse)
def admin_update_course(
    id: int,
    course_in: AdminCourseUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_course_manager)
):
    """Shared course-info update endpoint for admin / program coordinator / course
    coordinator. Catalog reassignment and prerequisite mapping are Program Coordinator
    (or admin) duties only - a Course Coordinator may update everything else (status,
    dates, description, capacity) but is blocked from those two fields."""
    course = db.query(Course).filter(Course.id == id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")

    role = current_user.role.lower()

    # Scope check applies regardless of which fields are being changed - a
    # course/program coordinator (the role-based, scoped variant - see
    # auth/routes.py resolve_catalog_ids/resolve_program_ids) may only touch
    # courses/programs they're assigned to. A coordinator promoted via the
    # additive is_program_coordinator/is_course_coordinator flags instead (role
    # stays "teacher") has no scope restriction here, same as admin.
    # get_current_course_manager returns a raw User (shared across all roles/
    # authorities), so scope is resolved here rather than in the dependency itself.
    if role == "course_coordinator":
        catalog_ids = resolve_catalog_ids(db, current_user)
        if catalog_ids is not None and course.catalog_id not in catalog_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not assigned as this course's Course Coordinator."
            )
    elif role == "program_coordinator":
        program_ids = resolve_program_ids(db, current_user)
        program_id = course.catalog_entry.program_id if course.catalog_entry else None
        if program_ids is not None and program_id not in program_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not a coordinator for this course's program."
            )

    update_data = course_in.model_dump(exclude_unset=True)
    is_catalog_manager = role in ("admin", "program_coordinator") or current_user.is_program_coordinator

    if not is_catalog_manager and ("catalog_id" in update_data or "prerequisite_course_id" in update_data):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a Program Coordinator (or admin) may change a course's catalog entry or prerequisite mapping."
        )

    if "catalog_id" in update_data and update_data["catalog_id"] is not None:
        catalog_entry = _get_catalog_entry_or_404(db, update_data["catalog_id"])
        course.catalog_id = catalog_entry.id
        course.name = catalog_entry.name
        course.code = catalog_entry.code
        update_data.pop("catalog_id")

    if "prerequisite_course_id" in update_data and update_data["prerequisite_course_id"]:
        if update_data["prerequisite_course_id"] == course.id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A course cannot be its own prerequisite.")
        prereq = db.query(Course).filter(Course.id == update_data["prerequisite_course_id"]).first()
        if not prereq:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Specified prerequisite course does not exist.")

    for field, value in update_data.items():
        setattr(course, field, value)

    db.commit()
    db.refresh(course)
    return course


# DELETE /courses/admin/{id} - deletes any course inside the caller's program scope.
# UI→API: ProgramCoordinatorDashboard.tsx · "Delete" button (deleteCourse) → programCoordinatorService.deleteCourse
@router.delete("/admin/{id}", status_code=status.HTTP_204_NO_CONTENT)
def admin_delete_course(
    id: int,
    db: Session = Depends(get_db),
    scope: ProgramScope = Depends(get_current_program_coordinator)
):
    course = db.query(Course).filter(Course.id == id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    program_id = course.catalog_entry.program_id if course.catalog_entry else None
    _assert_program_in_scope(scope, program_id)
    delete_course_cascade(db, course)
    return None


# --- Program Coordinators assign/unassign Course Coordinators for their own courses ---

# Body for assigning a course coordinator: the target user's ID.
class CourseCoordinatorAssignRequest(BaseModel):
    user_id: int


# A coordinator listed for a catalog subject (id, name, email).
class CourseCoordinatorEntry(BaseModel):
    id: int
    full_name: str
    email: str

    class Config:
        from_attributes = True


# POST .../catalog/{id}/coordinator - assigns a course coordinator to a subject (see docstring).
# UI→API: AdminDashboard.tsx · handleCourseDropdownChange() → programCoordinatorService.assignCourseCoordinator
# UI→API: ProgramCoordinatorDashboard.tsx · raw() → programCoordinatorService.assignCourseCoordinator
@router.post("/admin/catalog/{catalog_id}/coordinator", status_code=status.HTTP_201_CREATED)
def assign_course_coordinator(
    catalog_id: int,
    payload: CourseCoordinatorAssignRequest,
    db: Session = Depends(get_db),
    scope: ProgramScope = Depends(get_current_program_coordinator)
):
    """A Program Coordinator (or admin) designates a Course Coordinator for a
    catalog SUBJECT under their own program(s) - not a specific running section,
    since the concept graph itself is shared per subject (see
    knowledge_graph/services.py) and a coordinator should be assignable before any
    section exists yet, not blocked on a teacher creating one first.

    A Course Coordinator is scoped to exactly one subject at a time, so assigning
    someone here REPLACES any subject(s) they previously coordinated rather than
    adding to them."""
    catalog_entry = _get_catalog_entry_or_404(db, catalog_id)
    _assert_program_in_scope(scope, catalog_entry.program_id)

    target_user = db.query(User).filter(User.id == payload.user_id).first()
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if not target_user.is_course_coordinator:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Grant this user Course Coordinator authority first (Manage Coordinator Authorities), then assign a subject.",
        )

    # One coordinator per subject: refuse if somebody else already holds it (they must be unassigned first).
    holder = db.query(User).join(CourseCoordinatorAssignment, CourseCoordinatorAssignment.user_id == User.id).filter(
        CourseCoordinatorAssignment.catalog_id == catalog_entry.id, User.id != target_user.id
    ).first()
    if holder:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{catalog_entry.name} already has a Course Coordinator ({holder.full_name}). Remove them first.",
        )

    # Replace this user's entire course-coordinator scope with just this subject,
    # so they always end up coordinating exactly one - same "drop all existing
    # assignment rows, then insert the new one" pattern as the legacy role-based
    # editor (auth/routes.py change_staff_role) uses.
    db.query(CourseCoordinatorAssignment).filter(
        CourseCoordinatorAssignment.user_id == target_user.id
    ).delete()
    db.add(CourseCoordinatorAssignment(user_id=target_user.id, catalog_id=catalog_entry.id))

    db.commit()
    return {"message": f"{target_user.full_name} assigned as Course Coordinator for {catalog_entry.name}."}


# DELETE .../catalog/{id}/coordinator/{user_id} - unassigns a coordinator from a subject.
# UI→API: AdminDashboard.tsx · handleCourseDropdownChange() → programCoordinatorService.removeCourseCoordinator
# UI→API: AdminDashboard.tsx · handleProgramDropdownChange() → programCoordinatorService.removeCourseCoordinator
# UI→API: ProgramCoordinatorDashboard.tsx · "Unassign" button (removeCourseCoordinator) → programCoordinatorService.removeCourseCoordinator
@router.delete("/admin/catalog/{catalog_id}/coordinator/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_course_coordinator(
    catalog_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    scope: ProgramScope = Depends(get_current_program_coordinator)
):
    catalog_entry = _get_catalog_entry_or_404(db, catalog_id)
    _assert_program_in_scope(scope, catalog_entry.program_id)

    assignment = db.query(CourseCoordinatorAssignment).filter(
        CourseCoordinatorAssignment.user_id == user_id,
        CourseCoordinatorAssignment.catalog_id == catalog_entry.id,
    ).first()
    if not assignment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course coordinator assignment not found")

    db.delete(assignment)
    db.commit()
    return None


# GET .../catalog/{id}/coordinators - lists coordinators assigned to a subject.
# UI→API: AdminDashboard.tsx · fetchRequests() → programCoordinatorService.listCourseCoordinators
# UI→API: ProgramCoordinatorDashboard.tsx · myCourses() → programCoordinatorService.listCourseCoordinators
# UI→API: ProgramCoordinatorDashboard.tsx · refreshCourseCoordinators() → programCoordinatorService.listCourseCoordinators
@router.get("/admin/catalog/{catalog_id}/coordinators", response_model=List[CourseCoordinatorEntry])
def list_course_coordinators(
    catalog_id: int,
    db: Session = Depends(get_db),
    scope: ProgramScope = Depends(get_current_program_coordinator)
):
    catalog_entry = _get_catalog_entry_or_404(db, catalog_id)
    _assert_program_in_scope(scope, catalog_entry.program_id)

    return (
        db.query(User)
        .join(CourseCoordinatorAssignment, CourseCoordinatorAssignment.user_id == User.id)
        .filter(CourseCoordinatorAssignment.catalog_id == catalog_entry.id)
        .all()
    )
