from types import SimpleNamespace

from app.outcomes import change_requests as cr


def user(role="teacher", course=False, program=False):
    return SimpleNamespace(id=1, role=role, is_course_coordinator=course, is_program_coordinator=program)


def test_teacher_cannot_change_outcomes_directly(monkeypatch):
    t = user()
    assert not cr.can_manage_catalog(None, t, 22)
    assert not cr.can_manage_plo(None, t, 4)
    assert not cr.can_manage_request(None, t, SimpleNamespace(kind="ga", catalog_id=22, program_id=None))


def test_course_coordinator_owns_only_their_subjects(monkeypatch):
    monkeypatch.setattr(cr, "resolve_catalog_ids", lambda db, u: {22})
    c = user("course_coordinator")
    assert cr.can_manage_catalog(None, c, 22)
    assert not cr.can_manage_catalog(None, c, 23)
    # a PLO belongs to the program, so a course coordinator can only ask for a change to it
    assert not cr.can_manage_request(None, c, SimpleNamespace(kind="plo", catalog_id=22, program_id=4))


def test_program_coordinator_and_admin(monkeypatch):
    monkeypatch.setattr(cr, "resolve_program_ids", lambda db, u: {4})
    p = user("program_coordinator")
    assert cr.can_manage_plo(None, p, 4) and not cr.can_manage_plo(None, p, 5)
    assert not cr.can_manage_request(None, p, SimpleNamespace(kind="ga", catalog_id=None, program_id=None))
    a = user("admin")
    assert cr.can_manage_request(None, a, SimpleNamespace(kind="ga", catalog_id=None, program_id=None))
    assert cr.can_manage_catalog(None, a, 99)
