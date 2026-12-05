import pytest
from pydantic import ValidationError

from ara.config.models import GitSource, WorkspaceConfig


def test_unknown_key_rejected():
    with pytest.raises(ValidationError):
        WorkspaceConfig.model_validate({"id": "x", "unknown": 1})


def test_source_id_and_auth_validation():
    with pytest.raises(ValidationError):
        GitSource(id="Bad Id", type="git", url="x")
    with pytest.raises(ValidationError):
        GitSource(id="ok", type="git", url="x", auth="plaintext-token")
    GitSource(id="ok", type="git", url="x", auth="keychain:ara/github")
    GitSource(id="ok", type="git", url="x", auth="env:GITHUB_TOKEN")


def test_duplicate_source_ids():
    with pytest.raises(ValidationError):
        WorkspaceConfig.model_validate({"id": "x", "sources": [
            {"id": "a", "type": "git", "url": "u"}, {"id": "a", "type": "mdfolder", "path": "/tmp"}]})


def test_unsupported_source_type():
    with pytest.raises(ValidationError):
        WorkspaceConfig.model_validate({"id": "x", "sources": [{"id": "a", "type": "jira", "url": "u"}]})
