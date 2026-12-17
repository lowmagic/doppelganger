import errno
import fcntl
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from doppelganger.models import ConfigError, LockError


@contextmanager
def run_lock(path: Path) -> Iterator[None]:
    # Keep the inode in place so contenders always lock the same file.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError as error:
        raise ConfigError(f"cannot open run lock {str(path)!r}: {error.strerror}") from None
    try:
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ConfigError(f"run lock {str(path)!r} must be a regular file")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EAGAIN, errno.EACCES):
                raise LockError(f"another mirrorctl run holds {str(path)!r}") from None
            raise ConfigError(f"cannot acquire run lock {str(path)!r}: {error.strerror}") from None
        yield
    finally:
        os.close(fd)
