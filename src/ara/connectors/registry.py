"""Connector registry: built-ins plus third-party plugins via the 'ara.connectors' entry point."""

from __future__ import annotations

from importlib.metadata import entry_points

from .base import ConnectorContext
from .git import GitConnector
from .confluence import ConfluenceConnector
from .git_wiki import GitWikiConnector
from .github_issues import GitHubIssuesConnector
from .jira import JiraConnector
from .mdfolder import MdFolderConnector
from .ticketfile import TicketFileConnector

BUILTIN = {c.type: c for c in (GitConnector, MdFolderConnector, GitHubIssuesConnector, TicketFileConnector,
                                JiraConnector, ConfluenceConnector, GitWikiConnector)}


def connector_class(source_type: str):
    if source_type in BUILTIN:
        return BUILTIN[source_type]
    for ep in entry_points(group="ara.connectors"):
        if ep.name == source_type:
            return ep.load()
    raise KeyError(f"no connector for source type '{source_type}'")


def make_connector(source, ctx: ConnectorContext):
    return connector_class(source.type)(source, ctx)
