from __future__ import annotations

import re

_AGENT_RUN_REQUEST = re.compile(
    r"(?:\b(?:run|start|use|launch)\s+(?:(?:an?|the|your|my|this|another)\s+)?"
    r"(?:(?:ai|neo(?:'s)?|coding|local)\s+)?agent\b(?!\s+(?:fee|commission))|\bagent\s+runner\b|"
    r"\bstart\s+working\s+on\s+(?:the|this)?\s*task\b)",
    re.IGNORECASE,
)
# The patch, diff or proposal has to be named. "It" alone matched any question that
# ends "...do people actually use it?" or "should I install it?" and answered it with
# patch instructions.
_PATCH_APPLY_REQUEST = re.compile(
    r"\b(?:apply|install|use)\b.{0,30}\b(?:patch(?:es)?|diffs?|(?:patch\s+)?proposals?)\b",
    re.IGNORECASE,
)
_INFORMATIONAL_REQUEST = re.compile(
    r"^\s*(?:please\s+)?(?:explain|describe|document|write\s+(?:documentation|docs)|"
    r"compare|define|summari[sz]e|teach|tell\s+me\s+about|"
    r"what\b|why\b|how\b|when\b|where\b|who\b|which\b)",
    re.IGNORECASE,
)


def agent_run_guidance(prompt: str) -> str | None:
    """Say how to get a run, without starting one.

    A plain reply cannot escalate itself into an agent turn: asking for work to
    be done is not consent for files to be edited, and the model deciding that
    for itself is exactly the routing this design rejected. So the answer names
    the one gesture -- the toggle -- that does ask.
    """
    cleaned = prompt.strip()
    if _INFORMATIONAL_REQUEST.match(cleaned):
        return None
    if _PATCH_APPLY_REQUEST.search(cleaned):
        return (
            "Open the file or the task the suggestion belongs to, under Settings, Advanced. Choose "
            "the suggestion there and press Check it. If it still fits the files, press Make the "
            "change. Neither an answer nor a task makes it by itself."
        )
    if not _AGENT_RUN_REQUEST.search(cleaned):
        return None
    return (
        "Press Task below the message box and send that again. Then Neo does the work here in this "
        "chat and shows every step. Under + you choose the folder it works in and, under "
        "Permission, whether it only makes a plan, asks first or works without asking. You can "
        "stop it at any time and undo what it changed. In a chat Neo only answers, it starts "
        "no work by itself."
    )
