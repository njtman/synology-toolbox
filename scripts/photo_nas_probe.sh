#!/bin/sh
# One manual DSM task as the home owner. Only generated disposable files.
set -eu
umask 077
python3 -I -S -B - <<'PY'
import ctypes
import errno
import json
import os
import pwd
import sys

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def backend():
    libc = ctypes.CDLL(None, use_errno=True)
    args = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    if hasattr(libc, "renameat2"):
        fn = libc.renameat2
        fn.argtypes = args
        fn.restype = ctypes.c_int
        return "renameat2", fn
    # Older x86-64 libc may lack the wrapper. Same Linux syscall and flag.
    require(os.uname().machine == "x86_64" and ctypes.sizeof(ctypes.c_void_p) == 8,
            "No supported renameat2 binding")
    call = libc.syscall
    call.argtypes = [ctypes.c_long] + args
    call.restype = ctypes.c_long
    return "renameat2_x86_64", lambda *a: call(316, *a)

def check(fd, fn):
    def rename(a, b):
        if fn(fd, a, fd, b, 1) != 0:  # RENAME_NOREPLACE
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))

    def read(name):
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                               dir_fd=fd), "rb") as f:
            s = os.fstat(f.fileno())
            return s.st_dev, s.st_ino, s.st_mtime_ns, f.read(65)

    a, b, c = b"source", b"occupied", b"renamed"
    for name in (a, b):
        with os.fdopen(os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                               0o600, dir_fd=fd), "wb") as f:
            f.write(os.urandom(64))
    first, second = read(a), read(b)
    print("Checking collision refusal", flush=True)
    try:
        rename(a, b)
    except OSError as exc:
        if exc.errno != errno.EEXIST:
            raise
    else:
        raise RuntimeError("Occupied test destination was replaced")
    require((read(a), read(b)) == (first, second), "Collision changed a file")
    for start, end, stage in [(a, c, "rename"), (c, a, "rollback")]:
        print("Checking " + stage, flush=True)
        rename(start, end)
        require(set(os.listdir(fd)) == {end.decode(), "occupied"}
                and read(end) == first and read(b) == second, stage + " verification failed")

def main():
    require(sys.platform == "linux" and os.geteuid() != 0, "Use a non-root Linux account")
    name, fn = backend()
    home = os.path.realpath(pwd.getpwuid(os.geteuid()).pw_dir)
    require(home != "/" and os.path.isabs(home) and os.path.basename(home).lower() != "photos",
            "Expected a personal home")
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    parent = os.open(home, flags)
    folder = "SynologyNativeTest-" + os.urandom(8).hex()
    os.mkdir(folder, 0o700, dir_fd=parent)
    fd = os.open(folder, flags, dir_fd=parent)
    os.close(parent)
    print("Disposable home folder created", flush=True)
    result = {"backend": name, "passed": False}
    try:
        check(fd, fn)
        result["passed"] = True
    except (OSError, RuntimeError) as exc:
        result["error"] = str(exc)
    with os.fdopen(os.open("result.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                           0o600, dir_fd=fd), "w") as out:
        json.dump(result, out)
    os.close(fd)
    print(json.dumps(result))
    return 0 if result["passed"] else 1

sys.exit(main())
PY
