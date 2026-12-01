"""Create an immutable source snapshot from a ZIP or a staged read-only directory."""
import io
import os
import stat
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .config import MAX_ARCHIVE, MAX_EXPANDED
from .discovery import unpack


def regular(info):
    return not (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def staged_files(root):
    def failed(exc):
        raise ValueError("Could not read the mapped source folder.") from exc

    count = total = 0
    for directory, subdirs, filenames in os.walk(root, followlinks=False, onerror=failed):
        subdirs.sort()
        for name in subdirs:
            if not regular((Path(directory) / name).lstat()):
                raise ValueError("Mapped sources cannot contain symbolic links or reparse points.")
        for name in sorted(filenames):
            path = Path(directory) / name
            before = path.lstat()
            if not regular(before) or not stat.S_ISREG(before.st_mode):
                raise ValueError("Mapped sources must contain only regular files and directories.")
            count += 1
            total += before.st_size
            if count > 4000 or total > MAX_EXPANDED:
                raise ValueError("Mapped source exceeds the file or expanded-size limit.")
            with path.open("rb") as source:
                opened = os.fstat(source.fileno())
                if not os.path.samestat(before, opened):
                    raise ValueError("A mapped source file changed during snapshotting.")
                content = source.read(before.st_size + 1)
                after = os.fstat(source.fileno())
            if len(content) != before.st_size or after.st_mtime_ns != before.st_mtime_ns:
                raise ValueError("A mapped source file changed during snapshotting.")
            yield path.relative_to(root).as_posix(), content


def snapshot(source):
    source = Path(source).expanduser().absolute()
    info = source.lstat()
    if not regular(info):
        raise ValueError("Select the actual mapped folder or ZIP path.")
    if stat.S_ISDIR(info.st_mode):
        memory = io.BytesIO()
        with ZipFile(memory, "w", compression=ZIP_DEFLATED) as archive:
            for relative, content in staged_files(source):
                archive.writestr(ZipInfo(relative), content, compress_type=ZIP_DEFLATED)
                if memory.tell() > MAX_ARCHIVE:
                    raise ValueError("Mapped source exceeds the snapshot size limit.")
        data, origin = memory.getvalue(), "mapped folder"
    elif stat.S_ISREG(info.st_mode) and source.suffix.lower() == ".zip":
        with source.open("rb") as stream:
            data = stream.read(MAX_ARCHIVE + 1)
        origin = "zip"
    else:
        raise ValueError("Select a source folder or a .zip file.")
    unpack(data)
    return source.name, data, origin

