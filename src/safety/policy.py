"""Application data policy, loaded from the app's ``policy_file`` (e.g. knowledge/<app>/policy.yaml).

- ``denied_columns``: never allowed in a query (validation fails with RB-SQL-008)
- ``pii_columns``: allowed, but recorded on the validation result; result columns derived from
  them are masked before any report step (LLM, chart, exports) according to ``pii_masking``
- ``denied_functions``: extra functions blocked on top of the built-in per-dialect list
- ``balance_columns`` / ``snapshot_columns``: metric semantics enforced by the validator
  (a balance may only be summed within one snapshot date and must not be averaged row by row)
Columns are written ``table.column`` or ``schema.table.column``.
"""
from __future__ import annotations

from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..observability.errors import ConfigError

BUILTIN_VERSION = "builtin-1"


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = BUILTIN_VERSION
    denied_columns: list[str] = Field(default_factory=list)
    pii_columns: list[str] = Field(default_factory=list)
    denied_functions: list[str] = Field(default_factory=list)
    # Metric semantics: balances (point-in-time values) must not be summed across snapshot dates,
    # and must be totalled per snapshot before averaging. Snapshot columns identify one date.
    balance_columns: list[str] = Field(default_factory=list)
    snapshot_columns: list[str] = Field(default_factory=list)
    # How PII result values appear in reports: pseudonym (stable token per value), redact, or none.
    pii_masking: Literal["pseudonym", "redact", "none"] = "pseudonym"

    @staticmethod
    def _matches(rules: list[str], qualified: str) -> bool:
        qualified = qualified.lower()
        short = ".".join(qualified.split(".")[-2:])
        return any(rule.lower() in (qualified, short) for rule in rules)

    def is_denied(self, qualified_column: str) -> bool:
        return self._matches(self.denied_columns, qualified_column)

    def is_pii(self, qualified_column: str) -> bool:
        return self._matches(self.pii_columns, qualified_column)

    def is_balance(self, qualified_column: str) -> bool:
        return self._matches(self.balance_columns, qualified_column)

    def is_snapshot(self, qualified_column: str) -> bool:
        return self._matches(self.snapshot_columns, qualified_column)


def load_policy(config: Any = None) -> Policy:
    if config is None:
        from ..config import get_config

        config = get_config()
    if not config.app.policy_file:
        return Policy()
    path = config.path(config.app.policy_file)
    if not path.exists():
        return Policy()
    try:
        return Policy(**(yaml.safe_load(path.read_text(encoding="utf-8")) or {}))
    except (yaml.YAMLError, ValidationError, TypeError) as error:
        raise ConfigError(f"Policy file {path} is invalid: {error}", file=str(path)) from None
