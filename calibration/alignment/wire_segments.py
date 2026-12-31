"""Follow the EICrecon MXTF journal on TF boundaries, keeping logical byte offsets.

One writer closes a JSONL file before publishing its exclusive logical end in
sealed.u64 (one little-endian uint64 per segment). A single coordinator can then
retire that file, but only up to its contiguous verified output frontier. The
small index survives release so later intervals never depend on older payloads.
"""
import json
from pathlib import Path
import struct


DEFAULT_WIRE_SEGMENT_TFS = 1024
_END = struct.Struct("<Q")


def _part(root, index):
    return root / f"{index:012d}.jsonl"


def _offset(root, index):
    if index == 0:
        return 0
    with (root/"sealed.u64").open("rb") as stream:
        stream.seek((index-1)*_END.size)
        data = stream.read(_END.size)
    if len(data) != _END.size:
        raise ValueError(f"Missing MXTF segment boundary {index}")
    return _END.unpack(data)[0]


def _publish(path, record):
    temp = path.with_suffix(".tmp")
    with temp.open("x") as output:
        json.dump(record, output)
    temp.replace(path)


def wire_directory(run, config):
    """Old captures explicitly fall back to the Builder. Never mix the two sources."""
    return run/("received" if "wire_segment_tfs" in config or config.get("input_mode") == "direct-mxtf"
                else "builder")


class WireSource:
    """One open file per reader, with the byte origin of its current part."""

    def __init__(self, directory):
        self.directory = directory
        self.root = directory/"wire"
        self.limit = None
        manifest = self.root/"manifest.json"
        if manifest.is_file():
            self.limit = json.loads(manifest.read_bytes())["segment_tfs"]
            if type(self.limit) is not int or self.limit <= 0 or (directory/"wire.jsonl").exists():
                raise ValueError("Invalid or ambiguous MXTF journal")
        elif not (directory/"wire.jsonl").is_file():
            raise FileNotFoundError("Missing MXTF wire journal")
        self.stream = self.index = None

    def select(self, tf):
        index = tf//self.limit if self.limit else 0
        if index != self.index:
            self.close()
            self.base = _offset(self.root, index)
            path = _part(self.root, index) if self.limit else self.directory/"wire.jsonl"
            self.stream = path.open("rb")
            self.index = index
        return self.stream, self.base

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = self.index = None

    def blocks(self, row):
        """Bound reads by the original interval even if the last file is growing."""
        pos, end = row["byte_start"], row["byte_end"]
        tf = row.get("first_tf", 0)
        stream, base = self.select(tf)
        stream.seek(pos-base)
        while pos < end:
            block = stream.read(min(end-pos, 1024**2))
            if block:
                pos += len(block)
                yield block
                continue
            if not self.limit or (self.index+1)*self.limit > row["last_tf"]:
                raise ValueError("Short MXTF slice")
            stream, base = self.select((self.index+1)*self.limit)
            if pos != base:
                raise ValueError("Discontinuous MXTF slice")


class WireBuffer:
    """Single coordinator. Observing or releasing a legacy journal never mutates it."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.root = self.directory/"wire"
        self.cursor = self.root/"released.json"
        self.first = 0
        if self.cursor.is_file():
            self.first = json.loads(self.cursor.read_bytes())["segments"]
            if type(self.first) is not int or self.first < 0:
                raise ValueError("Invalid MXTF release cursor")
        self.released = _offset(self.root, self.first)

    def _sealed(self):
        # Ignore a partially appended index entry.
        return (self.root/"sealed.u64").stat().st_size // _END.size

    def snapshot(self):
        if not (self.root/"manifest.json").is_file():
            path = self.directory/"wire.jsonl"
            size = path.stat().st_size if path.is_file() else 0
            return dict(retention="retained", buffered_bytes=size, released_bytes=0)
        sealed = self._sealed()
        total = _offset(self.root, sealed)
        try:
            total += _part(self.root, sealed).stat().st_size
        except FileNotFoundError:
            pass  # Between parts or at EOS.
        if total < self.released:
            raise ValueError("Truncated MXTF segment index")
        return dict(retention="segmented", buffered_bytes=total-self.released,
                    released_bytes=self.released)

    def release_through(self, byte_end):
        if not (self.root/"manifest.json").is_file():
            return
        if (self.root.is_symlink() or self.directory.is_symlink()
                or (self.directory/"wire.jsonl").exists() or type(byte_end) is not int):
            raise ValueError("Unsafe MXTF release")
        start = self.first
        try:
            for index in range(start, self._sealed()):
                stop = _offset(self.root, index+1)
                if stop > byte_end:
                    break
                path = _part(self.root, index)
                if (stop <= self.released or path.is_symlink() or not path.is_file()
                        or path.stat().st_size != stop-self.released):
                    raise ValueError(f"Invalid sealed MXTF segment {index}")
                path.unlink()
                self.released = stop
                self.first = index+1
        finally:
            if self.first != start:
                _publish(self.cursor, dict(segments=self.first))
