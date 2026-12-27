"""Preview explicitly scoped original-card deletion and recheck it before unlinking."""
from collections import defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
import json
import os
from pathlib import Path, PurePosixPath
import sys
from threading import Event
import unicodedata

from dit_card_archive import archive_proofs
from dit_card_volume import appledouble, card_directory, card_file, card_parent, card_volume, sqlite_guard
from dit_fs import directory_identity, read_json, read_stable_sha256, record_digest, regular_identity, require, stat_identity
from dit_transfer import approved_names, outside_roots
from photo_selection import DATABASE_NAME, VIDEO_SUFFIXES, group_key, plan_photo_selection, video_xmp_keys


VIDEO_COMPANION_SUFFIXES = {'.srt', '.vtt', '.xml', '.xmp'}
DATABASE_FILES = {DATABASE_NAME + extension for extension in ('', '-wal', '-shm', '-journal')}


def clear_scope(root, files, selection, paths):
    require(not selection['issues'], 'Resolve current XMP and PhotoPicker issues before authorizing card clear')
    groups = {name: group for group in selection['groups'] for name in group['files']}
    videos = {key for name in files if PurePosixPath(name).suffix.casefold() in VIDEO_SUFFIXES
              for key in video_xmp_keys(PurePosixPath(name))}
    if paths is None:  # The preview may propose all rejected groups for review; apply uses its exact paths.
        paths = sorted(name for name, group in groups.items() if group['flag'] == 'rejected')
        if not paths:
            return {}
    require(isinstance(paths, list), 'Provide a relative-path JSON array for card clear')
    names = set(approved_names(paths, root))
    result = {}
    for name in sorted(names):
        path = PurePosixPath(name)
        require(name in files and all(not part.startswith('.') for part in path.parts),
                f'Card path is missing or protected: {name}')
        group = groups.get(name)
        if group:
            require(set(group['files']) <= names, f'Authorize the complete same-name photo group: {group["group"]}')
            is_rejected = group['flag'] == 'rejected'
            if is_rejected:
                require(group_key(path) not in videos, f'Photo and video share the rejected group name: {name}')
            result[name] = {'kind': 'photo', 'group': group['group'], 'flag': group['flag'],
                            'basis': 'rejected' if is_rejected else 'archive'}
        elif path.suffix.casefold() in VIDEO_SUFFIXES:
            result[name] = {'kind': 'video', 'basis': 'archive'}
        else:
            require(path.suffix.casefold() in VIDEO_COMPANION_SUFFIXES,
                    f'This file is outside the supported media and companion scope: {name}')
            result[name] = {'kind': 'video-companion', 'basis': 'archive'}
    return result


def source_evidence(root, files, selection):
    names = {name for group in selection['groups'] for name in group['files'] if name.lower().endswith('.xmp')}
    names.update(name for name in files if PurePosixPath(name).name.casefold() in DATABASE_FILES)
    return {name: read_stable_sha256(root / name, regular_identity(root / name)) for name in sorted(names)}


def card_entries(root_fd, device, files, scope):
    entries = {}
    for path, item in scope.items():
        with card_parent(root_fd, path, device) as (parent, name):
            identity = card_file(parent, name, device)
            auxiliary = appledouble(parent, '._' + name, device)
            hidden = PurePosixPath(path).with_name('._' + name).as_posix()
            require((auxiliary is None) == (hidden not in files), f'Unexpected AppleDouble name or state: {hidden}')
        entries[path] = {**item, 'identity': identity}
        if auxiliary:
            entries[path]['possible_appledouble'] = {'path': hidden, 'identity': auxiliary}
    return entries


def archive_entries(entries):
    return {name: item for name, item in entries.items() if item['basis'] == 'archive'}


def rejection_databases(root_fd, device, entries, files):
    dirs = {str(PurePosixPath(name).parent): name for name, item in entries.items() if item['basis'] == 'rejected'}
    files_by_dir = {directory: set(DATABASE_FILES) for directory in dirs}
    for name in files:
        path = PurePosixPath(name)
        if path.name.casefold() in DATABASE_FILES and str(path.parent) in dirs:
            files_by_dir[str(path.parent)].add(path.name)
    result = {}
    for directory, name in dirs.items():
        names = sorted(files_by_dir[directory])
        with card_parent(root_fd, name, device) as (parent, _):
            result[directory] = {'names': names, 'state': sqlite_guard(parent, names, device, DATABASE_NAME)}
    return result


def build_card_clear(root, baseline, paths, archives, snapshot, read_csv):
    root = Path(root)
    volume = card_volume(root)
    require(baseline['root'] == str(root) and snapshot(root, same_volume=True) == baseline,
            'Use a current complete snapshot of this exact card mount')
    selection = plan_photo_selection(root, baseline['files'])
    scope = clear_scope(root, baseline['files'], selection, paths)
    device = volume['root_identity']['device']
    with card_directory(root, volume['root_identity']) as handle:
        entries = card_entries(handle, device, baseline['files'], scope)
        databases = rejection_databases(handle, device, entries, baseline['files'])
    evidence = source_evidence(root, baseline['files'], selection) if entries else {}
    for name, item in entries.items():
        if item['basis'] == 'rejected':
            # FAT-like volumes can reuse coarse timestamps. Bind reviewed card bytes without reading backups.
            item['source_sha256'] = evidence[name] if name in evidence else read_stable_sha256(root / name, item['identity'])
    archives = read_json(outside_roots(archives, root)) if archive_entries(entries) and archives else None
    proofs = archive_proofs(root, archive_entries(entries), archives, read_csv)
    require(card_volume(root) == volume and snapshot(root, same_volume=True) == baseline and
            plan_photo_selection(root, baseline['files']) == selection,
            'Card files, mount or current flags changed during preview')
    return {'version': 1, 'kind': 'dit-card-clear-plan', 'snapshot': baseline, 'card': volume,
            'flag_evidence': evidence, 'rejection_databases': databases,
            'entries': entries, 'archives': archives, 'archive_proofs': proofs}


def clear_summary(plan):
    entries = plan['entries']
    root = Path(plan['snapshot']['root'])
    sources, archives = defaultdict(list), defaultdict(int)
    nfs_mounts = set()
    for name, item in entries.items():
        sources[(str((root / name).parent), item['basis'])].append(item['identity']['size'])
    for item in plan['archive_proofs'].values():
        archives[str(Path(item['path']).parent)] += 1
        if mount := item.get('rebound_nfs_mount'):
            nfs_mounts.add((mount['source'], mount['point']))
    return {'card_root': str(root), 'card': plan['card'],
            'files': len(entries), 'bytes': sum(item['identity']['size'] for item in entries.values()),
            'without_backup_check': sum(item['basis'] == 'rejected' for item in entries.values()),
            'with_archive_proof': len(plan['archive_proofs']),
            'with_nfs_archive_readback_required': sum('rebound_nfs_mount' in item
                                                      for item in plan['archive_proofs'].values()),
            'rebound_nfs_mounts': [{'source': source, 'point': point} for source, point in sorted(nfs_mounts)],
            'possible_passive_appledouble': sum('possible_appledouble' in item for item in entries.values()),
            'source_directories': [{'path': path, 'basis': basis, 'files': len(sizes), 'bytes': sum(sizes)}
                                   for (path, basis), sizes in sorted(sources.items())],
            'formal_archive_directories': [{'path': path, 'files': count} for path, count in sorted(archives.items())],
            'plan_sha256': record_digest(plan)}


def require_foreground_terminal(descriptor):
    try:
        foreground = os.tcgetpgrp(descriptor) == os.getpgrp()
    except OSError:
        foreground = False
    require(foreground, 'Card clear requires the same connected foreground terminal for this invocation')


def card_clear_terminal():
    require(os.name == 'posix' and all(stream and stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
            'Card clear requires an interactive terminal without pipes or redirection')
    descriptors = [stream.fileno() for stream in (sys.stdin, sys.stdout, sys.stderr)]
    require(len({os.ttyname(descriptor) for descriptor in descriptors}) == 1,
            'Card clear input and output must use the same interactive terminal')
    require_foreground_terminal(descriptors[0])
    return descriptors[0]


def terminal_path(path):
    require(not any(unicodedata.category(character) in ('Cc', 'Cf', 'Cs') for character in path),
            'A card clear path contains characters that cannot be safely confirmed in a terminal')
    return json.dumps(path, ensure_ascii=False)


def confirm_card_path(plan, descriptor):
    import termios

    summary = clear_summary(plan)
    root = summary['card_root']
    card = terminal_path(root)
    sources = [(terminal_path(item['path']), item) for item in summary['source_directories']]
    archives = [(terminal_path(item['path']), item) for item in summary['formal_archive_directories']]
    nfs_mounts = [(terminal_path(mount['source']), terminal_path(mount['point']))
                  for mount in summary['rebound_nfs_mounts']]
    require_foreground_terminal(descriptor)
    require(termios.tcgetattr(descriptor)[3] & termios.ICANON, 'Card clear requires standard terminal line input')
    print(f'Card mount root: {card}')
    print(f'Card device: {json.dumps(summary["card"], ensure_ascii=True, sort_keys=True)}')
    print(f'Approved originals: {summary["files"]:,} files, {summary["bytes"]:,} bytes')
    print('Card directories with approved files:')
    for path, item in sources:
        basis = 'rejected, backup check waived' if item['basis'] == 'rejected' else 'verified formal archive required'
        print(f'  {path} — {item["files"]:,} files, {item["bytes"]:,} bytes ({basis})')
    print('Verified formal archive directories to retain:')
    for path, item in archives:
        print(f'  {path} — {item["files"]:,} files')
    if nfs_mounts:
        print('Remounted NFS exports to read back:')
        for source, point in nfs_mounts:
            print(f'  {source} at {point}')
    if not archives:
        print('  No archive check for this rejected-only scope.')
    if summary['possible_passive_appledouble']:
        print(f'System-side AppleDouble removal may accompany {summary["possible_passive_appledouble"]:,} files.')
    sys.stdout.flush()
    try:
        termios.tcflush(descriptor, termios.TCIFLUSH)  # Ignore input queued before the prompt.
        print('Type the exact card mount root to permanently delete the listed originals, or press Enter to cancel:',
              flush=True)
        expected = os.fsencode(root) + b'\n'
        answer = os.read(descriptor, len(expected) + 1)
    except KeyboardInterrupt as exc:
        raise ValueError('Card clear cancelled before deletion') from exc
    except termios.error as exc:
        raise ValueError('Card clear terminal disconnected before deletion') from exc
    require(answer == expected, 'Card clear cancelled or card mount path did not match exactly')
    require_foreground_terminal(descriptor)


def checked_card_root(plan):
    require(plan.get('kind') == 'dit-card-clear-plan' and plan.get('version') == 1, 'Wrong card clear plan')
    root = Path(plan['snapshot']['root'])
    require(card_volume(root) == plan['card'], 'The approved physical card or mount changed')
    return root


def inspect_card(root, snapshot):
    root = Path(root)
    volume = card_volume(root)
    baseline = snapshot(root, same_volume=True)
    selection = plan_photo_selection(root, baseline['files'])
    require(card_volume(root) == volume and snapshot(root, same_volume=True) == baseline,
            'Card files or mount changed during inspection')
    return {'card_root': str(root), 'card': volume, 'selection_status': selection['status'],
            'rule': selection['rule'], 'counts': selection['counts'], 'issues': selection['issues']}


def record_destination(path, root, proofs):
    archive_roots = {Path(item['root']) for item in proofs.values()}
    return outside_roots(path, root, *archive_roots)


def checked_entry(parent, leaf, device, entry):
    require(card_file(parent, leaf, device) == entry['identity'], f'Approved file changed: {leaf}')
    expected = entry.get('possible_appledouble', {}).get('identity')
    require(appledouble(parent, '._' + leaf, device) == expected,
            f'Same-name hidden companion changed: {leaf}')
    return expected


def require_current_rejection(root, xmp, parent, device, files, database):
    require(sqlite_guard(parent, database['names'], device, DATABASE_NAME) == database['state'],
            f'PhotoPicker evidence changed before removing the rejected group: {xmp}')
    entry = files[xmp]
    require(read_stable_sha256(root / xmp, entry['identity']) == entry['source_sha256'],
            f'Rejected XMP evidence changed before removing the group: {xmp}')


def unlink_approved(root, root_fd, plan, entries, record, removed, terminal):
    identity = plan['card']['root_identity']
    device = identity['device']
    databases = plan['rejection_databases']
    groups, directories = defaultdict(list), {}
    for name, entry in entries.items():
        groups[(entry['basis'], entry.get('group', name))].append(name)
        directory = str(PurePosixPath(name).parent)
        if directory in databases and directory not in directories:
            with card_parent(root_fd, name, device) as (parent, _):
                directories[directory] = stat_identity(os.fstat(parent))

    def verify_parent(parent, directory):
        require(directory_identity(root) == identity, 'Card mount changed during deletion')
        if directory in directories:
            require(stat_identity(os.fstat(parent)) == directories[directory],
                    f'Card directory changed independently of this clear: {directory}')

    for (basis, _), names in groups.items():
        names.sort(key=lambda name: (name.lower().endswith('.xmp'), name))
        directory = str(PurePosixPath(names[0]).parent)
        xmp = names[-1] if basis == 'rejected' else None
        if xmp:
            require(xmp.lower().endswith('.xmp'), 'An approved rejected group must retain its XMP until last')
            with card_parent(root_fd, xmp, device) as (parent, _):
                verify_parent(parent, directory)
                require_current_rejection(root, xmp, parent, device, plan['entries'], databases[directory])
                for name in names:
                    checked_entry(parent, PurePosixPath(name).name, device, entries[name])
        for name in names:
            require_foreground_terminal(terminal)
            proof = plan['archive_proofs'].get(name)
            if proof:
                require(regular_identity(proof['path']) == proof['identity'],
                        f'Archive changed before removing its card original: {name}')
            with card_parent(root_fd, name, device) as (parent, leaf):
                verify_parent(parent, directory)
                if xmp:
                    require_current_rejection(root, xmp, parent, device, plan['entries'], databases[directory])
                expected = checked_entry(parent, leaf, device, entries[name])
                os.unlink(leaf, dir_fd=parent)  # Never unlink a companion or a directory.
                removed.append(name)
                record({'event': 'removed', 'path': name})
                require(appledouble(parent, '._' + leaf, device) in (None, expected),
                        f'Unexpected passive change to the hidden companion of {name}')
                if directory in directories:
                    directories[directory] = stat_identity(os.fstat(parent))


def card_clear_status(plan, snapshot):
    root = checked_card_root(plan)
    files = snapshot(root, same_volume=True)['files']
    original = plan['snapshot']['files']
    expected_hidden = {item['possible_appledouble']['path'] for item in plan['entries'].values()
                       if 'possible_appledouble' in item}
    gone, retained, changed = [], [], []
    for name in plan['entries']:
        if name not in files:
            gone.append(name)
        elif files[name] == original[name] and regular_identity(root / name) == plan['entries'][name]['identity']:
            retained.append(name)
        else:
            changed.append(name)
    allowed_missing = set(gone) | {plan['entries'][name]['possible_appledouble']['path'] for name in gone
                                  if 'possible_appledouble' in plan['entries'][name]}
    unexpected = sorted((original.keys() - files.keys() - allowed_missing) | (files.keys() - original.keys()) |
                        {name for name in files.keys() & original.keys() if files[name] != original[name]})
    return {'absent': gone, 'retained': retained, 'changed': changed, 'unexpected': unexpected,
            'passive_appledouble_absent': sorted(expected_hidden - files.keys())}


def verify_clear_contents(root, plan, flags, archived, read_csv):
    proofs = plan['archive_proofs']

    def verify_card(advance=None):
        for name, item in plan['entries'].items():
            expected = item.get('source_sha256') if item['basis'] == 'rejected' else proofs[name]['sha256']
            if advance:
                advance(0)
            actual = flags[name] if name in flags else read_stable_sha256(root / name, item['identity'], advance)
            require(expected and actual == expected,
                    f'Card file content changed since preview or archival: {name}')

    def verify_archive(advance=None):
        require(archive_proofs(root, archived, plan['archives'], read_csv, verify_content=True, advance=advance) == proofs,
                'Final archive evidence changed since preview')

    if not any('rebound_nfs_mount' in item for item in proofs.values()):
        verify_card()
        verify_archive()
        return

    # The rebound archive requires full readback on a volume separate from the card.
    stopped = Event()

    def advance(_):
        if stopped.is_set():
            raise CancelledError()

    def read_card():
        try:
            verify_card(advance)
        except BaseException:
            stopped.set()
            raise

    with ThreadPoolExecutor(max_workers=1) as executor:
        card = executor.submit(read_card)
        try:
            verify_archive(advance)
        except CancelledError:
            card.result()  # Surface the card error that stopped archive readback.
            raise
        except BaseException:
            stopped.set()
            raise
        card.result()


def apply_card_clear(plan, confirmation, report, snapshot, read_csv, *, plan_path=None):
    terminal = card_clear_terminal()
    require(confirmation == record_digest(plan), 'Confirmation must match the reviewed card clear plan SHA-256')
    root = checked_card_root(plan)
    require(plan['entries'], 'This card clear plan has no approved files')
    report = record_destination(report, root, plan['archive_proofs'])
    require(not report.exists() and report.parent.is_dir(), 'Use a new report path outside the card')
    device = plan['card']['root_identity']['device']
    with card_directory(root, plan['card']['root_identity']) as handle:
        import fcntl  # Only after a supported POSIX volume was verified.
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        baseline = plan['snapshot']
        require(snapshot(root, same_volume=True) == baseline,
                'Card files changed since preview; recheck before authorizing deletion')
        selection = plan_photo_selection(root, baseline['files'])
        scope = clear_scope(root, baseline['files'], selection, list(plan['entries']))
        entries = card_entries(handle, device, baseline['files'], scope)
        flags = source_evidence(root, baseline['files'], selection)
        require(entries == {name: {k: v for k, v in item.items() if k != 'source_sha256'}
                            for name, item in plan['entries'].items()} and
                flags == plan['flag_evidence'],
                'Approved card identities or flag evidence changed since preview')
        proofs = plan['archive_proofs']
        archived = archive_entries(entries)
        require(archive_proofs(root, archived, plan['archives'], read_csv) == proofs,
                'Final archive paths or evidence changed since preview')
        confirm_card_path(plan, terminal)
        require(plan_path is None or record_digest(read_json(plan_path)) == confirmation,
                'The card clear plan changed during confirmation; review and confirm a fresh plan')
        require(checked_card_root(plan) == root and snapshot(root, same_volume=True) == baseline,
                'Card files or mount changed during confirmation')
        verify_clear_contents(root, plan, flags, archived, read_csv)
        require(checked_card_root(plan) == root and snapshot(root, same_volume=True) == baseline and
                source_evidence(root, baseline['files'], selection) == plan['flag_evidence'] and
                rejection_databases(handle, device, entries, baseline['files']) == plan['rejection_databases'],
                'Card files, mount or flags changed before deletion')
        require(plan_path is None or record_digest(read_json(plan_path)) == confirmation,
                'The card clear plan changed before deletion; review and confirm a fresh plan')
        require_foreground_terminal(terminal)
        with report.open('x', encoding='utf-8', newline='\n') as log:
            def record(event):
                log.write(json.dumps(event, ensure_ascii=False) + '\n')
                log.flush()

            record({'plan_sha256': confirmation, 'event': 'start'})
            os.fsync(log.fileno())
            removed = []
            try:
                unlink_approved(root, handle, plan, entries, record, removed, terminal)
            finally:
                record({'event': 'stopped' if len(removed) != len(entries) else 'end', 'removed': removed})
                os.fsync(log.fileno())
        result = card_clear_status(plan, snapshot)
        require(len(result['absent']) == len(entries) and not result['unexpected'],
                'Unexpected card state after deletion; reconcile using card-clear-check and the report')
        return result
