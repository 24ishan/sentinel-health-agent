"""Scripted Phase 14 comparison. No clients, stores, model calls or external inputs."""

import json
from dataclasses import replace
from hashlib import sha256

from app.vector_db.registry_answer import (
    Abstention,
    EvidenceValidationError,
    RegistryAnswer,
)
from app.vector_db.registry_ingestion import EmbeddingIdentity, ProviderError
from app.vector_db.registry_query import RegistryQuery
from tests import answer_evaluation as answer
from tests import retrieval_evaluation as retrieval
from tests.evaluation_contract import CASES, COMPOSED_LIMIT, SCRIPT_VERSION, Mode
from tests.evaluation_trace import Stage, Trace, Verdict

# Canned observations for two runs of the same protocol. Integers are one-based
# positions in the supplied context, never frozen answer source numbers.
REFERENCE = {
    "Q1": ("D1 D2 D3", (1,)),
    "Q2": ("D2 D1 D6", (1,)),
    "Q3": ("D3 D5 D2", (1,)),
    "Q4": ("D4 D2 D1", (1,)),
    "Q5": ("D6 D5 D4", (2,)),
    "Q6": ("D6 D3 D2", (1,)),
    "Q7": ("D4 D3 D1", (1,)),
    "Q8": ("D4 D5 D1", (2,)),
    "Q9": ("D3 D1 D4", (1,)),
    "Q10": ("D2 D1 D3", (2,)),
    "Q11": ("D2 D5 D1", (1,)),
    "Q12": ("D6 D5 D1", (1,)),
    "Q13": ("D2 D5 D3", ()),
    "Q14": ("D6 D5 D1", (1, 2)),
    "Q15": ("D2 D3 D1", (1, 3)),
    "Q16": ("D1 D3 D5", ()),
    "Q17": ("D5 D6 D3", ()),
    "Q18": ("D4 D3 D1", ()),
}
CANDIDATE = REFERENCE | {
    "Q1": ("D2 D1 D3", (2,)),
    "Q3": ("D1 D5 D2", ()),
    "Q4": ("D4 D2 D1", "partial"),
    "Q6": ("", ()),
    "Q7": ("D4 D3 D1", "invalid"),
    "Q8": ("D5 D4 D1", (1,)),
    "Q9": ("D3 D1 D4", "timeout"),
    "Q10": ("D2 D1 D3", ()),
    "Q11": (None, ()),
    "Q12": ("D6 D5 D1", (2,)),
    "Q13": ("D3 D5 D2", (1,)),
    "Q14": ("D5 D1 D4", (2,)),
    "Q17": ("D5 D6 D3", (1,)),
}


def _source_key(hit):
    for key, chunk in answer.SOURCES.items():
        if (hit.document_id, hit.ordinal) == (chunk.document_id, chunk.ordinal):
            if replace(hit, cosine_distance=0.0) == chunk:
                return key
    raise ValueError("Unknown synthetic evidence")


class Script:
    """Route a one-hot query to a canned reader and select from actual payloads."""

    identity = EmbeddingIdentity(
        "synthetic", SCRIPT_VERSION, sha256(SCRIPT_VERSION.encode()).hexdigest(), 768
    )

    def __init__(self, trace, question, observation):
        self.trace = trace
        self.question = question
        self.labels, self.selection = observation
        self.hits = None
        self.ranking = None
        self.metrics = None

    async def embed(self, texts):
        (question,) = texts
        index = next(i for i, q in enumerate(retrieval.QUESTIONS) if q.text == question)
        vector = [0.0] * self.identity.dimension
        vector[index] = 1.0
        return [vector]

    async def search(self, vector, identity, limit):
        if (
            identity != self.identity
            or retrieval.QUESTIONS[vector.index(1.0)] != self.question
        ):
            raise ValueError("Unexpected scripted query")
        if self.labels is None:
            raise ProviderError("Scripted retrieval failure")
        chunks = {chunk.display_name: chunk for chunk in answer.SOURCES.values()}
        return tuple(chunks[label] for label in self.labels.split()[:limit])

    async def search_text(self, query, limit):
        with self.trace.stage(self.question.id, Stage.RETRIEVE) as span:
            reader = RegistryQuery(self, self, self.identity)
            self.hits = await reader.search_text(query, limit)
            self.ranking = tuple(
                (answer.SOURCES[_source_key(hit)].display_name, hit.ordinal)
                for hit in self.hits
            )
            self.metrics = retrieval.score(self.question.relevant, self.ranking)
            if not self.hits:
                self.trace.empty_retrieval(span)
            return self.hits

    async def generate(self, instructions, payload):
        with self.trace.stage(self.question.id, Stage.GENERATE):
            sources = json.loads(payload)["sources"]
            if self.selection == "timeout":
                raise TimeoutError
            if self.selection in ("partial", "invalid"):
                quote = "CSV" if self.selection == "partial" else "not in the source"
                evidence = [{"source_id": sources[0]["source_id"], "quote": quote}]
            else:
                evidence = [
                    {
                        "source_id": sources[n - 1]["source_id"],
                        "quote": sources[n - 1]["content"],
                    }
                    for n in self.selection
                ]
            return json.dumps(
                {"status": "answer" if evidence else "abstain", "evidence": evidence}
            )


def _score(case, hits, result):
    # Re-key only after resolving the actual ordered hit. The frozen scorer
    # then rechecks every citation's metadata, offsets and quote independently.
    slots = {f"E{position}": _source_key(hit) for position, hit in enumerate(hits, 1)}
    if result is None:
        scored = {"status": "invalid"}
    elif isinstance(result, Abstention) and result.reason == "empty_retrieval":
        if hits:
            raise ValueError("Inconsistent empty retrieval")
        scored = {"status": "empty_retrieval"}
    else:
        if not isinstance(result, Abstention):
            if any(c.source_id not in slots for c in result.evidence):
                raise ValueError("Citation outside returned context")
            result = replace(
                result,
                evidence=tuple(
                    replace(c, source_id=slots[c.source_id]) for c in result.evidence
                ),
            )
        scored = answer.score(case.id, result)

    status = scored["status"]
    citations = scored.get("citations", ())
    relevant = sum(c["source_correct"] for c in citations)
    available = set(slots.values())
    causes = []
    if any(key not in available for key, _ in case.required):
        causes.append("missing_evidence")
    if status == "invalid":
        causes.append("invalid_output")
    elif (
        relevant < len(citations)
        or any(key in available for key, _ in scored.get("missing", ()))
        or (status == "false_abstention" and not causes)
    ):
        causes.append("generation")
    if status != case.expected_answer and not causes:
        causes.append("indeterminate")
    return dict(
        status=status,
        covered=scored.get("covered", 0),
        verified=len(citations),
        relevant=relevant,
        causes=causes,
    )


async def run(*, reference=False):
    """Execute only the two local scripts. Unexpected harness errors abort."""
    script = REFERENCE if reference else CANDIDATE
    trace = Trace(Mode.COMPOSED)
    rows = {}
    for case, question in zip(CASES, retrieval.QUESTIONS, strict=True):
        deps = Script(trace, question, script[case.id])
        service = RegistryAnswer(deps, deps.generate)
        try:
            try:
                result = await service.answer(question.text, limit=COMPOSED_LIMIT)
            except EvidenceValidationError:
                result = None
        except (ProviderError, TimeoutError):
            causes = ["operational"]
            if deps.metrics is not None and deps.metrics["recall@3"] < 1:
                causes.append("missing_evidence")
            quality = dict(
                status="operational_failure",
                covered=None,
                verified=None,
                relevant=None,
                causes=causes,
            )
        else:
            with trace.stage(case.id, Stage.SCORE) as span:
                quality = _score(case, deps.hits, result)
                trace.verdict(
                    span,
                    Verdict.CORRECT
                    if quality["status"] == case.expected_answer
                    else Verdict.INCORRECT,
                )
        rows[case.id] = dict(
            category=case.category,
            stages={},
            required=len(case.required),
            ranking=None
            if deps.ranking is None
            else [label for label, _ in deps.ranking],
            retrieval=deps.metrics,
            **quality,
        )
    trace.close()
    for record in trace.records:
        span = record.span
        rows[span.case_id]["stages"][span.stage.name] = dict(
            stage_id=str(span.stage_id),
            exit=record.exit.name,
            elapsed_ns=record.elapsed_ns,
            verdict=record.verdict.name if record.verdict is not None else None,
        )
    return trace, rows
