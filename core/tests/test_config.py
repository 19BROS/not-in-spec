from pathlib import Path

import pytest

from notinspec.config import ConfigError, load_config


def test_config_root_is_its_own_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "project" / "notinspec.yaml"
    path.parent.mkdir()
    path.write_text('\ufeffdocs:\n  paths: ["docs/**/*.md"]\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    config = load_config(path)
    assert config.root == path.parent.resolve()
    assert config.paths == ("docs/**/*.md",)
    assert len(config.content_hash) == 64


@pytest.mark.parametrize(
    "text, message",
    [
        ("docs: [", "cannot read config"),
        ("[]", "docs mapping"),
        ("docs: {}", "at least one"),
        ("docs: {paths: docs}", "list of relative"),
        ("docs: {paths: [false]}", "non-empty relative"),
        ('docs: {paths: [""]}', "non-empty relative"),
        ('docs: {paths: ["../*.md"]}', "inside the config directory"),
        ('docs: {paths: ["/tmp/*.md"]}', "inside the config directory"),
        ("docs: {openapi: 'C:\\outside.yaml'}", "inside the config directory"),
        ("docs: {openapi: 42}", "non-empty relative"),
        ('docs: {sphinx: "docs/", paths: ["README.md"]}', "replaced by docs.sphinx_xml"),
        ('docs: {sphinx_xml: "../xml/"}', "inside the config directory"),
        ('docs: {sphinx_xml: "./"}', "folder below the config directory"),
        ("docs: {sphinx_xml: [xml]}", "non-empty relative"),
        ('project: ""\ndocs: {paths: ["README.md"]}', "non-empty string"),
        ("project: 42\ndocs: {paths: [README.md]}", "non-empty string"),
        ('project: "a > b"\ndocs: {paths: ["README.md"]}', "without '>'"),
        ('docs: {paths: ["guide.md"], openpai: api.yaml}', "unknown docs field"),
        ('docs: {paths: ["guide.md"], paths: ["other.md"]}', "duplicate config key"),
        ('docs: {paths: ["guide.md"]}\ndocs: {openapi: api.yaml}', "duplicate config key"),
        ('docs: {paths: ["guide.md"], 1: value}', "config keys must be strings"),
    ],
)
def test_invalid_config_is_explained(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "notinspec.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_config(path)


def test_openapi_only_config(tmp_path: Path) -> None:
    path = tmp_path / "notinspec.yaml"
    path.write_text("docs: {openapi: openapi.yaml}", encoding="utf-8")
    config = load_config(path)
    assert config.paths == ()
    assert config.openapi == "openapi.yaml"


def test_sphinx_xml_only_config(tmp_path: Path) -> None:
    path = tmp_path / "notinspec.yaml"
    path.write_text('docs: {sphinx_xml: ".\\\\build\\\\xml/"}', encoding="utf-8")
    config = load_config(path)
    assert config.sphinx_xml == "build/xml"
    assert config.paths == ()


def test_project_from_config(tmp_path: Path) -> None:
    path = tmp_path / "notinspec.yaml"
    path.write_text('project: " urllib3 "\ndocs: {paths: ["README.md"]}', encoding="utf-8")
    assert load_config(path).project == "urllib3"


def test_project_defaults_to_repo_name_in_ci(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "checkout" / "notinspec.yaml"
    path.parent.mkdir()
    path.write_text('docs: {paths: ["README.md"]}', encoding="utf-8")
    monkeypatch.setenv("GITHUB_REPOSITORY", "19BROS/notinspec-demo")
    assert load_config(path).project == "notinspec-demo"
    monkeypatch.delenv("GITHUB_REPOSITORY")
    assert load_config(path).project == "checkout"


def test_missing_config_is_explained(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read config"):
        load_config(tmp_path / "missing.yaml")


def test_reads_pr_models_from_yaml(tmp_path):
    path = tmp_path / "notinspec.yaml"
    path.write_text(
        "docs: {paths: [README.md]}\nmodels: {pr: [first, second, first]}\n",
        encoding="utf-8",
    )
    assert load_config(path).pr_models == ("first", "second")


@pytest.mark.parametrize(
    ("thresholds", "expected"),
    [
        ("", 5),
        ("thresholds: {fail_on_new_findings: [K1]}\n", 5),
        ("thresholds: {fail_below_score: 10}\n", 10),
        ("thresholds: {fail_below_score: 0}\n", 0),
    ],
)
def test_reads_the_fail_threshold_of_the_docs_score(tmp_path, thresholds, expected):
    path = tmp_path / "notinspec.yaml"
    path.write_text(f"docs: {{paths: [README.md]}}\n{thresholds}", encoding="utf-8")
    assert load_config(path).fail_below_score == expected


@pytest.mark.parametrize("value", ["101", "-1", "4.5", "true", "'5'"])
def test_a_bad_fail_threshold_is_an_input_error(tmp_path, value):
    path = tmp_path / "notinspec.yaml"
    path.write_text(
        f"docs: {{paths: [README.md]}}\nthresholds: {{fail_below_score: {value}}}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="fail_below_score"):
        load_config(path)
