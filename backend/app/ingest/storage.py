import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from backend.app.ingest.contracts import MAX_BYTES, InputError, digest

DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW
READ_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def read_descriptor(fd: int) -> bytes:
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise InputError("INPUT_NOT_REGULAR")
        content = stream.read(MAX_BYTES + 1)
    if not 0 < len(content) <= MAX_BYTES:
        raise InputError("INPUT_SIZE")
    return content


def read_file(path: Path) -> bytes:
    return read_descriptor(os.open(path, READ_FILE))


class RawStore:
    def __init__(self, root: Path) -> None:
        self.root = root.absolute()

    @contextmanager
    def directory(self) -> Iterator[int]:
        fd = os.open(self.root.anchor, DIRECTORY)
        try:
            for part in self.root.parts[1:]:
                if part == "..":
                    raise InputError("STORAGE_PATH")
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def get(self, key: str) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise InputError("STORAGE_KEY")
        with self.directory() as fd:
            content = read_descriptor(os.open(key, READ_FILE, dir_fd=fd))
        if digest(content) != key:
            raise InputError("RAW_HASH_MISMATCH")
        return content

    def put(self, content: bytes) -> str:
        if not 0 < len(content) <= MAX_BYTES:
            raise InputError("INPUT_SIZE")
        key = digest(content)
        with self.directory() as fd:
            temporary = f".incoming-{uuid4().hex}"
            try:
                descriptor = os.open(
                    temporary,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o400,
                    dir_fd=fd,
                )
                with os.fdopen(descriptor, "wb") as output:
                    output.write(content)
                    output.flush()
                    os.fsync(output.fileno())
                try:
                    os.link(temporary, key, src_dir_fd=fd, dst_dir_fd=fd)
                except FileExistsError:
                    pass
            finally:
                try:
                    os.unlink(temporary, dir_fd=fd)
                except FileNotFoundError:
                    pass
            os.fsync(fd)
        self.get(key)
        return key
