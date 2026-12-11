from pathlib import Path
from uuid import uuid4

import pytest


_TEMP_ROOT = Path(__file__).parent / "_fixture_temp"


@pytest.fixture
def tmp_path():
    """Use a workspace-local per-test directory in this restricted Windows environment."""
    path = _TEMP_ROOT / f"case-{uuid4().hex}"
    path.mkdir()
    try:
        yield path
    finally:
        for child in path.iterdir():
            if child.is_file() or child.is_symlink():
                child.unlink()
            elif child.is_dir():
                child.rmdir()
        path.rmdir()
