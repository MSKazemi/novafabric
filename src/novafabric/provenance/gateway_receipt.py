# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""AI gateway route, provider and cost-provenance receipt (experimental).

What a client was *configured* to call through an AI gateway, beside what was *reported*
about the call, with the origin of every number. Nothing observes a gateway or talks to
one: the caller reports a receipt through ``novafabric.capture.record.gateway_receipt``,
which stores it in the current run's capsule.

Three rules the shape enforces:

- **Nothing is inferred.** A provider nobody reported is absent. It is never filled in
  from the configured route or guessed from a model name.
- **A disagreement stays visible.** :func:`compare_route` reports ``mismatch`` and
  ``conflict``; it never picks a winner.
- **No free text.** There is no field for a prompt, a response, a header, a URL or a tag.
  Identifiers have a restricted alphabet and are refused when they look like a secret, a
  URL or an e-mail address. That check cannot recognise a personal name inside a route
  name.

Every value is a claim by whoever reported it. A gateway can report any model or provider,
so ``match`` means "what was reported agrees with the configuration", not "the call was
served by that model".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from novafabric.capture.secrets import scan_text_rule_ids

SCHEMA_VERSION = "0.1.0"

MAX_ID_LENGTH = 200
MAX_ENTRIES = 32
_MAX_COUNT = 2**63 - 1

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*")
# A top-level domain is letters, so a version suffix such as ``model@20240620`` is not one.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


class GatewayReceiptError(Exception):
    """Base class for gateway receipt failures. Messages never contain input values."""


class InvalidGatewayReceiptError(GatewayReceiptError):
    """The data does not have the receipt's shape."""


class SensitiveValueError(GatewayReceiptError):
    """An identifier looks like a secret, a URL or an e-mail address.

    Not a ``ValueError``, so pydantic lets it through unwrapped from a model constructor
    as well as from :func:`parse_gateway_receipt`.
    """


def _identifier(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("an identifier must be a string")
    if len(value) > MAX_ID_LENGTH:
        raise ValueError(f"an identifier is at most {MAX_ID_LENGTH} characters")
    # Before the alphabet check, so a credential-bearing URL is named for what it is.
    if "://" in value:
        raise SensitiveValueError("an identifier must not be a URL; URLs can carry credentials")
    if _EMAIL_RE.search(value):
        raise SensitiveValueError("an identifier must not contain an e-mail address")
    rules = scan_text_rule_ids(value)
    if rules:
        raise SensitiveValueError(f"an identifier matches secret rule(s): {', '.join(rules)}")
    if not _ID_RE.fullmatch(value):
        raise ValueError("an identifier holds letters, digits and ._:/@+- only")
    return value


Identifier = Annotated[str, BeforeValidator(_identifier)]
Ulid = Annotated[str, Field(pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")]
Count = Annotated[int, Field(strict=True, ge=0, le=_MAX_COUNT)]

#: Who reported a route or a latency. None of these is authenticated.
ObservationSource = Literal[
    "provider_response", "gateway_response", "gateway_trace", "gateway_log"
]
#: A usage count can also be an estimate made on this machine.
UsageSource = Literal[
    "provider_response", "gateway_response", "gateway_trace", "gateway_log", "local_estimate"
]
#: Where an amount came from. The five are not interchangeable: an estimate is not a bill.
CostSource = Literal[
    "provider_reported", "gateway_reported", "local_estimate", "allocation", "external_bill"
]
#: What an amount covers. Nothing here derives a per-call cost from an aggregate.
CostScope = Literal["call", "run", "aggregate"]


class _Closed(BaseModel):
    """Closed and frozen. ``hide_input_in_errors`` keeps a rejected value out of messages."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        protected_namespaces=(),
    )


class ConfiguredRoute(_Closed):
    """What the client was configured to call. Only the route name is required."""

    route: Identifier
    gateway: Identifier | None = None
    gateway_version: Identifier | None = None
    provider: Identifier | None = None
    model: Identifier | None = None


class RouteObservation(_Closed):
    """One report of who served the call. An unreported field stays ``None``."""

    source: ObservationSource
    provider: Identifier | None = None
    model: Identifier | None = None

    @model_validator(mode="after")
    def _says_something(self) -> RouteObservation:
        if self.provider is None and self.model is None:
            raise ValueError("an observation names a provider or a model")
        return self


class UsageClaim(_Closed):
    """Token counts from one source. An absent count is unknown, not zero.

    The counts are copied as reported. They are not added up or checked against each
    other, because providers differ on whether cached tokens are inside ``input_tokens``.
    """

    source: UsageSource
    unit: Literal["tokens"]
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    total_tokens: Count | None = None
    cached_tokens: Count | None = None

    @model_validator(mode="after")
    def _says_something(self) -> UsageClaim:
        counts = (self.input_tokens, self.output_tokens, self.total_tokens, self.cached_tokens)
        if all(count is None for count in counts):
            raise ValueError("a usage claim holds at least one count")
        return self


class CostClaim(_Closed):
    """One amount, in one currency, from one source.

    ``amount`` is a decimal string, so it is read back exactly. A local estimate names the
    pricing it used in ``pricing_ref`` (the ``sha256:`` digest of the pricing catalog).
    """

    source: CostSource
    amount: str = Field(pattern=r"^(0|[1-9][0-9]{0,14})(\.[0-9]{1,18})?$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    scope: CostScope
    pricing_ref: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _estimate_names_its_pricing(self) -> CostClaim:
        if self.source == "local_estimate" and self.pricing_ref is None:
            raise ValueError("a local_estimate cost needs pricing_ref")
        return self


class LatencyClaim(_Closed):
    """One duration from one source."""

    source: ObservationSource
    unit: Literal["ms"]
    value: float = Field(strict=True, ge=0, allow_inf_nan=False)


class GatewayReceipt(_Closed):
    """One gateway call: the configured route and whatever was reported about it.

    A receipt with no observations and no claims is valid: that is what an unreachable or
    silent gateway leaves.
    """

    schema_version: Literal["0.1.0"]
    run_id: Ulid | None = None
    model_call_id: Ulid | None = None
    configured: ConfiguredRoute
    observations: tuple[RouteObservation, ...] = Field(default=(), max_length=MAX_ENTRIES)
    usage: tuple[UsageClaim, ...] = Field(default=(), max_length=MAX_ENTRIES)
    cost: tuple[CostClaim, ...] = Field(default=(), max_length=MAX_ENTRIES)
    latency: tuple[LatencyClaim, ...] = Field(default=(), max_length=MAX_ENTRIES)


def parse_gateway_receipt(data: object) -> GatewayReceipt:
    """Validate decoded JSON as a receipt.

    Raises:
        InvalidGatewayReceiptError: wrong shape. Names the fields, never their values.
        SensitiveValueError: an identifier looks like a secret, URL or e-mail address.
    """
    try:
        return GatewayReceipt.model_validate(data)
    except ValidationError as exc:
        problems = []
        for error in exc.errors(include_input=False, include_url=False, include_context=False):
            path = [str(part) for part in error["loc"]]
            # The name of an unknown field is input too: a gateway log tag can be its key.
            if error["type"] == "extra_forbidden":
                path[-1] = "<unknown field>"
            problems.append(f"{'.'.join(path) or '<receipt>'}: {error['type']}")
        # ``from None``: the pydantic error still names unknown keys in a traceback.
        raise InvalidGatewayReceiptError(
            f"invalid gateway receipt: {'; '.join(problems)}"
        ) from None


#: ``conflict``: the reports disagree with each other. ``mismatch``: they agree with each
#: other and not with the configuration.
ComparisonStatus = Literal["match", "mismatch", "conflict", "unobserved", "unconfigured"]


@dataclass(frozen=True)
class FieldComparison:
    """Configured beside reported, for the provider or the model."""

    status: ComparisonStatus
    configured: str | None
    #: Every distinct reported value, in the order first reported.
    observed: tuple[str, ...]
    #: Who reported any value, so a match asserted only by the gateway can be seen as such.
    sources: tuple[ObservationSource, ...]


@dataclass(frozen=True)
class RouteComparison:
    provider: FieldComparison
    model: FieldComparison


def _compare(
    configured: str | None, reports: list[tuple[ObservationSource, str | None]]
) -> FieldComparison:
    observed = tuple(dict.fromkeys(value for _, value in reports if value is not None))
    sources = tuple(dict.fromkeys(source for source, value in reports if value is not None))
    status: ComparisonStatus
    if not observed:
        status = "unobserved"
    elif len(observed) > 1:
        status = "conflict"
    elif configured is None:
        status = "unconfigured"
    else:
        status = "match" if observed[0] == configured else "mismatch"
    return FieldComparison(status, configured, observed, sources)


def compare_route(receipt: GatewayReceipt) -> RouteComparison:
    """Compare the configured route with the reports, field by field.

    Comparison is exact. No alias is resolved, so ``gpt-4o`` configured and a dated
    snapshot reported is a ``mismatch``.
    """
    return RouteComparison(
        provider=_compare(
            receipt.configured.provider,
            [(o.source, o.provider) for o in receipt.observations],
        ),
        model=_compare(
            receipt.configured.model,
            [(o.source, o.model) for o in receipt.observations],
        ),
    )
