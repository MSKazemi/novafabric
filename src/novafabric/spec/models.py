from __future__ import annotations

import math
import re
from enum import Enum
from typing import Annotated, Any, Literal, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)


class AssetType(str, Enum):
    model = "model"
    agent = "agent"
    prompt = "prompt"
    tool = "tool"
    dataset = "dataset"
    evaluation = "evaluation"
    deployment = "deployment"


class AssetStatus(str, Enum):
    development = "development"
    validated = "validated"
    pending_approval = "pending_approval"
    staging = "staging"
    production = "production"
    archived = "archived"


def _reject_nonfinite(value: Any, field: str) -> Any:
    """Return *value*, or raise naming the first NaN/infinity anywhere inside it.

    A spec is stored with ``model_dump_json()``, which writes a non-finite float as
    ``null``: a declared ``.nan`` would be recorded (and digested into
    ``spec_sha256``) as a different value without a word. Walked iteratively, so
    nesting depth cannot exhaust the stack; each container is visited once.
    """
    stack: list[tuple[Any, str]] = [(value, field)]
    seen: set[int] = set()
    while stack:
        node, path = stack.pop()
        if isinstance(node, float) and not math.isfinite(node):
            raise ValueError(
                f"{path} is {node!r}; a spec value must be a finite number "
                "(JSON has no NaN or infinity, and it would be stored as null)"
            )
        if isinstance(node, (dict, list, tuple)):
            if id(node) in seen:
                continue
            seen.add(id(node))
            items = node.items() if isinstance(node, dict) else enumerate(node)
            stack.extend((child, f"{path}[{key!r}]") for key, child in items)
    return value


class _StrictSpecModel(BaseModel):
    """Every asset-spec model rejects keys it does not define (L33).

    A typo (``suite_name:`` for ``suite:``) used to validate and be dropped, so a
    spec registered without the field its author believed it set. Vendor or
    user data belongs in the declared ``extensions`` block (``BaseAssetSpec``) or
    ``tags`` / ``external_refs`` — the one escape hatch, explicit by name.
    """

    model_config = ConfigDict(extra="forbid")


_SEMVER_RE = re.compile(
    r"^v?[0-9]+\.[0-9]+(\.[0-9]+)?(-[a-zA-Z0-9.]+)?(\+[a-zA-Z0-9.]+)?\Z"
)


class BaseAssetSpec(_StrictSpecModel):
    novafabric_spec_version: str
    asset_type: AssetType
    name: str = Field(min_length=1, max_length=255)
    version: str
    status: AssetStatus = AssetStatus.development
    description: str | None = None
    tags: dict[str, str] = {}
    external_refs: dict[str, str] = {}
    dependencies: list[str] = Field(
        default_factory=list,
        description=(
            "Declared asset dependencies as 'name@version' refs. "
            "Recorded as DEPENDS_ON lineage edges when the asset is registered."
        ),
    )
    extensions: dict[str, Any] = Field(
        default_factory=dict,
        # Left out of model_dump/model_dump_json when empty, so the stored spec_json
        # (and its spec_sha256) of a spec without extensions is byte-identical to
        # what earlier versions wrote.
        exclude_if=lambda value: not value,
        description=(
            "Free-form vendor/user extension data, kept verbatim. Keys should be "
            "reverse-DNS-prefixed (e.g. 'com.example.owner'). The only place a spec "
            "may carry fields NovaFabric does not define; every other unknown key "
            "is a validation error."
        ),
    )

    @field_validator("extensions")
    @classmethod
    def _finite_extensions(cls, v: dict[str, Any]) -> dict[str, Any]:
        # "Kept verbatim" (above) does not hold for a NaN, which is stored as null.
        _reject_nonfinite(v, "extensions")
        return v

    @model_validator(mode="after")
    def _storable(self) -> BaseAssetSpec:
        # A spec is stored as JSON. YAML can say what JSON cannot (!!binary bytes that are
        # not UTF-8), which failed only at registration, with a traceback.
        try:
            self.model_dump_json()
        except ValueError as exc:  # PydanticSerializationError is one
            raise ValueError(
                "a value cannot be stored as JSON (for example !!binary data that is not "
                "UTF-8 text)"
            ) from exc
        return self

    @field_validator("version")
    @classmethod
    def validate_semver(cls, v: str) -> str:
        if not _SEMVER_RE.match(str(v)):
            raise ValueError(f"'{v}' is not a valid SemVer string")
        return str(v)


class ModelSpecFields(_StrictSpecModel):
    framework: str
    artifact_path: str


class ModelSpec(BaseAssetSpec):
    asset_type: Literal[AssetType.model] = AssetType.model
    spec: ModelSpecFields


class AgentModelRef(_StrictSpecModel):
    provider: str
    name: str
    temperature: float | None = Field(default=None, allow_inf_nan=False)


class AgentSpecFields(_StrictSpecModel):
    model: AgentModelRef
    tools: list[str]
    prompts: dict[str, Any]
    policies: list[Any]
    evals: list[str] = Field(min_length=1)
    memory: dict[str, Any] | None = None

    @field_validator("prompts", "policies", "memory")
    @classmethod
    def _finite_values(cls, v: Any, info: ValidationInfo) -> Any:
        return _reject_nonfinite(v, f"spec.{info.field_name}")


class AgentSpec(BaseAssetSpec):
    asset_type: Literal[AssetType.agent] = AssetType.agent
    spec: AgentSpecFields


class PromptSpecFields(_StrictSpecModel):
    template: str | None = None


class PromptSpec(BaseAssetSpec):
    asset_type: Literal[AssetType.prompt] = AssetType.prompt
    spec: PromptSpecFields | None = None


class ToolSpecFields(_StrictSpecModel):
    entrypoint: str | None = None


class ToolSpec(BaseAssetSpec):
    asset_type: Literal[AssetType.tool] = AssetType.tool
    spec: ToolSpecFields | None = None


class DatasetSpecFields(_StrictSpecModel):
    path: str | None = None


class DatasetSpec(BaseAssetSpec):
    asset_type: Literal[AssetType.dataset] = AssetType.dataset
    spec: DatasetSpecFields | None = None


class EvaluationSpecFields(_StrictSpecModel):
    suite: str | None = None


class EvaluationSpec(BaseAssetSpec):
    asset_type: Literal[AssetType.evaluation] = AssetType.evaluation
    spec: EvaluationSpecFields | None = None


class DeploymentSpecFields(_StrictSpecModel):
    endpoint: str | None = None


class DeploymentSpec(BaseAssetSpec):
    asset_type: Literal[AssetType.deployment] = AssetType.deployment
    spec: DeploymentSpecFields | None = None


AssetSpec = Annotated[
    Union[
        ModelSpec,
        AgentSpec,
        PromptSpec,
        ToolSpec,
        DatasetSpec,
        EvaluationSpec,
        DeploymentSpec,
    ],
    Field(discriminator="asset_type"),
]
