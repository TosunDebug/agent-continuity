"""Canonical local path/file identity; SQLite remains the only authority.

This detects ordinary copies, replacements and moves. Overwriting an old
snapshot into the same inode, or rolling back an entire filesystem, is outside
the supported restore model. No detection or automatic repair is promised.
"""
from __future__ import annotations
import os
from pathlib import Path
import stat
from .errors import ContinuityError

DATABASE_NAME = "ledger.sqlite3"


def canonical_directory(value: str | Path, *, must_exist: bool = True) -> Path:
    try:
        raw = Path(os.path.abspath(os.fspath(value)))
        if os.name == "nt" and str(raw).startswith("\\\\"):
            raise ContinuityError("UNSUPPORTED_PATH")
        for part in (raw, *raw.parents):
            if part.exists() or part.is_symlink():
                info = part.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                    raise ContinuityError("UNSUPPORTED_PATH")
        if must_exist and not raw.exists():
            raise ContinuityError("STORE_NOT_FOUND")
        resolved = raw.resolve(strict=must_exist)
        if must_exist and not resolved.is_dir():
            raise ContinuityError("UNSUPPORTED_PATH")
        return resolved
    except ContinuityError:
        raise
    except (OSError, ValueError, TypeError):
        raise ContinuityError("UNSUPPORTED_PATH") from None


def path_key(directory: Path) -> str:
    return os.path.normcase(os.path.realpath(directory))


def file_identity(path: Path) -> tuple[str, str]:
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & 1024
                or info.st_dev == 0 or info.st_ino == 0):
            raise ContinuityError("UNSUPPORTED_PATH")
        return str(info.st_dev), str(info.st_ino)
    except ContinuityError:
        raise
    except FileNotFoundError:
        raise ContinuityError("STORE_INCONSISTENT") from None
    except OSError:
        raise ContinuityError("STORE_IO") from None


def verify_identity(directory: Path, meta: dict) -> None:
    if (meta["canonical_dir"] != path_key(directory)
            or file_identity(directory / DATABASE_NAME) != (meta["db_device"], meta["db_inode"])):
        raise ContinuityError("STORE_IDENTITY_MISMATCH")
