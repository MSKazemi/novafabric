from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

if TYPE_CHECKING:
    from rich.console import Console

import yaml
from pydantic import TypeAdapter, ValidationError

from novafabric._bounded_yaml import BoundedSafeLoader
from novafabric._decode_error import without_document
from novafabric._utf8 import unencodable_field
from novafabric.cli._markup import safe as escape
from novafabric.spec.models import AssetSpec, AssetStatus, AssetType, BaseAssetSpec


class SpecValidationError(Exception):
    """An asset spec file could not be loaded or validated.

    ``errors`` is the Pydantic error list (empty when the file is missing, not
    YAML, or not a mapping); ``hint`` is a suggested fix.
    """

    def __init__(
        self,
        message: str,
        errors: list[Any] | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.errors = errors or []
        self.hint = hint


def print_spec_error(
    console: "Console", spec_file: "Path", exc: SpecValidationError
) -> None:
    # The path, message and hint can echo the file's text, which is not markup.
    console.print(f"[red]✗[/red] {escape(str(spec_file))}")
    console.print(f"  [bold red]{escape(str(exc))}[/bold red]")
    if exc.hint:
        console.print(f"\n  [yellow]Hint:[/yellow] {escape(exc.hint)}")


_adapter: TypeAdapter[Any] = TypeAdapter(AssetSpec)


def _hint_for_error(error: Any) -> str | None:
    loc = ".".join(str(p) for p in error.get("loc", []))
    error_type = error.get("type", "")
    msg = error.get("msg", "")
    ctx = error.get("ctx", {}) or {}

    if error_type == "missing":
        return f"Add required field '{loc}' to your YAML spec."
    if error_type == "extra_forbidden":
        # L33: unknown keys are refused rather than silently dropped.
        return (
            f"'{loc}' is not a spec field — check the spelling. Vendor or custom data "
            "belongs under the top-level `extensions:` mapping (reverse-DNS keys)."
        )
    # Pydantic v2 emits 'union_tag_invalid' when a discriminated-union
    # tag (asset_type) is unknown. The discriminator name is in
    # ctx.discriminator (single-quoted, e.g. "'asset_type'").
    if error_type == "union_tag_invalid":
        discriminator = str(ctx.get("discriminator", "")).strip("'\"")
        if discriminator == "asset_type":
            valid = ", ".join(t.value for t in AssetType)
            return f"Valid asset_type values: {valid}"
        if discriminator:
            return f"Unknown {discriminator}. Check the YAML spec."
    if error_type in ("enum", "literal_error"):
        expected = ctx.get("expected", "")
        if "asset_type" in loc:
            valid = ", ".join(t.value for t in AssetType)
            return f"Valid asset_type values: {valid}"
        if "status" in loc:
            valid = ", ".join(s.value for s in AssetStatus)
            return f"Valid status values: {valid}"
        if expected:
            return f"Expected one of: {expected}"
    if "semver" in msg.lower() or ("version" in loc and error_type == "value_error"):
        return "Use semver format: 1.0.0, v1.0.0, or v1.2.3-rc.1"
    if error_type == "too_short" and "evals" in loc:
        return "Agents require at least one eval suite: add a name under spec.evals."
    return None


class _RepeatedKeyError(yaml.constructor.ConstructorError):
    """Our own, so that the loader leaves the key in it: a user needs to know which one."""


class _UniqueKeyLoader(BoundedSafeLoader):
    """The bounded loader, also refusing a repeated key instead of keeping the last one."""

    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        # Checked on the composed node, before ``<<`` merge keys are expanded:
        # overriding a merged key is not a duplicate.
        node = super().compose_mapping_node(anchor)
        seen: set[tuple[str, str]] = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            if (key.tag, key.value) in seen:
                raise _RepeatedKeyError(
                    None, None, f"found duplicate key {key.value!r}", key.start_mark
                )
            seen.add((key.tag, key.value))
        return node


#: Most dependencies a spec registered over HTTP may declare. Each is a row written
#: in one transaction, during which the server answers nothing else.
MAX_HTTP_DEPENDENCIES: Final = 10_000


def check_dependency_count(spec: BaseAssetSpec) -> None:
    """Refuse a spec with more dependencies than an HTTP registration writes.

    Raises:
        SpecValidationError: *spec* declares more than :data:`MAX_HTTP_DEPENDENCIES`.
    """
    if len(spec.dependencies) > MAX_HTTP_DEPENDENCIES:
        raise SpecValidationError(
            f"dependencies holds {len(spec.dependencies)} entries; at most "
            f"{MAX_HTTP_DEPENDENCIES} can be registered over HTTP. Use `nova register`."
        )


def validate_spec(yaml_path: Path) -> BaseAssetSpec:
    """Load *yaml_path* and validate it as an asset spec.

    Returns the concrete spec model selected by its ``asset_type``.

    Raises:
        SpecValidationError: the file is missing, not valid YAML, not a mapping,
            or fails model validation.
    """
    if not yaml_path.exists():
        raise SpecValidationError(
            f"File not found: {yaml_path}",
            hint="Check the path and try again.",
        )

    try:
        # Bytes, so that PyYAML detects the encoding and reports a bad one itself.
        with open(yaml_path, "rb") as f:
            data = yaml.load(f, Loader=_UniqueKeyLoader)
    except OSError as exc:
        raise SpecValidationError(
            f"Cannot read {yaml_path}: {exc.strerror or exc}",
            hint="Pass a readable YAML file.",
        ) from exc
    # PyYAML lets a ValueError (an impossible date, an oversized integer) and a
    # RecursionError (very deep nesting) through unwrapped.
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise SpecValidationError(
            # PyYAML quotes the stream's whole path; a server answers with this text.
            f"YAML parse error in {yaml_path.name}: "
            + str(exc).replace(str(yaml_path), yaml_path.name),
            hint="Check for repeated keys, unbalanced quotes, bad indentation, or invalid "
            "characters.",
        ) from without_document(exc)

    if not isinstance(data, dict):
        raise SpecValidationError(
            "YAML file must contain a mapping at the top level",
            hint="The file should start with key: value pairs, not a list or scalar.",
        )

    # The decoded values: an escape such as "\\uD800" is plain ASCII in the file.
    if (field := unencodable_field(data)) is not None:
        raise SpecValidationError(
            f"Field '{field}' holds text that is not valid Unicode",
            hint="Write the character itself instead of a surrogate escape.",
        )

    try:
        return cast(BaseAssetSpec, _adapter.validate_python(data))
    except ValidationError as exc:
        errors = exc.errors()
        first = errors[0]
        loc = ".".join(str(p) for p in first["loc"])
        msg = first["msg"]
        hint = _hint_for_error(first)
        raise SpecValidationError(
            f"Validation error on field '{loc}': {msg}",
            errors=errors,
            hint=hint,
        ) from exc


# Alias used by spec/__init__.py and registry/service.py
validate_asset_spec = validate_spec
