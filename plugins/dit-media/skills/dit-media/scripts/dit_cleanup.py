"""Preview and remove only a DIT-owned staging tree after archival proof."""
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat

from dit_fs import (checked_lstat, directory_identity, read_json, read_stable_sha256, record_digest,
                    regular_identity, require, scoped_path, stat_identity)
from dit_transfer import (ARCHIVE_RECEIPT_VERSION, MARKER, SHA256, check_video_extension, outside_roots,
                          owned_stage, ownership, receipt_files, recorded_stages, require_final_destinations,
                          stage_root, within_staging)


THUMBNAIL = re.compile(r'SYNOPHOTO_THUMB_(?:XL|M|SM|RAW|L|S|XS)\.jpg')


def header(path, identity, magic):
    with path.open('rb') as stream:
        require(stat_identity(os.fstat(stream.fileno())) == identity and stream.read(len(magic)) == magic,
                f'Unexpected auxiliary file signature: {path}')
    require(regular_identity(path) == identity, f'Auxiliary file changed: {path}')


def known_auxiliary(path, is_directory, approved, parents):
    if len(path.parts) > 1 and '@eaDir' in path.parts:
        split = path.parts.index('@eaDir')
    elif path.parts[0] == '@eaDir':
        split = 0
    else:
        associated = path.with_name(path.name[2:]) if path.name.startswith('._') and len(path.name) > 2 else None
        if not is_directory and associated in approved | parents:
            return b'\x00\x05\x16\x07'
        return None
    parent, tail = PurePosixPath(*path.parts[:split]), path.parts[split + 1:]
    if parent not in parents:
        return None
    if not tail:
        return b'' if is_directory else None
    associated = parent / tail[0]
    if associated.name.startswith('._') and len(associated.name) > 2:
        associated = associated.with_name(associated.name[2:])
    if associated not in approved:
        return None
    if is_directory:
        return b'' if (len(tail) == 1 or tail[1:] == ('@eaDir',) or
                       (len(tail) == 3 and tail[1] == '@eaDir' and THUMBNAIL.fullmatch(tail[2]))) else None
    if len(tail) == 2 and THUMBNAIL.fullmatch(tail[1]):
        return b'\xff\xd8\xff'
    if (tail[-1] == 'SYNOINDEX_MEDIA_INFO' and
            (len(tail) == 2 or (len(tail) == 4 and tail[1] == '@eaDir' and THUMBNAIL.fullmatch(tail[2])))):
        return b''
    return None


def inventory(root, files):
    approved = {PurePosixPath(Path(name).relative_to(root).as_posix()): entry for name, entry in files.items()}
    parents = {parent for path in approved for parent in path.parents}
    device = directory_identity(root)['device']
    found = {}

    def scan_error(error):
        raise error

    for base, directories, names in os.walk(root, onerror=scan_error):
        for name in directories + names:
            path = Path(base, name)
            relative = PurePosixPath(path.relative_to(root).as_posix())
            current = checked_lstat(path)
            kind = 'directory' if stat.S_ISDIR(current.st_mode) else 'file'
            require(current.st_dev == device and (kind == 'directory' or stat.S_ISREG(current.st_mode)),
                    f'Unsupported file or volume in cleanup stage: {path}')
            identity = stat_identity(current) if kind == 'file' else {'device': current.st_dev, 'inode': current.st_ino}
            file = approved.get(relative)
            if relative.as_posix() == MARKER:
                require(kind == 'file', 'Stage ownership marker is not a regular file')
            elif file:
                require(kind == 'file' and identity == file['identity'], f'Owned media changed: {path}')
            elif not (kind == 'directory' and relative in parents):
                magic = known_auxiliary(relative, kind == 'directory', approved.keys(), parents)
                require(magic is not None, f'Unknown cleanup entry: {path}')
                if magic:
                    header(path, identity, magic)
            found[relative.as_posix()] = {'kind': kind, 'identity': identity}
    return found


def check_index(root, path, items, videos, separator, read_csv):
    index = Path(path).resolve(strict=True)
    require(index.is_relative_to(root), 'Archive index must be inside its library root')
    before = regular_identity(index)
    raw = index.read_bytes()
    require(regular_identity(index) == before, 'Archive index changed during readback')
    rows = read_csv(raw)
    primary = {}
    for row in rows:
        if row['路径']:
            require(row['路径'] not in primary, 'Duplicate indexed archive path')
            primary[row['路径']] = row
    indexed, companions, video_companions = set(), set(), {}
    for item in items:
        name = Path(item['archive_path']).relative_to(root).as_posix()
        row = primary.get(name)
        if row:
            require(row['大小'] == str(item['size']) and row['SHA256'].upper() == item['sha256'],
                    f'Archive index proof differs: {name}')
            indexed.add(name)
            links = row['配套'].split(separator) if separator else [row['配套']]
            companions.update(links)
            if Path(item['archive_path']) in videos:
                for link in filter(None, links):
                    video_companions.setdefault(link, set()).add(name)
    for item in items:
        dest = Path(item['archive_path'])
        name = dest.relative_to(root).as_posix()
        require(name in indexed or (dest not in videos and name in companions),
                f'Archive file not present in configured index or exact verified companion link: {name}')
    return video_companions


def checked_archive_root(data):
    require(data.get('kind') == 'dit-archive-receipt' and data.get('version') == ARCHIVE_RECEIPT_VERSION,
            'Archive receipt predates the staging boundary; regenerate its evidence')
    root = Path(data['root'])
    require(root.is_absolute() and root.resolve(strict=True) == root, 'Archive root or volume changed')
    return root, directory_identity(root)


def archive_root(data):
    root, identity = checked_archive_root(data)
    require(identity == data['root_identity'], 'Archive root or volume changed')
    return root


def check_archived_file(root, dest, item, verify_content, *, advance=None):
    if advance:
        advance(0)
    scoped_path(root, dest.relative_to(root).as_posix())
    identity = item['archive_identity']
    require(regular_identity(dest) == identity, f'Archived file changed: {dest}')
    if verify_content and (os.name == 'nt' or not item.get('usable_change_time')):
        require(read_stable_sha256(dest, identity, advance) == item['sha256'], f'Archived file digest changed: {dest}')


def archive_proof(stage, plan, files, archives, read_csv, verify_content=False):
    require(isinstance(archives, list) and archives, 'Specify one or more final archive receipts')
    covered, final_destinations, bound = set(), set(), []
    for spec in archives:
        require('index' in spec, 'Specify the published index path, or null for a library without an index')
        data = read_json(spec['receipt'])
        root = archive_root(data)
        staging_roots = recorded_stages(data)
        accepted, videos = [], set()
        for item in data['files']:
            path = item['path'] if item['path'] in files else item['source']
            if path not in files:
                continue
            require(path not in covered, f'Duplicate archive proof for stage file: {path}')
            expected = files[path]
            original_id = item['identity'] if path == item['path'] else item['source_identity']
            require(within_staging(Path(item['path']), staging_roots) and
                    original_id == expected['identity'] and item['sha256'] == expected['sha256'] and
                    SHA256.fullmatch(item['sha256']), f'Archive digest or intermediate identity differs: {path}')
            dest = Path(item['archive_path'])
            require(dest.is_relative_to(root) and not dest.is_relative_to(stage) and
                    not dest.is_relative_to(Path(plan['source_root'])) and dest not in final_destinations,
                    f'Final archive is outside its library, overlaps a source or is duplicated: {dest}')
            if check_video_extension(dest, expected['source'], expected['path'], item['source'], item['path']):
                videos.add(dest)
            check_archived_file(root, dest, item, verify_content)
            covered.add(path)
            final_destinations.add(dest)
            accepted.append(item)
        require(accepted, 'An archive receipt covers no file from this stage')
        require_final_destinations((Path(item['archive_path']) for item in accepted), staging_roots)
        if spec['index'] is not None:
            check_index(root, spec['index'], accepted, videos, spec.get('separator'), read_csv)
        else:
            require(not videos, 'A video archive requires its published index for cleanup')
        bound.append(record_digest(data))
    require(covered == files.keys(), 'Missing final archive proof for one or more staged files')
    return bound


def stage_receipt(plan, receipt):
    files = receipt_files(receipt)
    require(receipt['transfer'] == ownership(plan) and receipt['target_root'] == plan['target_root'] and
            receipt['target_identity'] == plan['target_identity'] and
            Path(plan['target_root']) in recorded_stages(receipt) and
            files.keys() == {item['path'] for item in plan['files']}, 'Readback receipt does not match the stage plan')
    return files


def build_cleanup(plan, receipt, archives, read_csv):
    root = owned_stage(plan)
    files = stage_receipt(plan, receipt)
    proven = archive_proof(root, plan, files, archives, read_csv)
    inventory_data = inventory(root, files)
    require(owned_stage(plan) == root, 'Stage changed during cleanup preview')
    return {'version': 1, 'kind': 'dit-cleanup-plan', 'transfer_plan': plan, 'receipt': receipt,
            'archives': archives, 'archive_digests': proven, 'entries': inventory_data}


def unlink_owned(path, identity, expected_parent):
    if os.unlink in os.supports_dir_fd and hasattr(os, 'O_NOFOLLOW'):
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parent = os.fstat(fd)
            entry = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            require((parent.st_dev, parent.st_ino) == (expected_parent['device'], expected_parent['inode']) and
                    stat.S_ISREG(entry.st_mode) and stat_identity(entry) == identity,
                    f'Cleanup path changed: {path}')
            os.unlink(path.name, dir_fd=fd)
        finally:
            os.close(fd)
    else:
        require(directory_identity(path.parent) == expected_parent and regular_identity(path) == identity,
                f'Cleanup path changed: {path}')
        path.unlink()


def finalization_state(cleanup, root):
    return {'kind': 'dit-cleanup-finalizing', 'version': 1, 'cleanup_sha256': record_digest(cleanup),
            'stage': str(root), 'root_identity': cleanup['transfer_plan']['target_identity']}


def validate_finalization(path, expected):
    identity = regular_identity(path)
    require(identity['size'] <= 4096 and read_json(path) == expected and regular_identity(path) == identity,
            'Cleanup finalization does not match this preview and stage')


def freeze_finalization(path, expected):
    try:
        stream = path.open('x', encoding='utf-8', newline='\n')
    except FileExistsError:
        validate_finalization(path, expected)
        return
    with stream:
        opened = os.fstat(stream.fileno())
        try:
            json.dump(expected, stream, ensure_ascii=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            identity = regular_identity(path)
            if (identity['device'], identity['inode']) == (opened.st_dev, opened.st_ino):
                stream.close()
                path.unlink()
            raise


def apply_cleanup(cleanup, read_csv, recovery_path):
    require(cleanup.get('kind') == 'dit-cleanup-plan' and cleanup.get('version') == 1, 'Wrong cleanup plan')
    plan = cleanup['transfer_plan']
    root = stage_root(plan)
    recovery_path = outside_roots(recovery_path, Path(plan['source_root']), root)
    files = stage_receipt(plan, cleanup['receipt'])
    finalization = finalization_state(cleanup, root)
    marker = root / MARKER
    if not marker.exists() and not marker.is_symlink():
        require(recovery_path.exists(), 'Stage marker missing with no frozen cleanup finalization')
        validate_finalization(recovery_path, finalization)
        if root.exists() or root.is_symlink():
            require(directory_identity(root) == plan['target_identity'] and not any(root.iterdir()),
                    'Markerless stage is no longer the frozen empty root')
            require(archive_proof(root, plan, files, cleanup['archives'], read_csv, verify_content=True) ==
                    cleanup['archive_digests'], 'Final archive evidence changed since preview')
            root.rmdir()
        require(not root.exists() and not root.is_symlink(), 'Stage still exists after finalization')
        return {'removed_files': 0, 'removed_bytes': 0, 'stage_removed': True}
    require(owned_stage(plan) == root, 'Stage changed before cleanup')
    found = inventory(root, files)
    expected = cleanup['entries']
    require(all(expected.get(path) == item for path, item in found.items()), 'Stage content changed after cleanup preview')
    require(archive_proof(root, plan, files, cleanup['archives'], read_csv, verify_content=True) ==
            cleanup['archive_digests'], 'Final archive evidence changed since preview')
    require(owned_stage(plan) == root, 'Stage changed before cleanup')
    released = removed = 0
    for name, entry in found.items():
        if entry['kind'] != 'file' or name == MARKER:
            continue
        path = scoped_path(root, name)
        if str(path) in files and (os.name == 'nt' or not cleanup['receipt'].get('usable_change_time')):
            require(read_stable_sha256(path, entry['identity']) == files[str(path)]['sha256'], 'Staged file digest changed')
        parent = expected.get(PurePosixPath(name).parent.as_posix(), {'identity': plan['target_identity']})
        unlink_owned(path, entry['identity'], parent['identity'])
        released += entry['identity']['size']
        removed += 1
    directories = [name for name, entry in found.items() if entry['kind'] == 'directory']
    for name in sorted(directories, key=lambda value: len(PurePosixPath(value).parts), reverse=True):
        directory = scoped_path(root, name)
        require(directory_identity(directory) == expected[name]['identity'], 'Owned directory changed before cleanup')
        directory.rmdir()
    require(owned_stage(plan) == root and {item.name for item in root.iterdir()} == {MARKER},
            'Stage contains unknown entries after cleanup')
    freeze_finalization(recovery_path, finalization)
    unlink_owned(marker, found[MARKER]['identity'], plan['target_identity'])
    root.rmdir()
    require(not root.exists() and not root.is_symlink(), 'Stage still exists after cleanup')
    return {'removed_files': removed, 'removed_bytes': released, 'stage_removed': True}
