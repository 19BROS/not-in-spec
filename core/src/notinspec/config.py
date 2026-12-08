"""The supported ingestion subset of notinspec.yaml (SPEC section 2.3).

Paths are relative to the config, not the terminal's working directory. Other top-level
settings (budget, the other thresholds) are left for later pipeline stages; `models.pr` and
`thresholds.fail_below_score` are read.
"""

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import yaml


class ConfigError(ValueError):
    """The configuration cannot be used by the ingestion prototype."""


class _ConfigLoader(yaml.SafeLoader):
    """Do not silently replace an earlier config entry with a duplicate key."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        self.flatten_mapping(node)
        result: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ConfigError(
                    f"config keys must be strings (line {key_node.start_mark.line + 1})"
                )
            if key in result:
                raise ConfigError(
                    f"duplicate config key {key!r} (line {key_node.start_mark.line + 1})"
                )
            result[key] = self.construct_object(value_node, deep=deep)
        return result


FAIL_BELOW_SCORE = 5  # `thresholds.fail_below_score` when the config has none (SPEC §7.1)

_DOC_FIELDS = frozenset({"paths", "openapi", "changelog", "sphinx_xml", "version"})


@dataclass(frozen=True)
class IngestConfig:
    root: Path
    content_hash: str
    project: str  # root of every breadcrumb (SPEC section 6.1)
    paths: tuple[str, ...]
    openapi: str | None
    changelog: str | None
    sphinx_xml: str | None = None  # folder with `sphinx-build -b xml` output + build-env.txt
    pr_models: tuple[str, ...] = ()
    fail_below_score: int = FAIL_BELOW_SCORE  # a PR's docs score below it fails (SPEC §7.1)


def load_config(path: Path) -> IngestConfig:
    try:
        data = path.read_bytes()
        config = yaml.load(data.decode("utf-8-sig"), Loader=_ConfigLoader)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    if not isinstance(config, dict) or not isinstance(config.get("docs"), dict):
        raise ConfigError("config must contain a docs mapping")
    docs = config["docs"]
    if "sphinx" in docs:
        raise ConfigError(
            "docs.sphinx was replaced by docs.sphinx_xml: build the XML with "
            "`sphinx-build -b xml` in a separate job without secrets and point to its folder"
        )
    if unknown := sorted(set(docs) - _DOC_FIELDS):
        raise ConfigError(f"unknown docs field(s): {', '.join(unknown)}")
    sphinx_xml = _optional_path(docs.get("sphinx_xml"), "docs.sphinx_xml")
    if sphinx_xml == ".":
        raise ConfigError("docs.sphinx_xml must be a folder below the config directory")
    paths = docs.get("paths", [])
    if not isinstance(paths, list):
        raise ConfigError("docs.paths must be a list of relative file patterns")
    patterns = tuple(relative_path(value, "docs.paths") for value in paths)
    openapi = _optional_path(docs.get("openapi"), "docs.openapi")
    changelog = _optional_path(docs.get("changelog"), "docs.changelog")
    if not patterns and openapi is None and changelog is None and sphinx_xml is None:
        raise ConfigError(
            "configure at least one of docs.sphinx_xml, docs.paths, docs.openapi or docs.changelog"
        )
    root = path.resolve().parent
    return IngestConfig(
        root=root,
        content_hash=hashlib.sha256(data).hexdigest(),
        project=_project(config.get("project"), root),
        paths=patterns,
        openapi=openapi,
        changelog=changelog,
        sphinx_xml=sphinx_xml,
        pr_models=_pr_models(config.get("models")),
        fail_below_score=_fail_below_score(config.get("thresholds")),
    )


def relative_path(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ConfigError(f"{field} must contain non-empty relative paths")
    value = value.replace("\\", "/")
    if (
        PurePosixPath(value).is_absolute()
        or PureWindowsPath(value).drive
        or ".." in PurePosixPath(value).parts
    ):
        raise ConfigError(f"{field}: paths must stay inside the config directory: {value}")
    return PurePosixPath(value).as_posix()


def _project(value: object, root: Path) -> str:
    """`project:` from the config; default: the repo name (in CI) or the config's folder."""
    if value is None:
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        return repository.rpartition("/")[2] or root.name
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("project must be a non-empty string")
    if ">" in value or "\n" in value:
        raise ConfigError("project must be one line without '>' (it starts every breadcrumb)")
    return value.strip()


def _optional_path(value: object, field: str) -> str | None:
    return None if value is None else relative_path(value, field)


def _pr_models(models: object) -> tuple[str, ...]:
    if models is None:
        return ()
    if not isinstance(models, dict):
        raise ConfigError("models must be a mapping")
    values = models.get("pr", [])
    if not isinstance(values, list) or any(
        not isinstance(value, str) or not value.strip() for value in values
    ):
        raise ConfigError("models.pr must be a list of non-empty model IDs")
    return tuple(dict.fromkeys(value.strip() for value in values))


def _fail_below_score(thresholds: object) -> int:
    """`thresholds.fail_below_score`: a whole number 0–100; the other thresholds are not read."""
    if thresholds is None:
        return FAIL_BELOW_SCORE
    if not isinstance(thresholds, dict):
        raise ConfigError("thresholds must be a mapping")
    value = thresholds.get("fail_below_score", FAIL_BELOW_SCORE)
    if type(value) is not int or not 0 <= value <= 100:
        raise ConfigError("thresholds.fail_below_score must be a whole number from 0 to 100")
    return value
