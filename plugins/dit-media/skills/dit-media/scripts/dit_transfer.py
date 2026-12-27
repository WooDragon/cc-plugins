"""Freeze an exact copy batch, check progress, and create readback receipts."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unicodedata
from uuid import uuid4

from dit_fs import (checked_lstat, directory_identity, read_json, read_stable_sha256, record_digest,
                    regular_identity, relative_parts, require)
from photo_selection import SELECTION_VERSION, VIDEO_SUFFIXES


MARKER = '.dit-stage.json'
READBACK = 'dit-transfer-readback'
ARCHIVE_RECEIPT_VERSION = 2
SHA256 = re.compile(r'[A-Fa-f0-9]{64}')


def check_video_extension(destination, *sources):
    """Preserve a known source video extension and identify destinations needing an index."""
    suffix = Path(destination).suffix.casefold()
    for source in sources:
        if source:
            original = Path(source).suffix.casefold()
            require(original not in VIDEO_SUFFIXES or suffix == original,
                    f'Video relocation must keep the {original} extension: {destination}')
    return suffix in VIDEO_SUFFIXES


def paths_in(root, names, missing_ok=False):
    """Check each distinct parent once, while retaining exact portable path spelling."""
    device = directory_identity(root)['device']
    parents = {root: True}
    paths = {}
    for name in names:
        parts = relative_parts(name)
        parent = root
        for part in parts[:-1]:
            path = parent / part
            if path not in parents:
                try:
                    parents[path] = parents[parent] and directory_identity(path)['device'] == device
                except FileNotFoundError:
                    if not missing_ok:
                        raise
                    parents[path] = False
                else:
                    require(parents[path] or not parents[parent], f'Path crosses a volume: {path}')
            parent = path
        paths[name] = parent / parts[-1]
    return paths


def approved_names(raw, source):
    if isinstance(raw, dict):
        require(raw.get('kind') == 'photo-selection' and raw.get('status') == 'ready' and
                raw.get('version') == SELECTION_VERSION and
                Path(raw['root']).resolve() == source, 'Use a ready photo selection for this source root')
        rejected = {name for group in raw['groups'] if group['flag'] == 'rejected' for name in group['files']}
        require(not rejected.intersection(raw['archive_files']), 'A rejected photo cannot enter the archive whitelist')
        raw = raw['archive_files']
    require(isinstance(raw, list) and raw, 'Supply a nonempty array of authorized relative file paths')
    names, aliases = set(), {}
    for name in raw:
        parts = relative_parts(name)
        name.encode('utf-8')  # Validate before creating the stage or a whitelist.
        require(name not in names, f'Duplicate transfer path: {name}')
        require(Path(parts[-1]).suffix.casefold() != '.lrf' and
                not any(part.startswith('._') or part.casefold() in ('@eadir', MARKER) for part in parts),
                f'Proxy or filesystem metadata cannot enter the media whitelist: {name}')
        for depth in range(1, len(parts) + 1):
            spelling = '/'.join(parts[:depth])
            alias = unicodedata.normalize('NFC', spelling).casefold()
            require(aliases.setdefault(alias, spelling) == spelling, f'Case/Unicode path collision: {spelling}')
        names.add(name)
    return sorted(names)


def outside_roots(path, *roots):
    path = Path(path)
    require(not path.is_symlink(), f'Task record path is a symbolic link: {path}')
    out = path.resolve()
    require(all(not out.is_relative_to(root) for root in roots), f'Task records must be outside media roots: {out}')
    return out


def usable_change_time(stage):
    """Check that this filesystem exposes a change stamp independent of restored mtime."""
    if os.name == 'nt':  # Python exposes birth time as st_ctime on Windows.
        return False
    with tempfile.NamedTemporaryFile(dir=stage, prefix='.dit-change-time-') as probe:
        probe.write(b'A')
        probe.flush()
        before = os.fstat(probe.fileno())
        probe.seek(0)
        probe.write(b'B')
        probe.flush()
        try:
            os.utime(probe.name, ns=(before.st_atime_ns, before.st_mtime_ns))
        except OSError:
            return False
        after = os.fstat(probe.fileno())
        return (after.st_mtime_ns == before.st_mtime_ns and
                after.st_ctime_ns != before.st_ctime_ns and after.st_ctime_ns % 1_000_000 != 0)


def reserve_output(stack, path, created):
    stream = stack.enter_context(path.open('x', encoding='utf-8', newline='\n'))
    identity = os.fstat(stream.fileno())
    created.append((path, identity.st_dev, identity.st_ino, False))
    return stream


def rollback_plan(created):
    retained = []
    for path, device, inode, is_directory in reversed(created):
        try:
            current = checked_lstat(path)
            require(inode != 0 and (current.st_dev, current.st_ino) == (device, inode), 'Created path changed')
            if is_directory:
                path.rmdir()
            else:
                path.unlink()
        except FileNotFoundError:
            continue
        except (ValueError, OSError):
            retained.append(str(path))
    return retained


def build_transfer(source_root, target_root, approved, out, whitelist, list_format):
    source = Path(source_root).resolve(strict=True)
    original_target = Path(target_root)
    require(original_target.is_absolute() and '..' not in original_target.parts,
            'Use an absolute path to a new stage directory')
    target_parent = original_target.parent.resolve(strict=True)
    target = target_parent / original_target.name
    require(not target.is_relative_to(source) and not source.is_relative_to(target),
            'Source and target roots must be disjoint')
    out = outside_roots(out, source, target)
    whitelist = outside_roots(whitelist, source, target)
    require(out != whitelist and not out.exists() and not whitelist.exists(), 'Use two new task output paths')
    output_parents = {path.parent: directory_identity(path.parent) for path in (out, whitelist)}
    names = approved_names(approved, source)
    source_id = directory_identity(source)
    parent_id = directory_identity(target_parent)
    sources = paths_in(source, names)
    files = []
    for name, path in sources.items():
        identity = regular_identity(path)
        require(identity['device'] == source_id['device'], f'Source crosses a volume: {path}')
        files.append({'relative': name, 'source': str(path), 'path': str(target / name),
                      'size': identity['size'], 'source_identity': identity})
    created = []
    try:
        with ExitStack() as stack:
            require(all(directory_identity(parent) == identity for parent, identity in output_parents.items()),
                    'Task output parent changed during planning')
            plan_stream = reserve_output(stack, out, created)
            whitelist_stream = reserve_output(stack, whitelist, created)
            require(directory_identity(target_parent) == parent_id, 'Target parent changed during planning')
            target.mkdir()  # Exclusively claim a new stage. Never adopt an existing directory.
            target_id = directory_identity(target)
            created.append((target, target_id['device'], target_id['inode'], True))
            require(target_id['device'] == parent_id['device'], 'Stage is on a different volume than its parent')
            plan = {'version': 1, 'kind': 'dit-transfer-plan', 'id': uuid4().hex, 'source_root': str(source),
                    'source_identity': source_id, 'target_root': str(target), 'target_identity': target_id,
                    'parent_identity': parent_id, 'usable_change_time': usable_change_time(target), 'files': files}
            marker = reserve_output(stack, target / MARKER, created)
            json.dump(ownership(plan), marker, ensure_ascii=False)
            marker.write('\n')
            for entry in files:
                # rsync accepts relative lines and some versions treat leading '#' as a comment.
                whitelist_stream.write((f"./{entry['relative']}" if list_format == 'rsync' else entry['source']) + '\n')
            marker.flush()
            whitelist_stream.flush()
            json.dump(plan, plan_stream, ensure_ascii=False, indent=2)
            plan_stream.write('\n')
    except BaseException as error:
        retained = rollback_plan(created)
        if retained:
            raise OSError(f'{error}; unconfirmed or nonempty task paths retained: {", ".join(retained)}') from error
        raise
    return {'planned_files': len(files), 'planned_bytes': sum(entry['size'] for entry in files)}


def ownership(plan):
    return {'id': plan['id'], 'plan_sha256': record_digest(plan)}


def stage_root(plan):
    require(plan.get('kind') == 'dit-transfer-plan' and plan.get('version') == 1, 'Wrong transfer plan')
    root = Path(plan['target_root'])
    require(root.is_absolute() and root.resolve() == root and
            directory_identity(root.parent) == plan['parent_identity'], 'Stage root or mounted volume changed')
    return root


def owned_stage(plan):
    root = stage_root(plan)
    require(directory_identity(root) == plan['target_identity'], 'Stage root or mounted volume changed')
    marker = root / MARKER
    marker_id = regular_identity(marker)
    require(marker_id['device'] == plan['target_identity']['device'] and marker_id['size'] <= 4096 and
            read_json(marker) == ownership(plan) and regular_identity(marker) == marker_id,
            'Stage ownership does not match the frozen plan')
    return root


def recorded_stages(record):
    raw = record.get('staging_roots')
    require(isinstance(raw, list) and raw, 'Missing staged-root evidence; regenerate the receipt or plan')
    roots = {Path(path) for path in raw}
    require(len(roots) == len(raw) and all(root.is_absolute() and '..' not in root.parts for root in roots),
            'Invalid staged-root evidence')
    return roots


def managed_stages(paths):
    candidates = {parent for path in paths for parent in path.parents}
    found = set()
    for parent in candidates:
        try:
            (parent / MARKER).lstat()
        except FileNotFoundError:
            continue
        found.add(parent)
    return found


def within_staging(path, roots):
    def portable_parts(candidate):
        return tuple(unicodedata.normalize('NFC', part).casefold() for part in candidate.parts)

    location = portable_parts(path)
    return any(location[:len(prefix)] == prefix for prefix in map(portable_parts, roots))


def require_final_destinations(paths, staged_roots=()):
    paths = tuple(paths)
    require(not any(within_staging(path, staged_roots) for path in paths) and
            not managed_stages(paths), 'Final archive cannot be inside a DIT staging tree')


def transfer_progress(plan):
    root = owned_stage(plan)
    paths = paths_in(root, (item['relative'] for item in plan['files']), missing_ok=True)
    landed = present = 0
    for item in plan['files']:
        path = paths[item['relative']]
        try:
            found = regular_identity(path)
        except FileNotFoundError:
            continue
        require(found['device'] == plan['target_identity']['device'], f'Stage file crosses a volume: {path}')
        present += min(found['size'], item['size'])
        landed += found['size'] == item['size']
    return {'planned_files': len(plan['files']), 'planned_bytes': sum(item['size'] for item in plan['files']),
            'size_matched_files': landed, 'observed_bytes': present}


def receipt_files(receipt):
    require(receipt.get('kind') == 'sha256-manifest' and receipt.get('method') == READBACK,
            'A DIT readback receipt is required')
    entries = {item['path']: item for item in receipt['files']}
    require(entries and len(entries) == len(receipt['files']) and
            all(SHA256.fullmatch(item['sha256']) for item in entries.values()), 'Invalid DIT receipt file records')
    return entries


class VerifyProgress:
    def __init__(self, files, total, enabled):
        self.files = files
        self.total = total
        self.enabled = enabled
        self.verified = self.bytes_read = 0
        self.last_report = time.monotonic()

    def show(self):
        if self.enabled:
            print(json.dumps({'verified_files': self.verified, 'total_files': self.files,
                              'bytes_read': self.bytes_read, 'readback_bytes': self.total}),
                  file=sys.stderr, flush=True)

    def advance(self, size):
        self.bytes_read += size
        if self.enabled and time.monotonic() - self.last_report >= 1:
            self.show()
            self.last_report = time.monotonic()


def verify_transfer(plan, previous=None, progress=False):
    target = owned_stage(plan)
    source = Path(plan['source_root'])
    names = [item['relative'] for item in plan['files']]
    require(names and len(set(names)) == len(names), 'Invalid transfer plan file set')
    require(directory_identity(source) == plan['source_identity'], 'Source root changed')
    sources, targets = paths_in(source, names), paths_in(target, names)
    prior = receipt_files(previous) if previous is not None else {}
    staging_roots = managed_stages((*sources.values(), *targets.values()))
    if previous is not None:
        require(previous['target_root'] == str(source) and previous['target_identity'] == plan['source_identity'],
                'Previous receipt does not belong to this intermediate root')
        parents = recorded_stages(previous)
        require(source in parents, 'Previous receipt did not bind the intermediate staging root')
        staging_roots.update(parents)
    reuse = previous is not None and previous.get('usable_change_time') is True and os.name != 'nt'
    meter = VerifyProgress(len(names), sum(item['size'] for item in plan['files']) * (1 if reuse else 2), progress)
    pairs, source_inodes, target_inodes = [], set(), set()
    for item in plan['files']:
        src, dst = sources[item['relative']], targets[item['relative']]
        before = item['source_identity']
        require(str(src) == item['source'] and str(dst) == item['path'] and regular_identity(src) == before,
                f'Source path or file changed since planning: {src}')
        identity = regular_identity(dst)
        require(before['size'] == identity['size'] == item['size'] and
                identity['device'] == plan['target_identity']['device'], f'Staged file size or volume differs: {dst}')
        source_inodes.add((before['device'], before['inode']))
        target_inodes.add((identity['device'], identity['inode']))
        claimed = prior.get(str(src))
        if previous is not None:
            require(claimed and claimed['identity'] == before,
                    f'Previous receipt omitted this source or its identity changed: {src}')
        pairs.append((src, dst, before, identity, claimed))
    require(source_inodes.isdisjoint(target_inodes) and len(target_inodes) == len(names),
            'Source and target files overlap or stage has hard-link aliases')
    entries = []
    meter.show()
    for src, dst, before, identity, claimed in pairs:
        source_sha = claimed['sha256'] if reuse else read_stable_sha256(src, before, meter.advance)
        if claimed:
            require(source_sha == claimed['sha256'], f'Previous source digest no longer matches: {src}')
        target_sha = read_stable_sha256(dst, identity, meter.advance)
        require(target_sha == source_sha, f'SHA-256 differs for {dst}')
        entries.append({'source': str(src), 'source_identity': before, 'path': str(dst), 'identity': identity,
                        'size': identity['size'], 'mtime_ns': identity['mtime_ns'], 'sha256': target_sha,
                        'usable_change_time': plan['usable_change_time']})
        meter.verified += 1
    require(owned_stage(plan) == target and directory_identity(source) == plan['source_identity'],
            'Transfer roots changed during verification')
    paths_in(source, names)
    paths_in(target, names)
    for item in entries:
        require(regular_identity(item['source']) == item['source_identity'] and
                regular_identity(item['path']) == item['identity'], 'Transfer file changed after readback')
    meter.show()
    return {'version': 1, 'kind': 'sha256-manifest', 'method': READBACK, 'transfer': ownership(plan),
            'target_root': str(target), 'target_identity': plan['target_identity'],
            'staging_roots': sorted(map(str, staging_roots | {target})),
            'usable_change_time': plan['usable_change_time'],
            'previous_receipt_sha256': record_digest(previous) if previous is not None else None,
            'reused_source_hashes': len(entries) if reuse else 0, 'bytes_read': meter.bytes_read, 'files': entries}
