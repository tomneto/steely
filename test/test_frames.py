"""
Tests for the frame extractor — the piece that turns a live traceback into the
``"path/file.py:123"`` list the backoffice alert hub needs.

The fixture builds a real package tree in a temp dir and raises for real: a
hand-written traceback would not prove that the filtering survives what CPython
actually puts in ``extract_tb``.
"""

import os
import sys

import pytest

from steely.logger._frames import exception_fields, extract_frames

# ---------------------------------------------------------------------------
# Fixture — a tiny project with one dependency in the middle of the stack
# ---------------------------------------------------------------------------

_APP = '''from vendorlib import call_back


def run():
    return call_back(_raise)


def _raise():
    raise RuntimeError("explodiu")
'''

_VENDOR = '''def call_back(fn):
    return fn()
'''


@pytest.fixture
def project(tmp_path):
    """A project root with ``app/service.py`` and a site-packages dependency."""
    root = tmp_path / "project"
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "service.py").write_text(_APP, encoding="utf-8")

    vendor = tmp_path / "venv" / "lib" / "site-packages"
    vendor.mkdir(parents=True)
    (vendor / "vendorlib.py").write_text(_VENDOR, encoding="utf-8")

    sys.path.insert(0, str(vendor))
    sys.path.insert(0, str(root))
    try:
        import app.service as service
        yield root, service
    finally:
        for path in (str(root), str(vendor)):
            if path in sys.path:
                sys.path.remove(path)
        for name in ("app", "app.service", "vendorlib"):
            sys.modules.pop(name, None)


def _raise_and_capture(service):
    try:
        service.run()
    except RuntimeError:
        return sys.exc_info()
    raise AssertionError("service.run() should have raised")


# ---------------------------------------------------------------------------
# extract_frames
# ---------------------------------------------------------------------------

def test_dependency_frame_in_the_middle_is_dropped(project):
    root, service = project
    frames = extract_frames(_raise_and_capture(service), root=str(root))

    ours = [frame for frame in frames if frame.startswith("app/")]
    assert ours == ["app/service.py:5", "app/service.py:9"]
    assert not any("site-packages" in frame for frame in frames)
    assert not any("vendorlib" in frame for frame in frames)


def test_paths_are_relative_to_the_project_root(project):
    root, service = project
    frames = extract_frames(_raise_and_capture(service), root=str(root))

    innermost = frames[-1]
    assert innermost == "app/service.py:9"
    assert not os.path.isabs(innermost)
    # The separator is "/" on every platform: the consumer matches these
    # against a git checkout, which always spells paths that way.
    assert "\\" not in innermost


def test_accepts_exception_traceback_or_exc_info(project):
    root, service = project
    exc_info = _raise_and_capture(service)
    root = str(root)

    from_tuple = extract_frames(exc_info, root=root)
    from_exception = extract_frames(exc_info[1], root=root)
    from_traceback = extract_frames(exc_info[2], root=root)

    assert from_tuple == from_exception == from_traceback


def test_no_traceback_yields_no_frames():
    assert extract_frames(None) == []
    assert extract_frames((None, None, None)) == []


def test_limit_keeps_the_innermost_frames(project):
    root, service = project
    frames = extract_frames(_raise_and_capture(service), limit=1, root=str(root))

    # The raise site survives truncation; the entry point is the one that
    # repeats across every error of a service.
    assert frames == ["app/service.py:9"]


# ---------------------------------------------------------------------------
# exception_fields
# ---------------------------------------------------------------------------

def test_exception_fields_names_the_type_and_the_raise_site(project):
    root, service = project
    fields = exception_fields(_raise_and_capture(service), root=str(root))

    assert fields["exc_type"] == "RuntimeError"
    assert fields["function"] == "_raise"
    assert fields["frames"][-1] == "app/service.py:9"


def test_exception_fields_carries_the_commit_when_the_env_names_it(project, monkeypatch):
    root, service = project
    monkeypatch.setenv("COMMIT_SHA", "deadbeef")
    fields = exception_fields(_raise_and_capture(service), root=str(root))

    assert fields["commit_sha"] == "deadbeef"


def test_exception_fields_is_empty_without_a_live_exception():
    assert exception_fields((None, None, None)) == {}
