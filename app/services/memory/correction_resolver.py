"""Deterministic taxonomy normalization and owner-bound correction resolution."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from uuid import NAMESPACE_URL, UUID, uuid5

from app.services.memory.contracts import (
    CandidateIntent,
    CandidateTargetHints,
    CanonicalMemorySnapshot,
    EvidenceRole,
    EvidenceSpan,
    Sensitivity,
    ValidatedCandidateProposal,
)
from app.services.memory.extraction_contracts import (
    ExtractionRequest,
    GroundingDecision,
    NormalizedExtractionCandidate,
)
from app.services.memory.grounding import value_supported
from app.services.memory.model_schema import (
    DurabilityHint,
    ModelAssertionProposal,
    ModelRetractionProposal,
)
from app.services.memory.normalization import is_current_fact
from app.services.memory.policy import classify_sensitivity
from app.services.memory.statements import (
    asked_for,
    asked_to_remember,
    close_one,
    in_full,
    names_someone_else,
    on_its_own,
    refusal,
    sentence_at,
    wish_subject,
)
from app.services.memory.taxonomy import (
    ANSWER_STYLE,
    CORE_IDENTITY_SLOT_KEYS,
    Cardinality,
    InitialDomain,
    MemoryType,
    TaxonomyError,
    build_slot,
    is_answer_style,
    is_named_answer_style,
    resolve_domain,
)

#: What is to be forgotten is not there, or could be more than one thing.
NOTHING_FITS = "retraction_target_ambiguous_or_missing"


class CorrectionResolutionKind(StrEnum):
    CREATE = "create"
    RECONFIRM = "reconfirm"
    REFINE = "refine"
    REPLACE = "replace"
    RETRACT = "retract"
    NEEDS_REVIEW = "needs_review"
    REJECT = "reject"


@dataclass(frozen=True)
class CandidateBuildResult:
    candidate: NormalizedExtractionCandidate | None
    reason: str
    review_required: bool = False


@dataclass(frozen=True)
class CorrectionResolution:
    kind: CorrectionResolutionKind
    reason: str
    targets: tuple[CanonicalMemorySnapshot, ...] = ()


def _fold(value: object) -> str:
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    normalized = unicodedata.normalize("NFKC", value).casefold()
    # Underscores separate words rather than joining them.  A model asked for a
    # canonical value answers "improve at urban sketching" on one turn and
    # "improve_at_urban_sketching" on the next; with ``\w`` the slug folds to a
    # single opaque token, so the two never compare equal and the same fact is
    # stored twice and can never be found again by a delete.
    words = re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)
    if words and words[0] in {"make", "making"}:
        words[0] = "create"
    # Global-style assertions are often stored as an imperative ("answer me
    # with detailed explanations") but corrected as a preference ("I don't
    # prefer detailed explanations").  This framing is not the value itself
    # and must not prevent an explicitly grounded replacement from finding its
    # predecessor.
    while words[:2] == ["always", "answer"]:
        words.pop(0)
    if words[:2] == ["answer", "me"]:
        del words[:2]
    if words[:1] == ["with"]:
        words.pop(0)
    return " ".join(words)


def _contains_phrase(haystack: str, needle: str) -> bool:
    """Return whether the folded needle appears in the haystack on word bounds."""

    if not needle or not haystack:
        return False
    return f" {needle} " in f" {haystack} "


def _candidate_uuid(request: ExtractionRequest, proposal_id: str) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"neo.memory.extraction:{request.owner_id}:{request.message_id}:{proposal_id}",
    )


def _explicitly_asked(request: ExtractionRequest, proposal: ModelAssertionProposal) -> bool:
    """Whether the user asked for this fact to be remembered.

    "Remember that I like tea. I have diabetes." asks for the tea only.
    """

    if not request.explicit_memory_intent or not asked_to_remember(request.user_message):
        return request.explicit_memory_intent
    return any(
        item.message_id == request.message_id
        and asked_for(request.user_message, item.start, item.end)
        for item in proposal.source_spans
    )


def _sensitivity(
    request: ExtractionRequest,
    proposal: ModelAssertionProposal,
    evidence_text: str,
) -> tuple[Sensitivity | None, str | None]:
    detected = classify_sensitivity(
        f"{proposal.display_hint}\n{json.dumps(proposal.typed_value, ensure_ascii=False)}\n"
        f"{evidence_text}\n{request.user_message}"
    )
    order = {Sensitivity.NORMAL: 0, Sensitivity.SENSITIVE: 1, Sensitivity.PROHIBITED: 2}
    effective = max((detected, proposal.sensitivity_hint), key=order.__getitem__)
    if effective is Sensitivity.PROHIBITED:
        return None, "prohibited_content_not_persisted"
    if effective is Sensitivity.SENSITIVE and not _explicitly_asked(request, proposal):
        return None, "sensitive_requires_explicit_request"
    return effective, None


def _domain_for(proposal: ModelAssertionProposal, source_text: str) -> str:
    topic_specific_video = bool(
        re.search(r"\b(?:video[- ]editing|video|youtube|instagram reels)\b", source_text, re.I)
    )
    global_style = bool(
        re.search(r"\b(?:always|all topics|every response|globally)\b", source_text, re.I)
    )
    explicit_domain = proposal.domain_hint
    if (
        proposal.memory_type_hint is MemoryType.PREFERENCE
        and explicit_domain == "global"
        and topic_specific_video
        and not global_style
    ):
        explicit_domain = "video_creation"
    try:
        return resolve_domain(source_text, explicit_domain=explicit_domain).key
    except TaxonomyError:
        pass
    # The model named a domain that is neither a known alias nor a phrase present
    # in the message (for example "demographics" for "i am 21 years old").  A
    # domain is only an organising facet, so fall back to what the message itself
    # supports rather than discarding a durable fact over the label.  The value
    # still has to be grounded in the user's own words; that check is enforced
    # separately by ``ground_assertion``.
    try:
        return resolve_domain(source_text).key
    except TaxonomyError:
        return InitialDomain.GLOBAL.value


_SLOT_TOKEN_ALPHABET = "abcdefghijklmnop"


def _entity_token(value: UUID) -> str:
    """Encode an identifier as letters only, for embedding inside a slot key.

    A raw hex identifier occasionally contains a Luhn-valid run of 13 or more
    digits, which the repository's content guard reads as a card number and
    refuses to persist.  Mapping each nibble onto a letter keeps the token
    unique and stable while making that false positive impossible.
    """

    return "".join(_SLOT_TOKEN_ALPHABET[int(char, 16)] for char in value.hex)


def _value_entity_id(
    proposal: ModelAssertionProposal,
    *,
    domain: str,
    candidate_id: UUID,
) -> UUID:
    """Derive an additive slot's entity component from the remembered value.

    An additive slot needs a component saying *which* item it holds.  That
    component used to be the candidate id, which mixes in the message id, so the
    same fact restated on a later turn produced a different slot, therefore a
    different canonical fingerprint, and therefore a brand new record instead of
    a reconfirmation of the existing one.  Every re-extraction of an earlier
    message, including the ones triggered by merely asking what is remembered,
    appended another copy, and a delete could then never resolve to a single
    target.

    Deriving the entity from the folded value makes the slot stable across
    turns: one fact, one slot.  A value that folds to nothing keeps the
    candidate id, so unrelated empty values cannot collapse onto one slot.
    """

    material = _fold(proposal.typed_value) or _fold(proposal.display_hint)
    if not material:
        return candidate_id
    return uuid5(
        NAMESPACE_URL,
        f"neo.memory.entity:{proposal.memory_type_hint.value}:{domain}:{material}",
    )


def distinct_slot(slot_key: str, text: str) -> str:
    """A slot like ``slot_key`` for another fact about the same value."""

    prefix, _, last = slot_key.rpartition(":")
    entity = uuid5(NAMESPACE_URL, f"neo.memory.entity:{slot_key}:{_fold(text)}")
    kind, separator, _token = last.rpartition("_")
    return f"{prefix}:{kind}_{_entity_token(entity)}" if separator else f"{prefix}:{entity}"


def _slot_for(
    proposal: ModelAssertionProposal,
    *,
    domain: str,
    candidate_id: UUID,
    source_text: str,
) -> tuple[str, Cardinality]:
    memory_type = proposal.memory_type_hint
    entity_id = _value_entity_id(proposal, domain=domain, candidate_id=candidate_id)
    if memory_type is MemoryType.GOAL:
        role = proposal.slot_hint
        if role in {"current_primary_goal", "primary_output"}:
            return_tuple = build_slot(memory_type, domain, goal_role=role)
        elif proposal.correction_group and not proposal.additive:
            return_tuple = build_slot(memory_type, domain, goal_role="current_primary_goal")
        else:
            return_tuple = build_slot(memory_type, domain, entity_id=entity_id)
        return return_tuple.slot_key, return_tuple.cardinality
    if memory_type is MemoryType.PREFERENCE:
        dimension = proposal.slot_hint
        if dimension == ANSWER_STYLE:
            # One slot per wish: several hold at once. Whether a new one replaces an old
            # one is decided by comparing the two.
            dimension = f"{ANSWER_STYLE}_{_entity_token(entity_id)}"
        if not dimension and domain == "global" and re.search(r"concis", source_text, re.I):
            dimension = "verbosity"
        if not dimension and domain == "video_creation":
            dimension = "practice_advice_format"
        if not dimension and domain == "learning":
            dimension = "learning_format"
        if not dimension:
            # Preference slots are single-valued and must name a dimension, but
            # only these few dimensions were ever recognised.  Every other
            # preference failed slot construction with
            # "preference_dimension_required" and was dropped into review
            # instead of being stored.  Fall back to a dimension derived from
            # this candidate so an unrecognised preference is still saved, and
            # so two different preferences do not overwrite one another by
            # sharing a single generic slot.  The dimension is derived from the
            # value rather than the message, so restating the same preference
            # reconfirms the existing record instead of adding another copy.
            dimension = f"item_{_entity_token(entity_id)}"
        definition = build_slot(memory_type, domain, preference_dimension=dimension)
        return definition.slot_key, definition.cardinality
    if memory_type is MemoryType.IDENTITY:
        identity_key = proposal.slot_hint or "profile_fact"
        definition = build_slot(memory_type, "global", identity_key=identity_key)
        return definition.slot_key, definition.cardinality
    definition = build_slot(memory_type, domain, entity_id=entity_id)
    return definition.slot_key, definition.cardinality


#: A home or job that is planned or over is not the current one.
_NOT_CURRENT = re.compile(
    r"\b(?:(?:moving|going|want|hope|hoping|plan|planning|like|love) to|will|used to|former(?:ly)?|"
    r"retired)\b",
    re.IGNORECASE,
)
_CURRENT_KEYS = frozenset({"employer", "occupation", "current_location"})
#: "I don't work at the bakery any more, I work at a school now": over, in its own part only.
_OVER_HERE = re.compile(r"\b(?:no longer|any\s?more|any longer)\b", re.IGNORECASE)
_CLAUSE_EDGE = re.compile(r"[,;:]|\s(?:but|and|while|whereas|though)\s", re.IGNORECASE)
_NO_VALUE = frozenset({"there", "here", "home", "it", "that", "this", "now", "me", "them"})


def _own_detail(request: ExtractionRequest, proposal: ModelAssertionProposal) -> bool:
    """Whether an identity fact really is the user's own and current.

    Small models file "My sister is called Ana" under the user's name.
    """

    if isinstance(proposal.typed_value, str) and proposal.typed_value.casefold() in _NO_VALUE:
        return False
    sentence = _sentence(request, proposal)
    return not names_someone_else(sentence) and not (
        proposal.slot_hint in _CURRENT_KEYS
        and (_NOT_CURRENT.search(sentence) or _OVER_HERE.search(_clause(request, proposal)))
    )


def _clause(request: ExtractionRequest, proposal: ModelAssertionProposal) -> str:
    """The part of the sentence that a quote is in, between commas and "but"s."""

    span = proposal.source_spans[0]
    message = request.authorized_user_messages()[span.message_id]
    whole = sentence_at(message, span.start, span.end)
    before, after = message[whole.start : span.start], message[span.end : whole.end]
    cuts = list(_CLAUSE_EDGE.finditer(before))
    cut = _CLAUSE_EDGE.search(after)
    return (
        before[cuts[-1].end() if cuts else 0 :]
        + message[span.start : span.end]
        + after[: cut.start() if cut else len(after)]
    )


def _sentence(request: ExtractionRequest, proposal: ModelAssertionProposal) -> str:
    span = proposal.source_spans[0]
    return sentence_at(
        request.authorized_user_messages()[span.message_id], span.start, span.end
    ).text


#: What is left once the subject is gone: "my desk is | number 14", "my shoe size? | It's 43".
_SUBJECT_LEFT_OUT = re.compile(
    r"(?:\b(?:is|are|was|were)|['’](?:s|re))\s*\|"
    r"|\|\s*(?:it|that|this|they)(?:['’](?:s|re)|\s+(?:is|are|was|were))\b",
    re.IGNORECASE,
)


def _asked_whole(
    request: ExtractionRequest, proposal: ModelAssertionProposal, display: str
) -> str | None:
    """The one thing the user asked Neo to remember, when ``display`` left out what it is about.

    "Can you remember my shoe size? It's 43" kept as "It's 43", or "Save this: my desk is
    number 14" as "number 14", would be read back without what it is about. A request that
    names several things is left as the model split it.
    """

    span = proposal.source_spans[0] if proposal.source_spans else None
    shown = display.strip(" .!?")
    if (
        span is None
        or not shown
        or span.message_id != request.message_id
        or proposal.memory_type_hint is MemoryType.IDENTITY
    ):
        return None
    for start, end, value in asked_to_remember(request.user_message):
        if value is None:
            # "Remember how I was obsessed with my old phone": a request to remember that names
            # no fact of its own, so there is nothing to read back whole. What the model found
            # in it is filed as it is, and a later request in the message is still looked at.
            continue
        if (
            start <= span.start
            and span.end <= end
            and value != shown
            and value.lower().endswith(shown.lower())
            and _SUBJECT_LEFT_OUT.search(f"{value[: len(value) - len(shown)]}|{shown}")
            and not re.search(r"[,;]|\b(?:and|or|also)\b", value, re.IGNORECASE)
        ):
            return in_full(value, request.user_message)
    return None


def _display_text_for(
    request: ExtractionRequest,
    proposal: ModelAssertionProposal,
    evidence_text: str,
) -> str:
    """Return display text the user actually said, preferring the model's phrasing.

    A proposal is accepted when either its value or its display hint is grounded,
    but only the display hint was ever stored, so a model that grounded the
    value and then summarised it in its own words ("preference for structured
    sketching practice sessions", where the user never wrote "structured") had
    that summary saved.  The invention is what the memory list shows the user and
    what the vector index embeds, so two recordings of one preference compared at
    0.62 instead of the 0.98 their real values share, and the duplicate stood.

    When the hint is not itself supported, fall back to the user's own quoted
    words rather than the bare value, except for identity facts whose slot
    already names the relation ("age", "employer"). The value alone drops the
    verb: "I have an iPhone 15 Plus" filed under preferences as "iphone 15 plus"
    was read back as "You prefer the iPhone 15 Plus", and "I hate X" would have
    read back the same way. The quote is grounded by definition and invents
    nothing; dedupe is unaffected, because preference slots derive from the value.

    A quote can also stop short of who or what it is about ("is allergic to
    peanuts", "distances in kilometres"). ``in_full`` then gives the sentence.
    """

    authorized = request.authorized_user_messages()
    cited = " ".join(
        dict.fromkeys(
            authorized[item.message_id]
            for item in proposal.source_spans
            if item.message_id in authorized
        )
    )
    if value_supported(proposal.display_hint, evidence_text, cited):
        return proposal.display_hint
    if proposal.memory_type_hint is not MemoryType.IDENTITY and evidence_text.strip():
        quote = " ".join(evidence_text.split())
        if proposal.ask_first:
            return on_its_own(quote)  # it starts with whom it is about
        wish = proposal.slot_hint == ANSWER_STYLE
        told = in_full(quote, _sentence(request, proposal), whole=wish)
        # "I used to row, now I sail": the rest of the sentence may tell of something over.
        return told if wish or is_current_fact(told) else quote
    if isinstance(proposal.typed_value, str) and proposal.typed_value.strip():
        return proposal.typed_value
    return proposal.display_hint


def _whole_display_text(
    request: ExtractionRequest, proposal: ModelAssertionProposal, evidence_text: str
) -> str:
    display = _display_text_for(request, proposal, evidence_text)
    return _asked_whole(request, proposal, display) or display


def build_candidate(
    request: ExtractionRequest,
    proposal: ModelAssertionProposal,
    grounding: GroundingDecision,
    retractions: tuple[ModelRetractionProposal, ...],
) -> CandidateBuildResult:
    if not grounding.accepted:
        return CandidateBuildResult(None, grounding.reason)
    if proposal.durability is DurabilityHint.TEMPORARY:
        return CandidateBuildResult(None, "temporary_candidate_ignored")
    if proposal.durability is DurabilityHint.UNCERTAIN:
        return CandidateBuildResult(None, "uncertain_durability_requires_review", True)
    authorized = request.authorized_user_messages()
    evidence_text = " ".join(
        authorized[item.message_id][item.start : item.end] for item in proposal.source_spans
    )
    for item in proposal.source_spans:
        reason = refusal(
            authorized[item.message_id],
            item.start,
            item.end,
            instruction=True if proposal.slot_hint == ANSWER_STYLE else None,
        )
        if reason == "about_someone_else" and proposal.ask_first:
            if close_one(authorized[item.message_id], item.start, item.end) is not None:
                continue  # it is not kept without a yes
        if reason is not None:
            return CandidateBuildResult(None, reason)
    if (
        proposal.memory_type_hint is MemoryType.IDENTITY
        and proposal.slot_hint
        and not _own_detail(request, proposal)
    ):
        proposal = proposal.model_copy(
            update={"memory_type_hint": MemoryType.KNOWLEDGE, "slot_hint": None}
        )
    sensitivity, sensitivity_error = _sensitivity(request, proposal, evidence_text)
    if sensitivity_error:
        return CandidateBuildResult(None, sensitivity_error)
    candidate_id = _candidate_uuid(request, proposal.proposal_id)
    try:
        domain = _domain_for(proposal, evidence_text)
        slot_key, cardinality = _slot_for(
            proposal,
            domain=domain,
            candidate_id=candidate_id,
            source_text=evidence_text,
        )
    except (TaxonomyError, ValueError) as exc:
        return CandidateBuildResult(None, str(exc), True)
    group_retractions = tuple(
        item
        for item in retractions
        if proposal.correction_group and item.correction_group == proposal.correction_group
    )
    old_values = tuple(item.old_value_hint for item in group_retractions)
    evidence = tuple(
        EvidenceSpan(
            role=EvidenceRole.ASSERTION,
            text=authorized[item.message_id][item.start : item.end],
            start=item.start,
            end=item.end,
        )
        for item in proposal.source_spans
    ) + tuple(
        EvidenceSpan(
            role=EvidenceRole.RETRACTION,
            text=authorized[span.message_id][span.start : span.end],
            start=span.start,
            end=span.end,
        )
        for retraction in group_retractions
        for span in retraction.source_spans
    )
    project_scoped = bool(
        request.active_project_id and proposal.memory_type_hint is MemoryType.PROJECT
    )
    candidate = ValidatedCandidateProposal(
        proposal_id=candidate_id,
        intent=CandidateIntent.REPLACE if group_retractions else CandidateIntent.ASSERT,
        subject_key="user",
        memory_type=proposal.memory_type_hint,
        scope_type="project" if project_scoped else "global",
        scope_project_id=request.active_project_id if project_scoped else None,
        domain_key=domain,
        slot_key=slot_key,
        cardinality=cardinality,
        canonical_value=proposal.typed_value,
        display_text=_whole_display_text(request, proposal, evidence_text),
        sensitivity=sensitivity or Sensitivity.NORMAL,
        confidence=proposal.confidence,
        importance=7,
        explicit_user_request=_explicitly_asked(request, proposal),
        target_hints=CandidateTargetHints(
            old_value_phrases=old_values,
            explicit_domain_change=proposal.explicit_domain_change,
            explicit_slot_change=proposal.explicit_slot_change,
        ),
        evidence=evidence,
    )
    return CandidateBuildResult(
        NormalizedExtractionCandidate(
            proposal=candidate,
            grounding_spans=grounding.spans,
            correction_group=proposal.correction_group,
            old_value_hints=old_values,
            explicit_type_change=proposal.explicit_type_change,
            explicit_domain_change=proposal.explicit_domain_change,
            explicit_slot_change=proposal.explicit_slot_change,
            expires_at=proposal.expires_at,
            ask_first=proposal.ask_first,
        ),
        "candidate_normalized",
    )


#: "my sister's name": whose name is to be forgotten, with the value left unsaid.
_WHOSE_NAME = re.compile(r"^(?:that\s+)?(?:my|our)\s+([\w\s-]{2,40}?)['’]s\s+name$", re.I)


def _whose_name(
    hint: str, records: tuple[CanonicalMemorySnapshot, ...]
) -> CanonicalMemorySnapshot | None:
    """The one memory that gives that person's name; ``None`` unless there is exactly one."""

    asked = _WHOSE_NAME.match(" ".join(hint.split()).rstrip(" .!?"))
    if asked is None:
        return None
    who = re.compile(rf"\b{re.escape(asked[1])}\b", re.IGNORECASE)
    naming = re.compile(r"\b(?:called|named|name\s+is|['’]s\s+name)\b", re.IGNORECASE)
    found = [
        item for item in records
        if who.search(item.display_text) and naming.search(item.display_text)
    ]
    return found[0] if len(found) == 1 else None



def _which_wish(
    hint: str, records: tuple[CanonicalMemorySnapshot, ...]
) -> CanonicalMemorySnapshot | None:
    """"that I want answers to end with Over" for "End every answer with the word Over".

    Only an answer wish about exactly what the forget names, and only when there is one.
    """

    about = wish_subject(hint)
    found = [
        item for item in records
        if is_answer_style(item.slot_key) and about and wish_subject(item.display_text) == about
    ]
    return found[0] if len(found) == 1 else None

class DeterministicCorrectionResolver:
    def resolve(
        self,
        candidate: NormalizedExtractionCandidate,
        records: tuple[CanonicalMemorySnapshot, ...],
    ) -> CorrectionResolution:
        proposal = candidate.proposal
        duplicates = tuple(
            item
            for item in records
            if item.subject_key == proposal.subject_key
            and item.memory_type is proposal.memory_type
            and item.domain_key == proposal.domain_key
            and item.slot_key == proposal.slot_key
            and _fold(item.canonical_value) == _fold(proposal.canonical_value)
        )
        if duplicates:
            return CorrectionResolution(
                CorrectionResolutionKind.RECONFIRM,
                "exact_active_duplicate",
                (duplicates[0],),
            )

        # The same fact can arrive under a different slot than the one it was
        # first stored in: a model names an unrecognised preference dimension
        # ("urban_sketching_practice" one turn, "practice_session_format" the
        # next), so a slot comparison alone sees two unrelated memories and
        # stores the identical sentence twice.  Meaning, not slot, decides
        # whether this is already remembered, and the existing record stays
        # authoritative so a delete still has one target to find.
        restated = tuple(
            item
            for item in records
            if item.subject_key == proposal.subject_key
            and item.memory_type is proposal.memory_type
            and item.domain_key == proposal.domain_key
            and item.scope_type == proposal.scope_type
            and item.scope_project_id == proposal.scope_project_id
            and _fold(item.canonical_value) == _fold(proposal.canonical_value)
        )
        if restated:
            return CorrectionResolution(
                CorrectionResolutionKind.RECONFIRM,
                "restated_active_value",
                (restated[0],),
            )

        if candidate.explicit_type_change:
            category_matches = tuple(
                item
                for item in records
                if item.subject_key == proposal.subject_key
                and _fold(item.canonical_value) == _fold(proposal.canonical_value)
                and item.memory_type is not proposal.memory_type
            )
            if len(category_matches) == 1:
                return CorrectionResolution(
                    CorrectionResolutionKind.REPLACE,
                    "grounded_category_change",
                    category_matches,
                )
            if len(category_matches) > 1:
                return CorrectionResolution(
                    CorrectionResolutionKind.NEEDS_REVIEW,
                    "grounded_category_target_ambiguous",
                    category_matches,
                )

        if candidate.old_value_hints:
            matches = tuple(
                item
                for item in records
                if item.subject_key == proposal.subject_key
                and any(
                    _fold(item.canonical_value) == _fold(old) for old in candidate.old_value_hints
                )
            )
            if matches:
                primary = matches[0]
                same_slot = tuple(
                    item
                    for item in records
                    if item.subject_key == primary.subject_key
                    and item.memory_type is primary.memory_type
                    and item.domain_key == primary.domain_key
                    and item.slot_key == primary.slot_key
                    and item.scope_type == primary.scope_type
                    and item.scope_project_id == primary.scope_project_id
                )
                return CorrectionResolution(
                    CorrectionResolutionKind.REPLACE,
                    "grounded_predecessor_match",
                    same_slot or matches,
                )
            return CorrectionResolution(
                CorrectionResolutionKind.NEEDS_REVIEW,
                "grounded_retraction_target_not_found",
            )

        occupied = tuple(
            item
            for item in records
            if item.subject_key == proposal.subject_key
            and item.memory_type is proposal.memory_type
            and item.domain_key == proposal.domain_key
            and item.slot_key == proposal.slot_key
            and item.scope_type == proposal.scope_type  # a project has its own
            and item.scope_project_id == proposal.scope_project_id
        )
        # Restating a core identity attribute *is* the correction.  Names,
        # ages, cities, employers and occupations each hold exactly one current
        # value, and "I live in Lisbon" from someone recorded in Berlin has no
        # second reading: they moved.  Sending it to review instead left the
        # stale value in the exclusive slot and, because these slots are always
        # eligible for recall, made it the answer to "what city do I live in?"
        # indefinitely: the user restates the fact, is told it is understood,
        # and keeps being called by their old name.
        #
        # This is the opposite of the goal case immediately below, where "now I
        # want X" implies the old goal is finished but never says so, and acting
        # on that inference would delete something the user did not retract.  A
        # goal is one of many a person may hold at once; an identity attribute
        # is single-valued by definition, so there is nothing to infer.
        #
        # Guarded three ways: the slot must be in the enumerated core set, so a
        # model-invented identity dimension cannot reach this path; exactly one
        # record may occupy it, so an ambiguous target still goes to review; and
        # the replacement supersedes rather than erases, so the previous value
        # stays recoverable.  Low-confidence proposals are separately held for
        # review by the coordinator, which is why no confidence test is needed
        # here.
        if (
            proposal.cardinality is Cardinality.EXCLUSIVE
            and len(occupied) == 1
            and proposal.memory_type is MemoryType.IDENTITY
            and proposal.slot_key in CORE_IDENTITY_SLOT_KEYS
        ):
            return CorrectionResolution(
                CorrectionResolutionKind.REPLACE,
                "restated_core_identity_attribute",
                occupied,
            )
        # The same goes for how long or how formal answers should be: there is one
        # answer to that, and the latest wish is it.
        if len(occupied) == 1 and is_named_answer_style(proposal.slot_key):
            return CorrectionResolution(
                CorrectionResolutionKind.REPLACE,
                "restated_answer_style",
                occupied,
            )

        if proposal.cardinality is Cardinality.EXCLUSIVE and occupied:
            return CorrectionResolution(
                CorrectionResolutionKind.NEEDS_REVIEW,
                "unlinked_exclusive_slot_conflict",
                occupied,
            )
        return CorrectionResolution(CorrectionResolutionKind.CREATE, "independent_assertion")

    def resolve_retraction(
        self,
        proposal: ModelRetractionProposal,
        records: tuple[CanonicalMemorySnapshot, ...],
    ) -> CorrectionResolution:
        hint = _fold(proposal.old_value_hint)
        eligible = tuple(
            item
            for item in records
            if (proposal.memory_type_hint is None or item.memory_type is proposal.memory_type_hint)
            and (proposal.domain_hint is None or item.domain_key == proposal.domain_hint)
            and (proposal.slot_hint is None or item.slot_key.endswith(f":{proposal.slot_hint}"))
        )
        # A user names the value inside a sentence ("forget that I use a
        # fineliner pen and a pocket watercolor set for urban sketching") while
        # the stored value is the bare phrase.  Requiring the two to be equal
        # meant an explicit delete resolved to no target at all and silently
        # became a review item, so accept a stored value the user's own words
        # fully contain.  Containment only ever runs in this direction: the user
        # must name at least the whole stored value, so naming one word of a
        # remembered phrase can never delete it.
        exact = tuple(item for item in eligible if _fold(item.canonical_value) == hint)
        matches = exact or tuple(
            item for item in eligible if _contains_phrase(hint, _fold(item.canonical_value))
        )
        if not matches:
            named = _whose_name(proposal.old_value_hint, eligible) or _which_wish(
                proposal.old_value_hint, eligible
            )
            if named is not None:
                return CorrectionResolution(
                    CorrectionResolutionKind.RETRACT, "named_persons_name", (named,)
                )
            # A forget that names a core identity attribute rather than its
            # value ("forget my name") has nothing for the value comparison
            # above to match, because the user never wrote "Soham".  The slot
            # they named holds exactly one thing by construction, so when one
            # record occupies it there is no ambiguity left to review.
            #
            # Kept to the enumerated core attributes and to a single occupant:
            # anything else, including a slot hint a model invented, still goes
            # to review rather than deleting on a guess.
            if proposal.slot_hint and len(eligible) == 1:
                named = eligible[0]
                if (
                    named.memory_type is MemoryType.IDENTITY
                    and named.slot_key in CORE_IDENTITY_SLOT_KEYS
                ):
                    return CorrectionResolution(
                        CorrectionResolutionKind.RETRACT,
                        "named_core_identity_attribute",
                        eligible,
                    )
            return CorrectionResolution(
                CorrectionResolutionKind.NEEDS_REVIEW,
                NOTHING_FITS,
            )
        # Every match is a value the user's own sentence spelled out, so all of
        # them were named and all of them go.  "Forget that I use a fineliner pen
        # and a pocket watercolor set" must clear both when they were stored as
        # two facts, and must clear every copy when one fact was stored twice.
        #
        # Only maximal matches are kept: when one stored value sits inside
        # another that also matched, the shorter one is a fragment of the longer
        # rather than a separate fact the user named, and retracting it would
        # reach past what was asked.
        maximal = tuple(
            item
            for item in matches
            if not any(
                other is not item
                and _contains_phrase(_fold(other.canonical_value), _fold(item.canonical_value))
                for other in matches
            )
        )
        return CorrectionResolution(
            CorrectionResolutionKind.RETRACT,
            "exact_retraction_target",
            maximal or matches,
        )
