from pathlib import Path

import pytest

from notinspec.adapters.python import ApiIndex
from notinspec.chunking import chunk_blocks
from notinspec.inventory import build_inventory
from notinspec.sphinx import read_sphinx_xml

URLLIB3 = Path(__file__).parents[2] / "examples" / "sphinx" / "urllib3" / "xml"


@pytest.fixture
def fixtures() -> Path:
    return Path(__file__).parent / "fixtures"


@pytest.fixture
def repo_root() -> Path:
    return Path(__file__).parents[3]


@pytest.fixture(scope="session")
def urllib3_api() -> ApiIndex:
    """The inventory built from the committed urllib3 docs (component B)."""
    sphinx = read_sphinx_xml(URLLIB3)
    chunks = [c for d in sphinx.documents for c in chunk_blocks(d, project="urllib3")]
    return ApiIndex(build_inventory(chunks).inventory)
