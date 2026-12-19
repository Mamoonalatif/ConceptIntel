"""AI generation of learning materials (flashcards, MCQs/quizzes, study guides)
from a single knowledge-graph concept - the Content Generation module. Reuses the
same OpenRouter client as concept extraction and assignment grading (see
app/content_processing/generation_service.py) rather than a third AI integration.

Correctness strategy: every generated item is validated against a strict Pydantic
schema (see schemas.py - e.g. an MCQ must have 2-5 options and a correct_index that
actually points at one of them) immediately after parsing. A structurally invalid response
is retried, never silently passed through - this is what "the result generated is
always correct" can actually mean for an LLM call: correct *shape*, guaranteed by
code, not by asking nicely. Factual/pedagogical correctness of content is then the
teacher's review-and-approve gate (GeneratedContent.status), the same safety net
already used for the concept graph and assignment grades.

GROUNDING
---------
Generation is grounded in the course's own uploaded material via RAG. Previously
these calls received nothing but a concept name and a one-line graph description,
so the model wrote from its own general knowledge - which is why generated content
could drift from what the course actually taught, use unfamiliar notation, or cover
material the course never introduced. Retrieved excerpts are now passed in and the
prompt instructs the model to prefer the course's own definitions, terminology and
notation. Retrieval failing or returning nothing is NOT fatal: generation degrades
to ungrounded rather than erroring, since a course may legitimately have no uploaded
material yet.

DIFFICULTY
----------
Difficulty is a real instruction, not a label. Each level changes what the model is
asked to produce - recall vs application vs synthesis - because tagging identical
content "Hard" would be worse than useless to a student.

Package layout (all names the old single-file module exposed are re-exported here):

  prompts.py       static prompt text and prompt fragments
  composition.py   system/user prompt assembly + CLO prompt helpers
  helpers.py       _client_or_raise, _call_and_validate
  generators.py    flashcards / mcq / study guide / assignment / refine assignment
  material.py      concept material generation and editing
"""
from app.content_processing.generation_service import (  # noqa: F401
    _get_client, openrouter_payment_error_message, _reasoning_extra_body,
)
from app.content_generation.schemas import (  # noqa: F401
    QUESTION_STYLES, FlashcardOut, MCQOut, StudyGuideOut, AssignmentDraftOut,
)
from app.core.difficulty import VALID_DIFFICULTIES, normalize_difficulty  # noqa: F401
from app.content_generation.service.prompts import (  # noqa: F401
    _DIFFICULTY_GUIDANCE, _SYSTEM_PROMPTS, _language_instruction, _SOURCE_TEXT_INSTRUCTION,
    _IMPORT_INSTRUCTION, _question_style_instruction, _OUTLINE_INSTRUCTION, _GROUNDING_INSTRUCTION,
)
from app.content_generation.service.composition import (  # noqa: F401
    _compose_system_prompt, _compose_user_content, _clo_block, _clo_line,
    _target_clo_instruction, _concept_clos_instruction,
)
from app.content_generation.service.helpers import _client_or_raise, _call_and_validate  # noqa: F401
from app.content_generation.service.generators import (  # noqa: F401
    generate_flashcards, generate_mcq, generate_study_guide, generate_assignment, generate_slides,
    refine_assignment_draft,
)
from app.content_generation.service.material import (  # noqa: F401
    generate_concept_material, edit_concept_material,
)
