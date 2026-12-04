"""File helpers: bounded reads of input files, bounded JSON numbers and atomic text-file writes."""

from __future__ import annotations

import json
import os
import stat
import tempfile

from .geo import RouteError

MAX_INPUT_BYTES = 50 * 1024 * 1024
# Longer numbers in a JSON file are refused. Converting a huge integer takes
# time that grows with the square of its length on Python 3.9 and 3.10, and
# 3.11+ refuses one over 4,300 digits; this limit makes every version agree.
MAX_JSON_NUMBER_CHARS = 1000


def _bounded(convert):
    def parse(text: str):
        if len(text) > MAX_JSON_NUMBER_CHARS:
            raise ValueError(f"a number is longer than {MAX_JSON_NUMBER_CHARS:,} characters")
        return convert(text)

    return parse


def load_json(text: str, **hooks):
    """``json.loads`` that refuses numbers longer than ``MAX_JSON_NUMBER_CHARS`` with ValueError."""
    return json.loads(text, parse_int=_bounded(int), parse_float=_bounded(float), **hooks)


def read_input_bytes(path: str, limit: int = MAX_INPUT_BYTES) -> bytes:
    """Read a regular file of at most ``limit`` bytes, raising RouteError otherwise.

    Devices, pipes and folders are refused before they are opened, so a path
    such as ``/dev/zero`` or a named pipe cannot hang the tool or fill memory.
    The read itself is bounded too, in case the file grows while it is read.
    """
    try:
        info = os.stat(path)
    except OSError as exc:
        raise RouteError(f"cannot read {path}: {exc.strerror or exc}") from None
    if not stat.S_ISREG(info.st_mode):
        raise RouteError(f"cannot read {path}: not a regular file")
    if info.st_size > limit:
        raise RouteError(f"{path} is {info.st_size // (1024 * 1024)} MB; the limit is {limit // (1024 * 1024)} MB")
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit + 1)
    except OSError as exc:
        raise RouteError(f"cannot read {path}: {exc.strerror or exc}") from None
    if len(data) > limit:
        raise RouteError(f"{path} is larger than the {limit // (1024 * 1024)} MB limit")
    return data


def _default_mode() -> int:
    """The mode a normal new file would get (0o666 minus the umask)."""
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


def atomic_write_text(path: str, text: str) -> None:
    """Write ``text`` to ``path`` so readers never see a half-written file.

    Raises OSError if the folder is missing or not writable; the temporary
    file is removed on any failure.
    """
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".part", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, _default_mode())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_new_text(path: str, text: str) -> None:
    """Write ``text`` to ``path``, which must not exist yet.

    The name is claimed with O_EXCL, so a file or link that appears there in
    the meantime is never overwritten or followed: the call fails with
    FileExistsError instead. A half-written file is removed on any failure.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o666)  # the umask applies, as for any new file
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
