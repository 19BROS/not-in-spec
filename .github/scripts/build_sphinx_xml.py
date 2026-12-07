"""Build the Sphinx 9.x XML of any Python project checked out in SRC (live demo, SPEC §2.3).

    python build_sphinx_xml.py SRC OUT --source owner/name --ref REF --commit SHA [--docs-dir DIR]

It runs the project's code (`pip install .`, conf.py, autodoc imports), so it runs only in a
container without capabilities, env or Docker socket on a GitHub-hosted runner
(.github/workflows/build-xml.yml), never on our VM (SPEC §1.1). Needs PyYAML for
.readthedocs.yaml; everything else is the standard library.

How it decides what to install, first match wins:
1. `.readthedocs.yaml`: `sphinx.configuration`, `python.install`, and the `post_install` and
   `pre_build` jobs (Read the Docs builds most Sphinx projects this way).
2. Otherwise: the folder with conf.py, the project itself with a `docs`/`doc` extra or a
   `docs` dependency group, and the usual docs requirements files.
Sphinx is constrained to 9.x for every install, so a project that pins another major fails
with that reason. An extension conf.py names but nothing installed is installed and the build
retried, a few times.

Output in OUT: `xml/` with `build-env.txt` (first line `sphinx-build 9.x.y`, which the reader
checks), `notinspec.yaml`, `build-warnings.txt` and `build.log`. Exit code 1 and a line
`FAILED: <reason>` when there is no XML.
"""

import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
import venv
from pathlib import Path

import yaml

SPHINX = "sphinx>=9,<10"  # the only major the reader supports (SPEC §6.1)
RTD_FILES = (".readthedocs.yaml", ".readthedocs.yml", "readthedocs.yml", "readthedocs.yaml")
DOCS_DIRS = ("docs", "doc", "docs/source", "doc/source", "documentation", "docs/src", "source")
REQUIREMENTS = (
    "docs/requirements.txt",
    "docs/requirements-docs.txt",
    "doc/requirements.txt",
    "docs/source/requirements.txt",
    "requirements-docs.txt",
    "requirements_docs.txt",
    "docs-requirements.txt",
    "doc-requirements.txt",
    "requirements/docs.txt",
    "requirements/doc.txt",
)
DOCS_EXTRAS = ("docs", "doc", "documentation")
MISSING_EXTENSION = re.compile(r"Could not import extension (\S+)")
# pip -q prints only "Cannot install Sphinx==8.2.3 because ..." when our constraint conflicts
SPHINX_CONFLICT = re.compile(r"(?i)^ERROR: (Cannot install .*\bsphinx\b.*)$", re.M)
SPHINX_REQUIREMENT = re.compile(r"(?i)^\s*sphinx\s*(\[[^\]]*\])?\s*(?=[<>=!~;]|$)")
# Sphinx 9 indents the exception under its "Traceback" heading (#165)
ERROR_LINE = re.compile(r"^[ \t]*([\w.]*(?:Error|Exception): .+)", re.M)
BLAMED_LINE = re.compile(r"\(line (\d+)\)")
BLAMED_NAME = re.compile(
    r"(?:install |and |, )([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*[<>=!~]"
)
REQUIREMENT_NAME = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?")
UNPIN_RETRIES = 3
# control characters XML 1.0 forbids; Sphinx writes them as is from docstrings ("\b" in rich)
NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
EXTENSION_RETRIES = 3
# extensions whose pip name is not the module name; others are guessed only for sphinx* modules,
# so a typo in conf.py never installs an unrelated package from PyPI
PIP_NAMES = {
    "notfound": "sphinx-notfound-page",
    "myst_parser": "myst-parser",
    "myst_nb": "myst-nb",
    "nbsphinx": "nbsphinx",
    "numpydoc": "numpydoc",
    "autoapi": "sphinx-autoapi",
    "autodocsumm": "autodocsumm",
    "breathe": "breathe",
    "jupyter_sphinx": "jupyter-sphinx",
    "IPython": "ipython",
    "matplotlib": "matplotlib",
}


class BuildFailed(Exception):
    """The reason goes to the job summary as is."""


class Builder:
    def __init__(self, src: Path, out: Path, log: Path) -> None:
        self.src, self.out, self.log = src, out, log
        # outside OUT, which is uploaded as the artifact
        self.env = Path(tempfile.mkdtemp(prefix="docs-venv-"))
        self.python = self.env / "bin" / "python"
        self.constraints = self.env / "constraints.txt"
        self.notes: list[str] = []  # what was installed and why, for the summary
        self.code = 0  # exit code of the last run

    def run(self, cmd: list[str], *, check: bool = True, cwd: Path | None = None) -> str:
        """Run in the docs venv's PATH; output goes to build.log and is returned."""
        env = {**os.environ, "PATH": f"{self.env / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        env["VIRTUAL_ENV"] = str(self.env)
        with self.log.open("a", encoding="utf-8") as log:
            log.write(f"\n$ {shlex.join(cmd)}\n")
        done = subprocess.run(
            cmd, cwd=cwd or self.src, env=env, capture_output=True, text=True, errors="replace"
        )
        output = done.stdout + done.stderr
        self.code = done.returncode
        with self.log.open("a", encoding="utf-8") as log:
            log.write(output)
        if check and done.returncode != 0:
            raise subprocess.CalledProcessError(done.returncode, cmd, output)
        return output

    def pip(self, *args: str) -> str:
        return self.run(
            [str(self.python), "-m", "pip", "install", "-q", "-c", str(self.constraints), *args]
        )

    def setup(self) -> None:
        venv.create(self.env, with_pip=True, clear=True)
        self.constraints.write_text(SPHINX + "\n", encoding="utf-8")
        self.run([str(self.python), "-m", "pip", "install", "-q", "--upgrade", "pip"])


def rtd_config(src: Path) -> dict[str, object] | None:
    for name in RTD_FILES:
        if (src / name).is_file():
            data = yaml.safe_load((src / name).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
    return None


def find_docs(src: Path, rtd: dict | None, given: str | None) -> Path:
    if given:
        docs = src / given
        if not (docs / "conf.py").is_file():
            raise BuildFailed(f"no conf.py in {given}")
        return docs
    configuration = ((rtd or {}).get("sphinx") or {}).get("configuration")
    if isinstance(configuration, str) and (src / configuration).is_file():
        return (src / configuration).parent
    for folder in DOCS_DIRS:
        if (src / folder / "conf.py").is_file():
            return src / folder
    skip = {".git", ".venv", "venv", "node_modules", "tests", "test", "site-packages", ".tox"}
    found = sorted(
        (p for p in src.rglob("conf.py") if not skip & set(p.relative_to(src).parts)),
        key=lambda p: (len(p.parts), str(p)),
    )
    if not found:
        raise BuildFailed("no conf.py found (not a Sphinx project?); pass docs-dir")
    return found[0].parent


def pyproject(src: Path) -> dict:
    path = src / "pyproject.toml"
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def rtd_installs(src: Path, rtd: dict) -> list[list[str]] | None:
    """pip arguments from `python.install`; None when the config has none."""
    entries = (rtd.get("python") or {}).get("install")
    if not isinstance(entries, list):
        return None
    installs = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if "requirements" in entry:
            installs.append(["-r", str(src / entry["requirements"])])
        elif "path" in entry:
            extras = entry.get("extra_requirements") or []
            target = str(src / entry["path"])
            installs.append([f"{target}[{','.join(extras)}]" if extras else target])
    return installs


def default_installs(src: Path, docs: Path) -> list[list[str]]:
    installs: list[list[str]] = []
    project = pyproject(src)
    if project or (src / "setup.py").is_file() or (src / "setup.cfg").is_file():
        extras = (project.get("project") or {}).get("optional-dependencies") or {}
        extra = next((e for e in DOCS_EXTRAS if e in extras), None)
        installs.append([f"{src}[{extra}]" if extra else str(src)])
        group = next(
            (g for g in DOCS_EXTRAS if g in (project.get("dependency-groups") or {})), None
        )
        if group:
            installs.append(["--group", f"{src / 'pyproject.toml'}:{group}"])
    candidates = [src / r for r in REQUIREMENTS] + [docs / "requirements.txt"]
    for path in dict.fromkeys(candidates):  # docs/requirements.txt may be listed twice
        if path.is_file():
            installs.append(["-r", str(path)])
    return installs


def rtd_jobs(rtd: dict | None, *names: str) -> list[str]:
    jobs = ((rtd or {}).get("build") or {}).get("jobs") or {}
    return [c for name in names for c in (jobs.get(name) or []) if isinstance(c, str)]


def pip_name(module: str) -> str | None:
    parts = module.split(".")
    if parts[0] in PIP_NAMES:
        return PIP_NAMES[parts[0]]
    if parts[0] in ("sphinxcontrib", "sphinxext") and len(parts) > 1:
        return f"{parts[0]}-{parts[1].replace('_', '-')}"
    return parts[0].replace("_", "-") if parts[0].startswith("sphinx") else None


def relax(requirements: list[str]) -> list[str]:
    """The same requirements with any version of Sphinx itself; the constraint picks 9.x."""
    return ["sphinx" if SPHINX_REQUIREMENT.match(r) else r for r in requirements]


def requirements_of(src: Path, args: list[str]) -> tuple[Path | None, list[str]] | None:
    """The requirement lines behind one install, so they can be relaxed; None for a plain path."""
    if args[0] == "-r":
        path = Path(args[1])
        return path, path.read_text(encoding="utf-8").splitlines()
    project = pyproject(src)
    if args[0] == "--group":
        return None, flatten(project.get("dependency-groups") or {}, args[1].rsplit(":", 1)[1])
    if "[" in args[0]:
        target, extras = args[0][:-1].split("[", 1)
        optional = (project.get("project") or {}).get("optional-dependencies") or {}
        return None, [target] + [r for e in extras.split(",") for r in optional.get(e, [])]
    return None


def pip_args(path: Path | None, requirements: list[str]) -> list[str]:
    if path is None:
        return requirements
    # next to the original, so its relative `-r` and `-c` lines still resolve
    copy = path.with_name(path.stem + ".relaxed.txt")
    copy.write_text("\n".join(requirements) + "\n", encoding="utf-8")
    return ["-r", str(copy)]


def unpin_blamed(requirements: list[str], conflict: str) -> tuple[list[str], list[str]]:
    """Drop the version of what pip blames for needing an older Sphinx: a line or a name."""
    lines = {int(n) for n in BLAMED_LINE.findall(conflict)}
    names = {n.lower() for n in BLAMED_NAME.findall(conflict)} - {"sphinx"}
    unpinned: list[str] = []
    result = []
    for number, requirement in enumerate(requirements, 1):
        name = REQUIREMENT_NAME.match(requirement)
        blamed = number in lines or (name is not None and name[1].lower() in names)
        if name and blamed and name[0].strip() != requirement.strip():
            unpinned.append(name[0].strip())
            requirement = name[0].strip()
        result.append(requirement)
    return result, unpinned


def flatten(groups: dict, name: str) -> list[str]:
    """A dependency group with its `include-group` entries resolved (PEP 735)."""
    found: list[str] = []
    for entry in groups.get(name, []):
        if isinstance(entry, str):
            found.append(entry)
        elif isinstance(entry, dict) and "include-group" in entry:
            found += flatten(groups, entry["include-group"])
    return found


def shown(src: Path, args: list[str]) -> str:
    return " ".join(a.replace(f"{src}/", "").replace(str(src), ".") for a in args)


def clean_xml(xml: Path) -> int:
    """Drop the characters XML 1.0 forbids, or the reader rejects the whole project."""
    dropped = 0
    for path in xml.rglob("*.xml"):
        text = path.read_text(encoding="utf-8")
        cleaned, count = NOT_XML.subn("", text)
        if count:
            path.write_text(cleaned, encoding="utf-8")
            dropped += count
    return dropped


def failure(output: str) -> str:
    """The line that says why: the exception, else the last lines."""
    errors = ERROR_LINE.findall(output)
    if errors:
        return errors[-1][:400]
    return " / ".join([line for line in output.splitlines() if line.strip()][-3:])[:400]


def installed(builder: Builder, *args: str) -> bool:
    try:
        builder.pip(*args)
        return True
    except subprocess.CalledProcessError:
        return False


def one_by_one(builder: Builder, src: Path, args: list[str]) -> None:
    """A failed install again, one package at a time, so one that fails drops only itself (#192).
    The project itself, when it does not build here (a C library), comes from PyPI as a wheel."""
    found = requirements_of(src, args)
    path, lines = found if found else (None, [args[0]])
    target = None if args[0] in ("-r", "--group") else args[0].split("[", 1)[0]
    lines = [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]
    failed = []
    for line in lines:
        # a plain path failed as a whole already: straight to PyPI
        if [line] != args and installed(builder, *pip_args(path, [line])):
            continue
        # shortcut: only a pyproject.toml name; a setup.py-only project gets no PyPI fallback
        name = line == target and (pyproject(Path(line)).get("project") or {}).get("name")
        if name and installed(builder, name):
            builder.notes.append(f"`{shown(src, [line])}` did not install; used `{name}` from PyPI")
            continue
        failed.append(shown(src, [line]))
    builder.notes.append(
        f"could not install `{shown(src, args)}` as a whole; one by one: "
        f"{len(lines) - len(failed)} of {len(lines)} installed"
        + (f", not {', '.join(f'`{f}`' for f in failed)}" if failed else "")
    )


def install(builder: Builder, src: Path, docs: Path, rtd: dict | None) -> None:
    installs = rtd_installs(src, rtd) if rtd else None
    builder.notes.append(
        "dependencies from .readthedocs.yaml"
        if installs is not None
        else "dependencies found by convention"
    )
    if installs is None:
        installs = default_installs(src, docs)
    for args in installs:
        try:
            builder.pip(*args)
            builder.notes.append(f"installed `{shown(src, args)}`")
            continue
        except subprocess.CalledProcessError as error:
            conflict = SPHINX_CONFLICT.search(error.output)
            if not conflict:
                one_by_one(builder, src, args)
                continue
        # the project pins another Sphinx major: try its requirements with Sphinx 9.x instead,
        # then without the version of whatever pip blames for needing the old one
        found = requirements_of(src, args)
        if found is None:
            raise BuildFailed(f"needs a Sphinx other than 9.x: {conflict[1]}")
        path, requirements = found
        requirements, unpinned = relax(requirements), []
        for _ in range(UNPIN_RETRIES + 1):
            try:
                builder.pip(*pip_args(path, requirements))
                break
            except subprocess.CalledProcessError as again:
                blame = SPHINX_CONFLICT.search(again.output)
                requirements, more = unpin_blamed(requirements, blame[1]) if blame else ([], [])
                if not more:
                    reason = blame[1] if blame else failure(again.output)
                    raise BuildFailed(f"needs a Sphinx other than 9.x: {reason}") from again
                unpinned += more
        else:
            raise BuildFailed(f"needs a Sphinx other than 9.x: {conflict[1]}")
        builder.notes.append(
            f"`{shown(src, args)}` pins an older Sphinx; used Sphinx 9.x"
            + (f" and the latest {', '.join(unpinned)}" if unpinned else "")
        )
    builder.pip(SPHINX)
    for command in rtd_jobs(rtd, "post_install"):
        builder.run(["bash", "-c", command], check=False)


def pandoc(builder: Builder) -> None:
    """nbsphinx converts notebook text with the `pandoc` program, which the image lacks and a
    non-root container cannot apt-get; pypandoc_binary ships it, so it goes on the venv's PATH."""
    if not installed(builder, "pypandoc_binary"):
        builder.notes.append("could not install `pypandoc_binary`; notebooks may fail (no pandoc)")
        return
    output = builder.run(
        [str(builder.python), "-c", "import pypandoc; print(pypandoc.get_pandoc_path())"],
        check=False,
    )
    found = Path((output.strip().splitlines() or [""])[-1])
    if builder.code or not found.is_file():
        builder.notes.append("pypandoc_binary has no pandoc; notebooks may fail")
        return
    (builder.env / "bin" / "pandoc").symlink_to(found)
    builder.notes.append("installed `pandoc` (pypandoc_binary) for nbsphinx")


def build(builder: Builder, docs: Path, rtd: dict | None) -> int:
    """sphinx-build's exit code: not 0 with XML means it may have stopped part way."""
    for command in rtd_jobs(rtd, "pre_build"):
        builder.run(["bash", "-c", command], check=False)
    xml = builder.out / "xml"
    tried: set[str] = set()
    # nbsphinx runs the notebooks, and one failing cell stops the build (#192); only when
    # conf.py uses it, as Sphinx warns about an unknown override
    conf = (docs / "conf.py").read_text(encoding="utf-8", errors="replace")
    overrides = ["-D", "nbsphinx_execute=never"] if "nbsphinx" in conf else []
    if overrides:
        pandoc(builder)
    for _ in range(EXTENSION_RETRIES + 1):
        output = builder.run(
            [
                "sphinx-build",
                "-b",
                "xml",
                "-q",
                "-j",
                "auto",
                "-d",
                "/tmp/doctrees",
                "-w",
                str(builder.out / "build-warnings.txt"),
                *overrides,
                str(docs),
                str(xml),
            ],
            check=False,
        )
        if (xml / "index.xml").is_file() or any(xml.glob("*.xml")):
            return builder.code
        missing = MISSING_EXTENSION.search(output)
        package = pip_name(missing[1]) if missing else None
        if not package or package in tried:
            break
        tried.add(package)
        try:
            builder.pip(package)
            builder.notes.append(f"installed `{package}` for the extension `{missing[1]}`")
        except subprocess.CalledProcessError:
            break
    raise BuildFailed("sphinx-build produced no XML: " + failure(output))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("src", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--source", required=True, help="owner/name, recorded in build-env.txt")
    parser.add_argument("--ref", default="", help="as asked for; empty = the default branch")
    parser.add_argument("--commit", required=True, help="from the host's checkout of SRC")
    parser.add_argument("--docs-dir", default="")
    args = parser.parse_args()
    src, out = args.src.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    builder = Builder(src, out, out / "build.log")
    summary: list[str] = [f"**{args.source}** {args.ref or '(default branch)'}"]
    try:
        rtd = rtd_config(src)
        docs = find_docs(src, rtd, args.docs_dir or None)
        summary.append(f"docs: `{docs.relative_to(src).as_posix() or '.'}`")
        builder.setup()
        install(builder, src, docs, rtd)
        code = build(builder, docs, rtd)
    except BuildFailed as error:
        summary.append(f"FAILED: {error}")
        return finish(builder, summary, 1)
    if code:
        summary.append(f"sphinx-build exited {code}; XML may be incomplete (build.log)")
    if dropped := clean_xml(out / "xml"):
        builder.notes.append(f"dropped {dropped} control characters XML does not allow")
    version = builder.run(["sphinx-build", "--version"]).strip()
    python = builder.run([str(builder.python), "--version"]).strip()
    freeze = builder.run([str(builder.python), "-m", "pip", "freeze"])
    (out / "xml" / "build-env.txt").write_text(
        f"{version}\n{python}\nsource https://github.com/{args.source}\n"
        f"ref {args.ref or '(default branch)'}\ncommit {args.commit}\n{freeze}",
        encoding="utf-8",
    )
    name = args.source.split("/")[-1]
    (out / "notinspec.yaml").write_text(
        f"# built by .github/workflows/build-xml.yml from {args.source} ({args.commit[:12]})\n"
        f'project: "{name}"\ndocs:\n  sphinx_xml: "xml/"\n',
        encoding="utf-8",
    )
    files = len(list((out / "xml").rglob("*.xml")))
    warnings = (
        (out / "build-warnings.txt").read_text(encoding="utf-8", errors="replace").count("WARNING")
    )
    summary += [f"{version}, {python}", f"{files} XML files, {warnings} Sphinx warnings"]
    return finish(builder, summary, 0)


def finish(builder: Builder, summary: list[str], code: int) -> int:
    lines = summary + [f"- {note}" for note in builder.notes]
    text = "\n".join(lines) + "\n"
    print(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    (builder.out / "summary.md").write_text(text, encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
