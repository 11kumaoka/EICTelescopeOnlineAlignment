"""Bounded checks for an append-only JSONL reader resuming after a poll."""
import os


def _sample(stream, offset):
    # Check the start as well as the cursor. A replay can truncate and regrow
    # the same inode between polls, and its final records may be identical.
    fd = stream.fileno()
    if offset <= 8192:
        return os.pread(fd, offset, 0)
    return os.pread(fd, 4096, 0) + os.pread(fd, 4096, offset - 4096)


class JournalCheckpoint:
    """Remember only a file stamp and up to 8 KiB of the consumed prefix."""

    def __init__(self, stream, info, offset):
        self.info = info
        self.offset = offset
        self.sample = _sample(stream, offset)

    def restarted(self, stream, info):
        old = self.info
        if info.st_size < old.st_size or (info.st_dev, info.st_ino) != (old.st_dev, old.st_ino):
            return True
        if (info.st_size == old.st_size and
                (info.st_mtime_ns, info.st_ctime_ns) != (old.st_mtime_ns, old.st_ctime_ns)):
            return True
        # An in-place rewrite can preserve both size and timestamps. Validate
        # the same bounded sample on idle polls as we do after an append.
        return _sample(stream, self.offset) != self.sample
