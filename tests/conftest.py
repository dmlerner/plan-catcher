import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "devtools/automation-chrome"))


def pytest_configure(config):
    config.addinivalue_line("markers", "live: sends fixtures through the real claude -p (opt-in: pytest -m live)")


def pytest_collection_modifyitems(config, items):
    import pytest
    if "live" not in (config.getoption("-m") or ""):
        skip = pytest.mark.skip(reason="live test: run pytest -m live")
        for it in items:
            if "live" in it.keywords:
                it.add_marker(skip)
