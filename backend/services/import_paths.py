"""Path containment for member-supplied import directories."""

import os
from pathlib import Path

from core.config import settings


def internal_data_dirs() -> set[tuple[int, int]]:
    """Return the (st_dev, st_ino) of every internal data root that exists.

    A host may bind-mount the data root a second time below ``/mnt``. realpath
    does not see through a bind mount, but both names share one inode.
    """
    found = set()
    for root in (
        settings.data_gallery_path,
        settings.data_cas_path,
        settings.data_thumbs_path,
        settings.data_library_path,
        settings.data_avatars_path,
        settings.data_training_path,
        settings.data_backups_path,
    ):
        try:
            st = os.stat(root)
        except OSError:
            continue
        found.add((st.st_dev, st.st_ino))
    return found


def is_internal_data_dir(path: str, internal: set[tuple[int, int]]) -> bool:
    """Return True if `path` is, or lies below, one of the `internal` directories."""
    for candidate in (Path(path), *Path(path).parents):
        try:
            st = os.stat(candidate)
        except OSError:
            continue
        if (st.st_dev, st.st_ino) in internal:
            return True
    return False


def resolve_import_dir(root_dir: str, path: str, internal: set[tuple[int, int]]) -> str:
    """Resolve `path` and return it, or raise ValueError if it is not importable.

    It must stay inside `root_dir` after symlinks are followed, and must not be
    an internal data directory: those hold every user's media.
    """
    real_root = os.path.realpath(root_dir)
    real_path = os.path.realpath(os.path.join(real_root, path))
    if real_path != real_root and not real_path.startswith(real_root.rstrip(os.sep) + os.sep):
        raise ValueError("path is outside root_dir")
    if is_internal_data_dir(real_path, internal):
        raise ValueError("path is an internal data directory")
    return real_path
