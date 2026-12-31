"""Shared macOS file checks for photo operations."""
from contextlib import contextmanager, ExitStack
import ctypes
import errno
import hashlib
import json
import os
import stat

BLOCK = 1024 * 1024


def signature(info):
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def exclusive(fd, source, target, *, target_fd=None):
    # Darwin RENAME_EXCL, anchored to open directories.
    rename = ctypes.CDLL(None, use_errno=True).renameatx_np
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(fd, os.fsencode(source), fd if target_fd is None else target_fd, os.fsencode(target), 0x00000004):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


@contextmanager
def directory(root, parts, device):
    with ExitStack() as stack:
        parent = None
        for name in (root, *parts):
            parent = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
            require(os.fstat(parent).st_dev == device, "Directory changed volumes")
        yield parent


def file_info(fd, name, device):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_dev == device and info.st_nlink == 1,
                "Expected one regular, unlinked file")
        digest = hashlib.sha256()
        size = 0
        for chunk in iter(lambda: stream.read(BLOCK), b""):
            size += len(chunk)
            digest.update(chunk)
        sig = signature(info)
        require(size == info.st_size and sig == signature(os.fstat(stream.fileno()))
                and sig == signature(os.stat(name, dir_fd=fd, follow_symlinks=False)),
                "File changed while hashing")
        return list(sig), digest.hexdigest()


def require_absent(fd, name):
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise FileExistsError(errno.EEXIST, "Destination already exists", name)
