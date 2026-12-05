"""File classification and tree-sitter grammar access.

Grammars are NEVER downloaded during indexing: only `ara setup grammars` (an explicit, audited
network action) downloads them. Parsing uses the local cache; a missing grammar falls back to
line-window chunking.
"""

from __future__ import annotations

from fnmatch import fnmatch
from functools import lru_cache
from pathlib import PurePosixPath

EXT_LANG = {
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".py": "python", ".ts": "typescript",
    ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx", ".js": "javascript",
    ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript", ".go": "go",
    ".rs": "rust", ".cs": "csharp", ".rb": "ruby", ".php": "php", ".scala": "scala",
    ".swift": "swift", ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".hpp": "cpp",
    ".vue": "vue", ".sql": "sql", ".sh": "bash", ".hh": "cpp", ".cxx": "cpp", ".rake": "ruby",
    ".phtml": "php",
}
DEFAULT_GRAMMARS = ["java", "kotlin", "python", "typescript", "tsx", "javascript", "go", "rust", "php", "ruby",
                    "c", "cpp", "csharp", "scala", "swift"]

CONFIG_EXT = {".yml", ".yaml", ".json", ".properties", ".toml", ".ini", ".gradle", ".xml", ".conf", ".cfg"}
CONFIG_NAMES = {"dockerfile", "makefile", "pom.xml", "build.gradle", "settings.gradle", "package.json",
                "pyproject.toml", "go.mod", "cargo.toml"}
DOC_EXT = {".md", ".markdown", ".rst", ".txt", ".adoc"}

TEST_GLOBS = ["*/test/*", "*/tests/*", "*/__tests__/*", "*/spec/*", "test/*", "tests/*",
              "*Test.java", "*Tests.java", "*Test.kt", "test_*.py", "*_test.py", "*_test.go",
              "*.spec.ts", "*.test.ts", "*.spec.js", "*.test.js", "*.spec.tsx", "*.test.tsx"]
GENERATED_GLOBS = ["*/generated/*", "*/gen/*", "*.pb.go", "*_pb2.py", "*.min.js", "*.bundle.js"]


def language_of(path: str) -> str | None:
    p = PurePosixPath(path)
    return EXT_LANG.get(p.suffix.lower())


def classify(path: str) -> str | None:
    """Return files.kind (source/test/config/doc/generated) or None to skip the file."""
    p = PurePosixPath(path)
    name, suffix = p.name.lower(), p.suffix.lower()
    if any(fnmatch(path, g) for g in GENERATED_GLOBS):
        return "generated"
    if suffix in DOC_EXT:
        return "doc"
    if language_of(path):
        return "test" if any(fnmatch(path, g) for g in TEST_GLOBS) else "source"
    if suffix in CONFIG_EXT or name in CONFIG_NAMES:
        return "config"
    return None


@lru_cache(maxsize=64)
def parser_for(lang: str):
    """tree-sitter Parser from the local grammar cache, or None if unavailable."""
    try:
        import tree_sitter
        import tree_sitter_language_pack as tslp

        language = tslp.get_language_cache_only(lang)
        return tree_sitter.Parser(language)
    except Exception:
        return None


def cached_grammars() -> list[str]:
    try:
        import tree_sitter_language_pack as tslp

        return sorted(tslp.downloaded_languages())
    except Exception:
        return []


def download_grammars(langs: list[str]) -> int:
    import tree_sitter_language_pack as tslp

    parser_for.cache_clear()
    return tslp.download(langs)
