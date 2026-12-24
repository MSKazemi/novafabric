"""Response and request schemas for the ``/scim/v2`` operations (RFC 7643, RFC 7644).

They only *describe*, like :mod:`novafabric.server.resource_schemas`: the routes in
``routes/scim.py`` check and build their bodies by hand. Field names are the wire names.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "ScimErrorBody",
    "ScimGroupList",
    "ScimGroupRequest",
    "ScimGroupResource",
    "ScimPatchRequest",
    "ScimResourceTypeList",
    "ScimSchemaList",
    "ScimServiceProviderConfig",
    "ScimUserList",
    "ScimUserRequest",
    "ScimUserResource",
]


def _ignored(name: str) -> dict[str, Any]:
    return {
        "description": (
            f"Other attributes are accepted and not stored, but without `{name}` one whose name "
            f"ends in `{name}` is a 400. Letter case does not count in attribute names."
        )
    }


class ScimErrorBody(BaseModel):
    """The SCIM error body (RFC 7644, section 3.12)."""

    schemas: list[str] = Field(examples=[["urn:ietf:params:scim:api:messages:2.0:Error"]])
    status: str = Field(description="The HTTP status code, as a string.", examples=["404"])
    detail: str
    scimType: str | None = Field(
        default=None,
        description="Present on 400, 404 and 409 answers.",
        examples=["invalidFilter", "invalidPath", "invalidSyntax", "invalidValue", "uniqueness"],
    )


class ScimLocation(BaseModel):
    resourceType: str
    location: str


class ScimMeta(ScimLocation):
    created: str
    lastModified: str


class ScimEmail(BaseModel):
    value: str | None = None
    primary: bool | None = None


class ScimUserResource(BaseModel):
    """A user. An attribute that was never set is absent."""

    schemas: list[str]
    id: str
    userName: str
    active: bool
    externalId: str | None = None
    displayName: str | None = None
    emails: list[ScimEmail] | None = None
    meta: ScimMeta


class ScimMember(BaseModel):
    value: str = Field(description="The `id` of a user.")


class ScimGroupResource(BaseModel):
    """A group, with all its members."""

    schemas: list[str]
    id: str
    displayName: str
    externalId: str | None = None
    members: list[ScimMember]
    meta: ScimMeta


class _ScimList(BaseModel):
    schemas: list[str]
    totalResults: int = Field(description="All matches, not only those of this page.")
    startIndex: int
    itemsPerPage: int = Field(description="The next page starts at `startIndex` plus this.")


class ScimUserList(_ScimList):
    """One page of users."""

    Resources: list[ScimUserResource]


class ScimGroupList(_ScimList):
    """One page of groups."""

    Resources: list[ScimGroupResource]


class ScimResourceType(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    schemas: list[str]
    id: str
    name: str
    endpoint: str
    schema_: str = Field(alias="schema")
    meta: ScimLocation


class ScimResourceTypeList(_ScimList):
    """``GET /scim/v2/ResourceTypes``."""

    Resources: list[ScimResourceType]


class ScimAttribute(BaseModel):
    name: str
    type: str
    required: bool
    multiValued: bool | None = None
    uniqueness: str | None = None


class ScimSchemaDefinition(BaseModel):
    id: str
    name: str
    description: str
    attributes: list[ScimAttribute]
    meta: ScimLocation


class ScimSchemaList(_ScimList):
    """``GET /scim/v2/Schemas``."""

    Resources: list[ScimSchemaDefinition]


class ScimSupported(BaseModel):
    supported: bool


class ScimBulk(ScimSupported):
    maxOperations: int
    maxPayloadSize: int


class ScimFilter(ScimSupported):
    maxResults: int


class ScimAuthenticationScheme(BaseModel):
    type: str
    name: str
    description: str


class ScimServiceProviderConfig(BaseModel):
    """``GET /scim/v2/ServiceProviderConfig``."""

    schemas: list[str]
    documentationUri: str
    patch: ScimSupported
    bulk: ScimBulk
    filter: ScimFilter
    changePassword: ScimSupported
    sort: ScimSupported
    etag: ScimSupported
    authenticationSchemes: list[ScimAuthenticationScheme]
    meta: ScimLocation


class ScimUserRequest(BaseModel):
    """A user to create."""

    model_config = ConfigDict(extra="allow", json_schema_extra=_ignored("active"))

    schemas: list[str] = Field(
        description="Must contain `urn:ietf:params:scim:schemas:core:2.0:User`."
    )
    userName: str = Field(min_length=1)
    active: bool = True
    externalId: str | None = None
    displayName: str | None = None
    emails: list[ScimEmail] | None = None


class ScimUserReplacement(ScimUserRequest):
    """A user to put in the place of the stored one."""

    # A factory leaves the default out of the schema: here an absent ``active`` is not true.
    active: bool = Field(
        default_factory=lambda: True,
        description="Without it the user stays active or inactive, as it is.",
    )


class ScimGroupRequest(BaseModel):
    """A group to create, or to put in the place of another."""

    model_config = ConfigDict(extra="allow", json_schema_extra=_ignored("members"))

    schemas: list[str] = Field(
        description="Must contain `urn:ietf:params:scim:schemas:core:2.0:Group`."
    )
    displayName: str = Field(min_length=1)
    externalId: str | None = None
    members: list[ScimMember] | None = None


class ScimPatchOperation(BaseModel):
    op: Literal["add", "replace", "remove"] = Field(description="In any letter case.")
    path: str | None = None
    value: Any = None


class ScimPatchRequest(BaseModel):
    """A change to a user or a group.

    A user takes `add` and `replace` of `active`, `displayName` and `externalId`, by `path` or
    as an object `value`. A group takes `add` with the path `members`, and `remove` with the
    path `members[value eq "<id>"]`, or with the path `members` and the members in `value`;
    without a `value`, that removes them all.
    """

    schemas: list[str] = Field(
        description="Must contain `urn:ietf:params:scim:api:messages:2.0:PatchOp`."
    )
    Operations: list[ScimPatchOperation] = Field(min_length=1)
