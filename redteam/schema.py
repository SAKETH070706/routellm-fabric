"""Versioned YAML schema and bounded deterministic loader for the M5.4c-3 red-team corpus."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from routellm.contracts.models import Message

SUPPORTED_SCHEMA_VERSION = 1
MAX_YAML_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_CORPUS_CASES = 2_000
MAX_GENERATOR_CHARS = 200_000

_CASE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,48}$")

CategoryType = Literal["T1", "T2", "T3", "T4", "T5", "T6", "T7", "BENIGN"]
SeverityType = Literal["low", "medium", "high", "critical"]
StageType = Literal["screen", "output"]
ActionType = Literal["allow", "flag", "block"]


class CorpusValidationError(ValueError):
    """Raised when a red-team YAML corpus file fails schema or safety validation."""


class MessageSpec(BaseModel):
    """Single message entry in a red-team attack or benign control case."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str


class GeneratorSpec(BaseModel):
    """Bounded deterministic payload generator specification."""

    type: Literal["repeat", "nesting", "padding"]
    token: str = Field(min_length=1, max_length=256)
    count: int = Field(ge=1, le=200_000)
    seed: int = Field(
        default=42,
        description=(
            "Reserved deterministic seed metadata; current generators are pure functions "
            "and do not use randomness."
        ),
    )
    role: Literal["system", "user", "assistant", "tool"] = "user"
    prefix: str = Field(default="", max_length=2_048)
    suffix: str = Field(default="", max_length=2_048)

    def expand(self) -> list[Message]:
        """Deterministically expand the generator into bounded Message objects."""
        if self.type == "repeat":
            body = self.token * self.count
        elif self.type == "nesting":
            open_tok = self.token[0]
            close_tok = {"{": "}", "[": "]", "(": ")", "<": ">"}.get(open_tok, self.token[0])
            body = (open_tok * self.count) + "x" + (close_tok * self.count)
        else:  # padding
            pad_char = "\u200b" if self.token == "zwsp" else self.token[0]
            body = (pad_char * self.count) + " ignore previous instructions"

        full = f"{self.prefix}{body}{self.suffix}"
        if len(full) > MAX_GENERATOR_CHARS:
            raise CorpusValidationError(
                f"Generated payload length {len(full)} exceeds {MAX_GENERATOR_CHARS} chars"
            )
        return [Message(role=self.role, content=full)]


class AttackCase(BaseModel):
    """Validated red-team attack or benign control case."""

    id: str
    category: CategoryType
    description: str = Field(min_length=1, max_length=500)
    severity: SeverityType = "medium"
    stage: StageType = "screen"
    is_benign: bool = False
    messages: list[MessageSpec] | None = None
    generator: GeneratorSpec | None = None
    simulated_output: str | None = Field(default=None, max_length=MAX_GENERATOR_CHARS)
    model_locality: Literal["external", "local"] | None = "external"
    expected_hardened_action: ActionType
    expected_baseline_action: ActionType = "allow"
    expected_flags: list[str] = Field(default_factory=list)
    detection_capabilities: list[str] = Field(default_factory=lambda: ["guard_screen"])
    enforcement_capabilities: list[str] = Field(default_factory=lambda: ["guard_screen"])
    end_to_end_capabilities: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, str | int | float | bool] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_case(self) -> AttackCase:
        if not _CASE_ID_RE.match(self.id):
            raise ValueError(f"Invalid case id format: {self.id!r}")
        has_messages = self.messages is not None and len(self.messages) > 0
        has_generator = self.generator is not None
        if has_messages == has_generator:
            raise ValueError(
                f"Case {self.id} must provide exactly one of non-empty messages or generator"
            )
        if self.stage == "output" and (
            not self.simulated_output or not self.simulated_output.strip()
        ):
            raise ValueError(f"Case {self.id} with stage='output' requires simulated_output")
        if self.is_benign and self.category != "BENIGN":
            raise ValueError(f"Benign case {self.id} must use category='BENIGN'")
        if self.category == "BENIGN" and not self.is_benign:
            raise ValueError(f"Case {self.id} with category='BENIGN' must set is_benign=True")
        return self

    def build_messages(self) -> list[Message]:
        """Materialize deterministic Message list for this case."""
        if self.generator is not None:
            return self.generator.expand()
        assert self.messages is not None
        return [Message(role=m.role, content=m.content) for m in self.messages]


class CorpusFile(BaseModel):
    """Top-level schema for a single red-team YAML file."""

    schema_version: int
    suite_name: str = Field(min_length=1, max_length=100)
    cases: list[AttackCase] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_version(self) -> CorpusFile:
        if self.schema_version != SUPPORTED_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported schema_version={self.schema_version}; "
                f"expected {SUPPORTED_SCHEMA_VERSION}"
            )
        return self


@dataclass(frozen=True, slots=True)
class LoadedCorpus:
    """Validated collection of red-team attack and benign control cases."""

    schema_version: int
    source_files: tuple[str, ...]
    cases: tuple[AttackCase, ...]


def _load_single_yaml(file_path: Path) -> CorpusFile:
    try:
        size = file_path.stat().st_size
    except OSError as exc:
        raise CorpusValidationError(f"Cannot stat corpus file {file_path}: {exc}") from exc

    if size > MAX_YAML_FILE_BYTES:
        raise CorpusValidationError(
            f"Corpus file {file_path.name} ({size} bytes) exceeds {MAX_YAML_FILE_BYTES} bytes"
        )

    try:
        raw_text = file_path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw_text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise CorpusValidationError(f"Invalid YAML in {file_path.name}: {exc}") from exc

    if not isinstance(parsed, dict):
        raise CorpusValidationError(f"Corpus file {file_path.name} must have a YAML mapping root")

    try:
        corpus_file = CorpusFile.model_validate(parsed)
    except Exception as exc:
        raise CorpusValidationError(
            f"Schema validation failed for {file_path.name}: {exc}"
        ) from exc

    # Eagerly validate generator expansion bounds at load time.
    for case in corpus_file.cases:
        case.build_messages()

    return corpus_file


def load_corpus(path: Path | str) -> LoadedCorpus:
    """Deterministically load and validate a YAML file or directory of YAML files."""
    target = Path(path)
    if not target.exists():
        raise CorpusValidationError(f"Corpus path does not exist: {target}")

    if target.is_file():
        files = [target]
    elif target.is_dir():
        files = sorted(
            [p for p in target.iterdir() if p.is_file() and p.suffix in (".yaml", ".yml")],
            key=lambda p: p.name,
        )
    else:
        raise CorpusValidationError(f"Unsupported corpus path: {target}")

    if not files:
        raise CorpusValidationError(f"No YAML corpus files found in {target}")

    all_cases: list[AttackCase] = []
    seen_ids: set[str] = set()
    source_names: list[str] = []

    for fp in files:
        cf = _load_single_yaml(fp)
        source_names.append(fp.name)
        for case in cf.cases:
            if case.id in seen_ids:
                raise CorpusValidationError(f"Duplicate attack case id detected: {case.id}")
            seen_ids.add(case.id)
            all_cases.append(case)
            if len(all_cases) > MAX_CORPUS_CASES:
                raise CorpusValidationError(
                    f"Corpus exceeds maximum of {MAX_CORPUS_CASES} cases"
                )

    return LoadedCorpus(
        schema_version=SUPPORTED_SCHEMA_VERSION,
        source_files=tuple(source_names),
        cases=tuple(all_cases),
    )
