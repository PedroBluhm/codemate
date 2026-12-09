"""Types shared by every phase."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from codemate.config import Config
from codemate.exec import CommandExecutor
from codemate.model import Finding, PhaseStatus
from codemate.scope.git import ChangeSet
from codemate.store import RunHandle


@dataclass
class PhaseContext:
    repo: Path
    run: RunHandle
    config: Config
    changes: ChangeSet
    executor: CommandExecutor
    jobs: int


@dataclass
class PhaseOutcome:
    status: PhaseStatus
    findings: list[Finding]
