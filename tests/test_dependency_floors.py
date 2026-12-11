"""M1-72, M1-81, M1-85, M1-109, M1-126, M1-196 and M1-214: the lock stays at
or above the releases that closed the advisories the dependency audit found
after v1.2.0 (Pillow 13.0.0, certifi 2026.10.19), after v1.2.1 (black
26.10.1), after v1.2.2 (filelock 4.2.1, pylint 4.0.9, pyasn1 0.6.5) and after
v1.3.0 (filelock 4.3.0, and langgraph-sdk 0.4.16 and langsmith 0.16.11, the
first releases without orjson, which has unfixed advisories)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Package -> the first release without the advisories; raise, never lower.
FLOORS = {
    "pillow": (13, 0, 0),
    "certifi": (2026, 10, 19),
    "black": (26, 10, 1),
    "filelock": (4, 3, 0),
    "pylint": (4, 0, 9),
    "pyasn1": (0, 6, 5),
    "langgraph-sdk": (0, 4, 16),
    "langsmith": (0, 16, 11),
}


def _locked_version(name: str) -> tuple[int, ...]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    [package] = [row for row in lock["package"] if row["name"] == name]
    return tuple(int(part) for part in re.findall(r"\d+", package["version"]))


def test_locked_releases_stay_above_the_advisory_floors():
    for name, floor in FLOORS.items():
        assert _locked_version(name) >= floor, name


def test_the_pillow_floor_is_declared_in_pyproject():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"Pillow>=13\.0\.0"', pyproject)


def test_the_black_floor_is_declared_in_pyproject():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"black>=26\.10\.1"', pyproject)


def _uv_constraints() -> list[str]:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return pyproject["tool"]["uv"]["constraint-dependencies"]


def test_the_filelock_floor_is_declared_in_pyproject():
    assert "filelock>=4.3.0" in _uv_constraints()


def test_the_floors_that_keep_orjson_out_are_declared_in_pyproject():
    assert "langgraph-sdk>=0.4.16" in _uv_constraints()
    assert "langsmith>=0.16.11" in _uv_constraints()


def test_orjson_is_not_in_the_lock():
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert "orjson" not in {row["name"] for row in lock["package"]}


def test_the_pylint_floor_is_declared_in_pyproject():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"pylint>=4\.0\.9"', pyproject)


def test_the_pyasn1_floor_is_declared_in_pyproject():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"pyasn1>=0\.6\.5"', pyproject)
