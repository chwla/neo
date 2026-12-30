"""Single Phase 4 extraction orchestrator; all writes delegate to Phase 3."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from time import monotonic
from uuid import UUID

from sqlalchemy.orm import Session

from app.repositories.memory import MemoryNotFoundError
from app.services.memory import choices, credentials
from app.services.memory.adapters import (
    ChatMemoryAdapter,
    MemoryAdapterContext,
    StructuredMemoryInput,
)
from app.services.memory.contracts import (
    CandidateIntent,
    CandidateLifecycleState,
    CandidatePersistenceOutcome,
    CanonicalMemorySnapshot,
    EvidenceRole,
    EvidenceSpan,
    MemoryCommandResult,
    MemoryLifecycleState,
    MemoryOutcome,
    MemoryRejectionCode,
    PersistExtractionCandidateCommand,
    Sensitivity,
    SourceKind,
    TargetRevision,
)
from app.services.memory.correction_resolver import (
    CorrectionResolution,
    CorrectionResolutionKind,
    DeterministicCorrectionResolver,
    build_candidate,
    distinct_slot,
)
from app.services.memory.extraction import (
    ExtractionModel,
    ExtractionModelError,
    ExtractionModelTimeout,
)
from app.services.memory.extraction_contracts import (
    CandidateAction,
    CurrentTurnOverride,
    ExtractionCandidateDecision,
    ExtractionDiagnostic,
    ExtractionMode,
    ExtractionRequest,
    ExtractionResult,
    ExtractionStatus,
    GroundingDecision,
    LifecycleHint,
    ModelExtractionInput,
    ModelProposalSummary,
    NormalizedExtractionCandidate,
    PreparsedSpan,
    PreparseKind,
    PreparseResult,
)
from app.services.memory.extraction_diagnostics import (
    ExtractionDiagnosticSink,
    InMemoryExtractionDiagnostics,
)
from app.services.memory.grounding import ground_assertion, ground_retraction
from app.services.memory.idempotency import MemoryIdempotency
from app.services.memory.model_schema import (
    DurabilityHint,
    ModelAssertionProposal,
    ModelOutputError,
    ModelProposalResponse,
    ModelRetractionProposal,
    ModelSourceSpan,
    SubjectHint,
    parse_model_output,
)
from app.services.memory.mutations import together_with
from app.services.memory.normalization import is_current_fact
from app.services.memory.policy import (
    ExtractionTrigger,
    classify_sensitivity,
    classify_withheld,
    extraction_timing_policy,
    legacy_hits_covered,
)
from app.services.memory.preparser import deterministic_model_response, preparse
from app.services.memory.statements import (
    asked_to_remember,
    chooses_otherwise,
    details,
    forbids,
    reverses,
    says_less,
    tells_a_change,
    turned,
    wished_for,
)
from app.services.memory.taxonomy import ANSWER_STYLE, MemoryType, is_answer_style
from app.services.memory.timeline import ChangesSince, erased_since
from app.services.memory.words import lexical_tokens
from app.services.provider_runtime.scheduler import current_token

EXTRACTOR_VERSION = "memory-extractor-v1"
REDACTED_SENSITIVE_ASSERTION = "[sensitive memory]"


#: How close a saved memory has to be for the model to be asked about it, and how many are.
_CLOSE = 0.65
_COMPARED = 2
#: Enough for a wish that changes an earlier one, and what only one statement reaches twice.
_RELATED = 0.5
_ALIKE = 0.9
_REPEATED = 0.8


#: What a person can stop being or doing, so a statement that it ended retires it.
_ENDING_KEYS = frozenset({"employer", "occupation", "current_location"})
_ARTICLES = frozenset({"a", "an", "the", "my", "our"})
_ENDED = "ended"
#: "I don't work at the bakery any more", not "I don't need any more help".
_ANY_MORE = re.compile(
    r"(?:n['’]t|\bnot|\bnever)\b[^.;!?]*\bany\s?more\b(?=\s*(?:[,.;!?]|$))", re.IGNORECASE
)


def _over(text: str) -> bool:
    return not is_current_fact(text) or bool(_ANY_MORE.search(text))

def _same_text(left: str, right: str) -> bool:
    return lexical_tokens(left) == lexical_tokens(right)


def _add_distinct(
    built: list[NormalizedExtractionCandidate], candidate: NormalizedExtractionCandidate
) -> None:
    """Add a fact unless it only repeats part of another one from the same message.

    Models split "I take milk these days, not black" into that and "I take milk these days".
    """

    def told(item: NormalizedExtractionCandidate) -> str:
        return f" {' '.join(lexical_tokens(item.proposal.display_text))} "

    if candidate.proposal.memory_type is not MemoryType.IDENTITY:
        for index, other in enumerate(built):
            if other.proposal.memory_type is MemoryType.IDENTITY:
                continue
            if told(candidate) in told(other):
                return
            if told(other) in told(candidate):
                built[index] = candidate
                return
    built.append(candidate)


def _adapted(
    candidate: NormalizedExtractionCandidate,
    related: CorrectionResolution,
    records: tuple[CanonicalMemorySnapshot, ...],
) -> NormalizedExtractionCandidate:
    """``candidate`` as it has to be written for what the comparison found."""

    proposal = candidate.proposal
    if related.kind is CorrectionResolutionKind.RECONFIRM:
        # The same fact: the saved record is confirmed as it is.
        target = related.targets[0]
        same = {
            name: getattr(target, name)
            for name in ("memory_type", "domain_key", "slot_key", "cardinality",
                         "canonical_value", "display_text", "sensitivity")
        }
        return candidate.model_copy(update={"proposal": proposal.model_copy(update=same)})
    if related.kind is CorrectionResolutionKind.REPLACE:
        target = related.targets[0]
        if is_answer_style(proposal.slot_key) and target.memory_type is proposal.memory_type:
            # What was a plain preference is now one that chat follows.
            return candidate.model_copy(
                update={
                    "explicit_slot_change": target.slot_key != proposal.slot_key,
                    "explicit_domain_change": target.domain_key != proposal.domain_key,
                }
            )
        return candidate
    if any(item.slot_key == proposal.slot_key for item in records):
        # Another fact about the same value ("cats") must not land in its slot.
        return candidate.model_copy(
            update={
                "proposal": proposal.model_copy(
                    update={"slot_key": distinct_slot(proposal.slot_key, proposal.display_text)}
                )
            }
        )
    return candidate


class CurrentTurnOverrideBuilder:
    """Derive prompt suppression authority from final typed outcomes, never target discovery."""

    def __init__(self, *, owner_id: str, source_message_id: str) -> None:
        self.owner_id = owner_id
        self.source_message_id = source_message_id
        self._suppressed_ids: list[UUID] = []
        self._suppressed_slots: list[str] = []
        self._candidate_target_ids: list[UUID] = []
        self._unresolved_slots: list[str] = []
        self._unresolved_hints: list[str] = []

    @staticmethod
    def _unique(items):
        return tuple(dict.fromkeys(items))

    def record_candidate_targets(
        self,
        targets: tuple[CanonicalMemorySnapshot, ...],
        *,
        unresolved: bool = False,
    ) -> None:
        self._candidate_target_ids.extend(item.memory_id for item in targets)
        if unresolved:
            self._unresolved_slots.extend(item.slot_key for item in targets)

    def record_unresolved_hint(self, hint: str) -> None:
        self._unresolved_hints.append(hint)

    def record_final_outcome(
        self,
        resolution: CorrectionResolutionKind,
        targets: tuple[CanonicalMemorySnapshot, ...],
        decision: ExtractionCandidateDecision,
    ) -> None:
        self.record_candidate_targets(targets, unresolved=decision.review_required)
        replacement_applied = (
            resolution is CorrectionResolutionKind.REPLACE
            and decision.action is CandidateAction.REPLACE
            and decision.outcome == MemoryOutcome.REPLACED.value
            and not decision.review_required
        )
        retraction_applied = (
            resolution is CorrectionResolutionKind.RETRACT
            and decision.action in {CandidateAction.RETRACT, CandidateAction.FORGET}
            and decision.outcome in {"archived", "forgotten", "erased_permanently"}
            and not decision.review_required
        )
        if replacement_applied or retraction_applied:
            self._suppressed_ids.extend(item.memory_id for item in targets)
            self._suppressed_slots.extend(item.slot_key for item in targets)

    def build(
        self,
        *,
        status: ExtractionStatus,
        sensitivity: Sensitivity,
        positive_current_assertion,
        confidence: float,
    ) -> CurrentTurnOverride:
        publish_semantics = status in {ExtractionStatus.APPLIED, ExtractionStatus.NEEDS_REVIEW}
        if sensitivity is Sensitivity.PROHIBITED or not publish_semantics:
            return CurrentTurnOverride(
                owner_id=self.owner_id,
                source_message_id=self.source_message_id,
                sensitivity=sensitivity,
            )
        review_required = status is ExtractionStatus.NEEDS_REVIEW
        suppressed_ids = () if review_required else self._unique(self._suppressed_ids)
        suppressed_slots = () if review_required else self._unique(self._suppressed_slots)
        positive = positive_current_assertion if sensitivity is Sensitivity.NORMAL else None
        redacted = (
            REDACTED_SENSITIVE_ASSERTION
            if sensitivity is Sensitivity.SENSITIVE and positive_current_assertion is not None
            else None
        )
        unresolved_hints = (
            self._unique(self._unresolved_hints) if sensitivity is Sensitivity.NORMAL else ()
        )
        return CurrentTurnOverride(
            owner_id=self.owner_id,
            source_message_id=self.source_message_id,
            suppressed_memory_ids=suppressed_ids,
            suppressed_slot_keys=suppressed_slots,
            candidate_target_memory_ids=self._unique(self._candidate_target_ids),
            unresolved_conflict_slot_keys=self._unique(self._unresolved_slots),
            positive_current_assertion=positive,
            redacted_current_assertion=redacted,
            sensitivity=sensitivity,
            review_required=review_required,
            contradicted_memory_ids=suppressed_ids,
            contradicted_slot_keys=suppressed_slots,
            unresolved_target_hints=unresolved_hints,
            confidence=confidence,
            contradiction_deterministic=bool(suppressed_ids),
        )


class MemoryExtractionCoordinator:
    def __init__(
        self,
        adapter: ChatMemoryAdapter,
        *,
        model: ExtractionModel | None = None,
        model_factory: Callable[[], ExtractionModel] | None = None,
        resolver: DeterministicCorrectionResolver | None = None,
        diagnostics: ExtractionDiagnosticSink | None = None,
        duplicate_finder=None,
        duplicate_threshold: float = 0.93,
    ) -> None:
        self.adapter = adapter
        self.model = model
        self._model_factory = model_factory
        self.resolver = resolver or DeterministicCorrectionResolver()
        self.diagnostics = diagnostics or InMemoryExtractionDiagnostics()
        self.duplicate_finder = duplicate_finder
        self.duplicate_threshold = duplicate_threshold

    def _model(self) -> ExtractionModel | None:
        if self.model is None and self._model_factory is not None:
            self.model = self._model_factory()
        return self.model

    def _related(
        self,
        candidate: NormalizedExtractionCandidate,
        resolution: CorrectionResolution,
        records: tuple[CanonicalMemorySnapshot, ...],
        said: str,
    ) -> CorrectionResolution | None:
        """Ask the model whether a new fact repeats or replaces one that is saved.

        Values and words cannot tell: "I love cats" and "I hate cats" are about the same
        value, "distances in miles" and "distances in kilometres" nearly the same words, and
        "keep it brief" and "short answers" share none. Only the closest memories are asked
        about, and nothing is asked when none is close. Where the model could be wrong, both
        are kept: a repetition costs less than a lost memory.

        None when there is no answer: the rules decide as they do without a model.
        """

        proposal = candidate.proposal
        if proposal.memory_type is MemoryType.IDENTITY:
            return None
        if _over(proposal.display_text):
            # "I don't work at the bakery any more" ends "a bakery", whichever slot a model
            # filed it under. Names and ages never end this way.
            told = set(lexical_tokens(proposal.display_text))
            over = tuple(
                item
                for item in records
                if item.memory_type is MemoryType.IDENTITY
                and item.subject_key == proposal.subject_key
                and item.slot_key.rsplit(":", 1)[-1] in _ENDING_KEYS
                and (named := set(lexical_tokens(item.display_text)) - _ARTICLES)
                and named <= told
            )
            if over:
                return CorrectionResolution(CorrectionResolutionKind.REPLACE, _ENDED, over)
        style = is_answer_style(proposal.slot_key)
        pool = {
            item.memory_id: item
            for item in records
            if item.subject_key == proposal.subject_key
            and item.memory_type is not MemoryType.IDENTITY
            and (not style or item.memory_type is MemoryType.PREFERENCE)
            and item.scope_type == proposal.scope_type
            and item.scope_project_id == proposal.scope_project_id
        }
        if any(_same_text(item.display_text, proposal.display_text) for item in pool.values()):
            return None
        for item in pool.values():
            if turned(item.display_text, proposal.display_text) or (
                style and (
                    chooses_otherwise(item.display_text, proposal.display_text)
                    or reverses(item.display_text, proposal.display_text)
                )
            ):
                return CorrectionResolution(
                    CorrectionResolutionKind.REPLACE, "compared_replaces", (item,)
                )
        near = getattr(self.duplicate_finder, "near", None)
        scores = dict(near(proposal.display_text, frozenset(pool))) if near and pool else {}
        words = set(lexical_tokens(proposal.display_text))

        def closeness(item: CanonicalMemorySnapshot) -> float:
            if item in resolution.targets:
                return 1.0
            if item.memory_id in scores:
                return scores[item.memory_id]
            # Not in the index, or there is none.
            return len(words & set(lexical_tokens(item.display_text))) / max(1, len(words))

        # "Long answers" and "actually, short ones" are further apart than two wordings of one.
        changed = tells_a_change(said, denied=False)
        enough = _RELATED if style and changed else _CLOSE
        close = sorted(
            (item for item in pool.values() if closeness(item) >= enough),
            key=closeness,
            reverse=True,
        )[:_COMPARED]
        compare = getattr(self._model(), "compare", None) if close else None
        if compare is None:
            return None
        relation = None
        for item in close:
            try:
                relation = compare(item.display_text, proposal.display_text)
            except ExtractionModelError:
                token = current_token.get()
                if token is not None and token.cancelled:
                    raise
                return None
            if relation is None:
                return None
            if relation == "separate":
                continue
            other = details(proposal.display_text) - details(item.display_text)
            if style and closeness(item) < _REPEATED and (
                forbids(item.display_text) and forbids(proposal.display_text)
            ):
                continue  # "No slang" and "no Latin" never stand in each other's way
            if style or is_answer_style(item.slot_key):
                # The latest wording counts, whichever of the two it is.
                kind = CorrectionResolutionKind.REPLACE
            elif says_less(item.display_text, proposal.display_text):
                kind = CorrectionResolutionKind.RECONFIRM
            elif relation == "replaces":
                if item not in resolution.targets and not tells_a_change(said) and (
                    other or closeness(item) < _ALIKE
                ):
                    continue
                kind = CorrectionResolutionKind.REPLACE
            elif other and changed:
                kind = CorrectionResolutionKind.REPLACE  # the same question, another answer
            elif other:
                continue  # another name, day or number: not the same after all
            else:
                kind = CorrectionResolutionKind.RECONFIRM
            return CorrectionResolution(kind, f"compared_{relation}", (item,))
        if relation is None:
            return None
        return CorrectionResolution(CorrectionResolutionKind.CREATE, "separate_from_saved")

    def _resolve(
        self,
        request: ExtractionRequest,
        candidate: NormalizedExtractionCandidate,
        records: tuple[CanonicalMemorySnapshot, ...],
    ) -> tuple[NormalizedExtractionCandidate, CorrectionResolution]:
        """What a new fact means for the memories there are, and the fact as it is then saved."""

        resolution = self.resolver.resolve(candidate, records)
        related = None
        if request.mode is not ExtractionMode.FOREGROUND_DETERMINISTIC and resolution.kind in {
            CorrectionResolutionKind.CREATE,
            CorrectionResolutionKind.RECONFIRM,
        }:
            related = self._related(candidate, resolution, records, request.user_message)
        if related is not None:
            candidate, resolution = _adapted(candidate, related, records), related
        elif resolution.kind is CorrectionResolutionKind.CREATE:
            restated = self._semantic_duplicate(candidate, records)
            if restated is not None:
                resolution = CorrectionResolution(
                    CorrectionResolutionKind.RECONFIRM,
                    "semantic_active_duplicate",
                    (restated,),
                )
        if resolution.kind is CorrectionResolutionKind.RECONFIRM and resolution.targets:
            # Recognising a restatement is not enough on its own.  The write
            # kernel matches on the canonical fingerprint, and the slot key is
            # part of that fingerprint, so a candidate the resolver matched to
            # a record in a different slot still hashed differently and was
            # written as a second copy.  The model naming another dimension
            # for one preference does not make it another preference: adopt
            # the slot of the record this restates.
            target = resolution.targets[0]
            if target.slot_key != candidate.proposal.slot_key:
                proposal = candidate.proposal.model_copy(
                    update={
                        "slot_key": target.slot_key,
                        "cardinality": target.cardinality,
                    }
                )
                candidate = candidate.model_copy(update={"proposal": proposal})
        return candidate, resolution

    @staticmethod
    def _requested(
        request: ExtractionRequest, response: ModelProposalResponse | None
    ) -> ModelProposalResponse | None:
        """Add what the user asked to remember, or wished for "from now on", and the model left
        out, in their own words."""

        covered = [
            (span.start, span.end)
            for item in (response.assertions if response else ())
            for span in item.source_spans
            if span.message_id == request.message_id
        ]
        missing = []
        wishes = wished_for(request.user_message)
        for start, end, value in (*asked_to_remember(request.user_message), *wishes):
            at = request.user_message.find(value, start, end) if value else -1
            if at < 0 or any(left < end and start < right for left, right in covered):
                continue
            missing.append(
                ModelAssertionProposal(
                    proposal_id=f"requested-{start}",
                    source_spans=(
                        ModelSourceSpan(
                            message_id=request.message_id,
                            start=at,
                            end=at + len(value),
                            quoted_text=value,
                        ),
                    ),
                    subject_hint=SubjectHint.USER,
                    memory_type_hint=(
                        MemoryType.PREFERENCE if (start, end, value) in wishes
                        else MemoryType.KNOWLEDGE
                    ),
                    slot_hint=ANSWER_STYLE if (start, end, value) in wishes else None,
                    typed_value=value,
                    display_hint=value,
                    durability=DurabilityHint.DURABLE,
                    confidence=0.99,
                    sensitivity_hint=Sensitivity.NORMAL,
                )
            )
        if not missing:
            return response
        base = response or ModelProposalResponse()
        return base.model_copy(update={"assertions": (*base.assertions, *missing)})

    def _semantic_duplicate(
        self,
        candidate: NormalizedExtractionCandidate,
        records: tuple[CanonicalMemorySnapshot, ...],
    ) -> CanonicalMemorySnapshot | None:
        """Find an active record already meaning what this candidate says.

        Only reached once the deterministic resolver has decided this is a new
        fact, so this is the last check before a second copy of one memory is
        written.  Comparison is restricted to records the candidate could
        legitimately be a restatement of (same subject, type, domain and scope)
        so a semantic near-miss can never reach across categories.
        """

        if self.duplicate_finder is None:
            return None
        proposal = candidate.proposal
        comparable = {
            item.memory_id: item
            for item in records
            if item.subject_key == proposal.subject_key
            and item.memory_type is proposal.memory_type
            and item.domain_key == proposal.domain_key
            and item.scope_type == proposal.scope_type
            and item.scope_project_id == proposal.scope_project_id
        }
        if not comparable:
            return None
        try:
            match = self.duplicate_finder(
                proposal.display_text,
                frozenset(comparable),
                threshold=self.duplicate_threshold,
            )
        except Exception:
            # Not noticing a duplicate leaves the store exactly as it was before
            # this check existed; letting the failure escape would lose a memory
            # the user asked to keep.
            return None
        return comparable.get(match) if match is not None else None

    def process(
        self,
        request: ExtractionRequest,
        context: MemoryAdapterContext,
        *,
        transport: str = "sync",
        withdrawn: Callable[[], str | None] = lambda: None,
    ) -> ExtractionResult:
        """Find and save what a message says, never a credential or a standing permission.

        Before anything reads the message (rules, model, grounding, excerpts), what it says
        of a credential or a permission is taken out (``credentials.beside``), and every
        value in the conversation window is withheld (``credentials.withhold``), so the facts
        beside them can still be kept and nothing downstream ever holds the value. The result
        says which kinds were withheld (reason codes only, never the text).
        """

        prepared, withheld = _withhold_request(request)
        result = self._process(
            prepared, context, transport=transport, withdrawn=withdrawn, withheld=bool(withheld)
        )
        if not withheld:
            return result
        codes = tuple(f"{kind}_withheld" for kind in sorted(withheld))
        diagnostic = result.diagnostic.model_copy(
            update={"reason_codes": (*result.diagnostic.reason_codes, *codes)}
        )
        return result.model_copy(update={"diagnostic": diagnostic})

    def _process(
        self,
        request: ExtractionRequest,
        context: MemoryAdapterContext,
        *,
        transport: str = "sync",
        withdrawn: Callable[[], str | None] = lambda: None,
        withheld: bool = False,
    ) -> ExtractionResult:
        """Find and save what a message says.

        ``withdrawn`` is asked right before anything is saved, as the model may have taken a
        while: a reason why nothing may be, such as memory having been switched off.
        """

        if transport not in {"sync", "stream"}:
            raise ValueError("unsupported_chat_transport")
        gated = self._gate(request, context)
        if gated is not None:
            return gated
        source_sensitivity = (
            classify_withheld(request.user_message)
            if withheld
            else classify_sensitivity(request.user_message)
        )
        if source_sensitivity is Sensitivity.PROHIBITED:
            prohibited = PreparseResult(
                kind=PreparseKind.IGNORE,
                reason="prohibited_source_rejected_before_model",
                sensitive_content_redacted=True,
            )
            return self._finish(
                request,
                prohibited,
                timing="not_run",
                status=ExtractionStatus.REJECTED,
                model_summary=self._empty_model_summary(),
                reason_codes=("prohibited_source_rejected_before_model",),
                sensitivity=Sensitivity.PROHIBITED,
            )
        parsed = preparse(request)
        timing = self._timing(request, parsed)

        if parsed.kind is PreparseKind.IGNORE:
            return self._finish(
                request,
                parsed,
                timing=timing,
                status=ExtractionStatus.NO_ACTION,
                model_summary=self._empty_model_summary(),
                reason_codes=(parsed.reason,),
                sensitivity=source_sensitivity,
            )

        response, model_summary, model_error, model_meta = self._proposals(request, parsed)
        token = current_token.get()
        if (
            request.mode is not ExtractionMode.FOREGROUND_DETERMINISTIC
            and not parsed.deterministic
            and (response is not None or token is None or not token.cancelled)
        ):
            response = self._requested(request, response)
            if response is not None:
                model_error = None
        # Every proposal there is, whoever made it, and nothing compared, copied or saved yet.
        guard = _CountersignGuard(request)
        response, parsed, withheld_reasons = guard.screen(response, parsed)
        if source_sensitivity is Sensitivity.SENSITIVE:
            model_summary = model_summary.model_copy(update={"raw_output_hash": None})
        if model_error is not None or response is None:
            review = self._persist_grounded_preparse_review(
                request,
                context,
                parsed,
                timing=timing,
                model_summary=model_summary,
                model_error=model_error or "proposal_generation_failed",
                model_meta=model_meta,
                sensitivity=source_sensitivity,
                guard=guard,
            )
            if review is not None:
                return review
            status = (
                ExtractionStatus.NEEDS_REVIEW
                if parsed.kind is PreparseKind.AMBIGUOUS
                else ExtractionStatus.FAILED
            )
            return self._finish(
                request,
                parsed,
                timing=timing,
                status=status,
                model_summary=model_summary,
                reason_codes=(model_error or "proposal_generation_failed",),
                model_meta=model_meta,
                sensitivity=source_sensitivity,
            )

        response, capped_count = self._apply_candidate_cap(request, response)
        if capped_count:
            model_summary = model_summary.model_copy(update={"capped_count": capped_count})
        response, nested_count = self._drop_nested_assertions(response)
        if nested_count:
            reason_codes_nested = ("nested_assertion_dropped",)
        else:
            reason_codes_nested = ()

        grounding: list[GroundingDecision] = []
        grounded_retractions: list[ModelRetractionProposal] = []
        retraction_grounding: dict[str, GroundingDecision] = {}
        for item in response.retractions:
            decision = ground_retraction(request, item)
            grounding.append(decision)
            retraction_grounding[item.proposal_id] = decision
            if decision.accepted:
                grounded_retractions.append(item)

        assertion_grounding: dict[str, GroundingDecision] = {}
        for item in response.assertions:
            decision = ground_assertion(request, item)
            grounding.append(decision)
            assertion_grounding[item.proposal_id] = decision

        built: list[NormalizedExtractionCandidate] = []
        decisions: list[ExtractionCandidateDecision] = []
        reason_codes: list[str] = list(reason_codes_nested)
        for item in response.assertions:
            candidate = build_candidate(
                request,
                item,
                assertion_grounding[item.proposal_id],
                tuple(grounded_retractions),
            )
            if candidate.candidate is None:
                review = candidate.review_required
                decisions.append(
                    ExtractionCandidateDecision(
                        action=CandidateAction.REVIEW if review else CandidateAction.REJECT,
                        reason=candidate.reason,
                        review_required=review,
                    )
                )
                reason_codes.append(candidate.reason)
                continue
            # Again, as it would be saved: a short quote may have become its whole sentence.
            refused = guard.refuses_candidate(candidate.candidate)
            if refused is not None:
                withheld_reasons.append(refused)
            else:
                _add_distinct(built, candidate.candidate)
        for refused in withheld_reasons:
            decisions.append(
                ExtractionCandidateDecision(action=CandidateAction.REJECT, reason=refused)
            )
            reason_codes.append(refused)
        if withheld_reasons:
            # Hashes of output that holds what was withheld go too, as for a sensitive turn.
            model_summary = model_summary.model_copy(update={"raw_output_hash": None})
            model_meta = {**model_meta, "response_content_hash": None}

        effective_sensitivity = source_sensitivity
        if any(item.proposal.sensitivity is Sensitivity.SENSITIVE for item in built):
            effective_sensitivity = Sensitivity.SENSITIVE
            model_summary = model_summary.model_copy(update={"raw_output_hash": None})

        records = ()
        if built or grounded_retractions:
            records = self.adapter.list_active_memories(
                context,
                include_archived=parsed.lifecycle_hint is LifecycleHint.RESTORE,
            )
        active_records = tuple(
            item for item in records if item.status is MemoryLifecycleState.ACTIVE
        )
        override_builder = CurrentTurnOverrideBuilder(
            owner_id=request.owner_id,
            source_message_id=request.message_id,
        )

        # Every question to the model comes before the first write: one of them may be cut
        # short for someone's message, and the run then starts again.
        prepared = []
        for candidate in built:
            status = self.adapter.candidate_status(context, candidate.proposal.proposal_id)
            resolution = None
            if status is None or status.state not in {
                CandidateLifecycleState.APPLIED,
                CandidateLifecycleState.NEEDS_REVIEW,
            }:
                candidate, resolution = self._resolve(request, candidate, active_records)
            prepared.append((candidate, status, resolution))
        # "I don't work at the bakery any more, I work at a school now": where the school takes
        # the bakery's place, the bakery is not ended on its own as well.
        taken = {
            item.memory_id
            for _candidate, _status, resolution in prepared
            if resolution is not None
            and resolution.kind is CorrectionResolutionKind.REPLACE
            and resolution.reason != _ENDED
            for item in resolution.targets
        }
        prepared = [
            (
                candidate,
                status,
                replace(resolution, targets=tuple(
                    item for item in resolution.targets if item.memory_id not in taken
                ))
                if resolution is not None and resolution.reason == _ENDED
                else resolution,
            )
            for candidate, status, resolution in prepared
        ]
        since = ChangesSince()
        if built and request.said_at is not None:
            since = self.adapter.changes_since(context, request.said_at)
        reason = withdrawn()
        if reason is not None:
            return self._finish(
                request,
                parsed,
                timing=timing,
                status=ExtractionStatus.NO_ACTION,
                model_summary=model_summary,
                reason_codes=(reason,),
                model_meta=model_meta,
                sensitivity=source_sensitivity,
            )

        for candidate, status, resolution in prepared:
            if status is not None and status.state is CandidateLifecycleState.APPLIED:
                decisions.append(
                    ExtractionCandidateDecision(
                        candidate_id=status.candidate_id,
                        action=CandidateAction.IDEMPOTENT_REPLAY,
                        reason="candidate_already_applied",
                        operation_id=status.applied_operation_id,
                        outcome=(
                            status.decision_outcome.value if status.decision_outcome else None
                        ),
                    )
                )
                continue
            if status is not None and status.state is CandidateLifecycleState.NEEDS_REVIEW:
                decisions.append(
                    ExtractionCandidateDecision(
                        candidate_id=status.candidate_id,
                        action=CandidateAction.REVIEW,
                        reason="candidate_already_requires_review",
                        review_required=True,
                    )
                )
                continue

            if request.said_at is not None:  # the person may have gone on in the meantime
                since = self.adapter.changes_since(context, request.said_at)
            targets = resolution.targets
            outdated = None
            if since.removed_like(candidate.proposal.memory_type, candidate.proposal.slot_key):
                outdated = "removed_after_it_was_said"
            elif resolution.kind is not CorrectionResolutionKind.RECONFIRM and any(
                item.memory_id in since.newer for item in targets
            ):
                outdated = "something_newer_is_saved"
            if outdated is not None:
                decisions.append(
                    ExtractionCandidateDecision(
                        candidate_id=candidate.proposal.proposal_id,
                        action=CandidateAction.REJECT,
                        reason=outdated,
                    )
                )
                reason_codes.append(outdated)
                continue
            if (
                resolution.kind is CorrectionResolutionKind.REPLACE
                and not is_answer_style(candidate.proposal.slot_key)
                and (
                    resolution.reason == _ENDED
                    or not is_current_fact(candidate.proposal.display_text)
                )
            ):
                if not targets:
                    decisions.append(
                        ExtractionCandidateDecision(
                            candidate_id=candidate.proposal.proposal_id,
                            action=CandidateAction.REJECT,
                            reason="ended_by_what_replaces_it",
                        )
                    )
                    reason_codes.append("ended_by_what_replaces_it")
                    continue
                # "I no longer have a dog": nothing new to save, and the old one is over.
                # It is archived, not deleted: nobody asked for that.
                spans = tuple(
                    ModelSourceSpan(
                        message_id=item.message_id,
                        start=item.start,
                        end=item.end,
                        quoted_text=request.authorized_user_messages()[item.message_id][
                            item.start : item.end
                        ],
                    )
                    for item in candidate.grounding_spans
                )
                for target in targets:
                    applied = self._apply_retraction(
                        request,
                        context,
                        ModelRetractionProposal(
                            proposal_id=f"ended-{candidate.proposal.proposal_id}",
                            source_spans=spans,
                            subject_hint=SubjectHint.USER,
                            old_value_hint=target.display_text,
                            confidence=candidate.proposal.confidence,
                        ),
                        target.memory_id,
                        target.revision,
                        LifecycleHint.ARCHIVE,
                    )
                    decisions.append(applied)
                    override_builder.record_final_outcome(
                        CorrectionResolutionKind.RETRACT, (target,), applied
                    )
                continue
            if not targets:
                for hint in candidate.old_value_hints:
                    override_builder.record_unresolved_hint(hint)

            saving, asked = choices.saving(), _was_asked_for(candidate, request)
            if saving is choices.Saving.WHEN_ASKED and not asked:
                # "Remember that the key is under the mat. I love opera.": the mat only.
                decisions.append(
                    ExtractionCandidateDecision(
                        candidate_id=candidate.proposal.proposal_id,
                        action=CandidateAction.REJECT,
                        reason=ONLY_WHEN_ASKED,
                    )
                )
                reason_codes.append(ONLY_WHEN_ASKED)
                continue
            review_required = (
                resolution.kind is CorrectionResolutionKind.NEEDS_REVIEW
                or parsed.kind is PreparseKind.AMBIGUOUS
                or candidate.proposal.confidence < 0.85
                or request.mode is ExtractionMode.SUGGESTION_ONLY
                or candidate.expires_at is not None
            )
            ask_first = not asked and (
                candidate.ask_first or saving is choices.Saving.AFTER_YES
            )
            if review_required or ask_first:
                review_reason = ASKS_FIRST if not review_required else (
                    "typed_expiry_requires_review"
                    if candidate.expires_at is not None
                    else (
                        "preparse_ambiguity_requires_review"
                        if parsed.kind is PreparseKind.AMBIGUOUS
                        and resolution.kind is not CorrectionResolutionKind.NEEDS_REVIEW
                        else resolution.reason
                    )
                )
                proposed = candidate
                if resolution.kind is CorrectionResolutionKind.REPLACE:
                    # What it takes the place of is part of the question.
                    proposed = _in_place_of(candidate, targets)
                persisted = self._persist_candidate(
                    request,
                    context,
                    proposed,
                    tuple(grounded_retractions),
                    retraction_grounding,
                    model_summary,
                    needs_review=True,
                    reason=review_reason,
                )
                if persisted is None:
                    decisions.append(
                        ExtractionCandidateDecision(
                            candidate_id=candidate.proposal.proposal_id,
                            action=CandidateAction.REJECT,
                            reason="candidate_persistence_rejected",
                        )
                    )
                    reason_codes.append("candidate_persistence_rejected")
                    continue
                decisions.append(
                    ExtractionCandidateDecision(
                        candidate_id=persisted,
                        action=CandidateAction.REVIEW,
                        reason=review_reason,
                        review_required=True,
                        memory_ids=tuple(item.memory_id for item in targets),
                    )
                )
                override_builder.record_candidate_targets(targets, unresolved=True)
                reason_codes.append(review_reason)
                continue

            if resolution.kind is CorrectionResolutionKind.REPLACE:
                candidate = _in_place_of(candidate, targets)

            persisted = self._persist_candidate(
                request,
                context,
                candidate,
                tuple(grounded_retractions),
                retraction_grounding,
                model_summary,
                needs_review=False,
                reason=resolution.reason,
            )
            if persisted is None:
                decisions.append(
                    ExtractionCandidateDecision(
                        candidate_id=candidate.proposal.proposal_id,
                        action=CandidateAction.REJECT,
                        reason="candidate_persistence_rejected",
                    )
                )
                reason_codes.append("candidate_persistence_rejected")
                continue
            with together_with(_unless_erased(request.said_at)):
                applied = self._apply_candidate(
                    request,
                    context,
                    candidate,
                    resolution.kind,
                    targets,
                    transport=transport,
                )
            decisions.append(applied)
            override_builder.record_final_outcome(resolution.kind, targets, applied)

        linked_groups = {
            item.correction_group for item in response.assertions if item.correction_group
        }
        pure_retractions = tuple(
            item
            for item in grounded_retractions
            if not item.correction_group or item.correction_group not in linked_groups
        )
        for retraction in pure_retractions:
            eligible = records
            if parsed.lifecycle_hint is not LifecycleHint.RESTORE:
                eligible = active_records
            resolution = self.resolver.resolve_retraction(retraction, eligible)
            if resolution.kind is not CorrectionResolutionKind.RETRACT:
                decisions.append(
                    ExtractionCandidateDecision(
                        action=CandidateAction.REVIEW,
                        reason=resolution.reason,
                        review_required=True,
                        memory_ids=tuple(item.memory_id for item in resolution.targets),
                    )
                )
                override_builder.record_candidate_targets(
                    resolution.targets,
                    unresolved=True,
                )
                override_builder.record_unresolved_hint(retraction.old_value_hint)
                reason_codes.append(resolution.reason)
                continue
            # Every target here holds the same value, so all of them are the fact
            # the user asked to remove.  Retracting only the first left the
            # duplicates active and the value returned on the next recall.
            targets = resolution.targets
            if request.said_at is not None:
                # "Forget my name", read late, is not about the name written there since.
                since = self.adapter.changes_since(context, request.said_at)
                targets = tuple(item for item in targets if item.memory_id not in since.newer)
                if not targets:
                    decisions.append(
                        ExtractionCandidateDecision(
                            action=CandidateAction.REJECT, reason="something_newer_is_saved"
                        )
                    )
                    reason_codes.append("something_newer_is_saved")
                    continue
            for target in targets:
                applied = self._apply_retraction(
                    request,
                    context,
                    retraction,
                    target.memory_id,
                    target.revision,
                    parsed.lifecycle_hint,
                )
                decisions.append(applied)
                override_builder.record_final_outcome(
                    CorrectionResolutionKind.RETRACT,
                    (target,),
                    applied,
                )

        positive = next(
            (
                item.typed_value
                for item in response.assertions
                if assertion_grounding[item.proposal_id].accepted
            ),
            None,
        )
        confidence = max(
            (item.confidence for item in response.assertions),
            default=max((item.confidence for item in response.retractions), default=0.0),
        )
        if any(item.review_required for item in decisions):
            final_status = ExtractionStatus.NEEDS_REVIEW
        elif any(
            item.action
            in {
                CandidateAction.CREATE,
                CandidateAction.RECONFIRM,
                CandidateAction.REPLACE,
                CandidateAction.RETRACT,
                CandidateAction.FORGET,
                CandidateAction.IDEMPOTENT_REPLAY,
            }
            for item in decisions
        ):
            final_status = ExtractionStatus.APPLIED
        elif decisions:
            final_status = ExtractionStatus.REJECTED
        else:
            final_status = ExtractionStatus.NO_ACTION
        if capped_count:
            reason_codes.append("automatic_candidate_cap_applied")
        override = override_builder.build(
            status=final_status,
            sensitivity=effective_sensitivity,
            positive_current_assertion=positive,
            confidence=confidence,
        )
        return self._finish(
            request,
            parsed,
            timing=timing,
            status=final_status,
            model_summary=model_summary,
            grounding=tuple(grounding),
            decisions=tuple(decisions),
            override=override,
            reason_codes=tuple(reason_codes),
            model_meta=model_meta,
            sensitivity=effective_sensitivity,
        )

    def _gate(
        self,
        request: ExtractionRequest,
        context: MemoryAdapterContext,
    ) -> ExtractionResult | None:
        flags = self.adapter.coordinator.flags
        placeholder = PreparseResult(kind=PreparseKind.IGNORE, reason="extraction_not_started")
        reason = None
        if request.owner_id != context.execution.validated_owner():
            reason = "request_owner_context_mismatch"
        elif request.message_id != context.message_id:
            reason = "request_message_context_mismatch"
        elif request.conversation_id != context.conversation_id:
            reason = "request_conversation_context_mismatch"
        elif request.session_id != context.session_id:
            reason = "request_session_context_mismatch"
        elif request.incognito or context.execution.is_incognito:
            reason = "incognito_extraction_disabled"
        elif not request.memory_enabled or not context.execution.memory_enabled:
            reason = "memory_disabled_extraction"
        elif not flags.extraction_enabled:
            reason = "memory_extraction_disabled"
        elif (
            request.mode is ExtractionMode.FOREGROUND_DETERMINISTIC
            and not flags.foreground_extraction_enabled
        ):
            reason = "foreground_extraction_disabled"
        elif (
            request.mode is ExtractionMode.POST_TURN_AUTOMATIC
            and not flags.post_turn_extraction_enabled
        ):
            reason = "post_turn_extraction_disabled"
        elif len(request.user_message) > flags.extraction_max_input_chars:
            reason = "extraction_input_too_large"
        if reason is None:
            return None
        status = (
            ExtractionStatus.REJECTED if reason.endswith("mismatch") else ExtractionStatus.DISABLED
        )
        return self._finish(
            request,
            placeholder,
            timing="not_run",
            status=status,
            model_summary=self._empty_model_summary(),
            reason_codes=(reason,),
        )

    def _proposals(
        self,
        request: ExtractionRequest,
        parsed: PreparseResult,
    ) -> tuple[
        ModelProposalResponse | None,
        ModelProposalSummary,
        str | None,
        dict[str, object],
    ]:
        deterministic_kinds = {
            PreparseKind.DETERMINISTIC_ASSERTION,
            PreparseKind.DETERMINISTIC_CORRECTION,
            PreparseKind.EXPLICIT_LIFECYCLE,
            PreparseKind.EXPLICIT_BATCH,
        }
        if parsed.kind in deterministic_kinds and parsed.deterministic:
            response = deterministic_model_response(parsed)
            raw_hash = hashlib.sha256(
                json.dumps(response.model_dump(mode="json"), sort_keys=True).encode()
            ).hexdigest()
            return (
                response,
                ModelProposalSummary(
                    called=False,
                    assertion_count=len(response.assertions),
                    retraction_count=len(response.retractions),
                    exclusion_count=len(response.exclusions),
                    raw_output_hash=raw_hash,
                ),
                None,
                {},
            )
        if request.mode is ExtractionMode.FOREGROUND_DETERMINISTIC:
            return None, self._empty_model_summary(), "foreground_structure_not_deterministic", {}
        model = self._model()
        if model is None:
            return None, self._empty_model_summary(), "extraction_model_not_configured", {}

        visible = ModelExtractionInput.from_trusted_request(request)
        started = monotonic()
        last_error = "model_output_invalid"
        response_meta: dict[str, object] = {}
        for attempt in range(2):
            try:
                model_response = model.extract(visible)
                response_meta = {
                    "model_version": model_response.model_version,
                    "prompt_version": model_response.prompt_version,
                    "provider_kind": model_response.metadata.provider_kind,
                    "http_status": model_response.metadata.http_status,
                    "response_envelope_shape": (model_response.metadata.response_envelope_shape),
                    "content_present": model_response.metadata.content_present,
                    "content_byte_length": model_response.metadata.content_byte_length,
                    "response_content_hash": (model_response.metadata.response_content_hash),
                    "sanitized_provider_error_code": (
                        model_response.metadata.sanitized_failure_code
                    ),
                    "provider_timeout_stage": model_response.metadata.timeout_stage,
                }
                response = parse_model_output(model_response.raw_output)
                raw_hash = model_response.metadata.response_content_hash
                if raw_hash is None:
                    if isinstance(model_response.raw_output, bytes):
                        encoded = model_response.raw_output
                    elif isinstance(model_response.raw_output, str):
                        encoded = model_response.raw_output.encode("utf-8")
                    else:
                        encoded = json.dumps(
                            model_response.raw_output,
                            sort_keys=True,
                            separators=(",", ":"),
                        ).encode()
                    raw_hash = hashlib.sha256(encoded).hexdigest()
                latency = int((monotonic() - started) * 1000)
                response_meta["model_latency_ms"] = latency
                response_meta["json_parse_result"] = "parsed"
                response_meta["schema_validation_result"] = "valid"
                response_meta["schema_error_codes"] = ()
                return (
                    response,
                    ModelProposalSummary(
                        called=True,
                        assertion_count=len(response.assertions),
                        retraction_count=len(response.retractions),
                        exclusion_count=len(response.exclusions),
                        raw_output_hash=raw_hash,
                    ),
                    None,
                    response_meta,
                )
            except ExtractionModelTimeout as exc:
                if exc.metadata is not None:
                    response_meta.update(
                        {
                            "provider_kind": exc.metadata.provider_kind,
                            "http_status": exc.metadata.http_status,
                            "response_envelope_shape": exc.metadata.response_envelope_shape,
                            "content_present": exc.metadata.content_present,
                            "content_byte_length": exc.metadata.content_byte_length,
                            "response_content_hash": exc.metadata.response_content_hash,
                            "sanitized_provider_error_code": (exc.metadata.sanitized_failure_code),
                            "provider_timeout_stage": exc.metadata.timeout_stage,
                        }
                    )
                response_meta["json_parse_result"] = "not_attempted"
                response_meta["schema_validation_result"] = "not_attempted"
                response_meta["model_latency_ms"] = int((monotonic() - started) * 1000)
                return (
                    None,
                    self._empty_model_summary(
                        called=True,
                        raw_output_hash=response_meta.get("response_content_hash"),
                    ),
                    exc.code,
                    response_meta,
                )
            except ExtractionModelError as exc:
                if exc.metadata is not None:
                    response_meta.update(
                        {
                            "provider_kind": exc.metadata.provider_kind,
                            "http_status": exc.metadata.http_status,
                            "response_envelope_shape": exc.metadata.response_envelope_shape,
                            "content_present": exc.metadata.content_present,
                            "content_byte_length": exc.metadata.content_byte_length,
                            "response_content_hash": exc.metadata.response_content_hash,
                            "sanitized_provider_error_code": (exc.metadata.sanitized_failure_code),
                            "provider_timeout_stage": exc.metadata.timeout_stage,
                        }
                    )
                response_meta["json_parse_result"] = "not_attempted"
                response_meta["schema_validation_result"] = "not_attempted"
                response_meta["model_latency_ms"] = int((monotonic() - started) * 1000)
                return (
                    None,
                    self._empty_model_summary(
                        called=True,
                        raw_output_hash=response_meta.get("response_content_hash"),
                    ),
                    exc.code,
                    response_meta,
                )
            except ModelOutputError as exc:
                last_error = exc.code
                response_meta["json_parse_result"] = (
                    "parsed" if exc.code == "invalid_model_schema" else "invalid"
                )
                response_meta["schema_validation_result"] = (
                    "invalid" if exc.code == "invalid_model_schema" else "not_attempted"
                )
                response_meta["schema_error_codes"] = exc.schema_error_codes
                if attempt == 0:
                    continue
        response_meta["model_latency_ms"] = int((monotonic() - started) * 1000)
        return (
            None,
            self._empty_model_summary(
                called=True,
                raw_output_hash=response_meta.get("response_content_hash"),
            ),
            last_error,
            response_meta,
        )

    def _persist_grounded_preparse_review(
        self,
        request: ExtractionRequest,
        context: MemoryAdapterContext,
        parsed: PreparseResult,
        *,
        timing: str,
        model_summary: ModelProposalSummary,
        model_error: str,
        model_meta: dict[str, object],
        sensitivity: Sensitivity,
        guard: _CountersignGuard,
    ) -> ExtractionResult | None:
        if parsed.kind is not PreparseKind.AMBIGUOUS or not parsed.assertions:
            return None
        fallback = deterministic_model_response(parsed)
        grounding: list[GroundingDecision] = []
        decisions: list[ExtractionCandidateDecision] = []
        positive = None
        override_builder = CurrentTurnOverrideBuilder(
            owner_id=request.owner_id,
            source_message_id=request.message_id,
        )
        for source_hint, proposal in zip(parsed.assertions, fallback.assertions, strict=True):
            proposal = proposal.model_copy(update={"confidence": 0.5})
            grounded = ground_assertion(request, proposal)
            grounding.append(grounded)
            built = build_candidate(request, proposal, grounded, ())
            if built.candidate is None or guard.refuses_candidate(built.candidate) is not None:
                continue
            category_unresolved = parsed.reason == "category_reference_unresolved"
            domain_unresolved = source_hint.domain_hint is None or category_unresolved
            slot_unresolved = source_hint.slot_hint is None or category_unresolved
            reason = f"grounded_preparse_review_after_{model_error}"
            persisted = self._persist_candidate(
                request,
                context,
                built.candidate,
                (),
                {},
                model_summary,
                needs_review=True,
                reason=reason,
                additional_grounding_evidence={
                    "model_failure_reason": model_error,
                    "preparse_review_fallback": True,
                    "domain_unresolved": domain_unresolved,
                    "slot_unresolved": slot_unresolved,
                },
            )
            if persisted is None:
                continue
            positive = proposal.typed_value
            override_builder.record_unresolved_hint(source_hint.normalized_value)
            decisions.append(
                ExtractionCandidateDecision(
                    candidate_id=persisted,
                    action=CandidateAction.REVIEW,
                    reason=reason,
                    review_required=True,
                    proposed_memory_type=proposal.memory_type_hint.value,
                    proposed_domain_hint=(None if domain_unresolved else source_hint.domain_hint),
                    proposed_slot_hint=(None if slot_unresolved else source_hint.slot_hint),
                    domain_unresolved=domain_unresolved,
                    slot_unresolved=slot_unresolved,
                    model_failure_reason=model_error,
                )
            )
        if not decisions:
            return None
        override = override_builder.build(
            status=ExtractionStatus.NEEDS_REVIEW,
            sensitivity=sensitivity,
            positive_current_assertion=positive,
            confidence=0.5,
        )
        return self._finish(
            request,
            parsed,
            timing=timing,
            status=ExtractionStatus.NEEDS_REVIEW,
            model_summary=model_summary,
            grounding=tuple(grounding),
            decisions=tuple(decisions),
            override=override,
            reason_codes=(model_error, "grounded_preparse_review_persisted"),
            model_meta=model_meta,
            sensitivity=sensitivity,
        )

    @staticmethod
    def _drop_nested_assertions(
        response: ModelProposalResponse,
    ) -> tuple[ModelProposalResponse, int]:
        """Drop an assertion whose evidence sits wholly inside another's.

        Asked to record "simple 25-minute practice sessions with perspective
        steps, line-control drills, shading notes, and progress tracking", the
        model proposes both the whole preference and "perspective steps" cut out
        of the middle of it.  The fragment is not a second preference the user
        holds, it is part of the first, and storing it produced a spurious extra
        memory and an exclusive-slot conflict that landed in review.

        Only same-type neighbours are compared, so a goal quoted inside a wide
        preference span survives: a fact of a different kind is never merely a
        piece of the one around it.  Assertions citing equal spans both survive,
        because neither is the container.
        """

        assertions = response.assertions
        if len(assertions) < 2:
            return response, 0

        def envelopes(item) -> dict[str, tuple[int, int]]:
            bounds: dict[str, tuple[int, int]] = {}
            for span in item.source_spans:
                start, end = bounds.get(span.message_id, (span.start, span.end))
                bounds[span.message_id] = (min(start, span.start), max(end, span.end))
            return bounds

        spans = {item.proposal_id: envelopes(item) for item in assertions}
        kept = []
        for item in assertions:
            mine = spans[item.proposal_id]
            nested = False
            for other in assertions:
                if other.proposal_id == item.proposal_id:
                    continue
                if other.memory_type_hint is not item.memory_type_hint:
                    continue
                theirs = spans[other.proposal_id]
                if not mine or set(mine) - set(theirs):
                    continue
                inside = all(
                    theirs[key][0] <= mine[key][0] and mine[key][1] <= theirs[key][1]
                    for key in mine
                )
                narrower = any(
                    theirs[key][0] < mine[key][0] or mine[key][1] < theirs[key][1] for key in mine
                )
                if inside and narrower:
                    nested = True
                    break
            if not nested:
                kept.append(item)
        if len(kept) == len(assertions):
            return response, 0
        return response.model_copy(update={"assertions": tuple(kept)}), len(assertions) - len(kept)

    @staticmethod
    def _apply_candidate_cap(
        request: ExtractionRequest,
        response: ModelProposalResponse,
    ) -> tuple[ModelProposalResponse, int]:
        limit = request.maximum_candidates
        if len(response.assertions) <= limit:
            return response, 0
        ranked = sorted(
            response.assertions,
            key=lambda item: (
                item.durability.value != "durable",
                -item.confidence,
                item.proposal_id,
            ),
        )
        kept = tuple(ranked[:limit])
        groups = {item.correction_group for item in kept if item.correction_group}
        retractions = tuple(
            item
            for item in response.retractions
            if not item.correction_group or item.correction_group in groups
        )
        return (
            response.model_copy(update={"assertions": kept, "retractions": retractions}),
            len(response.assertions) - len(kept),
        )

    def _persist_candidate(
        self,
        request: ExtractionRequest,
        context: MemoryAdapterContext,
        candidate: NormalizedExtractionCandidate,
        retractions: tuple[ModelRetractionProposal, ...],
        retraction_grounding: dict[str, GroundingDecision],
        model_summary: ModelProposalSummary,
        *,
        needs_review: bool,
        reason: str,
        additional_grounding_evidence: dict[str, object] | None = None,
    ) -> UUID | None:
        linked = tuple(
            item
            for item in retractions
            if candidate.correction_group and item.correction_group == candidate.correction_group
        )
        spans = [*candidate.grounding_spans]
        for item in linked:
            spans.extend(retraction_grounding[item.proposal_id].spans)
        old_hashes = [
            hashlib.sha256(item.old_value_hint.casefold().encode()).hexdigest() for item in linked
        ]
        command = PersistExtractionCandidateCommand(
            owner_id=request.owner_id,
            candidate=candidate.proposal,
            state=(
                CandidateLifecycleState.NEEDS_REVIEW
                if needs_review
                else CandidateLifecycleState.VALIDATED
            ),
            decision_outcome=MemoryOutcome.NEEDS_REVIEW if needs_review else None,
            rejection_code=(MemoryRejectionCode.AMBIGUOUS_CONFLICT if needs_review else None),
            decision_reason=reason,
            source_message_id=request.message_id,
            source_spans=tuple(spans),
            predecessor_evidence={
                "correction_group": candidate.correction_group,
                "old_value_hashes": old_hashes,
            },
            grounding_evidence={
                "exact_span_count": len(spans),
                "speaker": "user",
                "source_content_hash": request.source_content_hash,
                **(
                    {"expires_at": candidate.expires_at.isoformat()}
                    if candidate.expires_at is not None
                    else {}
                ),
                **(additional_grounding_evidence or {}),
            },
            extractor_name=(
                "memory-model" if model_summary.called else "memory-deterministic-preparser"
            ),
            extractor_version=EXTRACTOR_VERSION,
            raw_output_hash=model_summary.raw_output_hash,
        )
        result = self.adapter.persist_extraction_candidate(
            context, command, said_at=request.said_at
        )
        if result.outcome in {
            CandidatePersistenceOutcome.PERSISTED,
            CandidatePersistenceOutcome.ALREADY_EXISTS,
        }:
            return result.candidate_id
        return None

    def _apply_candidate(
        self,
        request: ExtractionRequest,
        context: MemoryAdapterContext,
        candidate: NormalizedExtractionCandidate,
        resolution: CorrectionResolutionKind,
        targets,
        *,
        transport: str,
    ) -> ExtractionCandidateDecision:
        proposal = candidate.proposal
        item = StructuredMemoryInput(
            memory_type=proposal.memory_type,
            domain_key=proposal.domain_key,
            slot_key=proposal.slot_key,
            cardinality=proposal.cardinality,
            canonical_value=proposal.canonical_value,
            display_text=proposal.display_text,
            # Carry the resolved scope through to the stored record.  Omitting
            # it silently fell back to the "global" default, so a project
            # memory was written as readable from every chat even though the
            # candidate row had already recorded the correct project scope.
            scope_type=proposal.scope_type,
            scope_project_id=proposal.scope_project_id,
            sensitivity=proposal.sensitivity,
            confidence=proposal.confidence,
            importance=proposal.importance,
            explicit_user_request=proposal.explicit_user_request,
            subject_key=proposal.subject_key,
            proposal_id=proposal.proposal_id,
            value_schema_version=proposal.value_schema_version,
            evidence=proposal.evidence,
        )
        effective_context = replace(
            context,
            source_kind=(
                SourceKind.DIRECT_COMMAND
                if request.mode
                in {ExtractionMode.FOREGROUND_DETERMINISTIC, ExtractionMode.EXPLICIT_BATCH}
                else SourceKind.AUTOMATIC_EXTRACTION
            ),
            source_id=EXTRACTOR_VERSION,
            message_id=request.message_id,
            evidence=(),
        )
        if resolution is CorrectionResolutionKind.REPLACE:
            result = self.adapter.apply_structured_replacement(
                effective_context,
                item,
                tuple(
                    TargetRevision(
                        memory_id=target.memory_id,
                        expected_revision=target.revision,
                    )
                    for target in targets
                ),
                extraction_version=EXTRACTOR_VERSION,
                candidate_key=str(proposal.proposal_id),
                transport=transport,
                explicit_domain_change=candidate.explicit_domain_change,
                explicit_slot_change=candidate.explicit_slot_change,
            )
            action = CandidateAction.REPLACE
        else:
            result = self.adapter.apply_structured_candidate(
                effective_context,
                item,
                extraction_version=EXTRACTOR_VERSION,
                candidate_key=str(proposal.proposal_id),
                transport=transport,
            )
            action = (
                CandidateAction.RECONFIRM
                if resolution is CorrectionResolutionKind.RECONFIRM
                else CandidateAction.CREATE
            )
        mutation = result.mutation
        return ExtractionCandidateDecision(
            candidate_id=proposal.proposal_id,
            action=action,
            reason="phase3_command_completed",
            review_required=bool(mutation and mutation.outcome is MemoryOutcome.NEEDS_REVIEW),
            memory_ids=mutation.affected_memory_ids if mutation else (),
            operation_id=mutation.operation_id if mutation else None,
            outcome=mutation.outcome.value if mutation else "disabled",
        )

    def _apply_retraction(
        self,
        request: ExtractionRequest,
        context: MemoryAdapterContext,
        retraction: ModelRetractionProposal,
        memory_id: UUID,
        revision: int,
        lifecycle_hint: LifecycleHint | None,
    ) -> ExtractionCandidateDecision:
        authorized = request.authorized_user_messages()
        evidence = tuple(
            EvidenceSpan(
                role=EvidenceRole.RETRACTION,
                text=authorized[item.message_id][item.start : item.end],
                start=item.start,
                end=item.end,
            )
            for item in retraction.source_spans
        )
        effective_context = replace(
            context,
            source_kind=SourceKind.DIRECT_COMMAND,
            source_id=EXTRACTOR_VERSION,
            message_id=request.message_id,
            evidence=evidence,
        )
        # The target is part of the key.  One retraction can resolve to several
        # memories -- "forget that I use Python" when the value is stored twice --
        # and this runs once per target.  Keyed on the proposal alone, every
        # target computed the same key, so the second forget replayed the first
        # operation's record, found it named a different memory, and returned
        # FAILED while the turn still reported success.
        key = MemoryIdempotency.chat(
            request.owner_id,
            request.message_id,
            EXTRACTOR_VERSION,
            f"{retraction.proposal_id}:{memory_id}",
        )
        target = TargetRevision(memory_id=memory_id, expected_revision=revision)
        action = CandidateAction.RETRACT
        if lifecycle_hint is LifecycleHint.FORGET or retraction.explicit_forget:
            result = self.adapter.forget(effective_context, target, idempotency_key=key)
            action = CandidateAction.FORGET
        elif lifecycle_hint is LifecycleHint.ERASE_PERMANENTLY:
            result = self.adapter.erase_permanently(effective_context, target, idempotency_key=key)
            action = CandidateAction.FORGET
        elif lifecycle_hint is LifecycleHint.RESTORE:
            result = self.adapter.restore(effective_context, target, idempotency_key=key)
        else:
            result = self.adapter.archive(effective_context, target, idempotency_key=key)
        return ExtractionCandidateDecision(
            action=action,
            reason="phase3_lifecycle_command_completed",
            memory_ids=(memory_id,),
            operation_id=result.mutation.operation_id if result.mutation else None,
            outcome=(result.mutation.outcome.value if result.mutation else "disabled"),
        )

    @staticmethod
    def _timing(request: ExtractionRequest, parsed: PreparseResult) -> str:
        if request.mode is ExtractionMode.POST_TURN_AUTOMATIC:
            trigger = ExtractionTrigger.AUTOMATIC_LLM
        elif parsed.kind is PreparseKind.DETERMINISTIC_CORRECTION:
            trigger = ExtractionTrigger.DETERMINISTIC_CORRECTION
        else:
            trigger = ExtractionTrigger.EXPLICIT_MEMORY_COMMAND
        decision = extraction_timing_policy(trigger)
        return decision.timing.value

    @staticmethod
    def _empty_model_summary(
        *, called: bool = False, raw_output_hash: object = None
    ) -> ModelProposalSummary:
        return ModelProposalSummary(
            called=called,
            assertion_count=0,
            retraction_count=0,
            exclusion_count=0,
            raw_output_hash=(str(raw_output_hash) if raw_output_hash else None),
        )

    def _finish(
        self,
        request: ExtractionRequest,
        parsed: PreparseResult,
        *,
        timing: str,
        status: ExtractionStatus,
        model_summary: ModelProposalSummary,
        grounding: tuple[GroundingDecision, ...] = (),
        decisions: tuple[ExtractionCandidateDecision, ...] = (),
        override: CurrentTurnOverride | None = None,
        reason_codes: tuple[str, ...] = (),
        model_meta: dict[str, object] | None = None,
        sensitivity: Sensitivity = Sensitivity.NORMAL,
    ) -> ExtractionResult:
        if sensitivity is not Sensitivity.NORMAL:
            parsed = parsed.model_copy(
                update={
                    "assertions": (),
                    "retractions": (),
                    "sensitive_content_redacted": True,
                }
            )
            model_summary = model_summary.model_copy(update={"raw_output_hash": None})
            grounding = tuple(item.model_copy(update={"spans": ()}) for item in grounding)
            model_meta = {**(model_meta or {}), "response_content_hash": None}
        if override is None:
            builder = CurrentTurnOverrideBuilder(
                owner_id=request.owner_id,
                source_message_id=request.message_id,
            )
            if status is ExtractionStatus.NEEDS_REVIEW:
                for item in parsed.retractions:
                    builder.record_unresolved_hint(item.normalized_value)
            override = builder.build(
                status=status,
                sensitivity=sensitivity,
                positive_current_assertion=(
                    parsed.assertions[0].normalized_value if parsed.assertions else None
                ),
                confidence=(0.99 if parsed.deterministic else (0.5 if parsed.assertions else 0.0)),
            )
        meta = model_meta or {}
        diagnostic = ExtractionDiagnostic(
            request_id=request.request_id,
            owner_id=request.owner_id,
            message_id=request.message_id,
            extractor_version=EXTRACTOR_VERSION,
            model_version=(str(meta["model_version"]) if meta.get("model_version") else None),
            prompt_version=(str(meta["prompt_version"]) if meta.get("prompt_version") else None),
            model_latency_ms=(
                int(meta["model_latency_ms"]) if meta.get("model_latency_ms") is not None else None
            ),
            provider_kind=(str(meta["provider_kind"]) if meta.get("provider_kind") else None),
            http_status=(int(meta["http_status"]) if meta.get("http_status") else None),
            response_envelope_shape=(
                str(meta["response_envelope_shape"])
                if meta.get("response_envelope_shape")
                else None
            ),
            content_present=(
                bool(meta["content_present"]) if meta.get("content_present") is not None else None
            ),
            content_byte_length=(
                int(meta["content_byte_length"])
                if meta.get("content_byte_length") is not None
                else None
            ),
            response_content_hash=(
                str(meta["response_content_hash"]) if meta.get("response_content_hash") else None
            ),
            sanitized_provider_error_code=(
                str(meta["sanitized_provider_error_code"])
                if meta.get("sanitized_provider_error_code")
                else None
            ),
            provider_timeout_stage=(
                str(meta["provider_timeout_stage"]) if meta.get("provider_timeout_stage") else None
            ),
            json_parse_result=(
                str(meta["json_parse_result"]) if meta.get("json_parse_result") else None
            ),
            schema_validation_result=(
                str(meta["schema_validation_result"])
                if meta.get("schema_validation_result")
                else None
            ),
            schema_error_codes=tuple(str(item) for item in meta.get("schema_error_codes", ())),
            parse_outcome=status.value,
            proposal_count=model_summary.assertion_count + model_summary.retraction_count,
            accepted_count=sum(
                item.action
                in {
                    CandidateAction.CREATE,
                    CandidateAction.RECONFIRM,
                    CandidateAction.REPLACE,
                    CandidateAction.RETRACT,
                    CandidateAction.FORGET,
                    CandidateAction.IDEMPOTENT_REPLAY,
                }
                for item in decisions
            ),
            rejected_count=sum(item.action is CandidateAction.REJECT for item in decisions),
            review_count=sum(item.review_required for item in decisions),
            reason_codes=reason_codes,
            operation_ids=tuple(
                item.operation_id for item in decisions if item.operation_id is not None
            ),
            suppressed_memory_ids=override.suppressed_memory_ids,
            candidate_target_memory_ids=override.candidate_target_memory_ids,
            unresolved_conflict_slot_keys=override.unresolved_conflict_slot_keys,
        )
        self.diagnostics.record(diagnostic)
        return ExtractionResult(
            request_id=request.request_id,
            owner_id=request.owner_id,
            message_id=request.message_id,
            status=status,
            timing=timing,
            preparse=parsed,
            model_summary=model_summary,
            grounding=grounding,
            decisions=decisions,
            current_turn_override=override,
            diagnostic=diagnostic,
        )


def _in_place_of(
    candidate: NormalizedExtractionCandidate, targets: tuple[CanonicalMemorySnapshot, ...]
) -> NormalizedExtractionCandidate:
    """The candidate as one that takes the place of ``targets``."""

    hints = candidate.proposal.target_hints.model_copy(
        update={"target_memory_ids": tuple(item.memory_id for item in targets)}
    )
    proposal = candidate.proposal.model_copy(
        update={"intent": CandidateIntent.REPLACE, "target_hints": hints}
    )
    return candidate.model_copy(update={"proposal": proposal})


#: Why a candidate was left out. Fixed words: what was left out is never part of them.
def _unless_erased(said_at: datetime | None) -> Callable[[Session, MemoryCommandResult], None]:
    """Asked in the same step that saves: whoever forgets everything at this very moment does not
    get one of the memories back."""

    def check(session: Session, kept: MemoryCommandResult) -> None:
        if said_at is not None and erased_since(session, kept.owner_id, said_at):
            raise MemoryNotFoundError("erased_after_it_was_said")

    return check


def _was_asked_for(
    candidate: NormalizedExtractionCandidate, request: ExtractionRequest
) -> bool:
    """Whether the person asked to remember just this: that is their yes. What else the same
    message says is not covered by it."""

    asked = [(start, end) for start, end, _ in asked_to_remember(request.user_message)]
    said = [span for span in candidate.grounding_spans if span.message_id == request.message_id]
    return bool(said) and all(
        any(start <= span.start and span.end <= end for start, end in asked) for span in said
    )


_CREDENTIAL_WITHHELD = "credential_candidate_withheld"
#: The person wants to be asked before anything new is kept, or this is about someone close.
ASKS_FIRST = "person_is_asked_first"
#: The person wants nothing kept but what they ask for, and this they did not.
ONLY_WHEN_ASKED = "only_when_asked"
_CREDENTIAL_CHECK_FAILED = "credential_check_failed"


class _CountersignGuard:
    """Leaves out candidates that say a countersign, which ``credentials.find`` does not know.

    A model returns the bare value ("velvet heron"), which says nothing by itself, so each
    candidate is compared with what the conversation calls a countersign. Where that cannot be
    told, because reading the conversation or comparing the candidate failed, the candidate is
    left out too. The error is dropped: its text may quote what it failed on.
    """

    def __init__(self, request: ExtractionRequest) -> None:
        self._said = (*(item.content for item in request.supporting_window), request.user_message)
        self._known: frozenset[str] | None
        try:
            self._known = credentials.countersigns(self._said)
        except Exception:
            self._known = None

    def _refuses(self, texts: tuple, labels: tuple = ()) -> str | None:
        if self._known is None:
            return _CREDENTIAL_CHECK_FAILED
        try:
            held = credentials.holds_countersign(self._known, self._said, texts, labels)
        except Exception:
            return _CREDENTIAL_CHECK_FAILED
        return _CREDENTIAL_WITHHELD if held else None

    def refuses_candidate(self, candidate: NormalizedExtractionCandidate) -> str | None:
        """Why a built candidate may not be saved, or None."""

        proposal = candidate.proposal
        return self._refuses(
            (
                proposal.display_text,
                proposal.canonical_value,
                *(item.text for item in proposal.evidence),
                *proposal.target_hints.old_value_phrases,
                *candidate.old_value_hints,
            ),
            (
                proposal.subject_key,
                proposal.domain_key,
                proposal.slot_key,
                candidate.correction_group,
            ),
        )

    def _allows_span(self, item: PreparsedSpan) -> bool:
        return (
            self._refuses(
                (
                    item.normalized_value,
                    item.quoted_text,
                    *(span.quoted_text for span in item.additional_source_spans),
                ),
                (item.domain_hint, item.slot_hint, item.correction_group),
            )
            is None
        )

    def screen(
        self, response: ModelProposalResponse | None, parsed: PreparseResult
    ) -> tuple[ModelProposalResponse | None, PreparseResult, list[str]]:
        """``response`` and ``parsed`` without what may not be saved, and a reason for each
        assertion that was left out of ``response``.

        A retraction goes with the only assertion it belongs to, as under the candidate cap:
        alone, it would end the saved memory it was meant to correct. Any other retraction
        stays, so a countersign that was saved before can still be forgotten.
        """

        reasons: list[str] = []
        if response is not None:
            kept, dropped = [], set()
            for item in response.assertions:
                reason = self._refuses(
                    (
                        item.typed_value,
                        item.display_hint,
                        *(span.quoted_text for span in item.source_spans),
                    ),
                    (item.domain_hint, item.slot_hint, item.correction_group, item.proposal_id),
                )
                if reason is None:
                    kept.append(item)
                else:
                    reasons.append(reason)
                    dropped.add(item.correction_group)
            if reasons:
                alone = dropped - {None} - {item.correction_group for item in kept}
                response = response.model_copy(
                    update={
                        "assertions": tuple(kept),
                        "retractions": tuple(
                            item
                            for item in response.retractions
                            if item.correction_group not in alone
                        ),
                    }
                )
        # Also handed on in the result, and saved for review when the model fails.
        assertions = tuple(item for item in parsed.assertions if self._allows_span(item))
        retractions = tuple(item for item in parsed.retractions if self._allows_span(item))
        if (len(assertions), len(retractions)) != (
            len(parsed.assertions),
            len(parsed.retractions),
        ):
            parsed = parsed.model_copy(
                update={
                    "assertions": assertions,
                    "retractions": retractions,
                    "sensitive_content_redacted": True,
                }
            )
        return response, parsed, reasons


def _withhold_request(request: ExtractionRequest) -> tuple[ExtractionRequest, frozenset[str]]:
    """The request with every credential value and permission clause withheld, and the kinds
    withheld; the request unchanged when there is nothing to withhold, or when the older
    keyword rules saw something the detector would not take out (then the message is
    refused whole, as before: withholding only ever tightens)."""

    said = [item.content for item in request.supporting_window]
    earlier = [said[:index] for index in range(len(said) + 1)]
    texts = [*said, request.user_message]
    if not any(credentials.find_after(*pair) for pair in zip(earlier, texts, strict=True)):
        return request, frozenset()
    if not legacy_hits_covered(request.user_message):
        return request, frozenset()
    # Nothing but a credential or a permission: refused whole before any model, as before.
    # One that only the messages before it make a credential ("use 9934 instead") is not
    # refused by what it says itself, so its value is taken out here.
    if credentials.find(request.user_message) and not credentials.says_something_else(
        request.user_message, said
    ):
        return request, frozenset()
    _message, kinds = credentials.withhold(request.user_message, said)
    message = credentials.beside(request.user_message, said) or credentials.PLACEHOLDER
    window = []
    for before, item in zip(earlier, request.supporting_window, strict=False):
        content, found = credentials.withhold(item.content, before)
        kinds |= found
        window.append({**item.model_dump(), "content": content or credentials.PLACEHOLDER})
    data = request.model_dump()
    data.update(
        user_message=message,
        supporting_window=window,
        source_content_hash=ExtractionRequest.content_hash(message),
    )
    return ExtractionRequest.model_validate(data), kinds
