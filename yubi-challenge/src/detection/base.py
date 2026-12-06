"""Detector protocol. Deterministic detectors enforce mandatory invariants; ML/model detectors
(if ever plugged in) must tag findings with Method.MODEL and are advisory only."""
from __future__ import annotations

from typing import Protocol

from src.models.domain import ConversationInput, Finding


class Detector(Protocol):
    name: str

    def detect(self, conversation: ConversationInput) -> list[Finding]:
        ...
