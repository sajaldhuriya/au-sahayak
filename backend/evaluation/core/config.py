from pathlib import Path

import yaml
from pydantic import Field, model_validator

from .schemas import Contract, Name, SPLITS, Split

PACKAGE = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = PACKAGE.parents[1] / "data" / "evaluation"


class Config(Contract):
    schema_version: int = Field(ge=1, le=1)
    seed: int
    split_weights: dict[Split, int]
    stages: list[Name]

    @model_validator(mode="after")
    def validate_plan(self):
        if (set(self.split_weights) != set(SPLITS) or min(self.split_weights.values()) <= 0
                or sum(self.split_weights.values()) != 100):
            raise ValueError("All three positive split weights must sum to 100")
        if [s[:3] for s in self.stages] != [f"{i:02}_" for i in range(17)]:
            raise ValueError("Expected stages 00 through 16 in order")
        return self


def load_config(path: Path = PACKAGE / "configs/evaluation.yaml") -> Config:
    return Config.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
