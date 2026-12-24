"""Private, user-owned paths outside Git on Linux. No implicit permission fixes."""
import os
from pathlib import Path
import stat


def external(path):
    path = Path(path).expanduser().absolute()
    for part in (path, *path.parents):
        if (part.name in {".git", ".."} or part.is_symlink() or os.path.lexists(part / ".git")
                or ((part / "HEAD").exists() and (part / "objects").is_dir())):
            raise ValueError("An external path without links is required")
    return path


def directory(path, *, create=True):
    path = external(path)
    if path == path.parent or path == Path.home():
        raise ValueError("Choose a dedicated data directory")
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    s = path.lstat()
    if (s.st_uid != os.getuid() or not stat.S_ISDIR(s.st_mode)
            or stat.S_IMODE(s.st_mode) != 0o700):
        raise PermissionError("Data directories must be private (0700)")
    return path


def private(path, *, required=False):
    path = external(path)
    if required or os.path.lexists(path):
        s = path.lstat()
        if (s.st_uid != os.getuid() or not stat.S_ISREG(s.st_mode)
                or s.st_nlink != 1 or stat.S_IMODE(s.st_mode) != 0o600):
            raise PermissionError("Data files must be private (0600)")
    return path


def database(path, *, create=True):
    path = external(path)
    directory(path.parent, create=create)
    for suffix in ("-wal", "-shm", "-journal"):
        private(str(path) + suffix)
    if create and not os.path.lexists(path):
        path.touch(mode=0o600, exist_ok=False)
    return private(path, required=True)
