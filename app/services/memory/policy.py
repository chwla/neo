"""Approved Phase 0 product policy for Neo personal memory memory."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from app.services import text_task
from app.services.memory import credentials
from app.services.memory.contracts import (
    CandidateProposal,
    MemoryCommandBase,
    MemoryCommandResult,
    MemoryOperationKind,
    MemoryOutcome,
    MemoryRejectionCode,
    Sensitivity,
)
from app.services.memory.statements import RELATIVE, may_state_something
from app.services.memory.versions import POLICY_VERSION

MEMORY_POLICY_VERSION = POLICY_VERSION


FORGET_TOMBSTONE_DAYS = 30
MAX_RECALL_RECORDS = 5
MAX_RECALL_CONTEXT_CHARS = 2_400
MAX_AUTOMATIC_CANDIDATES_PER_TURN = 4
MAX_EXPLICIT_CANDIDATES_PER_BATCH = 50
USAGE_AFFECTS_RANKING = False
CURRENT_USER_MESSAGE_OVERRIDES_STORED_CONTEXT = True


class GuestStoreKind(StrEnum):
    REGISTERED_PROFILE = "registered_profile"
    EPHEMERAL_PROFILE = "ephemeral_profile"


class ConflictEvidence(StrEnum):
    EXPLICIT_CORRECTION = "explicit_correction"
    LINKED_RETRACTION_REPLACEMENT = "linked_retraction_replacement"
    GROUNDED_SAME_SLOT_ASSERTION = "grounded_same_slot_assertion"
    UNMARKED_INCOMPATIBLE_ASSERTION = "unmarked_incompatible_assertion"


class ConflictAction(StrEnum):
    APPLY_REPLACEMENT = "apply_replacement"
    NEEDS_REVIEW = "needs_review"


class ExtractionTrigger(StrEnum):
    EXPLICIT_MEMORY_COMMAND = "explicit_memory_command"
    DETERMINISTIC_CORRECTION = "deterministic_correction"
    AUTOMATIC_LLM = "automatic_llm"


class ExtractionTiming(StrEnum):
    BEFORE_RESPONSE = "before_response"
    AFTER_TURN = "after_turn"


@dataclass(frozen=True)
class MemoryExecutionContext:
    memory_enabled: bool = True
    incognito: bool = False
    is_guest: bool = False


@dataclass(frozen=True)
class CandidatePolicyDecision:
    allowed: bool
    sensitivity: Sensitivity
    rejection_code: MemoryRejectionCode | None = None


@dataclass(frozen=True)
class ConflictPolicyDecision:
    action: ConflictAction
    outcome: MemoryOutcome
    rejection_code: MemoryRejectionCode | None
    existing_record_stays_active: bool


@dataclass(frozen=True)
class ExtractionTimingDecision:
    timing: ExtractionTiming
    use_current_turn_overlay: bool


@dataclass(frozen=True)
class DeletionPolicy:
    operation: MemoryOperationKind
    remove_recallable_content: bool
    remove_derived_indexes: bool
    remove_provenance: bool
    remove_eligible_audit_content: bool
    retain_fingerprint_tombstone_days: int
    automatic_resurrection_blocked: bool
    explicit_reconfirmation_allowed: bool


@dataclass(frozen=True)
class PinPolicy:
    ranking_boost_only: bool = True
    max_score_boost: float = 0.05
    guarantees_inclusion: bool = False
    bypasses_owner: bool = False
    bypasses_status: bool = False
    bypasses_expiry: bool = False
    bypasses_sensitivity: bool = False
    bypasses_relevance: bool = False
    bypasses_domain: bool = False
    bypasses_token_budget: bool = False
    bypasses_recall_limit: bool = False


PIN_POLICY = PinPolicy()


_PROHIBITED_PATTERNS = (
    re.compile(r"\bpassword\b\s*(?:is|[:=])\s*\S+", re.IGNORECASE),
    re.compile(
        r"\b(?:otp|one[- ]time password|verification code)\b"
        r"\s*(?:is|[:=])?\s*\d{4,8}\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:api[ _-]?key|access[ _-]?token|authentication[ _-]?secret|"
        r"auth[ _-]?secret|client[ _-]?secret)\b\s*(?:is|[:=])\s*\S+",
        re.IGNORECASE,
    ),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    # PINs and the codes that open things: what a thief needs, not what a helper does.
    re.compile(
        r"\b(?:pin|pin\s+code|pin\s+number|passcode|pass\s+code|security\s+code|cvv|cvc|"
        r"(?:door|gate|alarm|safe|lock|locker|garage|entry|access|unlock)\s+"
        r"(?:code|combination)|combination)\b[^.?!\d]{0,24}\d(?:[ -]?\d){2,9}\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:seed|recovery|backup)\s+(?:phrase|words|codes?)\b\s*(?:is|are|[:=])", re.IGNORECASE
    ),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", re.IGNORECASE),
)

_CONDITIONS = (
    r"(?:cancer|diabetes|diabetic|asthma|adhd|autis(?:m|tic)|depress(?:ion|ed)|bipolar|"
    r"schizophreni\w*|anxiety|epilep(?:sy|tic)|hiv|aids|migraines?|arthritis|dementia|"
    r"alzheimer\w*|parkinson\w*|stroke|chemo(?:therapy)?|dialysis|rehab|therap(?:y|ist)|"
    r"pregnan(?:t|cy)|miscarriage|addict(?:ed|ion)?|alcoholi[cs]m?|suicidal|disorder|disease|"
    r"syndrome|illness|wheelchair|disabled|disability|allerg(?:y|ies|ic)|"
    r"\w+(?:itis|osis|emia|opathy))"
)
_SENSITIVE_PATTERNS = (
    # The health of other people, whom nobody asked.
    re.compile(
        rf"\b(?:(?:my|our|his|her|their)\s+(?:[\w-]+\s+){{0,2}}?{RELATIVE}\b(?:\s+\w+)?|he|she|they)"
        rf"(?:['’]s|['’]re)?\s+(?:[\w'’-]+\s+){{0,4}}?{_CONDITIONS}\b",
        re.IGNORECASE,
    ),
    # The "i have" branch is a health disclosure, so it must be followed by
    # something medical.  Left bare it matched every ordinary "I have ..."
    # sentence ("I have two cats"), classifying routine facts as sensitive and
    # silently refusing to store them without an explicit request.
    re.compile(
        r"\b(?:my diagnosis|i was diagnosed with|my medical condition|"
        r"my medication|i take medication|my mental health|"
        r"i have\s+(?:\w+\s+){0,3}?(?:cancer|diabetes|asthma|adhd|autism|"
        r"depression|anxiety|epilepsy|hiv|aids|migraines?|arthritis|"
        r"disorder|disease|syndrome|condition|illness|allerg(?:y|ies)|"
        r"\w+(?:itis|osis|emia|opathy)))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:my )?(?:aadhaar|aadhar|social security|ssn|passport|"
        r"driver'?s licen[cs]e)\b(?: number)?\s*(?:is|[:=])\s*[A-Z0-9 -]{4,}",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:my )?(?:bank account|financial account|routing number|iban)\b"
        r"(?: number)?\s*(?:is|[:=])\s*[A-Z0-9 -]{4,}",
        re.IGNORECASE,
    ),
    re.compile(
        # Where the user lives, however it is put: "my home address is", "my home is at",
        # "our flat's at", "we live at". A place of work ("my desk is", "my office is at")
        # is not a home address and stays ordinary.
        r"\b(?:(?:my|our) (?:home |private )?address\s*(?:is|at|[:=])"
        r"|(?:my|our) (?:home|house|flat|apartment)\s*(?:is|['’]s)\s+at"
        r"|(?:i|we) live\s*(?:is|at|[:=]))\s*"
        r"\d{1,6}\s+[A-Za-z0-9 .'-]+\s+"
        # Longer forms first so "court" is not shadowed by "ct" and "square" not
        # by "sq". The list previously stopped at boulevard, so a home address on
        # a Way, Court, Place or Crescent classified as NORMAL and could be
        # stored without the explicit request a home address is meant to require.
        r"(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd"
        r"|parkway|pkwy|court|ct|place|pl|terrace|terr|crescent|cres"
        r"|square|sq|close|way)\b",
        re.IGNORECASE,
    ),
)


def _luhn_valid(number: str) -> bool:
    digits = [int(character) for character in number if character.isdigit()]
    if not 13 <= len(digits) <= 19 or len(set(digits)) == 1:
        return False
    total = 0
    parity = len(digits) % 2
    for index, digit in enumerate(digits):
        if index % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _contains_complete_card_number(text: str) -> bool:
    candidates = re.findall(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)", text)
    return any(_luhn_valid(candidate) for candidate in candidates)


def turn_may_contain_memory(text: str) -> bool:
    """Return whether a turn can plausibly contain something worth storing.

    Extraction used to run on every turn, so asking "what do you remember about
    my goals?" spent a local model call on a message that states nothing, and,
    because extraction also reads the supporting window, re-asserted facts from
    earlier messages as brand new candidates.  See ``may_state_something``.
    """

    # "Correct this: my name are Bob" is a text, and no word about the person. "More polite
    # please" is about the answer above.
    return (
        may_state_something(text)
        and text_task.split(text) is None
        and not text_task.another_version(text)
        and not text_task.from_memory(text)
    )


def classify_sensitivity(text: str) -> Sensitivity:
    detected = keyword_sensitivity(text)
    # A credential or a standing permission, however it is put (``credentials``): never
    # kept, whatever was asked. Only ever tightens what the keyword rules found.
    # JSON lines in the text (a canonical value beside its display text) are read as the
    # values they hold, not as punctuation.
    if detected is not Sensitivity.PROHIBITED and credentials.material_flagged(
        text, keys=False, placeholder=False
    ):
        return Sensitivity.PROHIBITED
    return detected


def keyword_sensitivity(text: str) -> Sensitivity:
    """The older keyword rules alone. For serialized material (the repository's JSON),
    whose credentials ``credentials.material_flagged`` reads from the values themselves."""

    if any(pattern.search(text) for pattern in _PROHIBITED_PATTERNS):
        return Sensitivity.PROHIBITED
    if _contains_complete_card_number(text):
        return Sensitivity.PROHIBITED
    if any(pattern.search(text) for pattern in _SENSITIVE_PATTERNS):
        return Sensitivity.SENSITIVE
    return Sensitivity.NORMAL


def legacy_hits_covered(text: str) -> bool:
    """Whether every hit of the older keyword rules lies inside a span ``credentials`` will
    withhold. Only then may a message go on, withheld, instead of being dropped whole: what
    the older rules saw must be exactly what is taken out."""

    folded = unicodedata.normalize("NFKC", text)
    spans = credentials.find(folded)

    def covered(start: int, end: int) -> bool:
        return any(span.start < end and span.end > start for span in spans)

    for pattern in _PROHIBITED_PATTERNS:
        for match in pattern.finditer(folded):
            if not covered(match.start(), match.end()):
                return False
    for match in re.finditer(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)", folded):
        if _luhn_valid(match.group(0)) and not covered(match.start(), match.end()):
            return False
    return True


def classify_withheld(text: str) -> Sensitivity:
    """The sensitivity of text whose credentials and permissions are already withheld.

    The older keyword rules would still see "password is [withheld]" and refuse the
    message whole, losing the facts beside it; they are not asked again here, because
    ``legacy_hits_covered`` held before the text was withheld.
    """

    rest = text.replace(credentials.PLACEHOLDER, " ")
    if credentials.find(rest) or _contains_complete_card_number(rest):
        return Sensitivity.PROHIBITED
    if any(pattern.search(rest) for pattern in _SENSITIVE_PATTERNS):
        return Sensitivity.SENSITIVE
    return Sensitivity.NORMAL


def candidate_persistence_decision(proposal: CandidateProposal) -> CandidatePolicyDecision:
    candidate_text = f"{proposal.display_text}\n{json.dumps(proposal.canonical_value)}"
    detected = keyword_sensitivity(candidate_text)
    if credentials.material_flagged(proposal.display_text, proposal.canonical_value):
        detected = Sensitivity.PROHIBITED
    order = {Sensitivity.NORMAL: 0, Sensitivity.SENSITIVE: 1, Sensitivity.PROHIBITED: 2}
    sensitivity = max((proposal.sensitivity, detected), key=order.__getitem__)

    if sensitivity is Sensitivity.PROHIBITED:
        return CandidatePolicyDecision(
            allowed=False,
            sensitivity=sensitivity,
            rejection_code=MemoryRejectionCode.PROHIBITED_SENSITIVE_CONTENT,
        )
    if sensitivity is Sensitivity.SENSITIVE and not proposal.explicit_user_request:
        return CandidatePolicyDecision(
            allowed=False,
            sensitivity=sensitivity,
            rejection_code=MemoryRejectionCode.SENSITIVE_REQUIRES_EXPLICIT_REQUEST,
        )
    return CandidatePolicyDecision(allowed=True, sensitivity=sensitivity)


def can_recall_sensitivity(
    sensitivity: Sensitivity,
    *,
    directly_relevant: bool,
) -> bool:
    if sensitivity is Sensitivity.PROHIBITED:
        return False
    if sensitivity is Sensitivity.SENSITIVE:
        return directly_relevant
    return True


def deletion_policy(operation: MemoryOperationKind) -> DeletionPolicy:
    if operation is MemoryOperationKind.FORGET:
        return DeletionPolicy(
            operation=operation,
            remove_recallable_content=True,
            remove_derived_indexes=True,
            remove_provenance=False,
            remove_eligible_audit_content=False,
            retain_fingerprint_tombstone_days=FORGET_TOMBSTONE_DAYS,
            automatic_resurrection_blocked=True,
            explicit_reconfirmation_allowed=True,
        )
    if operation is MemoryOperationKind.ERASE_PERMANENTLY:
        return DeletionPolicy(
            operation=operation,
            remove_recallable_content=True,
            remove_derived_indexes=True,
            remove_provenance=True,
            remove_eligible_audit_content=True,
            retain_fingerprint_tombstone_days=0,
            automatic_resurrection_blocked=False,
            explicit_reconfirmation_allowed=True,
        )
    raise ValueError("deletion_policy_requires_forget_or_erase_permanently")


def conflict_policy_decision(
    evidence: ConflictEvidence,
    *,
    target_relationship_deterministic: bool,
) -> ConflictPolicyDecision:
    automatic_evidence = {
        ConflictEvidence.EXPLICIT_CORRECTION,
        ConflictEvidence.LINKED_RETRACTION_REPLACEMENT,
        ConflictEvidence.GROUNDED_SAME_SLOT_ASSERTION,
    }
    if evidence in automatic_evidence and target_relationship_deterministic:
        return ConflictPolicyDecision(
            action=ConflictAction.APPLY_REPLACEMENT,
            outcome=MemoryOutcome.REPLACED,
            rejection_code=None,
            existing_record_stays_active=False,
        )
    return ConflictPolicyDecision(
        action=ConflictAction.NEEDS_REVIEW,
        outcome=MemoryOutcome.NEEDS_REVIEW,
        rejection_code=MemoryRejectionCode.AMBIGUOUS_CONFLICT,
        existing_record_stays_active=True,
    )


def extraction_timing_policy(trigger: ExtractionTrigger) -> ExtractionTimingDecision:
    if trigger in {
        ExtractionTrigger.EXPLICIT_MEMORY_COMMAND,
        ExtractionTrigger.DETERMINISTIC_CORRECTION,
    }:
        return ExtractionTimingDecision(
            timing=ExtractionTiming.BEFORE_RESPONSE,
            use_current_turn_overlay=trigger is ExtractionTrigger.DETERMINISTIC_CORRECTION,
        )
    return ExtractionTimingDecision(
        timing=ExtractionTiming.AFTER_TURN,
        use_current_turn_overlay=False,
    )


def guest_store_kind(*, is_guest: bool) -> GuestStoreKind:
    return GuestStoreKind.EPHEMERAL_PROFILE if is_guest else GuestStoreKind.REGISTERED_PROFILE


def gate_memory_command(
    command: MemoryCommandBase,
    context: MemoryExecutionContext,
) -> MemoryCommandResult | None:
    if context.incognito:
        return MemoryCommandResult.disabled_for(
            command,
            rejection_code=MemoryRejectionCode.INCOGNITO_DISABLED,
            message="Personal memory is disabled in incognito mode.",
        )
    if not context.memory_enabled:
        return MemoryCommandResult.disabled_for(
            command,
            rejection_code=MemoryRejectionCode.MEMORY_DISABLED,
            message="Personal memory is disabled.",
        )
    return None
