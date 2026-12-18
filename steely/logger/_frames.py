"""
frame extraction — turn a live traceback into the ``"path/file.py:123"`` list
that a reader of the REPOSITORY can act on.

The consumer is the backoffice alert hub: it receives these frames as
structured metadata next to the log line and hands them to whoever has to fix
the bug — a person opening the file, or an agent that clones the repository
into a container. Neither of them has the running container's filesystem, so
an absolute path like ``/app/api/routes/users.py`` is a dead end and a frame
from ``site-packages`` points at a dependency that is almost never the cause.

Hence the two rules enforced here: only the application's own frames, and the
path relative to the project root, which is what matches a checkout.
"""

import os
import sys
import sysconfig
import traceback

__all__ = ["MAX_FRAMES", "project_root", "extract_frames", "exception_fields"]

MAX_FRAMES = 20
"""Upper bound on the frames reported. A recursion blowup prints thousands."""

# Environment variables an application may already export with the revision
# that is running. Read in order; the first non-empty one wins.
_COMMIT_ENV = ("STEELY_COMMIT_SHA", "COMMIT_SHA", "GIT_COMMIT", "GIT_SHA", "SOURCE_COMMIT")

# Path fragments that mean "this frame is not ours". ``<frozen ...>`` and
# ``<string>`` are the importlib bootstrap and exec'd code, which have no file
# to open at all.
_VENDOR_FRAGMENTS = ("site-packages", "dist-packages", "<frozen", "<string>", "<stdin>")

_vendor_prefixes_cache = None


def _vendor_prefixes():
    """Absolute directories whose frames are never application code.

    The stdlib and the install roots are read from ``sysconfig`` rather than
    guessed from the path, because a virtualenv, a system install and a Docker
    image put them in three different places.
    """
    global _vendor_prefixes_cache
    if _vendor_prefixes_cache is not None:
        return _vendor_prefixes_cache

    prefixes = []
    for name in ("stdlib", "platstdlib", "purelib", "platlib"):
        try:
            path = sysconfig.get_path(name)
        except (KeyError, OSError):
            path = None
        if path:
            prefixes.append(os.path.normcase(os.path.abspath(path)))

    # Steely's own package: a frame of the logger or of the @log decorator is
    # the reporter, never the bug.
    prefixes.append(os.path.normcase(os.path.abspath(os.path.dirname(os.path.dirname(__file__)))))

    _vendor_prefixes_cache = tuple(dict.fromkeys(prefixes))
    return _vendor_prefixes_cache


def project_root() -> str:
    """The directory the reported paths are relative to.

    ``STEELY_PROJECT_ROOT`` when the application sets it — a container whose
    working directory is not the source root needs to say so — otherwise the
    process's working directory, which is the source root in every normal
    layout.
    """
    root = os.environ.get("STEELY_PROJECT_ROOT")
    if root:
        return os.path.abspath(root)
    try:
        return os.getcwd()
    except OSError:
        return os.sep


def _is_ours(filename: str) -> bool:
    if not filename:
        return False
    for fragment in _VENDOR_FRAGMENTS:
        if fragment in filename:
            return False
    absolute = os.path.normcase(os.path.abspath(filename))
    for prefix in _vendor_prefixes():
        if absolute == prefix or absolute.startswith(prefix + os.sep):
            return False
    return True


def _relative(filename: str, root: str) -> str:
    """``/app/api/routes/users.py`` -> ``api/routes/users.py``.

    A file outside the root keeps the path it has: a wrong-looking absolute
    path still names the file, while a mangled relative one names nothing.
    """
    try:
        relative = os.path.relpath(os.path.abspath(filename), root)
    except (ValueError, OSError):
        # Different drives on Windows, or a cwd that no longer exists.
        return filename.replace("\\", "/")
    if relative.startswith(os.pardir) or os.path.isabs(relative):
        return filename.replace("\\", "/")
    return relative.replace("\\", "/")


def extract_frames(tb, limit: int = MAX_FRAMES, root: str = None) -> list:
    """Extract ``["api/routes/users.py:88", ...]`` from a traceback.

    Parameters
    ----------
    tb : traceback or BaseException or tuple, optional
        A traceback object, an exception, or an ``exc_info`` triple.
    limit : int, optional
        Maximum number of frames kept. Default :data:`MAX_FRAMES`.
    root : str, optional
        Project root the paths are made relative to. Default
        :func:`project_root`.

    Returns
    -------
    list of str
        Outermost frame first, innermost last — the order CPython prints and
        the order the hub already stores. When more frames exist than *limit*
        allows, the innermost ones are kept: the entry point repeats across
        every error of a service, the raise site does not.

        An empty list when the traceback has no application frame, which is
        honest: a stack entirely inside a dependency gives the reader nothing
        to open in the repository.
    """
    if isinstance(tb, tuple):
        tb = tb[2] if len(tb) > 2 else None
    elif isinstance(tb, BaseException):
        tb = tb.__traceback__
    if tb is None:
        return []

    if root is None:
        root = project_root()

    frames = []
    for entry in traceback.extract_tb(tb):
        if not _is_ours(entry.filename):
            continue
        frames.append("%s:%d" % (_relative(entry.filename, root), entry.lineno or 0))

    if limit and len(frames) > limit:
        frames = frames[-limit:]
    return frames


def exception_fields(exc_info=None, limit: int = MAX_FRAMES, root: str = None) -> dict:
    """The structured fields that travel alongside the log line.

    Returns an empty dict when there is no live exception, so a caller can
    attach the result unconditionally.

    Keys
    ----
    frames : list of str
        See :func:`extract_frames`.
    exc_type : str
        Exception class name.
    function : str
        Function of the innermost application frame — the raise site.
    commit_sha : str
        Revision the process is running, when the environment names it.
    """
    if exc_info is None:
        exc_info = sys.exc_info()
    elif isinstance(exc_info, BaseException):
        exc_info = (type(exc_info), exc_info, exc_info.__traceback__)
    if not exc_info or exc_info[0] is None:
        return {}

    tb = exc_info[2] if len(exc_info) > 2 else None
    if root is None:
        root = project_root()

    fields = {"exc_type": getattr(exc_info[0], "__name__", str(exc_info[0]))}

    frames = extract_frames(tb, limit=limit, root=root)
    if frames:
        fields["frames"] = frames

    if tb is not None:
        for entry in reversed(traceback.extract_tb(tb)):
            if _is_ours(entry.filename):
                fields["function"] = entry.name
                break

    for name in _COMMIT_ENV:
        value = os.environ.get(name)
        if value:
            fields["commit_sha"] = value.strip()
            break

    return fields
