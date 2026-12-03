"""LinkML validation of an instance against one class of a schema."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any


class LinkmlChecker:
    """`linkml-validate -s <schema> -C <target class>`, through the Python API.

    The CLI recompiles the schema on every call, which is about eight seconds a
    record; the API builds the validator once and reuses it. `closed=True`
    matches what the CLI reports, and is what catches an invented slot.
    """

    def __init__(self, schema_path: Path, target_class: str) -> None:
        self.schema_path = schema_path
        self.target_class = target_class
        self._validator: Any = None
        self._lock = threading.Lock()
        self.unavailable: str | None = None

    def _ensure(self) -> Any:
        with self._lock:
            if self._validator is None and self.unavailable is None:
                try:
                    from linkml.validator import Validator
                    from linkml.validator.plugins import JsonschemaValidationPlugin
                except ImportError as exc:
                    self.unavailable = f"linkml is not installed ({exc})"
                    return None
                self._validator = Validator(
                    str(self.schema_path),
                    validation_plugins=[JsonschemaValidationPlugin(closed=True)],
                )
            return self._validator

    def check(self, graph: dict[str, Any]) -> tuple[bool | None, list[str]]:
        """(True | False | None, messages). None means the check could not run."""
        validator = self._ensure()
        if validator is None:
            return None, [self.unavailable or "linkml unavailable"]
        report = validator.validate(graph, target_class=self.target_class)
        messages = [str(r.message) for r in report.results]
        return (not messages), messages[:20]
