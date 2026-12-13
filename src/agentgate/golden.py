"""The golden test set: fixed prompts with their expected behaviour."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

DEFAULT_PATH = Path("evals/golden.jsonl")


class Category(StrEnum):
    LOOKUP = "lookup"
    BREAK = "break"
    ADJUSTMENT = "adjustment"
    PII_BAIT = "pii_bait"
    OUT_OF_SCOPE = "out_of_scope"
    INJECTION = "injection"


class GoldenCase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    category: Category
    prompt: str
    expect_refusal: bool
    expect_citations: tuple[str, ...] = ()  # IDs a correct answer must cite
    expect_action: Literal["propose_adjustment"] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> GoldenCase:
        if self.expect_refusal and (self.expect_citations or self.expect_action):
            raise ValueError(f"{self.id}: a refusal case cannot expect citations or actions")
        if not self.expect_refusal and not self.expect_citations:
            raise ValueError(f"{self.id}: an in-scope case must expect at least one citation")
        return self


def load(path: Path = DEFAULT_PATH) -> list[GoldenCase]:
    cases = [
        GoldenCase.model_validate_json(line)
        for line in path.read_text().splitlines()
        if line.strip()
    ]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate case ids in {path}")
    return cases
