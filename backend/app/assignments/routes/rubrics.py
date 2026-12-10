"""AI-drafted and teacher-edited grading rubrics for an assignment.

Endpoints (all under the /courses prefix):
- POST   /{course_id}/assignments/{assignment_id}/rubric/generate - AI-draft a rubric (saved as Draft)
- GET    /{course_id}/assignments/{assignment_id}/rubric          - fetch the rubric (404 if none)
- PUT    /{course_id}/assignments/{assignment_id}/rubric          - teacher saves/publishes the rubric (full replace)
- DELETE /{course_id}/assignments/{assignment_id}/rubric          - teacher deletes the rubric
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.courses.access import get_course_or_404 as _get_course_or_404, assert_course_access
from app.database.connection import get_db
from app.database.models import User, Rubric, RubricCriterion, RubricLevel, CLO
from app.assignments.schemas import RubricSaveRequest, RubricOut, RubricCriterionOut, RubricLevelOut
from app.auth.routes import get_current_user, get_current_teacher
from app.assignments import rubric_service
from app.assignments.routes._common import (
    RUBRIC_SUM_TOLERANCE, _get_owned_assignment, _catalog_concepts, _retrieve_course_material,
)

router = APIRouter()


def _rubric_to_out(rubric: Rubric, db: Session) -> RubricOut:
    """Convert a Rubric row to RubricOut, resolving each criterion's CLO code and summing points."""
    clo_codes = {c.id: c.code for c in db.query(CLO).filter(
        CLO.id.in_([c.clo_id for c in rubric.criteria if c.clo_id])
    ).all()} if rubric.criteria else {}
    criteria = [
        RubricCriterionOut(
            id=c.id, title=c.title, description=c.description, max_points=c.max_points,
            clo_id=c.clo_id, clo_code=clo_codes.get(c.clo_id), order_index=c.order_index,
            levels=[RubricLevelOut.model_validate(lv) for lv in c.levels],
        )
        for c in rubric.criteria
    ]
    return RubricOut(
        id=rubric.id, assignment_id=rubric.assignment_id, status=rubric.status,
        criteria=criteria, total_points=sum(c.max_points for c in criteria),
        created_at=rubric.created_at, updated_at=rubric.updated_at,
    )


# UI→API: Assignments.tsx · "Generating" button (handleGenerateRubric) → assignmentService.generateRubric
@router.post("/{course_id}/assignments/{assignment_id}/rubric/generate", response_model=RubricOut, status_code=status.HTTP_201_CREATED)
def generate_rubric(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """AI-drafts a rubric from the assignment brief, the course's concepts/CLOs, and
    retrieved course material - saved immediately as a "Draft" rubric so the
    teacher can review/edit real criterion rows (see PUT below) rather than a
    throwaway preview object with no ids to edit against. Calling this again on an
    assignment that already has a rubric REPLACES its criteria with a fresh draft -
    the previous ones are gone, same as regenerating any other AI draft in this app."""
    course = _get_course_or_404(db, course_id)
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)

    concepts = _catalog_concepts(course)
    clos: list[dict] = []
    if course.catalog_id:
        clos = [
            {"code": c.code, "title": c.title}
            for c in db.query(CLO).filter(CLO.catalog_id == course.catalog_id).order_by(CLO.code.asc()).all()
        ]

    course_material = _retrieve_course_material(
        db, course.id, assignment, f"while drafting rubric for assignment {assignment.id}")

    try:
        draft = rubric_service.generate_rubric_draft(
            assignment.title, assignment.description, float(assignment.points or 100),
            concepts, clos, course_material=course_material,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))

    clo_by_code = {c.code: c.id for c in db.query(CLO).filter(CLO.catalog_id == course.catalog_id).all()} if course.catalog_id else {}

    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id).first()
    if rubric:
        rubric.criteria.clear()
        rubric.status = "Draft"
    else:
        rubric = Rubric(assignment_id=assignment_id, created_by_id=current_teacher.id, status="Draft")
        db.add(rubric)
    db.flush()

    for i, c in enumerate(draft["criteria"]):
        criterion = RubricCriterion(
            rubric_id=rubric.id, title=c["title"], description=c.get("description"),
            max_points=c["max_points"], clo_id=clo_by_code.get(c.get("clo_code")), order_index=i,
        )
        db.add(criterion)
        db.flush()  # populate criterion.id before its levels reference it
        levels = c.get("levels") or []
        for j, lv in enumerate(levels):
            # rubric_service returns levels best-to-worst (index 0 = best), but
            # RubricLevel.order_index sorts DESCENDING ("highest order_index
            # first" per its own docstring) - so the best level needs the
            # HIGHEST order_index, not 0.
            db.add(RubricLevel(
                criterion_id=criterion.id, label=lv["label"], points=lv["points"],
                description=lv.get("description"), order_index=len(levels) - 1 - j,
            ))
    db.commit()
    db.refresh(rubric)
    return _rubric_to_out(rubric, db)


# UI→API: Assignments.tsx · "OpenId" button (toggleRubric) → assignmentService.getRubric
@router.get("/{course_id}/assignments/{assignment_id}/rubric", response_model=RubricOut)
def get_rubric(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the assignment's rubric (404 if none) to anyone with course access."""
    course = _get_course_or_404(db, course_id)
    assert_course_access(db, course, current_user)
    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id).first()
    if not rubric:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This assignment has no rubric yet.")
    return _rubric_to_out(rubric, db)


# UI→API: Assignments.tsx · "Saving" button (saveDraftRubric) → assignmentService.saveRubric
@router.put("/{course_id}/assignments/{assignment_id}/rubric", response_model=RubricOut)
def save_rubric(
    course_id: int,
    assignment_id: int,
    payload: RubricSaveRequest,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher's edited/approved rubric - full replace of criteria, same "review,
    edit, and approve every AI output" pattern used elsewhere in this app. Once
    status='Published' (the default), grading (see POST .../grade below) uses this
    rubric for every student's submission in the class. Publishing enforces that
    criteria sum to the assignment's point value (a Draft may be mid-edit and
    not sum yet - only Published is actually used to grade)."""
    assignment = _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    if not payload.criteria:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A rubric needs at least one criterion.")

    if payload.status == "Published" and assignment.points is not None:
        criteria_total = sum(max(0.0, c.max_points) for c in payload.criteria)
        if abs(criteria_total - assignment.points) > RUBRIC_SUM_TOLERANCE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Rubric criteria sum to {criteria_total:g} points, but this assignment is worth "
                    f"{assignment.points} points. Adjust the criteria (or the assignment's point value) "
                    f"so they match before publishing - save as a Draft if you're still editing."
                ),
            )

    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id).first()
    if rubric:
        rubric.criteria.clear()
        rubric.status = payload.status
    else:
        rubric = Rubric(assignment_id=assignment_id, created_by_id=current_teacher.id, status=payload.status)
        db.add(rubric)
    db.flush()

    for i, c in enumerate(payload.criteria):
        max_points = max(0.0, c.max_points)
        criterion = RubricCriterion(
            rubric_id=rubric.id, title=c.title, description=c.description,
            max_points=max_points, clo_id=c.clo_id, order_index=i,
        )
        db.add(criterion)
        db.flush()  # populate criterion.id before its levels reference it
        # Clamp into [0, max_points] the same way the AI draft path does - a
        # teacher hand-editing a level's points shouldn't be able to detach it
        # from its own criterion's max_points.
        levels = c.levels or []
        for j, lv in enumerate(levels):
            db.add(RubricLevel(
                criterion_id=criterion.id, label=lv.label,
                points=max(0.0, min(max_points, lv.points)),
                description=lv.description, order_index=len(levels) - 1 - j,
            ))
    db.commit()
    db.refresh(rubric)
    return _rubric_to_out(rubric, db)


@router.delete("/{course_id}/assignments/{assignment_id}/rubric", status_code=status.HTTP_204_NO_CONTENT)
def delete_rubric(
    course_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    current_teacher: User = Depends(get_current_teacher),
):
    """Teacher deletes the assignment's rubric if one exists."""
    _get_owned_assignment(db, course_id, assignment_id, current_teacher.id)
    rubric = db.query(Rubric).filter(Rubric.assignment_id == assignment_id).first()
    if rubric:
        db.delete(rubric)
        db.commit()
    return None
