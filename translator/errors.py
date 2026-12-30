"""Structured exception type for library code so CLI handles exit codes cleanly (T29)."""
from __future__ import annotations

from typing import Any


class ToolError(Exception):
    """Error raised by library functions instead of calling sys.exit directly."""

    def __init__(
        self,
        code: int,
        message: str,
        details: dict[str, Any] | None = None,
        next_action: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = int(code)
        self.message = str(message)
        self.details = details or {}
        self.next_action = next_action

    def to_json_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'error': {
                'code': self.code,
                'message': self.message,
            }
        }
        if self.details:
            payload['error']['details'] = self.details
        if self.next_action:
            payload['error']['next_action'] = self.next_action
        return payload
