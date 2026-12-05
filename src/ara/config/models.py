"""Configuration models (P0 §3). Unknown keys are errors (extra='forbid')."""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

AUTH_RE = re.compile(r"^(keychain:[^/\s]+/[^\s]+|env:[A-Za-z_][A-Za-z0-9_]*)$")
SOURCE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- global


class LLMConfig(Strict):
    endpoint: str = "http://127.0.0.1:8080/v1"
    model: str = "qwen-9b-mlx-4bit"
    backend: Literal["mlx", "llamacpp", "vllm"] = "mlx"
    autostart: bool = True
    idle_unload_seconds: int = 120
    context_tokens: int = 32768
    request_timeout_seconds: int = 120
    server_args: list[str] = []     # extra autostart args, e.g. ["--chat-template-args", '{"enable_thinking": false}']


class EmbeddingConfig(Strict):
    enabled: bool = False
    model: str | None = None


class EgressConfig(Strict):
    policy: Literal["strict", "audit_only"] = "strict"
    allow_hosts: list[str] = []
    llm_hosts: list[str] = ["127.0.0.1", "localhost", "::1"]


class TeamConfig(Strict):
    bind: str = "0.0.0.0:8700"
    auth: Literal["oidc", "ldap"] | None = None


class GlobalConfig(Strict):
    schema_version: int = 1
    mode: Literal["personal", "team"] = "personal"
    default_workspace: str | None = None
    llm: LLMConfig = LLMConfig()
    embedding: EmbeddingConfig = EmbeddingConfig()
    egress: EgressConfig = EgressConfig()
    team: TeamConfig = TeamConfig()


# --------------------------------------------------------------------------- sources


class BuildConfig(Strict):
    cmd: str | None = None
    test: str | None = None
    timeout_seconds: int = 600


class SourceBase(Strict):
    id: str

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not SOURCE_ID_RE.match(v):
            raise ValueError("source id must match ^[a-z][a-z0-9_-]{1,63}$")
        return v


DEFAULT_EXCLUDES = [
    "**/node_modules/**",
    "**/dist/**",
    "**/build/**",
    "**/target/**",
    "**/.venv/**",
    "**/vendor/**",
    "**/*.min.js",
    "**/*.lock",
    "**/package-lock.json",
]


class GitSource(SourceBase):
    type: Literal["git"]
    url: str
    auth: str | None = None
    auth_user: str = "x-access-token"
    branch: str = "auto"
    include: list[str] = ["**/*"]
    exclude: list[str] = DEFAULT_EXCLUDES
    local_path: str | None = None
    build: BuildConfig | None = None

    @field_validator("auth")
    @classmethod
    def _auth(cls, v: str | None) -> str | None:
        if v is not None and not AUTH_RE.match(v):
            raise ValueError("auth must be 'keychain:<service>/<account>' or 'env:<VAR>'")
        return v


class MdFolderSource(SourceBase):
    type: Literal["mdfolder"]
    path: str
    include: list[str] = ["**/*.md", "**/*.markdown"]
    exclude: list[str] = []


class GitHubIssuesSource(SourceBase):
    """Closed issues + merged pull requests of one GitHub repository (REST API)."""
    type: Literal["github_issues"]
    repo: str                                   # owner/name
    api_url: str = "https://api.github.com"     # GitHub Enterprise: https://<host>/api/v3
    auth: str | None = None
    since_days: int = 730
    max_items: int = 3000

    @field_validator("repo")
    @classmethod
    def _repo(cls, v: str) -> str:
        if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", v):
            raise ValueError("repo must be 'owner/name'")
        return v

    @field_validator("auth")
    @classmethod
    def _auth(cls, v: str | None) -> str | None:
        if v is not None and not AUTH_RE.match(v):
            raise ValueError("auth must be 'keychain:<service>/<account>' or 'env:<VAR>'")
        return v


class TicketFileSource(SourceBase):
    """Offline ticket export (JSON array or JSONL): key, summary, description, status, resolved_at …"""
    type: Literal["ticketfile"]
    path: str
    key_field: str = "key"
    summary_field: str = "summary"
    description_field: str = "description"
    status_field: str = "status"
    resolved_field: str = "resolved_at"
    url_template: str | None = None             # e.g. https://jira.acme.io/browse/{key}


class _AtlassianBase(SourceBase):
    """Jira / Confluence. Cloud: auth_user = account e-mail + API token (Basic).
    Server / Data Center: personal access token without auth_user (Bearer)."""
    url: str                                    # https://acme.atlassian.net  |  https://jira.acme.io
    auth: str | None = None
    auth_user: str | None = None

    @field_validator("auth")
    @classmethod
    def _auth(cls, v: str | None) -> str | None:
        if v is not None and not AUTH_RE.match(v):
            raise ValueError("auth must be 'keychain:<service>/<account>' or 'env:<VAR>'")
        return v

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not re.match(r"^https?://[^/\s]+", v):
            raise ValueError("url must be http(s)://host[/path]")
        return v.rstrip("/")


class JiraSource(_AtlassianBase):
    """Jira issues (Cloud REST v3 /search/jql, Server/DC REST v2 /search)."""
    type: Literal["jira"]
    api_version: Literal["3", "2"] = "3"        # Cloud: 3, Server/Data Center: 2
    projects: list[str] = []                    # project keys; also become ticket key patterns
    jql: str | None = None                      # extra filter, ANDed
    since_days: int = 730
    max_items: int = 5000
    acceptance_field: str | None = None         # e.g. customfield_10042 (acceptance criteria)

    @field_validator("projects")
    @classmethod
    def _projects(cls, v: list[str]) -> list[str]:
        for k in v:
            if not re.match(r"^[A-Z][A-Z0-9_]{0,31}$", k):
                raise ValueError(f"invalid Jira project key: {k}")
        return v


class ConfluenceSource(_AtlassianBase):
    """Confluence pages of the given spaces (REST /rest/api/content; Cloud url ends with /wiki)."""
    type: Literal["confluence"]
    spaces: list[str]
    max_pages: int = 5000

    @field_validator("spaces")
    @classmethod
    def _spaces(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("at least one space key")
        return v


class GitWikiSource(SourceBase):
    """Git-backed wiki (GitHub *.wiki.git, GitLab *.wiki.git, Gitea …): Markdown pages at the default branch."""
    type: Literal["git_wiki"]
    url: str
    auth: str | None = None
    auth_user: str = "x-access-token"
    include: list[str] = ["**/*.md", "**/*.markdown"]

    @field_validator("auth")
    @classmethod
    def _auth(cls, v: str | None) -> str | None:
        if v is not None and not AUTH_RE.match(v):
            raise ValueError("auth must be 'keychain:<service>/<account>' or 'env:<VAR>'")
        return v


Source = Annotated[GitSource | MdFolderSource | GitHubIssuesSource | TicketFileSource | JiraSource
                   | ConfluenceSource | GitWikiSource, Field(discriminator="type")]

DOC_SOURCE_TYPES = {"mdfolder", "confluence", "git_wiki"}           # replaced as a whole on digest change
TICKET_SOURCE_TYPES = {"github_issues", "ticketfile", "jira"}


# --------------------------------------------------------------------------- workspace


class LinkingConfig(Strict):
    ticket_key_patterns: list[str] = []
    use_pr_issue_links: bool = True
    merge_detection: Literal["auto", "merge_commit", "squash", "rebase"] = "auto"


class HistoryConfig(Strict):
    enabled: bool = True
    window_months: int = 24
    max_commits: int = 20000
    max_files_per_commit: int = 30
    exclude_authors_regex: list[str] = [r"\[bot\]$", r"^dependabot", r"^renovate"]
    exclude_message_regex: list[str] = [r"^(chore|style)(\(.*\))?:", r"(?i)\bbump .* from .* to\b"]
    min_link_confidence: float = 0.8
    hash_authors: bool = False


class CalibrationConfig(Strict):
    # 0.2 / 5: on 22 benchmark repos READY precision ~0.95 (plan §10.3). 0.1 makes nearly everything NEEDS_INFO
    # at current localization accuracy.
    alpha: float = Field(0.2, gt=0, lt=1)          # target miss rate of the conformal candidate set
    max_set_size: int = Field(5, ge=1)             # set size 2..k -> AMBIGUOUS, >k -> NEEDS_INFO


class RankConfig(Strict):
    enabled: Literal["auto", "on", "off"] = "auto"  # auto = use a promoted ranker when one exists
    min_examples: int = 150                        # labelled queries required before training counts
    candidates: int = 50                           # files re-ranked per query
    models: list[Literal["linear", "lgbm"]] = ["linear", "lgbm"]  # lgbm only if installed
    calibration: CalibrationConfig = CalibrationConfig()


class LexiconConfig(Strict):
    builtin_packs: list[str] = ["ko-dev"]          # shipped general developer glossary
    min_cooccurrence: int = 3
    min_pmi: float = 2.0
    max_candidates_per_term: int = 5
    max_expansions_per_term: int = 3
    use_candidates: bool = False                   # true = also expand with unapproved PMI candidates


class LayerMatch(Strict):
    repo_regex: str | None = None
    path_glob: str | None = None


class LayerRule(Strict):
    layer: str
    match: LayerMatch


class LayersConfig(Strict):
    preset: Literal["default", "none"] = "default"
    rules: list[LayerRule] = []


class ChunkingConfig(Strict):
    strategy: Literal["ast", "lines"] = "ast"
    fallback_lines: int = 80
    overlap_lines: int = 10
    max_symbol_lines: int = 200


class ComplexityConfig(Strict):
    core_ccn: int = 10
    trivial_ccn: int = 2


class BoilerplateConfig(Strict):
    class_name_regex: list[str] = [r"(Dto|DTO|Vo|VO|Request|Response|Entity)$"]
    accessor_regex: list[str] = [r"^(get|set|is)[A-Z_]"]


class IndexingConfig(Strict):
    max_file_bytes: int = 1_048_576
    chunking: ChunkingConfig = ChunkingConfig()
    complexity: ComplexityConfig = ComplexityConfig()
    boilerplate: BoilerplateConfig = BoilerplateConfig()
    min_file_ratio: float = 0.5  # snapshot check #4


class ScrubConfig(Strict):
    secrets: bool = True
    pii: bool = False
    custom_regex: list[str] = []


class MemoryConfig(Strict):
    max_chars: int = 8000
    session_retention_days: int = 180


class ServeConfig(Strict):
    host: str = "127.0.0.1"
    port: int = 8740
    auth: Literal["local_token"] = "local_token"        # oidc | ldap: team mode (P8)


class GatewayModel(Strict):
    model: str | None = None                            # backend model name; None = llm.model


class GatewayConfig(Strict):
    """Channel ① — OpenAI-compatible API with context injection (P0 appendix E.2)."""
    enabled: bool = True
    inject: Literal["system_addendum", "off"] = "system_addendum"
    max_context_tokens: int = 2000
    max_items: int = 6
    per_client: dict[str, dict] = {}                    # User-Agent substring -> {inject, max_context_tokens}
    models: dict[str, GatewayModel] = {"ara-chat": GatewayModel(), "ara-coder": GatewayModel()}


class McpConfig(Strict):
    transports: list[Literal["stdio", "http"]] = ["stdio", "http"]
    write_tools: Literal["approval", "disabled"] = "disabled"


class SessionsConfig(Strict):
    retention_days: int = 180
    record_channels: list[Literal["cli", "api", "mcp", "web"]] = ["cli", "api", "mcp", "web"]


class AgentConfig(Strict):
    max_tool_calls: int = 8
    use_tools: Literal["auto", "on", "off"] = "auto"   # off = retrieve once, answer (small models)
    prefetch: int = 6                                   # evidence retrieved before the first LLM call


class WorkspaceConfig(Strict):
    schema_version: int = 1
    id: str
    name: str | None = None
    language_packs: list[Literal["ko", "en"]] = ["ko", "en"]
    sources: list[Source] = []
    linking: LinkingConfig = LinkingConfig()
    history: HistoryConfig = HistoryConfig()
    rank: RankConfig = RankConfig()
    lexicon: LexiconConfig = LexiconConfig()
    layers: LayersConfig = LayersConfig()
    indexing: IndexingConfig = IndexingConfig()
    scrub: ScrubConfig = ScrubConfig()
    triage: dict = {}
    memory: MemoryConfig = MemoryConfig()
    training: dict = {}
    agent: AgentConfig = AgentConfig()
    serve: ServeConfig = ServeConfig()
    gateway: GatewayConfig = GatewayConfig()
    mcp: McpConfig = McpConfig()
    sessions: SessionsConfig = SessionsConfig()
    snapshot_retention: int = 3

    @field_validator("sources")
    @classmethod
    def _unique_ids(cls, v: list) -> list:
        ids = [s.id for s in v]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError(f"duplicate source ids: {sorted(dup)}")
        return v

    def source(self, source_id: str):
        for s in self.sources:
            if s.id == source_id:
                return s
        raise KeyError(source_id)
