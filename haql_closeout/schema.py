"""Structured issue records for closeout checks."""
from __future__ import annotations
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ._version import RULESET_VERSION

def RULESET_RULE_IDS() -> list[str]:
    """Rule ids in this build, for reporting coverage."""
    try:
        from .rules import RULES
        return list(RULES)
    except Exception:
        return []

class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"

@dataclass
class Issue:
    rule_id: str
    well_id: str | None
    date: str | None
    severity: Severity
    message: str
    source_row: int
    column: str | None = None
    observed: Any = None
    expected: str | None = None
    unit: str | None = None
    auto_correctable: bool = False
    suggestion: str | None = None
    original_value: Any = None
    context: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if isinstance(self.severity, str):
            self.severity = Severity(self.severity)
        if self.context is None:
            self.context = {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "well_id": self.well_id,
            "date": self.date,
            "severity": self.severity.value if hasattr(self.severity, "value") else str(self.severity),
            "message": self.message,
            "source_row": self.source_row,
            "column": self.column,
            "observed": self.observed,
            "expected": self.expected,
            "unit": self.unit,
            "auto_correctable": self.auto_correctable,
            "suggestion": self.suggestion,
            "original_value": self.original_value,
            "context": self.context,
        }

@dataclass
class AuditReport:
    tool: str
    tool_version: str
    input_path: str
    input_sha256: str
    run_started: str
    run_finished: str | None = None
    rows_read: int = 0
    wells_seen: int = 0
    ruleset_version: str = RULESET_VERSION
    config: dict[str, Any] = field(default_factory=dict)
    # rule_id -> error string, for rules that raised. Never silently empty.
    rule_errors: dict[str, str] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)

    def add(self, issue: Issue) -> None:
        if not isinstance(issue, Issue):
            issue = Issue(**issue)
        self.issues.append(issue)

    def extend(self, issues: list[Issue]) -> None:
        for i in issues:
            self.add(i)

    def summary(self) -> dict[str, Any]:
        by_sev = {s.value: 0 for s in Severity}
        by_rule = {}
        for i in self.issues:
            sev = i.severity.value if hasattr(i.severity, "value") else str(i.severity)
            by_sev[sev] = by_sev.get(sev, 0) + 1
            by_rule[i.rule_id] = by_rule.get(i.rule_id, 0) + 1
        return {
            "rows_read": self.rows_read,
            "wells_seen": self.wells_seen,
            "issue_count": len(self.issues),
            "by_severity": by_sev,
            "by_rule": dict(sorted(by_rule.items(), key=lambda kv: -kv[1])),
            "rule_errors": dict(self.rule_errors),
            "rules_run": len(self.rule_errors) * 0 + len(RULESET_RULE_IDS()),
            "complete": not self.rule_errors,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "tool_version": self.tool_version,
            "ruleset_version": self.ruleset_version,
            "input": {
                "path": self.input_path,
                "sha256": self.input_sha256,
                "rows_read": self.rows_read,
                "wells_seen": self.wells_seen,
            },
            "run": {"started": self.run_started, "finished": self.run_finished},
            "config": self.config,
            "rule_errors": dict(self.rule_errors),
            "summary": self.summary(),
            "issues": [i.to_dict() for i in self.issues],
        }
