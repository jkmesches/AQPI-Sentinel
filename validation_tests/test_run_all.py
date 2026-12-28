"""Check that run_all.py cannot report a broken, skipped, or hung test as a pass."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import run_all

PASSES = "import sys\nprint('fine')\nsys.exit(0)\n"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point run_all at an empty test folder with short limits."""
    (tmp_path / "js").mkdir()
    monkeypatch.setattr(run_all, "TESTS", tmp_path)
    monkeypatch.setattr(run_all, "ROOT", tmp_path)
    monkeypatch.setattr(run_all, "SCRIPT_TIMEOUT_S", 5)
    # Options and plugins meant for the pytest that runs this file, not for the one it starts.
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("PYTEST_PLUGINS", raising=False)
    return tmp_path


def scripts(*, require_db: bool = False) -> int:
    return run_all.run_files(run_all.script_files(), require_db=require_db)


def test_a_passing_script_passes(folder: Path) -> None:
    (folder / "test_a.py").write_text(PASSES)
    assert scripts(require_db=True) == 0


def test_a_failing_script_fails_and_shows_its_output(
    folder: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (folder / "test_a.py").write_text(PASSES)
    (folder / "test_b.py").write_text("import sys\nprint('the reason')\nsys.exit(3)\n")
    assert scripts() == 1
    out = capfd.readouterr().out
    assert "the reason" in out
    assert "2 files, 1 failed: test_b.py" in out


def test_a_skipped_script_fails_only_when_the_database_is_required(folder: Path) -> None:
    (folder / "test_a.py").write_text("import sys\nprint('SKIP no database')\nsys.exit(0)\n")
    assert scripts() == 0
    assert scripts(require_db=True) == 1


def test_an_empty_group_fails(folder: Path) -> None:
    assert scripts() == 1
    assert run_all.run_pytest(require_db=False) == 1


@pytest.mark.parametrize(
    "text",
    [
        "def test_x():\n    assert False\n",
        "def main():\n    return 1\nif __name__ == '__main__':\n    main()\n",
        '"""Reports through sys.exit."""\ndef test_x():\n    assert False\n',
    ],
)
def test_a_script_that_cannot_fail_is_refused(folder: Path, text: str) -> None:
    (folder / "test_a.py").write_text(text)
    with pytest.raises(ValueError, match="cannot fail"):
        _ = run_all.script_files()


def test_a_javascript_test_that_cannot_fail_is_refused(folder: Path) -> None:
    (folder / "js/test_a.mjs").write_text("export const runTests = () => 1;\n")
    with pytest.raises(ValueError, match="cannot fail"):
        run_all.js_files()


def test_a_hung_script_is_stopped_with_its_children(
    folder: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (folder / "test_a.sh").write_text("echo started\n(sleep 8; touch survived) &\nsleep 60\n")
    assert scripts() == 1
    assert "started" in capfd.readouterr().out
    time.sleep(4)  # past the moment a surviving child would write its file
    assert not (folder / "survived").exists()


def test_a_script_that_leaves_a_child_behind_still_passes_at_once(folder: Path) -> None:
    (folder / "test_a.sh").write_text("sleep 60 &\nexit 0\n")
    start = time.monotonic()
    assert scripts() == 0
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    ("text", "plain", "required"),
    [
        ("def test_x():\n    pass\n", 0, 0),
        ("def test_x():\n    assert False\n", 1, 1),
        ("def test_x():\n    pytest.skip('no database')\ndef test_y():\n    pass\n", 0, 1),
        ("pytest.importorskip('no_such_module')\ndef test_x():\n    pass\n", 0, 1),
        ("X = 1\n", 0, 1),
    ],
    ids=["passes", "fails", "skips one", "skips the module", "has no tests"],
)
def test_pytest_files_must_pass_something(
    folder: Path, text: str, plain: int, required: int
) -> None:
    (folder / "test_ok.py").write_text("import pytest\ndef test_ok():\n    pass\n")
    (folder / "test_a.py").write_text("import pytest\n" + text)
    assert run_all.run_pytest(require_db=False) == plain
    assert run_all.run_pytest(require_db=True) == required


def test_the_real_suite_is_collected() -> None:
    names = {p.name for p in [*run_all.pytest_files(), *run_all.script_files()]}
    on_disk = {p.name for p in run_all.TESTS.glob("test_*") if p.suffix in (".py", ".sh")}
    assert names | run_all.LIVE_PROBES == on_disk
    assert len(run_all.js_files()) > 40
