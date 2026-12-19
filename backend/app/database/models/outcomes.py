"""Curriculum and outcome-based education: graduate attributes, PLOs, CLOs, their mappings and attainment records."""
from sqlalchemy import Column, Integer, String, Float, ForeignKey, DateTime, Text, UniqueConstraint, func
from sqlalchemy.orm import relationship
from app.database.connection import Base

class GraduateAttribute(Base):
    """A fixed, institution-wide Graduate Attribute (GA) - the top of the outcome
    chain in an Outcome-Based Education (OBE) model: Concept -> CLO -> PLO -> GA.
    Global (not scoped to a Program), mirroring how accreditation bodies (e.g. PEC's
    12 GAs for engineering) define a single shared list every program's PLOs map
    into. Mirrored into Neo4j as a `GA` node (see app/outcomes/services.py) so the
    knowledge graph can render/traverse the full outcome chain, not just Concepts."""
    __tablename__ = "graduate_attributes"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String, nullable=False, unique=True)  # e.g. "GA1"
    title = Column(String, nullable=False)  # e.g. "Engineering Knowledge"
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

class PLO(Base):
    """A Program Learning Outcome, scoped to one Program - what a graduate of that
    program should be able to do. Maps up to one or more GraduateAttributes
    (PLOGAMap) and down to one or more CLOs (CLOPLOMap)."""
    __tablename__ = "plos"
    __table_args__ = (
        UniqueConstraint("program_id", "code", name="uq_plo_program_code"),
    )

    id = Column(Integer, primary_key=True, index=True)
    program_id = Column(Integer, ForeignKey("programs.id"), nullable=False, index=True)
    code = Column(String, nullable=False)  # e.g. "PLO1", scoped unique per program
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    program = relationship("Program")

class PLOGAMap(Base):
    """M2M: which GraduateAttribute(s) a PLO maps up to."""
    __tablename__ = "plo_ga_map"
    __table_args__ = (
        UniqueConstraint("plo_id", "ga_id", name="uq_plo_ga_map"),
    )

    id = Column(Integer, primary_key=True, index=True)
    plo_id = Column(Integer, ForeignKey("plos.id"), nullable=False, index=True)
    ga_id = Column(Integer, ForeignKey("graduate_attributes.id"), nullable=False, index=True)

    plo = relationship("PLO")
    ga = relationship("GraduateAttribute")

class CLO(Base):
    """A Course Learning Outcome, scoped to a CourseCatalog subject (shared across
    every section/teacher teaching that catalog entry, same scoping as the concept
    graph itself - see Neo4jService's catalog_id-keyed Concept nodes). Maps up to
    one or more PLOs (CLOPLOMap) and links down to the concepts that address it
    (ConceptCLOMap) and to the rubric criteria that assess it (RubricCriterion.clo_id)."""
    __tablename__ = "clos"
    __table_args__ = (
        UniqueConstraint("catalog_id", "code", name="uq_clo_catalog_code"),
    )

    id = Column(Integer, primary_key=True, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), nullable=False, index=True)
    code = Column(String, nullable=False)  # e.g. "CLO1", scoped unique per catalog subject
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    created_at = Column(DateTime, server_default=func.now())

    catalog_entry = relationship("CourseCatalog")

class CLOPLOMap(Base):
    """M2M: which PLO(s) a CLO maps up to."""
    __tablename__ = "clo_plo_map"
    __table_args__ = (
        UniqueConstraint("clo_id", "plo_id", name="uq_clo_plo_map"),
    )

    id = Column(Integer, primary_key=True, index=True)
    clo_id = Column(Integer, ForeignKey("clos.id"), nullable=False, index=True)
    plo_id = Column(Integer, ForeignKey("plos.id"), nullable=False, index=True)

    clo = relationship("CLO")
    plo = relationship("PLO")

class ConceptCLOMap(Base):
    """Links one knowledge-graph Concept to one CLO. Concepts live in Neo4j, not as a
    SQL table (same convention as ConceptMastery/GeneratedContent), so concept_node_id
    is the deterministic string id (see knowledge_graph/services.py build_node_id),
    not a foreign key. This is the Postgres source of truth; app/outcomes/services.py
    mirrors it into Neo4j as an (Concept)-[:ADDRESSES]->(CLO) relationship so the
    graph itself can be queried/visualized with the full Concept -> CLO -> PLO -> GA
    chain, not just prerequisites."""
    __tablename__ = "concept_clo_map"
    __table_args__ = (
        UniqueConstraint("catalog_id", "concept_node_id", "clo_id", name="uq_concept_clo_map"),
    )

    id = Column(Integer, primary_key=True, index=True)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), nullable=False, index=True)
    concept_node_id = Column(String, nullable=False, index=True)
    concept_name = Column(String, nullable=False)
    clo_id = Column(Integer, ForeignKey("clos.id"), nullable=False, index=True)
    created_at = Column(DateTime, server_default=func.now())

    clo = relationship("CLO")

class CLOAttainment(Base):
    """Per-student, per-CLO running attainment score (0-100) - the CLO-level mirror
    of ConceptMastery, fed by rubric-criterion scores at grading time (see
    app/assignments/routes.py grade_submission). Read by Analytics/Program
    Coordinator views to report CLO/PLO/GA attainment, not just concept mastery."""
    __tablename__ = "clo_attainment"
    __table_args__ = (
        UniqueConstraint("student_id", "course_id", "clo_id", name="uq_student_course_clo_attainment"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    clo_id = Column(Integer, ForeignKey("clos.id"), nullable=False, index=True)
    attainment_score = Column(Float, default=0.0, nullable=False)
    evidence_count = Column(Integer, default=0, nullable=False)
    last_updated = Column(DateTime, server_default=func.now(), onupdate=func.now())

    student = relationship("User")
    course = relationship("Course")
    clo = relationship("CLO")

class CLOAttainmentEvidence(Base):
    """Audit trail behind CLOAttainment - one row per rubric-criterion score that
    fed it, mirroring MasteryEvidence's role for ConceptMastery."""
    __tablename__ = "clo_attainment_evidence"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    clo_id = Column(Integer, ForeignKey("clos.id"), nullable=False, index=True)
    source_type = Column(String, nullable=False)  # "assignment"
    source_id = Column(Integer, nullable=False)  # AssignmentSubmission.id
    score = Column(Float, nullable=False)  # 0-100 for this one criterion
    created_at = Column(DateTime, server_default=func.now(), index=True)

class PLOAttainment(Base):
    """Per-student, per-PLO attainment score (0-100) - the other half of the
    Concept -> CLO -> PLO -> GA chain that CLOAttainment never rolled up into.
    CLOPLOMap already records WHICH PLOs a CLO supports (used for tagging), but
    nothing computed a student's actual PLO-level score from it until this table -
    see app/outcomes/services.py recompute_plo_attainment, called from
    app/assignments/routes.py grade_submission right after CLOAttainment updates.

    A PLO is program-level (not course-scoped, unlike CLOAttainment) since a
    program's PLOs are meant to be demonstrated across the whole degree, not one
    course - so this is simply keyed by student + plo, not + course_id too."""
    __tablename__ = "plo_attainment"
    __table_args__ = (
        UniqueConstraint("student_id", "plo_id", name="uq_student_plo_attainment"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    plo_id = Column(Integer, ForeignKey("plos.id"), nullable=False, index=True)
    attainment_score = Column(Float, default=0.0, nullable=False)
    # How many of the PLO's own mapped CLOs currently have any evidence at all -
    # not a running count of writes like CLOAttainment.evidence_count, since this
    # score is recomputed as an average over CLOAttainment rows each time, not
    # accumulated incrementally.
    evidence_count = Column(Integer, default=0, nullable=False)
    last_updated = Column(DateTime, server_default=func.now(), onupdate=func.now())

    student = relationship("User")
    plo = relationship("PLO")


class OutcomeChangeRequest(Base):
    """A proposed change to a CLO, PLO or GA. A teacher's edit is stored here as "pending" and only applied when the
    person who owns that outcome approves it (course coordinator for a CLO, program coordinator or admin for a PLO,
    admin for a GA). Someone who already owns it has the change applied straight away and it is recorded as approved."""
    __tablename__ = "outcome_change_requests"

    id = Column(Integer, primary_key=True, index=True)
    kind = Column(String, nullable=False)  # clo | plo | ga
    action = Column(String, nullable=False)  # create | update | delete | set_plos
    target_id = Column(Integer, nullable=True)  # id of the CLO/PLO/GA being changed (none for create)
    catalog_id = Column(Integer, ForeignKey("course_catalog.id"), nullable=True, index=True)  # subject it was asked from
    program_id = Column(Integer, nullable=True)  # program of the PLO, for permission checks
    payload = Column(Text, nullable=False, default="{}")  # JSON of the new values
    summary = Column(String, nullable=False, default="")
    requested_by_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    status = Column(String, nullable=False, default="pending", index=True)  # pending | approved | rejected
    decided_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    decision_note = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
