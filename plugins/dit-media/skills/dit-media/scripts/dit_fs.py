"""Shared path, identity and small-record helpers for DIT bookkeeping."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save_json(path, data):
    with Path(path).open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def record_digest(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def relative_parts(value):
    require(isinstance(value, str) and value, 'Empty relative path')
    parts = value.split('/')
    require(not PurePosixPath(value).is_absolute() and
            all(p not in ('', '.', '..') and not p.endswith((' ', '.')) for p in parts)
            and not any(c in value for c in '\\:*?"<>|\r\n\0'),
            f'Unsafe or noncanonical relative path: {value}')
    return parts


def checked_lstat(path):
    entry = Path(path).lstat()
    require(not stat.S_ISLNK(entry.st_mode) and not (getattr(entry, 'st_file_attributes', 0) & 1024),
            f'Link or reparse point is not supported: {path}')
    return entry


def directory_identity(path):
    entry = checked_lstat(path)
    require(stat.S_ISDIR(entry.st_mode) and entry.st_ino != 0, f'Cannot identify directory: {path}')
    return {'device': entry.st_dev, 'inode': entry.st_ino}


def stat_identity(entry):
    return {'device': entry.st_dev, 'inode': entry.st_ino, 'size': entry.st_size,
            'mtime_ns': entry.st_mtime_ns, 'ctime_ns': entry.st_ctime_ns}


def regular_identity(path):
    entry = checked_lstat(path)
    require(stat.S_ISREG(entry.st_mode) and entry.st_ino != 0, f'Cannot identify regular file: {path}')
    return stat_identity(entry)


def scoped_path(root, relative):
    parts = relative_parts(relative)
    current = Path(root)
    device = directory_identity(current)['device']
    for component in parts[:-1]:
        current /= component
        require(directory_identity(current)['device'] == device, f'Path crosses a volume: {current}')
    return current / parts[-1]


def read_stable_sha256(path, expected, advance=None):
    """Read one bounded stream and bind its bytes to the opened path's identity."""
    require(regular_identity(path) == expected, f'File changed before SHA-256: {path}')
    hasher = hashlib.sha256()
    read_bytes = 0
    with Path(path).open('rb') as stream:
        require(stat_identity(os.fstat(stream.fileno())) == expected, f'File replaced at open: {path}')
        while block := stream.read(1024 * 1024):
            hasher.update(block)
            read_bytes += len(block)
            if advance:
                advance(len(block))
        require(stat_identity(os.fstat(stream.fileno())) == expected and read_bytes == expected['size'],
                f'File changed during SHA-256: {path}')
    require(regular_identity(path) == expected, f'Path changed during SHA-256: {path}')
    return hasher.hexdigest().upper()
