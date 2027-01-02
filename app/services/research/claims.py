"""Claims: what the report may say, synthesized only from accepted evidence ids."""

from __future__ import annotations

import re
from collections import defaultdict

from pydantic import BaseModel, ConfigDict, Field

from app.services.research.capability import items_per_call
from app.services.research.llm_json import (
    STAGE_FAILURES,
    LLMBudget,
    LLMFactory,
    call_json,
)
from app.services.research.textutil import (
    asked_ways,
    compact,
    jaccard,
    normalize_ws,
    says_what_to_do,
    split_sentences,
    stem_set,
    token_set,
)
from app.services.research.types import (
    Basis,
    Claim,
    ClaimFit,
    ClaimType,
    ComparisonDimension,
    EvidenceItem,
    Importance,
    Polarity,
    ResearchPlan,
    ResearchTrace,
    Strength,
    Sufficiency,
    Support,
    TargetState,
    Tier,
)

#: Evidence per synthesis call on a capable model; a smaller model gets fewer.
MAX_EVIDENCE_PER_CALL = 40
#: Output one claim costs: a sentence, its ids and its scope.
CLAIM_OUTPUT_TOKENS = 120
#: Output a synthesis answer needs besides its claims: its JSON frame and any conflicts.
CLAIM_OVERHEAD_TOKENS = 300
MAX_EVIDENCE_PER_CELL = 6

CLAIM_INSTRUCTIONS = """\
Build the claims a research report may make, using only the accepted evidence in the INPUT.

- Every claim cites evidence_ids from the INPUT that together state it. Use no outside knowledge.
- claim_type: fact, comparison (how two or more entities differ or are alike on the same
  aspect), tradeoff (a gain on one aspect comes with a cost on another), mechanism (how
  something works), limitation, negative (something is not the case), recommendation, or
  uncertainty. A statement about two or more entities on the same aspect is a comparison.
- A comparison needs evidence about every compared entity on the same aspect, or evidence
  that compares them directly. When evidence covers only some entities, state facts about
  those entities instead.
- For a comparative question where evidence covers every compared entity on the same
  aspect, also write the comparison or tradeoff that the evidence supports.
- A negative claim needs evidence that explicitly says so. Never turn missing evidence into
  a negative.
- When evidence items disagree, do not pick a side: write an uncertainty claim that
  describes the disagreement, cite both sides, and list them under conflicts.
- Recommendations only when the task asks for a decision. Make them conditional on a user
  priority or constraint (put it in condition), list supporting_claim_ids, and never name an
  overall winner when evidence about the options is incomplete or one-sided.
- Keep each claim within the strength of its evidence; partial support means a hedged claim.
- Say only what the cited excerpts themselves say. Never carry a subject, treatment, product,
  population, condition or qualifier over from the question into a claim when the excerpts
  do not state it: evidence that does not say what it is about cannot answer the question.
- State each fact once: when several evidence items say the same thing, write one claim
  citing all of them.
- Evidence limited to different scopes (a place, population, version or condition) does
  not merge into one general claim: write separate claims and name each stated scope.
- Cover every question that has evidence: write at least one claim for each question whose
  evidence_ids support one, and as many distinct claims as the evidence genuinely
  supports. A simple question may need one; a rich one may need several. Merge evidence
  that says the same thing into a single claim rather than restating it.
- question_id is the question the claim answers (null only for recommendations drawing on
  several questions). entity_ids are the entities the claim is about.
- Write plain sentences without citation markers.

Output: {"claims": [{"id", "text", "claim_type", "polarity", "question_id", "entity_ids",
"evidence_ids", "supporting_claim_ids", "condition"}], "conflicts": [{"evidence_ids": [...],
"detail": "..."}]}
"""


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)


class _DraftClaim(_Lenient):
    id: str = ""
    text: str = ""
    claim_type: str = "fact"
    polarity: str = "affirms"
    question_id: str | None = None
    entity_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    supporting_claim_ids: list[str] = Field(default_factory=list)
    condition: str | None = None


class _DraftConflict(_Lenient):
    evidence_ids: list[str] = Field(default_factory=list)
    detail: str = ""


class _ClaimOutput(_Lenient):
    claims: list[_DraftClaim] = Field(default_factory=list)
    conflicts: list[_DraftConflict] = Field(default_factory=list)


_FIT_RANK = {ClaimFit.ESTABLISHES: 0, ClaimFit.SUPPORTS: 1, ClaimFit.CONTEXT: 2, None: 3}
_SUPPORT_RANK = {Support.DIRECT: 0, Support.PARTIAL: 1, Support.NONE: 2}


def build_claims(
    plan: ResearchPlan,
    evidence: list[EvidenceItem],
    states: dict[str, TargetState] | None,
    *,
    llm_factory: LLMFactory,
    llm_budget: LLMBudget,
    trace: ResearchTrace,
) -> tuple[list[Claim], list[tuple[str, str]]]:
    accepted = [
        item
        for item in evidence
        if item.status == "accepted"
        and item.duplicate_of is None
        and item.claim_fit != ClaimFit.INSUFFICIENT
    ]
    if not accepted:
        return [], []
    selected = _select_evidence(plan, accepted)
    batches = _batches(plan, selected, llm_budget)
    drafts: list[_DraftClaim] = []
    conflict_links: list[tuple[str, str]] = []
    for batch in batches:
        payload = {
            "query": plan.query,
            "task_type": plan.understanding.task_type.value,
            "answer_shape": plan.understanding.answer_shape,
            "entities": [
                {"id": e.id, "name": e.name, "type": e.type} for e in plan.understanding.entities
            ],
            "constraints": [c.model_dump() for c in plan.understanding.constraints],
            "decision_criteria": [c.model_dump() for c in plan.understanding.decision_criteria],
            "dimensions": [{"id": d.id, "name": d.name} for d in plan.decomposition.dimensions],
            "questions": [
                {
                    "id": t.id,
                    "text": t.text,
                    "dimension_id": t.dimension_id,
                    "form": t.form.value,
                    "importance": t.tier.value,
                    "entity_ids": t.subject_ids,
                    "scope": t.scope_note,
                    "evidence_ids": [item.id for item in batch if item.question_id == t.id],
                }
                for t in plan.targets
            ],
            "coverage": [
                {
                    "question_id": state.target_id,
                    "sufficiency": state.sufficiency.value,
                    "basis": state.basis.value,
                }
                for state in (states or {}).values()
            ],
            "evidence": [_evidence_payload(item) for item in batch],
        }
        try:
            output = call_json(
                llm_factory,
                stage="claim_synthesis",
                instructions=CLAIM_INSTRUCTIONS,
                payload=payload,
                schema=_ClaimOutput,
                budget=llm_budget,
                # Room for this batch's claims, as the batching above counted it. Asking for
                # far more let a small CPU model write for 20+ minutes in one call; an answer cut
                # short keeps its complete claims, and evidence it left out gets extractive ones.
                num_predict=min(6000, CLAIM_OVERHEAD_TOKENS + len(batch) * CLAIM_OUTPUT_TOKENS),
                notes=trace.errors,
                reserved=True,
            )
        except STAGE_FAILURES as exc:
            trace.errors.append(f"claim synthesis batch skipped: {exc}")
            continue
        drafts.extend(output.claims)
        for conflict in output.conflicts:
            ids = [item for item in conflict.evidence_ids if isinstance(item, str)]
            conflict_links.extend(zip(ids, ids[1:], strict=False))
    claims = _normalize(plan, drafts)
    extractive = extractive_claims(plan, selected, claims)
    if extractive:
        trace.errors.append(
            f"{len(extractive)} finding(s) were written from their excerpts' own words, "
            "because no usable model answer covered that evidence"
        )
    return [*claims, *extractive], conflict_links


#: Findings code may write per (question, entities) from the excerpts' own words.
MAX_EXTRACTIVE_PER_CELL = 3


#: Longest finding code writes from an excerpt, in characters.
EXTRACTIVE_CHARS = 320
_FOOTNOTE = re.compile(r"\s*\[\s*(?:\d+|citation needed|[a-z])\s*\]", re.IGNORECASE)


#: Sentences of an excerpt that are not findings: the writer's own taste ("Personally, I
#: prefer Black Ops' story.") or an instruction to the reader ("Do not compare 33 with 30.").
_ASIDE = re.compile(
    r"^[\"'(]*(?:personally\b|in my (?:opinion|view|experience)\b|imo\b|"
    r"i (?:personally |really |still )?(?:think|feel|believe|prefer|love|like|hate|recommend|"
    r"would|'d)\b|i'd\b|"
    r"(?P<order>do not|don't|please|remember|make sure|ignore)\b)",
    re.IGNORECASE,
)
#: As long as evidence keeps of a claim or an excerpt: what ends there was cut off.
_CUT_AT = (400, 600)


def _readable(text: str, *, tips: bool = False) -> str:
    """An excerpt as a finding: footnote markers and asides out, whole sentences, never cut
    mid-word. Of ``tips`` only what tells somebody to do something is kept, if any does:
    "make sure the filters are clean" is the answer then, and no aside."""
    cut = len(text or "") in _CUT_AT and not (text or "").rstrip().endswith((".", "!", "?"))
    text = normalize_ws(_FOOTNOTE.sub("", text or ""))
    sentences = split_sentences(text)
    if cut and len(sentences) > 1:
        sentences = sentences[:-1]
    sentences = [s for s in sentences if not (said := _ASIDE.match(s)) or (tips and said["order"])]
    if tips:
        sentences = [s for s in sentences if says_what_to_do(s)] or sentences
    text = " ".join(sentences)
    if len(text) <= EXTRACTIVE_CHARS:
        return text
    kept = ""
    for sentence in sentences:
        if kept and len(kept) + 1 + len(sentence) > EXTRACTIVE_CHARS:
            break
        kept = f"{kept} {sentence}".strip()
    if len(kept) > EXTRACTIVE_CHARS:
        kept = kept[:EXTRACTIVE_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return kept


#: Words that say subjects are compared without saying how they compare.
_COMPARING = frozenset(
    stem_set(
        "differ differs different difference differences similar similarity similarities alike "
        "same both compare compared comparison versus unlike between each other main key "
        "significant major various several many way ways aspect aspects terms"
    )
)


def _generic_words(plan: ResearchPlan) -> frozenset[str]:
    """Words a finding can use without saying anything specific: the query's own, its
    subjects' names and words that only announce a comparison."""
    names = " ".join(name for e in plan.understanding.entities for name in e.names())
    return _COMPARING | stem_set(plan.query) | stem_set(names)


def _carries(text: str, item: EvidenceItem, generic: frozenset[str]) -> bool:
    """Whether a finding states something specific that this evidence says.

    "Modern Warfare and Black Ops differ in their gameplay style" cited six excerpts about
    campaign settings, movement systems and studios. It says nothing those excerpts say beyond
    the subjects' names, so citing them must not count as having reported them.
    """
    said = stem_set(text) - generic
    if not said:
        return False
    shared = said & (stem_set(f"{item.claim} {item.excerpt}") - generic)
    return len(shared) >= min(2, len(said))


def unsupported_specifics(plan: ResearchPlan, text: str, cited: list[EvidenceItem]) -> bool:
    """Whether a finding's own content appears in none of its cited excerpts.

    Its own content is every word but the query's, its subjects' names and words that only
    announce a comparison. "Modern Warfare and Black Ops differ in their gameplay style" cited
    six excerpts, none of which says "gameplay" or "style", and a 3B auditor passed it.
    """
    generic = _generic_words(plan)
    said = stem_set(text) - generic
    if not said:
        return False
    return not said & (stem_set(" ".join(item.excerpt for item in cited)) - generic)


def extractive_claims(
    plan: ResearchPlan, evidence: list[EvidenceItem], existing: list[Claim]
) -> list[Claim]:
    """Findings stated in their evidence's own words, for evidence no model claim covers.

    Used when synthesis failed, was skipped, ran out of time or left some evidence unused, so
    accepted evidence is never silently dropped. Evidence a claim cites without stating any of
    it (a vague claim citing everything) counts as unused. An extractive claim says only what
    its excerpt says and still goes through verification like any other.
    """
    by_id = {item.id: item for item in evidence}
    ways = bool(asked_ways(plan.query))
    most = MAX_EXTRACTIVE_PER_CELL * (3 if ways else 1)
    generic = _generic_words(plan)
    covered = {
        evidence_id
        for claim in existing
        for evidence_id in claim.evidence_ids
        if evidence_id in by_id and _carries(claim.text, by_id[evidence_id], generic)
    }
    by_cell: dict[tuple[str, tuple[str, ...]], list[EvidenceItem]] = defaultdict(list)
    for item in evidence:
        if item.id in covered or item.duplicate_of is not None:
            continue
        by_cell[(item.question_id, tuple(sorted(item.entity_ids)))].append(item)
    claims: list[Claim] = []
    taken = {claim.id for claim in existing}
    number = len(existing)
    stated = [token_set(claim.text) for claim in existing]
    for (question_id, entity_ids), items in by_cell.items():
        items.sort(
            key=lambda item: (
                _SUPPORT_RANK[item.support],
                _FIT_RANK.get(item.claim_fit, 3),
                item.id,
            )
        )
        written: list[Claim] = []
        for item in items:
            text = _readable(item.excerpt, tips=True) if ways else _readable(
                item.claim or item.excerpt
            )
            if not text:
                continue
            words = token_set(text)
            if any(jaccard(words, other) >= 0.75 for other in stated):
                continue  # already a finding, from this evidence's copy elsewhere
            same = next(
                (c for c in written if jaccard(token_set(c.text), token_set(text)) >= 0.75), None
            )
            if same is not None:
                same.evidence_ids.append(item.id)
                continue
            if len(written) >= most:
                continue
            number += 1
            while f"c{number}" in taken:
                number += 1
            taken.add(f"c{number}")
            written.append(
                Claim(
                    id=f"c{number}",
                    text=text,
                    claim_type=ClaimType.FACT,
                    polarity=item.polarity,
                    question_id=question_id if plan.target(question_id) else None,
                    entity_ids=list(entity_ids),
                    evidence_ids=[item.id],
                    origin="extractive",
                )
            )
        claims.extend(written)
        stated.extend(token_set(claim.text) for claim in written)
    return claims


def build_comparison(
    plan: ResearchPlan, claims: list[Claim], states: dict[str, TargetState] | None
) -> list[ComparisonDimension]:
    """Deterministic comparison frame: one row per dimension, one column per entity."""
    entities = [e.id for e in plan.understanding.entities]
    if len(entities) < 2:
        return []
    states = states or {}
    rows: list[ComparisonDimension] = []
    for dimension in plan.decomposition.dimensions:
        targets = [t for t in plan.targets if t.dimension_id == dimension.id]
        question_ids = {t.id for t in targets}
        involved = [e for e in entities if any(e in t.subject_ids for t in targets)]
        if len(involved) < 2:
            continue
        row = ComparisonDimension(
            dimension_id=dimension.id,
            name=dimension.name,
            importance=Importance.CORE
            if any(t.tier == Tier.CORE for t in targets)
            else Importance.SUPPORTING,
        )
        for entity_id in involved:
            row.entity_claim_ids[entity_id] = [
                claim.id
                for claim in claims
                if claim.question_id in question_ids
                and claim.entity_ids == [entity_id]
                and claim.claim_type
                in (ClaimType.FACT, ClaimType.NEGATIVE, ClaimType.LIMITATION, ClaimType.MECHANISM)
            ]
            cell_strengths = [
                strength_of(states[t.id])
                for t in targets
                if t.subject_ids == [entity_id] and t.id in states
            ] or [strength_of(states[t.id]) for t in targets if t.id in states]
            if cell_strengths:
                row.strength_by_entity[entity_id] = max(
                    cell_strengths,
                    key=lambda s: ["missing", "weak", "medium", "strong"].index(s.value),
                )
        row.comparison_claim_ids = [
            claim.id
            for claim in claims
            if claim.question_id in question_ids
            and claim.claim_type in (ClaimType.COMPARISON, ClaimType.TRADEOFF)
        ]
        rows.append(row)
    return rows


def strength_of(state: TargetState) -> Strength:
    """How firmly a target is established, on the scale the comparison frame shows."""
    if state.sufficiency == Sufficiency.INSUFFICIENT:
        return Strength.WEAK if state.evidence_ids else Strength.MISSING
    if state.sufficiency == Sufficiency.HEDGED:
        return Strength.WEAK
    return (
        Strength.STRONG
        if state.basis == Basis.DECISIVE or state.has_provenance_a
        else Strength.MEDIUM
    )


def _select_evidence(plan: ResearchPlan, accepted: list[EvidenceItem]) -> list[EvidenceItem]:
    by_cell: dict[tuple[str, tuple[str, ...]], list[EvidenceItem]] = defaultdict(list)
    for item in accepted:
        by_cell[(item.question_id, tuple(sorted(item.entity_ids)))].append(item)
    chosen: list[EvidenceItem] = []
    for items in by_cell.values():
        items.sort(
            key=lambda item: (
                item.contradiction_group is None,
                _SUPPORT_RANK[item.support],
                _FIT_RANK.get(item.claim_fit, 3),
                item.id,
            )
        )
        # Conflicting evidence first so disagreements are never trimmed away.
        chosen.extend(items[:MAX_EVIDENCE_PER_CELL])
    return chosen


def _batches(
    plan: ResearchPlan, items: list[EvidenceItem], budget: LLMBudget | None = None
) -> list[list[EvidenceItem]]:
    """Split evidence into calls whose answers the routed model can finish."""
    per_call = MAX_EVIDENCE_PER_CALL
    if budget is not None:
        per_call = min(
            per_call,
            items_per_call(
                budget.capability,
                output_tokens_per_item=CLAIM_OUTPUT_TOKENS,
                overhead_tokens=200,
                ceiling=MAX_EVIDENCE_PER_CALL,
            ),
        )
    if len(items) <= per_call:
        return [items]
    by_dimension: dict[str, list[EvidenceItem]] = defaultdict(list)
    for item in items:
        question = plan.target(item.question_id)
        by_dimension[question.dimension_id if question else ""].append(item)
    batches: list[list[EvidenceItem]] = [[]]
    for group in by_dimension.values():
        if batches[-1] and len(batches[-1]) + len(group) > per_call:
            batches.append([])
        batches[-1].extend(group[:per_call])
    return batches


def _normalize(plan: ResearchPlan, drafts: list[_DraftClaim]) -> list[Claim]:
    lookup = {e.id: e.id for e in plan.understanding.entities}
    for entity in plan.understanding.entities:
        for name in entity.names():
            lookup.setdefault(compact(name), entity.id)
    ways = bool(asked_ways(plan.query))
    id_map: dict[str, str] = {}
    claims: list[Claim] = []
    by_text: dict[tuple[str, ClaimType], Claim] = {}
    for draft in drafts:
        text = normalize_ws(draft.text)[:500]
        if not text:
            continue
        try:
            claim_type = ClaimType(draft.claim_type.strip().lower())
        except ValueError:
            claim_type = ClaimType.FACT
        entity_ids = list(
            dict.fromkeys(
                entity_id
                for raw in draft.entity_ids
                if (entity_id := lookup.get(raw) or lookup.get(compact(raw)))
            )
        )
        if ways and len(entity_ids) < 2 and claim_type in (
            ClaimType.COMPARISON, ClaimType.TRADEOFF, ClaimType.MECHANISM
        ):
            claim_type = ClaimType.FACT  # A tip has no other side that could be missing.
        question_id = draft.question_id if plan.target(draft.question_id) else None
        existing = by_text.get((text.lower(), claim_type)) or _restatement_of(
            claims, text, claim_type, question_id, entity_ids
        )
        if existing is not None:
            # The same statement drawn from several questions is one claim with more support.
            existing.evidence_ids = list(
                dict.fromkeys([*existing.evidence_ids, *draft.evidence_ids])
            )
            existing.entity_ids = list(dict.fromkeys([*existing.entity_ids, *entity_ids]))
            if draft.id:
                id_map[draft.id] = existing.id
            continue
        claim_id = f"c{len(claims) + 1}"
        if draft.id:
            id_map[draft.id] = claim_id
        polarity = (
            Polarity.NEGATES if draft.polarity.strip().lower() == "negates" else Polarity.AFFIRMS
        )
        claim = Claim(
            id=claim_id,
            text=text,
            claim_type=claim_type,
            polarity=polarity,
            question_id=draft.question_id if plan.target(draft.question_id) else None,
            entity_ids=entity_ids,
            evidence_ids=list(dict.fromkeys(draft.evidence_ids)),
            supporting_claim_ids=list(draft.supporting_claim_ids),
            condition=normalize_ws(draft.condition or "")[:200] or None,
        )
        claims.append(claim)
        by_text[(text.lower(), claim_type)] = claim
    for claim in claims:
        claim.supporting_claim_ids = list(
            dict.fromkeys(
                id_map.get(raw, raw)
                for raw in claim.supporting_claim_ids
                if id_map.get(raw, raw) != claim.id
            )
        )
    return claims


def _restatement_of(
    claims: list[Claim],
    text: str,
    claim_type: ClaimType,
    question_id: str | None,
    entity_ids: list[str],
) -> Claim | None:
    """An existing claim that says the same thing: same question, entities, type and numbers."""
    if claim_type == ClaimType.RECOMMENDATION:
        return None
    words = token_set(text)
    numbers = sorted(re.findall(r"\d+(?:[.,]\d+)?", text))
    for claim in claims:
        if (
            claim.claim_type == claim_type
            and claim.question_id == question_id
            and set(claim.entity_ids) == set(entity_ids)
            and sorted(re.findall(r"\d+(?:[.,]\d+)?", claim.text)) == numbers
            and jaccard(token_set(claim.text), words) >= 0.75
        ):
            return claim
    return None


def _evidence_payload(item: EvidenceItem) -> dict:
    return {
        "id": item.id,
        "question_id": item.question_id,
        "entity_ids": item.entity_ids,
        "claim": item.claim,
        # The words the audit will hold the claim to: writing from them keeps claims faithful.
        "excerpt": item.excerpt[:300],
        "polarity": item.polarity.value,
        "attribute": item.attribute,
        "value": item.value,
        "unit": item.unit,
        "scope": item.scope,
        "qualifiers": item.qualifiers,
        "as_of": item.as_of,
        "support": item.support.value,
        "fit": item.claim_fit.value if item.claim_fit else "unassessed",
        "freshness": item.freshness_fit.value,
        # The items this one actually disagrees with; a group's other members may not.
        **(
            {"disagrees_with": item.contradicted_by}
            if item.contradicted_by is not None
            else {"contradiction_group": item.contradiction_group}
        ),
    }
