"""Pydantic v2 data models for PM Lens."""

import datetime as _dt
import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Ledger models that a whole-file rewrite round-trips (decisions.yaml,
# knowledge.yaml) keep keys they do not know (PMSERV-218 / ADR-056). Under the
# pydantic default (extra="ignore") an older pmlens that rewrites the file
# silently drops every field a newer pmlens added — the same version-skew
# failure ADR-055 fixed for the rule sections. This only protects files
# rewritten by THIS version onward; already-shipped readers still drop them.
_KEEP_UNKNOWN = ConfigDict(extra="allow")

# Alias to avoid field-name collisions (e.g. Decision.date vs date type)
_Date = _dt.date


# ─── Enums ───────────────────────────────────────────


class ProjectStatus(StrEnum):
    """Project lifecycle status."""

    DESIGN = "design"
    DEVELOPMENT = "development"
    TESTING = "testing"
    MAINTENANCE = "maintenance"
    ARCHIVED = "archived"


class TaskStatus(StrEnum):
    """Task workflow status."""

    TODO = "todo"
    IN_PROGRESS = "in_progress"
    REVIEW = "review"
    DONE = "done"
    BLOCKED = "blocked"


class Priority(StrEnum):
    """Task priority level."""

    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class SuggestedModel(StrEnum):
    """Recommended model for a task's implementation session (PMSERV-155 / ADR-041).

    ``any`` (the default) means "no preference" — it behaves like an unset
    field so existing tasks stay backward compatible and the prompt-pack diagram
    simply omits a model chip for them.
    """

    OPUS = "opus"
    SONNET = "sonnet"
    HAIKU = "haiku"
    ANY = "any"


class PhaseStatus(StrEnum):
    """Phase lifecycle status."""

    PLANNED = "planned"
    ACTIVE = "active"
    COMPLETED = "completed"


class RiskSeverity(StrEnum):
    """Risk severity level."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RiskStatus(StrEnum):
    """Risk tracking status."""

    OPEN = "open"
    MITIGATED = "mitigated"
    CLOSED = "closed"


class DecisionStatus(StrEnum):
    """ADR decision status."""

    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    DEPRECATED = "deprecated"
    SUPERSEDED = "superseded"


# Decision Lineage vocabularies (ADR-056 S1). They live in the per-ADR lineage
# file (.pm/decision_lineage/ADR-NNN.yaml), never in decisions.yaml, whose
# status keeps the four DecisionStatus values above. Writers validate against
# these enums; readers keep whatever string the file holds (ADR-056: lenient
# reads), so a value a newer pmlens adds does not break this one.


class DecisionLifecycle(StrEnum):
    """Where an ADR stands. Projected onto DecisionStatus for older readers."""

    PROPOSED = "proposed"
    ADOPTED = "adopted"
    DEPRECATED = "deprecated"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"
    REVERTED = "reverted"


class DecisionOrigin(StrEnum):
    """Who made the decision, as the caller declared it (never verified)."""

    AI_AUTO = "ai_auto"
    AI_PROPOSED_HUMAN_DECIDED = "ai_proposed_human_decided"
    HUMAN = "human"
    UNKNOWN = "unknown"


class RecordedTiming(StrEnum):
    """When the ADR was recorded relative to the implementation (declared)."""

    BEFORE_IMPL = "before_impl"
    DURING_IMPL = "during_impl"
    POST_HOC = "post_hoc"
    UNKNOWN = "unknown"


class DecisionKind(StrEnum):
    """What kind of decision the ADR is (declared once, never changed)."""

    SPEC_POLICY = "spec_policy"
    PREMISE_DEPENDENT = "premise_dependent"
    TECHNICAL = "technical"
    UNKNOWN = "unknown"


class EvaluationKind(StrEnum):
    """Source of an evaluation event. ``ai_review`` is never a human review."""

    TEST = "test"
    AI_REVIEW = "ai_review"
    OUTCOME = "outcome"
    OTHER = "other"


class FactSource(StrEnum):
    """Where a fact of an ADR's fact core came from. pmlens writes only proposal."""

    PROPOSAL = "proposal"
    OBSERVED = "observed"  # reserved for facts checked against commits and tests


class Reversibility(StrEnum):
    """How the decision can be undone, as its F-revert fact states it.

    Only code_revertable lets a person who cannot judge the decision skip the
    check before an irreversible effect; unknown is treated like
    external_irreversible.
    """

    CODE_REVERTABLE = "code_revertable"
    EXTERNAL_IRREVERSIBLE = "external_irreversible"
    UNKNOWN = "unknown"


class FeedbackKind(StrEnum):
    """What a recorded reply about an ADR says. Replies are recorded, never scored.

    approve and reject change neither the lifecycle nor the status; check_answer
    is the reply to the question asked after an explanation.
    """

    PREMISE_MISMATCH = "premise_mismatch"
    WHAT_IF = "what_if"
    UNACCEPTABLE = "unacceptable"
    TRY_ALTERNATIVE = "try_alternative"
    APPROVE = "approve"
    REJECT = "reject"
    COMMENT = "comment"
    CHECK_ANSWER = "check_answer"


class RespondentScope(StrEnum):
    """Whether the person who replied can judge this kind of decision, as declared.

    A declaration made when the reply is recorded; pmlens never checks it, and
    it is shown as declared, never as a review that took place.
    """

    CAN_JUDGE = "can_judge"
    CANNOT_JUDGE = "cannot_judge"
    UNKNOWN = "unknown"


class DecisionPosture(StrEnum):
    """How to lean when the user cannot judge a kind of decision (the project's posture).

    Kept in .pm/decision_policy.yaml, not in project.yaml, so an older pmlens
    that rewrites project.yaml cannot drop it. bold suits new or exploratory
    work, cautious maintenance and fixes; unset (not chosen yet, or no file)
    acts as cautious.
    """

    BOLD = "bold"
    CAUTIOUS = "cautious"
    UNSET = "unset"


class LogCategory(StrEnum):
    """Daily log entry category."""

    PROGRESS = "progress"
    DECISION = "decision"
    BLOCKER = "blocker"
    NOTE = "note"
    MILESTONE = "milestone"


class IssueSeverity(StrEnum):
    """Classifies a child issue's nature — gates auto-revert behavior.

    defect      = flaw found during review; parent reopens to 'review'
    enhancement = future improvement idea; parent stays 'done'
    """

    DEFECT = "defect"
    ENHANCEMENT = "enhancement"


class MemoryType(StrEnum):
    """Memory observation type."""

    OBSERVATION = "observation"
    INSIGHT = "insight"
    LESSON = "lesson"


class KnowledgeCategory(StrEnum):
    """Knowledge record category."""

    RESEARCH = "research"
    MARKET = "market"
    SPIKE = "spike"
    REQUIREMENT = "requirement"
    CONSTRAINT = "constraint"
    TRADEOFF = "tradeoff"
    RISK_ANALYSIS = "risk_analysis"
    SPEC = "spec"
    API_DESIGN = "api_design"


class KnowledgeStatus(StrEnum):
    """Knowledge record lifecycle status."""

    DRAFT = "draft"
    VALIDATED = "validated"
    SUPERSEDED = "superseded"


class ConfidenceLevel(StrEnum):
    """Confidence level for knowledge records."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class WorkflowStepStatus(StrEnum):
    """Workflow step lifecycle status."""

    PENDING = "pending"
    ACTIVE = "active"
    DONE = "done"
    SKIPPED = "skipped"


class WorkflowStatus(StrEnum):
    """Workflow instance lifecycle status."""

    ACTIVE = "active"
    COMPLETED = "completed"
    PAUSED = "paused"
    ABANDONED = "abandoned"


# ─── Exceptions ──────────────────────────────────────


class PmServerError(Exception):
    """Base exception for PM Lens."""


class ProjectNotFoundError(PmServerError):
    """No .pm/ directory found."""


class TaskNotFoundError(PmServerError):
    """Task ID does not exist."""


class DecisionNotFoundError(PmServerError):
    """Decision ID does not exist."""


class WorkflowNotFoundError(PmServerError):
    """Workflow ID does not exist."""


class KnowledgeNotFoundError(PmServerError):
    """Knowledge record ID does not exist."""


# ─── Data Models ─────────────────────────────────────


class Phase(BaseModel):
    """Project phase definition."""

    id: str
    name: str
    status: PhaseStatus = PhaseStatus.PLANNED
    target_date: _Date | None = None


class ProjectHealth(BaseModel):
    """Computed project health metrics."""

    velocity: float | None = None
    blockers: int = 0
    overdue: int = 0


class Task(BaseModel):
    """A single task within a project."""

    id: str
    title: str
    phase: str
    status: TaskStatus = TaskStatus.TODO
    priority: Priority = Priority.P1
    assignee: str = "claude-code"
    estimate_hours: float | None = None
    actual_hours: float | None = None
    depends_on: list[str] = Field(default_factory=list)
    blocked_by: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    created: _Date = Field(default_factory=_dt.date.today)
    updated: _Date = Field(default_factory=_dt.date.today)
    description: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    notes: str = ""
    parent_id: str | None = None
    severity: IssueSeverity | None = None
    # Prompt Pack v2 (PMSERV-155 / ADR-041). All optional & defaulted so
    # existing tasks load unchanged; a prompt pack reads these when present.
    suggested_model: SuggestedModel = SuggestedModel.ANY
    after_recommended: list[str] = Field(default_factory=list)  # soft deps (≠ blocked_by)
    track: str = ""  # lane key for prompt-pack group_by="track"


class Consequences(BaseModel):
    """ADR consequences structure."""

    model_config = _KEEP_UNKNOWN

    positive: list[str] = Field(default_factory=list)
    negative: list[str] = Field(default_factory=list)
    mitigations: list[str] = Field(default_factory=list)


class Decision(BaseModel):
    """Architecture Decision Record (ADR)."""

    model_config = _KEEP_UNKNOWN

    id: str
    title: str
    date: _Date = Field(default_factory=_dt.date.today)
    # A status outside DecisionStatus (a hand edit, or another tool) is kept as
    # the raw string instead of failing the whole decisions.yaml load, and is
    # written back unchanged (PMSERV-218). left_to_right makes known values
    # still parse as the enum. Writers must validate against DecisionStatus.
    status: DecisionStatus | str = Field(
        default=DecisionStatus.ACCEPTED, union_mode="left_to_right"
    )
    context: str = ""
    decision: str = ""
    consequences: Consequences = Field(default_factory=Consequences)


class Milestone(BaseModel):
    """Project milestone."""

    id: str
    name: str
    target_date: _Date | None = None
    status: PhaseStatus = PhaseStatus.PLANNED
    deliverables: list[str] = Field(default_factory=list)


class Risk(BaseModel):
    """Risk or issue tracking entry."""

    id: str
    title: str
    severity: RiskSeverity = RiskSeverity.MEDIUM
    status: RiskStatus = RiskStatus.OPEN
    description: str = ""
    mitigation: str = ""
    related_tasks: list[str] = Field(default_factory=list)
    created: _Date = Field(default_factory=_dt.date.today)


class DailyLogEntry(BaseModel):
    """Single entry in a daily log."""

    time: str  # HH:MM format
    category: LogCategory = LogCategory.PROGRESS
    entry: str = ""


class DailyLog(BaseModel):
    """A day's log entries."""

    date: _Date
    entries: list[DailyLogEntry] = Field(default_factory=list)


# The userinfo of every URL in the text: a transport prefix ("hg::https://…")
# or a proxy that takes the URL as its path ("https://proxy/https://…") puts
# one after another. Up to the last "@" of the authority, as git reads it.
# It starts at "://" rather than at the scheme, so that a long run without a
# URL (project.yaml comes with the repository) takes linear time.
_URL_USERINFO_RE = re.compile(r"://([^/?#]*)@")
# Schemes where the user name alone can be the credential (a GitHub token is
# accepted as one) and is not needed to name the repository.
_WEB_SCHEMES = ("http", "https", "ftp", "ftps")
# A token in the place of the user name. Those of GitHub, Azure DevOps and Gitea
# hold 36 or more letters and digits in a row, the name of a user or a team
# hardly 30. Those of GitLab are shorter and start with glpat-.
_TOKEN_RE = re.compile(r"^glpat-|[A-Za-z0-9]{30}")


def _has_web_scheme(url: str, at: int) -> bool:
    """Whether the ``://`` at position ``at`` follows one of ``_WEB_SCHEMES``."""
    return url[max(0, at - 5) : at].lower().endswith(_WEB_SCHEMES)


def strip_url_credentials(url: str) -> str:
    """``url`` without the credentials in it (PMSERV-273).

    For http(s) and ftp(s) the whole ``user:password@`` goes. For any other
    scheme (``ssh://git@host/path``) only the password goes, since the user name
    is part of how the repository is reached. A URL without credentials, the
    scp form ``git@host:path`` and a local path come back unchanged.
    """

    def bare(match: re.Match[str]) -> str:
        if _has_web_scheme(url, match.start()):
            return "://"
        return f"://{match.group(1).partition(':')[0]}@"

    return _URL_USERINFO_RE.sub(bare, url)


def has_url_credentials(url: str) -> bool:
    """Whether ``url`` holds something to revoke: a password, or a token.

    An http(s) user name without a password is usually just a name, as in the
    clone URLs of Azure DevOps and Bitbucket. It counts only when it looks like
    a token; :func:`strip_url_credentials` leaves it out either way.
    """
    for match in _URL_USERINFO_RE.finditer(url):
        user, _, password = match.group(1).partition(":")
        if password or (_has_web_scheme(url, match.start()) and _TOKEN_RE.search(user)):
            return True
    return False


class Project(BaseModel):
    """Root model for project.yaml."""

    name: str
    display_name: str = ""
    version: str = "0.1.0"
    status: ProjectStatus = ProjectStatus.DEVELOPMENT
    started: _Date = Field(default_factory=_dt.date.today)
    owner: str = ""
    repository: str | None = None
    description: str = ""
    phases: list[Phase] = Field(default_factory=list)
    health: ProjectHealth = Field(default_factory=ProjectHealth)
    pm_schema: int = 1
    # Prompt Pack v2 (PMSERV-155 / ADR-041): project-wide discipline text and
    # verification commands injected into generated session prompts. Optional &
    # defaulted (v1 read verify_commands from raw YAML; now formalized as fields).
    discipline: str = ""
    verify_commands: list[str] = Field(default_factory=list)

    @field_validator("repository")
    @classmethod
    def _repository_without_credentials(cls, value: str | None) -> str | None:
        """Drop credentials a project.yaml written before PMSERV-273 may still hold.

        On the model, so that no tool's response carries them. The file keeps
        them until the user removes them; pm_init and pm_status say so.
        """
        return strip_url_credentials(value) if value else value


class RegistryEntry(BaseModel):
    """Single project entry in the global registry."""

    path: str
    name: str
    registered: _Date = Field(default_factory=_dt.date.today)


class Registry(BaseModel):
    """Root model for ~/.pm/registry.yaml."""

    projects: list[RegistryEntry] = Field(default_factory=list)


# ─── Knowledge Records ─────────────────────────────


class KnowledgeRecord(BaseModel):
    """A structured knowledge record.

    Sits between casual Memory (observation/insight/lesson) and formal ADR.
    Used for research findings, requirements, trade-off analyses, specs, etc.
    Stored in .pm/knowledge.yaml.
    """

    model_config = _KEEP_UNKNOWN

    id: str
    category: KnowledgeCategory
    title: str
    status: KnowledgeStatus = KnowledgeStatus.DRAFT
    confidence: ConfidenceLevel = ConfidenceLevel.MEDIUM
    findings: str = ""
    conclusion: str = ""
    sources: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    task_id: str | None = None
    workflow_id: str | None = None
    created: _Date = Field(default_factory=_dt.date.today)
    updated: _Date = Field(default_factory=_dt.date.today)


# ─── Memory Layer Models ──────────────────────────


class Memory(BaseModel):
    """A single memory entry stored in SQLite."""

    id: int | None = None
    session_id: str
    type: MemoryType = MemoryType.OBSERVATION
    content: str
    task_id: str | None = None
    decision_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    created_at: str = ""
    project: str = ""


class SessionSummary(BaseModel):
    """Session summary for cross-session continuity.

    `created_at` is the original creation timestamp (preserved across re-saves).
    `updated_at` is the latest save timestamp (refreshed by save_session_summary
    when the same session_id is saved again). Use updated_at for ambiguity
    detection windows so still-active sessions are captured even when their
    initial summary was created long ago.

    `branch` is the git branch the summary was recorded on (detected from
    `.git/HEAD` as text on the save path; "" when not in a git repo, on a
    detached HEAD, or in a worktree whose `.git` is a file). It powers
    branch-aware recall via `pm_recall(track=...)` (PMSERV-124 / ADR-028).
    """

    id: int | None = None
    session_id: str
    summary: str
    goals: str = ""
    tasks_done: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    project: str = ""
    branch: str = ""


# ─── Workflow Models ────────────────────────────────


class WorkflowStep(BaseModel):
    """A single step in a workflow.

    Used both in templates (definition) and instances (runtime state).
    Template fields define the step's behavior and hints.
    Runtime fields (status, artifacts, iteration, notes) track execution state.
    """

    id: str
    name: str
    description: str = ""
    status: WorkflowStepStatus = WorkflowStepStatus.PENDING

    # Step behavior
    loop: bool = False
    loop_group: str | None = None
    gate: str | None = None  # e.g. "user_approval"
    optional: bool = False

    # Hints for Claude — which tool/skill/agent to use
    tool_hint: str | None = None
    skill_hint: str | None = None
    agent_hint: str | None = None

    # Knowledge integration (Phase 6)
    required_artifacts: list[str] = Field(default_factory=list)
    produces: list[str] = Field(default_factory=list)
    consumes: list[str] = Field(default_factory=list)

    # Runtime state
    artifacts: list[str] = Field(default_factory=list)
    iteration: int = 0
    notes: str = ""


class WorkflowTemplate(BaseModel):
    """Blueprint for creating workflow instances.

    Templates define the steps and their configuration.
    Stored as YAML in templates/workflows/ (built-in) or .pm/workflow_templates/ (custom).
    """

    name: str
    description: str = ""
    chain_to: str | None = None
    steps: list[WorkflowStep] = Field(default_factory=list)


class Workflow(BaseModel):
    """A workflow instance created from a template.

    Tracks the execution state of a feature development workflow.
    Each step progresses through pending → active → done/skipped.
    Supports loops (brainstorming), gates (user approval), and chaining.
    """

    id: str
    name: str
    feature: str
    template: str
    steps: list[WorkflowStep] = Field(default_factory=list)
    current_step_index: int = 0
    status: WorkflowStatus = WorkflowStatus.ACTIVE
    chain_to: str | None = None
    created: _Date = Field(default_factory=_dt.date.today)
    updated: _Date = Field(default_factory=_dt.date.today)
