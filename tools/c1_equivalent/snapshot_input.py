"""Bounded UTF-8 snapshot inputs for the isolated OpenCode diagnostic."""

import os
import re
import stat
from contextlib import ExitStack
from pathlib import Path

MAX_FILE_BYTES = 1024  # MCP stdio read limit
MAX_TOTAL_BYTES = 4096  # MCP stdio per-session read limit
MAX_ENTRIES = 32
MAX_DEPTH = 6
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")


def checked_path(value):
    if not isinstance(value, str):
        raise ValueError("snapshot_relative_path_invalid")
    parts = value.split("/")
    if not 1 <= len(parts) <= MAX_DEPTH or not all(_SEGMENT.fullmatch(p) for p in parts):
        raise ValueError("snapshot_relative_path_invalid")
    return parts


def worker_input(files, target):
    checked_path(target)
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_ENTRIES or target not in files:
        raise ValueError("snapshot_files_or_target_invalid")
    total = 0
    entries = set(files)
    for path, content in files.items():
        parts = checked_path(path)
        for end in range(1, len(parts)):
            parent = "/".join(parts[:end])
            if parent in files:
                raise ValueError("snapshot_file_directory_conflict")
            entries.add(parent)
        if not isinstance(content, str):
            raise ValueError("snapshot_content_not_text")
        size = len(content.encode("utf-8"))
        if size > MAX_FILE_BYTES:
            raise ValueError("snapshot_file_size_exceeded")
        total += size
    if total > MAX_TOTAL_BYTES or len(entries) > MAX_ENTRIES:
        raise ValueError("snapshot_tree_limit_exceeded")
    return {"files": files, "target": target}


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def capture(directory):
    """Read without following any symlinks. Return bytes as text and tree identity."""
    path = Path(directory).absolute()
    if path == Path("/") or ".." in path.parts or path.anchor != "/":
        raise ValueError("snapshot_directory_invalid")
    files, identities = {}, {}
    total = 0

    def verify(fd, before, name, parent):
        if (before != _identity(os.fstat(fd))
                or before != _identity(os.stat(name, dir_fd=parent, follow_symlinks=False))):
            raise ValueError("snapshot_entry_changed_during_capture")

    def walk(fd, prefix):
        nonlocal total
        with os.scandir(fd) as entries:
            for entry in entries:
                name = entry.name
                rel = prefix + name
                checked_path(rel)
                if len(identities) > MAX_ENTRIES:
                    raise ValueError("snapshot_entry_count_exceeded")
                info = entry.stat(follow_symlinks=False)
                before = identities[rel] = _identity(info)
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(name, DIR_FLAGS, dir_fd=fd)
                    try:
                        if before != _identity(os.fstat(child)):
                            raise ValueError("snapshot_entry_changed_during_capture")
                        walk(child, rel + "/")
                        verify(child, before, name, fd)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    if info.st_size > MAX_FILE_BYTES or total + info.st_size > MAX_TOTAL_BYTES:
                        raise ValueError("snapshot_tree_size_exceeded")
                    child = os.open(name, FILE_FLAGS, dir_fd=fd)
                    with os.fdopen(child, "rb") as stream:
                        if before != _identity(os.fstat(child)):
                            raise ValueError("snapshot_entry_changed_during_capture")
                        data = stream.read(MAX_FILE_BYTES + 1)
                        verify(child, before, name, fd)
                    if len(data) != info.st_size:
                        raise ValueError("snapshot_entry_changed_during_capture")
                    files[rel] = data.decode("utf-8")
                    total += len(data)
                else:
                    raise ValueError("snapshot_symlink_hardlink_or_special_file")

    with ExitStack() as stack:
        fd = os.open("/", DIR_FLAGS)
        stack.callback(os.close, fd)
        for name in path.parts[1:]:
            parent, fd = fd, os.open(name, DIR_FLAGS, dir_fd=fd)
            stack.callback(os.close, fd)
        before = identities["."] = _identity(os.fstat(fd))
        walk(fd, "")
        verify(fd, before, name, parent)
    return files, identities
