"""Graph revision workflow: AI-extracted concepts are diffed against the live graph (diff.py),
reviewed by a teacher and approved by a coordinator before being merged into Neo4j (revisions.py).
Manual graph edits follow the same propose -> coordinator-decision path (edit_proposals.py).
Nothing reaches Neo4j without approval. serializers.py turns DB rows into response dicts.

Everything callers used as `revision_service.<name>` is re-exported here."""
from app.knowledge_graph.revision_service.diff import (  # noqa: F401
    _semantic_text, _semantic_dedup, compute_diff,
)
from app.knowledge_graph.revision_service.revisions import (  # noqa: F401
    create_revision, teacher_review, coordinator_decide, merge_diff_into_graph,
)
from app.knowledge_graph.revision_service.edit_proposals import (  # noqa: F401
    propose_edit, _apply_edit_operation, decide_edit_proposal,
)
from app.knowledge_graph.revision_service.serializers import (  # noqa: F401
    serialize_edit_proposal, serialize_revision,
)
