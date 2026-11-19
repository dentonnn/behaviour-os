from __future__ import annotations


class DomainError(Exception):
    """A typed, agent-visible validation or state failure."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class CorosUnavailable(Exception):
    """The fake or real COROS boundary could not return a usable read."""


class OperationalBlocker(Exception):
    """A host-level failure that must stop operation without a replacement ledger."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
