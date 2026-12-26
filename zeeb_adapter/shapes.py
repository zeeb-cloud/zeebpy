"""The neutral vocabulary of a host's framework port, as zeebpy's adapter reads it.

These are the shapes that cross the port: what the host asks an adapter to
generate (entities, resources, functions, auth) and what an adapter reports
back (operation results, the project snapshot). Nothing here names zeebpy: a
field type is ``"string"`` rather than ``CharField``; :mod:`.adapter` translates.

This module mirrors the host's own port schemas so that the adapter imports
nothing of the host. The host holds the two together: a test there compares
every model's JSON schema and every vocabulary constant with this module, so a
drift fails the host's bump of zeebpy, not a project's build. Change a shape
here only together with the host's port schemas.

The models are lenient on purpose. An adapter may need an option the host
has never heard of (a database-specific index type, a framework-specific
serializer knob), so :class:`FieldSpec` and :class:`FunctionSpec` accept extra
keys and pass them through untouched. What the host *does* pin is the part
every framework must agree on: the closed vocabularies below, the required keys,
and the result statuses the host's idempotency depends on.
"""

from __future__ import annotations

from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---------------------------------------------------------------------------
# Closed vocabularies
# ---------------------------------------------------------------------------

#: Field types a FeatureSpec may use. Deliberately the aliases the FeatureSpec
#: guide (``mcp://docs/feature-spec``) has always documented, so a spec written
#: against the docs is valid against the port. An adapter maps each one onto its
#: own column/field class and reports the *neutral* name back in its snapshot.
NEUTRAL_FIELD_TYPES: Final[tuple[str, ...]] = (
    "string",
    "text",
    "email",
    "url",
    "slug",
    "int",
    "smallint",
    "bigint",
    "float",
    "decimal",
    "bool",
    "date",
    "datetime",
    "time",
    "duration",
    "json",
    "uuid",
    "binary",
    "ip",
    "enum",
    "relation",
)

#: Aliases an author may write for a neutral type; normalised before the port.
NEUTRAL_FIELD_TYPE_ALIASES: Final[dict[str, str]] = {
    "str": "string",
    "char": "string",
    "varchar": "string",
    "integer": "int",
    "boolean": "bool",
    "timestamp": "datetime",
    "bytes": "binary",
    "ipaddress": "ip",
}

RELATION_CARDINALITIES: Final[tuple[str, ...]] = ("many-to-one", "one-to-one", "many-to-many")

#: CRUD operations a resource may expose.
RESOURCE_OPERATIONS: Final[tuple[str, ...]] = ("list", "retrieve", "create", "update", "delete")

#: Verbs an author may write for an operation; normalised before the port.
RESOURCE_OPERATION_ALIASES: Final[dict[str, str]] = {
    "destroy": "delete",
    "remove": "delete",
    "partial_update": "update",
    "patch": "update",
    "put": "update",
    "post": "create",
    "add": "create",
    "get": "retrieve",
    "read": "retrieve",
    "detail": "retrieve",
    "index": "list",
    "all": "list",
}

#: How a resource authenticates callers. ``required`` — every call needs a
#: user; ``read_only_public`` — reads are open, writes need a user; ``public`` —
#: everything is open.
AUTHENTICATION_MODES: Final[tuple[str, ...]] = ("required", "read_only_public", "public")

#: Who may drive a workflow transition or call a declared function.
ACTORS: Final[tuple[str, ...]] = ("anyone", "authenticated", "owner", "admin")

#: Kinds of code a spec may declare beyond CRUD. ``action`` — a custom verb on a
#: resource; ``endpoint`` — a free-standing route; ``hook`` — runs on an entity's
#: lifecycle; ``task`` — a background job; ``rule`` — a reusable permission.
FUNCTION_KINDS: Final[tuple[str, ...]] = ("action", "endpoint", "hook", "task", "rule")

#: Lifecycle points a ``hook`` may fire on.
HOOK_TRIGGERS: Final[tuple[str, ...]] = ("pre_save", "post_save", "pre_delete", "post_delete")

HTTP_METHODS: Final[tuple[str, ...]] = ("get", "post", "put", "patch", "delete")

#: Presets a ``rule`` may be generated from when no body is given.
RULE_LOGIC_PRESETS: Final[tuple[str, ...]] = (
    "deny_all",
    "allow_all",
    "owner_only",
    "staff_only",
    "authenticated",
)

#: What a write operation reports it did. The executor's idempotency reads this
#: and nothing else: a re-run converges because a present artifact is
#: ``skipped``, an absent one on removal is ``absent``, and a composite that got
#: halfway is ``partial`` (with ``parts`` naming which half).
OP_STATUSES: Final[tuple[str, ...]] = (
    "created",
    "updated",
    "repaired",
    "skipped",
    "removed",
    "absent",
    "partial",
)

#: Statuses that mean "nothing on disk changed".
OP_STATUSES_UNCHANGED: Final[frozenset[str]] = frozenset({"skipped", "absent"})


# ---------------------------------------------------------------------------
# What the host asks for
# ---------------------------------------------------------------------------


class FieldSpec(BaseModel):
    """One column of an entity, in neutral terms.

    ``type="relation"`` carries ``target``/``cardinality``; ``type="enum"``
    carries ``values``. Any key not declared here is a framework-specific option
    and is passed to the adapter as-is (``extra="allow"``).
    """

    model_config = ConfigDict(extra="allow")

    name: str
    type: str
    #: ``False`` makes the column nullable and optional on write.
    required: bool = True
    default: Any = None
    unique: bool = False
    max_length: int | None = None
    #: ``enum`` only.
    values: list[str] | None = None
    #: ``relation`` only: another entity in the spec, an existing entity name,
    #: a dotted ``app.Entity``, or ``"self"``.
    target: str | None = None
    cardinality: str | None = None
    on_delete: str | None = None
    related_name: str | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not value.isidentifier():
            raise ValueError(f"field name {value!r} is not an identifier")
        return value

    @field_validator("type")
    @classmethod
    def _check_type(cls, value: str) -> str:
        normalized = NEUTRAL_FIELD_TYPE_ALIASES.get(value.strip().lower(), value.strip().lower())
        if normalized not in NEUTRAL_FIELD_TYPES:
            raise ValueError(
                f"unknown field type {value!r}; valid: {', '.join(NEUTRAL_FIELD_TYPES)}"
            )
        return normalized

    @model_validator(mode="after")
    def _check_shape(self) -> FieldSpec:
        if self.type == "relation":
            if not self.target:
                raise ValueError(f"relation field {self.name!r} needs a target")
            if self.cardinality is None:
                self.cardinality = "many-to-one"
            elif self.cardinality not in RELATION_CARDINALITIES:
                raise ValueError(
                    f"relation field {self.name!r}: unknown cardinality {self.cardinality!r}; "
                    f"valid: {', '.join(RELATION_CARDINALITIES)}"
                )
        elif self.type == "enum":
            if not self.values or not all(isinstance(v, str) and v for v in self.values):
                raise ValueError(
                    f"enum field {self.name!r} needs a non-empty list of string values"
                )
            if self.default is not None and self.default not in self.values:
                raise ValueError(
                    f"enum field {self.name!r}: default {self.default!r} is not one of "
                    f"{self.values}"
                )
        return self

    def options(self) -> dict[str, Any]:
        """Framework-specific passthrough keys (everything not declared here)."""
        return dict(self.model_extra or {})


class EntitySpec(BaseModel):
    """A data model: its fields and the table-level options every framework has."""

    name: str
    fields: list[FieldSpec] = Field(min_length=1)
    #: Add ``created_at``/``updated_at`` automatically.
    timestamps: bool = True
    ordering: list[str] = Field(default_factory=list)
    #: Composite uniqueness constraints, each a list of field names.
    unique_together: list[list[str]] = Field(default_factory=list)
    indexes: list[list[str]] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not value.isidentifier() or not value[0].isupper():
            raise ValueError(f"entity name {value!r} must be a PascalCase identifier")
        return value


class TransitionSpec(BaseModel):
    """One edge of a workflow state machine."""

    model_config = ConfigDict(populate_by_name=True)

    name: str
    from_states: list[str] = Field(alias="from")
    to: str
    actor: str | None = None
    #: A framework permission class name; validated against the snapshot's
    #: vocabulary at compile time, never by the host itself.
    permission: str | None = None

    @field_validator("from_states", mode="before")
    @classmethod
    def _coerce_from(cls, value: Any) -> list[str]:
        return [value] if isinstance(value, str) else list(value or [])

    @field_validator("actor")
    @classmethod
    def _check_actor(cls, value: str | None) -> str | None:
        if value is not None and value not in ACTORS:
            raise ValueError(f"unknown actor {value!r}; valid: {', '.join(ACTORS)}")
        return value


class WorkflowSpec(BaseModel):
    """A status field plus the transitions that may move it."""

    field: str = "status"
    states: list[str] = Field(min_length=1)
    initial: str | None = None
    transitions: list[TransitionSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_states(self) -> WorkflowSpec:
        if self.initial is None:
            self.initial = self.states[0]
        if self.initial not in self.states:
            raise ValueError(f"workflow initial state {self.initial!r} is not one of {self.states}")
        for transition in self.transitions:
            unknown = [s for s in [*transition.from_states, transition.to] if s not in self.states]
            if unknown:
                raise ValueError(f"transition {transition.name!r} names unknown states {unknown}")
        return self


class OwnershipSpec(BaseModel):
    """Per-row ownership: which field holds the owner and whether reads are scoped."""

    field: str = "owner"
    #: ``None`` means scoped: list and retrieve return only the caller's rows.
    #: ``False`` (owner-write, everyone-read, e.g. blog posts) must be explicit.
    scope_reads: bool | None = None


class FunctionSpec(BaseModel):
    """Code beyond CRUD, declared rather than pasted.

    ``body`` and ``imports`` are framework source and pass through untouched —
    the platform never generates code, it only asks the adapter to. Unknown keys
    pass through as well.
    """

    model_config = ConfigDict(extra="allow")

    name: str
    kind: str
    #: The entity an ``action`` or ``hook`` belongs to.
    entity: str | None = None
    body: str | None = None
    imports: list[str] = Field(default_factory=list)
    #: ``action``: per-object (``/{prefix}/{id}/{name}``) or collection-level.
    detail: bool = True
    methods: list[str] | None = None
    #: ``endpoint`` only.
    path: str | None = None
    method: str | None = None
    #: ``hook`` only.
    trigger: str | None = None
    #: ``task`` only (cron-like, adapter-interpreted).
    schedule: str | None = None
    actor: str | None = None
    permission: str | None = None
    #: ``rule`` only: a preset when no body is given.
    logic: str | None = None
    request_schema: str | None = None
    response_schema: str | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not value.isidentifier():
            raise ValueError(f"function name {value!r} is not an identifier")
        return value

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, value: str) -> str:
        if value not in FUNCTION_KINDS:
            raise ValueError(f"unknown function kind {value!r}; valid: {', '.join(FUNCTION_KINDS)}")
        return value

    @field_validator("methods", mode="before")
    @classmethod
    def _lower_methods(cls, value: Any) -> list[str] | None:
        if value is None:
            return None
        return [str(m).lower() for m in value]

    @model_validator(mode="after")
    def _check_shape(self) -> FunctionSpec:
        if self.kind == "endpoint":
            if not self.path:
                raise ValueError(f"endpoint {self.name!r} needs a path")
            self.method = (self.method or "get").lower()
            if self.method not in HTTP_METHODS:
                raise ValueError(f"endpoint {self.name!r}: unknown method {self.method!r}")
        elif self.kind == "hook":
            if self.trigger not in HOOK_TRIGGERS:
                raise ValueError(
                    f"hook {self.name!r} needs a trigger in {', '.join(HOOK_TRIGGERS)}"
                )
            if not self.entity:
                raise ValueError(f"hook {self.name!r} needs an entity")
        elif self.kind == "action":
            if not self.entity:
                raise ValueError(f"action {self.name!r} needs an entity")
            self.methods = self.methods or ["post"]
            bad = [m for m in self.methods if m not in HTTP_METHODS]
            if bad:
                raise ValueError(f"action {self.name!r}: unknown methods {bad}")
        elif self.kind == "rule":
            if self.logic is not None and self.logic not in RULE_LOGIC_PRESETS and not self.body:
                raise ValueError(f"rule {self.name!r}: unknown logic preset {self.logic!r}")
            if self.logic is None and not self.body:
                self.logic = "deny_all"
        if self.actor is not None and self.actor not in ACTORS:
            raise ValueError(f"function {self.name!r}: unknown actor {self.actor!r}")
        return self

    def options(self) -> dict[str, Any]:
        """Framework-specific passthrough keys (everything not declared here)."""
        return dict(self.model_extra or {})


class ResourceSpec(BaseModel):
    """How an entity is exposed over HTTP — one value for what used to be a
    serializer, a viewset and a route registration."""

    #: URL prefix under the API root. ``None`` lets the adapter derive it
    #: (conventionally the pluralised, lower-cased entity name).
    prefix: str | None = None
    operations: list[str] = Field(default_factory=lambda: list(RESOURCE_OPERATIONS))
    authentication: str = "read_only_public"
    #: Framework permission class names layered on top of ``authentication``.
    permissions: list[str] | None = None
    ownership: OwnershipSpec | None = None
    #: Fields to expose; ``None`` exposes every field.
    fields: list[str] | None = None
    read_only_fields: list[str] | None = None
    search_fields: list[str] | None = None
    ordering_fields: list[str] | None = None
    #: Field paths ``POST /query`` may filter and order by, through relations
    #: (``author__name``). ``None`` leaves it to the framework; ``[]`` allows none.
    query_fields: list[str] | None = None
    #: A framework pagination style name, validated against the vocabulary.
    pagination: str | None = None
    #: ``field -> lookups`` (``{"status": ["exact"], "created_at": ["gte", "lte"]}``).
    filters: dict[str, list[str]] | None = None
    workflow: WorkflowSpec | None = None
    #: ``action`` functions attached at exposure time.
    actions: list[FunctionSpec] = Field(default_factory=list)

    @field_validator("operations", mode="before")
    @classmethod
    def _normalise_operations(cls, value: Any) -> list[str]:
        if not isinstance(value, list) or not value:
            raise ValueError("operations must be a non-empty list")
        normalised = [
            RESOURCE_OPERATION_ALIASES.get(str(op).lower(), str(op).lower()) for op in value
        ]
        unknown = [op for op in normalised if op not in RESOURCE_OPERATIONS]
        if unknown:
            raise ValueError(
                f"unknown operations {unknown}; valid: {', '.join(RESOURCE_OPERATIONS)}"
            )
        return list(dict.fromkeys(normalised))

    @field_validator("authentication")
    @classmethod
    def _check_authentication(cls, value: str) -> str:
        if value not in AUTHENTICATION_MODES:
            raise ValueError(
                f"unknown authentication {value!r}; valid: {', '.join(AUTHENTICATION_MODES)}"
            )
        return value

    @property
    def read_only(self) -> bool:
        """Whether the resource serves reads only (``list`` and ``retrieve``)."""
        return set(self.operations) <= {"list", "retrieve"}


class ResourceChanges(BaseModel):
    """What may change about an exposed resource without re-exposing it.

    Every field is optional; ``None`` means "leave as is".
    """

    authentication: str | None = None
    permissions: list[str] | None = None
    ownership: OwnershipSpec | None = None
    search_fields: list[str] | None = None
    ordering_fields: list[str] | None = None
    #: Replaces the ``POST /query`` allow-list; ``[]`` allows none.
    query_fields: list[str] | None = None
    pagination: str | None = None
    filters: dict[str, list[str]] | None = None
    #: Fields to add to / drop from the exposed representation (the counterpart
    #: of ``add_field``/``remove_field`` on the entity).
    expose_fields: list[str] = Field(default_factory=list)
    hide_fields: list[str] = Field(default_factory=list)
    read_only_fields: list[str] | None = None
    #: A whole workflow to add (the status field is added by the compiler).
    workflow: WorkflowSpec | None = None
    #: Transitions to add to an existing workflow.
    add_transitions: list[TransitionSpec] = Field(default_factory=list)
    #: The workflow's status field, when ``add_transitions`` is used alone.
    workflow_field: str | None = None

    @field_validator("authentication")
    @classmethod
    def _check_authentication(cls, value: str | None) -> str | None:
        if value is not None and value not in AUTHENTICATION_MODES:
            raise ValueError(
                f"unknown authentication {value!r}; valid: {', '.join(AUTHENTICATION_MODES)}"
            )
        return value


class AuthProviderSpec(BaseModel):
    """One OAuth provider, named by the adapter's vocabulary."""

    provider: str
    client_id_env: str | None = None
    client_secret_env: str | None = None
    scopes: list[str] | None = None
    redirect_uri: str | None = None


class UserModelSpec(BaseModel):
    """A custom user entity replacing the framework's default one."""

    app: str = "accounts"
    model_name: str = "User"
    extra_fields: list[FieldSpec] = Field(default_factory=list)


class UserSpec(BaseModel):
    """A user account to create (the first admin, a demo login)."""

    model_config = ConfigDict(extra="allow")

    email: str
    password: str
    staff: bool = False
    superuser: bool = False


class AuthSpec(BaseModel):
    """Everything about how a project authenticates, as one declaration."""

    #: Password (token) login.
    password: bool = True
    registration: bool = True
    providers: list[AuthProviderSpec] = Field(default_factory=list)
    user_model: UserModelSpec | None = None
    users: list[UserSpec] = Field(default_factory=list)
    url_prefix: str = "/auth"
    access_token_minutes: int | None = None
    refresh_token_days: int | None = None


# ---------------------------------------------------------------------------
# What an adapter reports back
# ---------------------------------------------------------------------------


class OpResult(BaseModel):
    """The envelope every port operation returns.

    Structurally the same ``success``/``message``/``data`` triple the platform
    has always used, plus the fields the executor reads: ``status`` (from
    :data:`OP_STATUSES`) for write operations, ``files`` touched, ``warnings``,
    and for a composite operation ``parts`` naming each sub-step's status.

    An adapter may return any object with ``success``/``message``/``data``
    attributes instead; the port coerces it. ``status`` then comes from
    ``data["status"]``, defaulting to ``created`` on success.
    """

    model_config = ConfigDict(extra="allow")

    success: bool = True
    message: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    status: str | None = None
    files: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    parts: dict[str, str] = Field(default_factory=dict)
    error_code: str | None = None
    suggestions: list[str] = Field(default_factory=list)

    @field_validator("status")
    @classmethod
    def _check_status(cls, value: str | None) -> str | None:
        if value is not None and value not in OP_STATUSES:
            raise ValueError(f"unknown op status {value!r}; valid: {', '.join(OP_STATUSES)}")
        return value

    def __bool__(self) -> bool:
        return self.success

    @property
    def changed(self) -> bool:
        """Whether the operation succeeded and changed something."""
        return self.success and self.status not in OP_STATUSES_UNCHANGED


class MigrationData(BaseModel):
    """``data`` of ``make_migrations`` / ``run_migrations``."""

    created: str | None = None
    applied: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    warning: str | None = None
    #: Fields the new migration drops and re-adds that look like one renamed
    #: (``{"model", "old", "new", ...}``). Applying it loses the old column's
    #: data, so ``zeeb_migrate`` stops before applying when any are reported.
    possible_renames: list[dict[str, Any]] = Field(default_factory=list)
    #: The pairs ``make_migrations_with_renames`` wrote as a rename, data kept.
    renamed: list[dict[str, Any]] = Field(default_factory=list)


class RollbackDrop(BaseModel):
    """Data a rollback deletes: an entity's whole table, or one field's column.

    Named in the neutral vocabulary (entity, field) so the platform can check
    them against the snapshot — a dropped column the models still declare comes
    back with the next migration — with the framework's own ``table`` name
    alongside for the reader.
    """

    model_config = ConfigDict(extra="allow")

    entity: str
    app: str | None = None
    #: ``None`` for the whole table.
    field: str | None = None
    table: str | None = None

    @property
    def ref(self) -> str:
        """``app.Entity`` or ``app.Entity.field`` — the form the change confirmations use."""
        qualified = f"{self.app}.{self.entity}" if self.app else self.entity
        return f"{qualified}.{self.field}" if self.field else qualified


class RollbackStep(BaseModel):
    """One migration a rollback would unapply."""

    model_config = ConfigDict(extra="allow")

    name: str
    #: The app whose history it belongs to, on a framework that keeps one per
    #: app; ``None`` for a project-wide history.
    app: str | None = None
    #: Project-relative path of the migration's file, when it has one.
    file: str | None = None
    #: What unapplying it does, one line per operation ("drop table blog_post").
    operations: list[str] = Field(default_factory=list)
    #: ``False`` when an operation cannot be reversed — the framework will then
    #: refuse the whole rollback before touching anything.
    reversible: bool = True


class RollbackPlan(BaseModel):
    """``data`` of ``plan_rollback``: what a rollback would do, computed without doing it."""

    model_config = ConfigDict(extra="allow")

    #: The resolved target — a migration name or ``"zero"`` — which
    #: ``rollback_migrations`` accepts as it is.
    target: str
    #: In the order they would be unapplied, newest first. Empty: nothing to do.
    migrations: list[RollbackStep] = Field(default_factory=list)
    #: The tables and columns whose data goes. ``None`` when the framework
    #: cannot tell, which is not the same as an empty list.
    drops: list[RollbackDrop] | None = None


class RollbackData(BaseModel):
    """``data`` of ``rollback_migrations``."""

    model_config = ConfigDict(extra="allow")

    target: str | None = None
    #: What was unapplied, in the order it was — empty when nothing was.
    unapplied: list[str] = Field(default_factory=list)


class CodeDiagnostic(BaseModel):
    """One problem ``check_code`` found. ``kind`` is ``syntax`` or ``import``."""

    model_config = ConfigDict(extra="allow")

    kind: str
    file: str | None = None
    line: int | None = None
    message: str = ""
    module: str | None = None
    missing_module: str | None = None


class TestReport(BaseModel):
    """``data`` of ``run_tests``."""

    model_config = ConfigDict(extra="allow")

    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    failed_tests: list[str] = Field(default_factory=list)
    no_tests: bool = False
    output: str = ""


class AppSnapshot(BaseModel):
    name: str
    #: Registered with the framework (installed) and routed.
    installed: bool = True
    served: bool = True


class FieldSnapshot(BaseModel):
    name: str
    #: The neutral type, or ``None`` when the adapter cannot map it back —
    #: which the compiler treats as "no drift information", never as a change.
    type: str | None = None
    native_type: str | None = None
    required: bool | None = None
    unique: bool | None = None
    target: str | None = None


class EntitySnapshot(BaseModel):
    app: str
    name: str
    fields: list[FieldSnapshot] = Field(default_factory=list)
    exposed: bool = False


class ResourceSnapshot(BaseModel):
    app: str
    entity: str
    prefix: str
    #: The mounted path including the API root (``/api/v1/posts``), so a probe
    #: can be built without knowing where the framework mounts its router.
    path: str
    served: bool = True
    operations: list[str] = Field(default_factory=list)
    authentication: str | None = None
    permissions: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)


class FunctionSnapshot(BaseModel):
    app: str
    name: str
    kind: str
    entity: str | None = None


class AuthState(BaseModel):
    configured: bool = False
    registration: bool | None = None
    providers: list[str] = Field(default_factory=list)
    user_model: str | None = None


class MigrationEntry(BaseModel):
    name: str
    applied: bool
    file: str | None = None


class MigrationState(BaseModel):
    #: ``False`` when the state could not be read (no database yet).
    available: bool = True
    migrations: list[MigrationEntry] = Field(default_factory=list)

    @property
    def applied(self) -> list[str]:
        """The applied migrations' names, in order."""
        return [m.name for m in self.migrations if m.applied]

    @property
    def pending(self) -> list[str]:
        """The unapplied migrations' names, in order."""
        return [m.name for m in self.migrations if not m.applied]

    @property
    def pending_count(self) -> int:
        """How many migrations are unapplied."""
        return len(self.pending)


class Problem(BaseModel):
    """A wiring or state gap the adapter noticed, with a machine-applicable fix.

    ``fix`` is a ``change_feature`` operation (``{"operation": "ensure_app",
    "app": "blog"}``) when one exists, so the diagnose workflow can recommend
    it without parsing prose.
    """

    code: str
    message: str
    app: str | None = None
    entity: str | None = None
    fix: dict[str, Any] | None = None


class Vocabulary(BaseModel):
    """The framework-specific names a spec may reference, declared by the adapter
    so the compiler can validate them before anything is written."""

    field_types: list[str] = Field(default_factory=lambda: list(NEUTRAL_FIELD_TYPES))
    permission_classes: list[str] = Field(default_factory=list)
    #: Those that can guard an ``endpoint`` function, which has no object and no
    #: model. Empty: the framework writes such a route without a guard.
    endpoint_permission_classes: list[str] = Field(default_factory=list)
    pagination_styles: list[str] = Field(default_factory=list)
    function_kinds: list[str] = Field(default_factory=lambda: list(FUNCTION_KINDS))
    hook_triggers: list[str] = Field(default_factory=lambda: list(HOOK_TRIGGERS))
    rule_logic: list[str] = Field(default_factory=lambda: list(RULE_LOGIC_PRESETS))
    oauth_providers: list[str] = Field(default_factory=list)


class ProjectSnapshot(BaseModel):
    """The one read operation's payload: everything the intent layer needs to
    plan, verify and diagnose, computed by the adapter from the project tree."""

    model_config = ConfigDict(extra="allow")

    apps: list[AppSnapshot] = Field(default_factory=list)
    entities: list[EntitySnapshot] = Field(default_factory=list)
    resources: list[ResourceSnapshot] = Field(default_factory=list)
    functions: list[FunctionSnapshot] = Field(default_factory=list)
    auth: AuthState = Field(default_factory=AuthState)
    migrations: MigrationState = Field(default_factory=MigrationState)
    problems: list[Problem] = Field(default_factory=list)
    vocabulary: Vocabulary = Field(default_factory=Vocabulary)
    #: Where the API is mounted (``/api/v1``); used to build probe URLs for
    #: resources whose ``path`` an adapter did not fill in.
    api_prefix: str = ""

    def entity(self, name: str, app: str | None = None) -> EntitySnapshot | None:
        """The entity called *name* (in *app*, when given), or ``None``."""
        for entity in self.entities:
            if entity.name == name and (app is None or entity.app == app):
                return entity
        return None

    def resource(self, entity: str, app: str | None = None) -> ResourceSnapshot | None:
        """The resource that exposes *entity* (in *app*, when given), or ``None``."""
        for resource in self.resources:
            if resource.entity == entity and (app is None or resource.app == app):
                return resource
        return None


__all__ = [
    "ACTORS",
    "AUTHENTICATION_MODES",
    "FUNCTION_KINDS",
    "HOOK_TRIGGERS",
    "HTTP_METHODS",
    "NEUTRAL_FIELD_TYPES",
    "NEUTRAL_FIELD_TYPE_ALIASES",
    "OP_STATUSES",
    "OP_STATUSES_UNCHANGED",
    "RELATION_CARDINALITIES",
    "RESOURCE_OPERATIONS",
    "RESOURCE_OPERATION_ALIASES",
    "RULE_LOGIC_PRESETS",
    "AppSnapshot",
    "AuthProviderSpec",
    "AuthSpec",
    "AuthState",
    "CodeDiagnostic",
    "EntitySnapshot",
    "EntitySpec",
    "FieldSnapshot",
    "FieldSpec",
    "FunctionSnapshot",
    "FunctionSpec",
    "MigrationData",
    "MigrationEntry",
    "MigrationState",
    "OpResult",
    "OwnershipSpec",
    "Problem",
    "ProjectSnapshot",
    "ResourceChanges",
    "ResourceSnapshot",
    "ResourceSpec",
    "RollbackData",
    "RollbackDrop",
    "RollbackPlan",
    "RollbackStep",
    "TestReport",
    "TransitionSpec",
    "UserModelSpec",
    "UserSpec",
    "Vocabulary",
    "WorkflowSpec",
]
