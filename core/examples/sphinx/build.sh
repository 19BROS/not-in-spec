#!/usr/bin/env bash
# Build the Sphinx XML of one example library or corpus project in a throwaway container.
#
#   core/examples/sphinx/build.sh <lib> [<out-dir>] [<checkout-path-in-container>]
#
# sphinx-build runs the library's code (conf.py, autodoc imports, pip build hooks), so it
# runs only inside the container: no secrets, and the only host mount is the output folder
# (SPEC §1.1). Each library is built with its OWN pinned docs dependencies from the release
# tag below; we never add extensions. MVP supports Sphinx 9.x only.
#
# Output: <out-dir>/xml/*.xml + xml/build-env.txt, <out-dir>/build-warnings.txt.
# Corpus projects (corpus-*, SCRUM-80) are not redistributed: build them into tmp/corpus/<lib>,
# never into git. `ref` is a tag or, for a repo without tags, a full commit hash.
# Determinism check: build twice with different checkout paths and diff (see README.md).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
lib=$1
out=${2:-$here/$lib}
src=${3:-/src}
image=python:3.12.15-slim  # Sphinx 9.2 needs Python 3.13; all three pin 9.1.x for 3.12
freeze='pip freeze'
submodules=''
options=''  # extra sphinx-build options, e.g. -D plot_gallery=0 (never extensions)
from_docs=''  # run sphinx-build inside the docs folder, as the project's Makefile does

case $lib in
  urllib3)
    repo=https://github.com/urllib3/urllib3 ref=2.8.0
    install='pip install -q uv==0.9.* && UV_PROJECT_ENVIRONMENT=/venv uv sync -q --frozen --group docs --extra socks --extra brotli --extra zstd && . /venv/bin/activate'
    freeze='uv pip freeze --python /venv/bin/python'
    docs=docs ;;
  trio)
    repo=https://github.com/python-trio/trio ref=v0.35.0
    install='pip install -q -r docs-requirements.txt && pip install -q .'
    docs=docs/source ;;
  hydra-zen)
    repo=https://github.com/mit-ll-responsible-ai/hydra-zen ref=v0.17.2
    install='pip install -q . && pip install -q -r docs/requirements.txt'
    docs=docs/source ;;
  # --- corpus of unseen Sphinx 9.x projects (core/examples/sphinx/CORPUS.md) --------------
  corpus-packaging-guide)  # narrative only; pins sphinx==9.2.0, so Python 3.13
    repo=https://github.com/pypa/packaging.python.org ref=736275c87c6e76ff424e41e40b0c7b4dc38425b8
    image=python:3.13.18-slim
    install='pip install -q -r requirements.txt'
    docs=source ;;
  corpus-cpython)  # C domain, own extensions; 3.15.x pins sphinx<9, so the 3.16 alpha.
    # Fails: grammar_snippet's snippet_string_node has no XML visitor (sphinx-build -b xml)
    repo=https://github.com/python/cpython ref=v3.16.0a2
    install='pip install -q -r Doc/requirements.txt'
    docs=Doc ;;
  corpus-capi-compat)  # C domain (157 c:function / c:macro); no docs pins: plain Sphinx, as on RTD
    repo=https://github.com/python/pythoncapi-compat ref=9b616e38da51772923aa52d3049dd548ea387163
    install='pip install -q "sphinx>=9,<10"'
    docs=docs ;;
  corpus-sphinx)  # C++ / JS / rst domains, own object types in conf.py
    repo=https://github.com/sphinx-doc/sphinx ref=v9.1.1
    install='pip install -q ".[docs]"'
    docs=doc ;;
  corpus-anndata)  # NumPy docstrings via napoleon, MyST-NB. Fails: its conf.py hook
    # skip_private_bases raises in autodoc-process-bases ('str' has no `__name__`)
    repo=https://github.com/scverse/anndata ref=0.13.4
    install='pip install -q -U pip && pip install -q --group doc ".[dask]"'
    submodules=yes
    docs=docs ;;
  corpus-pydicom)  # NumPy docstrings via napoleon (anndata's own docs hook fails); no gallery run
    repo=https://github.com/pydicom/pydicom ref=v3.0.2
    install='pip install -q ".[docs]"'
    options='-D plot_gallery=0'
    from_docs=yes  # conf.py paths are relative to doc/
    docs=doc ;;
  corpus-telegram)  # Google docstrings via napoleon, own hooks in docs/auxil
    repo=https://github.com/python-telegram-bot/python-telegram-bot ref=v22.8
    install='pip install -q -U pip && pip install -q ".[all]" --group docs'
    docs=docs/source ;;
  corpus-networkx)  # autosummary: a page per function, numpydoc; the gallery is not executed
    repo=https://github.com/networkx/networkx ref=networkx-3.7
    install='pip install -q . -r requirements/default.txt -r requirements/doc.txt'
    options='-D plot_gallery=0'
    docs=doc ;;
  corpus-myst)  # MyST everywhere
    repo=https://github.com/executablebooks/MyST-Parser ref=v5.2.0
    install='pip install -q ".[linkify,rtd]"'
    docs=docs ;;
  corpus-sphinx-design)  # every sphinx-design component
    repo=https://github.com/executablebooks/sphinx-design ref=v0.8.0
    install='pip install -q ".[rtd]"'
    docs=docs ;;
  corpus-autoapi)  # API pages from sphinx-autoapi, not autodoc
    repo=https://github.com/readthedocs/sphinx-autoapi ref=v3.9.0
    install='pip install -q -U pip && pip install -q --group doc .'
    docs=doc/source ;;
  corpus-nox)  # reST :param:, MyST, sphinx-tabs
    repo=https://github.com/wntrblm/nox ref=2026.10.20
    install='pip install -q -U pip && pip install -q --group docs .'
    docs=docs ;;
  *) echo "unknown library: $lib (add a case above)" >&2; exit 2 ;;
esac

build_dir=$docs
[ -n "$from_docs" ] && build_dir=.
rm -rf "$out/xml"
mkdir -p "$out"
MSYS_NO_PATHCONV=1 docker run --rm -v "$out:/out" "$image" bash -c "
  set -euo pipefail
  apt-get update -qq && apt-get install -y -qq git make >/dev/null
  if [[ $ref =~ ^[0-9a-f]{40}$ ]]; then
    git init -q $src && cd $src && git remote add origin $repo
    git fetch -q --depth 1 origin $ref && git checkout -q FETCH_HEAD
  else
    git clone -q --depth 1 --branch $ref $repo $src && cd $src
  fi
  ${submodules:+git submodule update -q --init --recursive --depth 1}
  commit=\$(git rev-parse HEAD)
  $install
  ${from_docs:+cd $docs}
  sphinx-build -q -b xml -d /tmp/doctrees $options $build_dir /out/xml \
    2> /tmp/warnings.txt || { cat /tmp/warnings.txt; exit 1; }
  cd $src
  sed -e 's#^$src/#<checkout>/#' /tmp/warnings.txt > /out/build-warnings.txt
  { sphinx-build --version; python --version; echo \"source $repo @ $ref\";
    echo \"commit \$commit\"; $freeze; } > /out/xml/build-env.txt
"
head -1 "$out/xml/build-env.txt"
