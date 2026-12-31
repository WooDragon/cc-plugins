#!/usr/bin/env python3
"""DIT bookkeeping only. Python 3.10+, standard library; never copies media."""
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile

from dit_card_clear import (apply_card_clear, build_card_clear, card_clear_status, clear_summary, inspect_card,
                            record_destination)
from dit_cleanup import apply_cleanup, build_cleanup
from dit_fs import (directory_identity, read_json, read_stable_sha256, regular_identity,
                    relative_parts, require, save_json)
from dit_transfer import (ARCHIVE_RECEIPT_VERSION, READBACK, build_transfer, check_video_extension,
                          outside_roots, owned_stage, recorded_stages, require_final_destinations,
                          transfer_progress, verify_transfer, within_staging)
from photo_selection import plan_photo_selection

FIELDS = '路径 原名 来源 大小 SHA256 校验 状态 配套 关联 备注'.split()


def digest(data):
    return hashlib.sha256(data).hexdigest()  # Small metadata only, not media.


def key(path):
    return os.path.normcase(str(Path(path).resolve()))


def relative(root, value):
    parts = relative_parts(value)
    dest = root.joinpath(*parts).resolve()
    require(dest.is_relative_to(root.resolve()), f'Path escapes root: {value}')
    return dest


def snapshot(root, same_volume=False):
    root = Path(root).resolve(strict=True)
    require(root.is_dir(), 'Snapshot root must be a directory')
    device = root.stat().st_dev if same_volume else None
    def scan_error(error):
        raise error
    files = {}
    for base, directories, names in os.walk(root, onerror=scan_error):
        for name in directories + names:
            p = Path(base, name)
            entry = p.lstat()
            require(not p.is_symlink() and not (getattr(entry, 'st_file_attributes', 0) & 1024)
                    and p.resolve().is_relative_to(root),
                    f'Linked path not supported: {p}')
            require(device is None or entry.st_dev == device, f'Card snapshot cannot cross a mounted volume: {p}')
        for name in names:
            p = Path(base, name)
            s = p.stat()
            files[p.relative_to(root).as_posix()] = {'size': s.st_size, 'mtime_ns': s.st_mtime_ns}
    return {'version': 1, 'root': str(root), 'files': dict(sorted(files.items()))}


def verify_snapshot(path):
    previous = read_json(path)
    require(snapshot(previous['root']) == previous, 'Source files/size/mtime changed')
    return {'unchanged_files': len(previous['files'])}


def save_photo_selection(snapshot_path, out, include_unmarked, skip_remaining_unmarked):
    previous = read_json(snapshot_path)
    require(previous == snapshot(previous['root']), 'Source files/size/mtime changed')
    root = Path(previous['root'])
    require(not Path(out).resolve().is_relative_to(root), 'Photo selection output must be outside the source')
    data = plan_photo_selection(root, previous['files'], include_unmarked, skip_remaining_unmarked)
    require(previous == snapshot(root), 'Source files/size/mtime changed during photo selection')
    save_json(out, data)
    return data


def is_lrf_proxy(path):
    """Return true for an LRF proxy extension without changing historical index data."""
    return Path(path).suffix.casefold() == '.lrf'


def verify_fastcopy(log_path, manifest, exit_code):
    require(exit_code == 0, 'FastCopy exit code is not zero')
    text = Path(log_path).read_text(encoding='utf-8-sig')
    require(len(re.findall(r'^fcp\(ver', text, re.M)) == 1,
            'Use one complete, unappended FastCopy 4.2.1 file log per receipt')
    require('fcp(ver4.2.1)' in text and '(with Verify)' in text, 'Unsupported log version/mode')
    results = re.findall(r'Result\s*:\s*\(ErrFiles\s*:\s*(\d+)\s*/\s*ErrDirs\s*:\s*(\d+)\)', text)
    require(results == [('0', '0')], 'Missing/failed completion summary')
    counts = [int(value.replace(',', '')) for value in re.findall(
        r'^VerifyFiles\s*=\s*(\d{1,3}(?:,\d{3})+|\d+)\s*$', text, re.M)]
    expected = {}
    for item in manifest:
        manifest_path = Path(item['path'])
        require(manifest_path.is_absolute(), 'Manifest paths must be absolute')
        require(not is_lrf_proxy(item['path']), 'LRF proxies are excluded from new transfers')
        k = key(item['path'])
        require(k not in expected, 'Duplicate manifest destination')
        require(type(item['size']) is int and item['size'] >= 0, 'Invalid manifest size')
        expected[k] = item
    require(counts == [len(expected)] and expected, 'Verified count does not match manifest')
    entries = {}
    pattern = r'^\+ (.+?)\s+<\d{8}-\d{6}\s+([\d,]+) sha256=([a-fA-F0-9]{64})>\s*$'
    for match in re.finditer(pattern, text, re.M):
        path, size, sha = match.groups()
        logged_path = Path(path)
        require(logged_path.is_absolute() and logged_path.is_file() and not logged_path.is_symlink(),
                'FastCopy log path must be an existing absolute non-symlink file')
        resolved = logged_path.resolve()
        require(not is_lrf_proxy(logged_path) and not is_lrf_proxy(resolved),
                'LRF proxies are excluded from new transfers')
        k = key(path)
        require(k not in entries, 'Duplicate verification record')
        entries[k] = {'path': str(resolved), 'size': int(size.replace(',', '')),
                      'sha256': sha.upper()}
    require(entries.keys() == expected.keys(), 'Missing/extra SHA-256 records (skips are not verification)')
    for k, entry in entries.items():
        manifest_path = Path(expected[k]['path'])
        require(manifest_path.is_file() and not manifest_path.is_symlink(),
                'Manifest destinations must be regular non-symlink files')
        require(not is_lrf_proxy(manifest_path.resolve()), 'LRF proxies are excluded from new transfers')
        require(entry['size'] == expected[k]['size'], 'Log size differs from manifest')
        stat = Path(entry['path']).stat()
        require(stat.st_size == entry['size'], 'Verified file has changed size')
        entry['mtime_ns'] = stat.st_mtime_ns
    return {'version': 1, 'kind': 'fastcopy-sha256', 'log_sha256': digest(text.encode()),
            'files': list(entries.values())}


def sha256_log_entries(path):
    """Read a complete POSIX shasum/sha256sum text manifest."""
    text = Path(path).read_text(encoding='utf-8-sig')
    require(text.endswith('\n'), 'SHA-256 manifest must be complete and newline terminated')
    entries = {}
    for line in text.splitlines():
        match = re.fullmatch(r'([a-fA-F0-9]{64}) [ *](.+)', line)
        require(match, 'Unsupported SHA-256 manifest line')
        sha, value = match.groups()
        item = Path(value)
        require(item.is_absolute() and item.is_file(), 'SHA-256 manifest path must be an existing absolute file')
        require(not item.is_symlink(), 'SHA-256 manifest paths must not be symlinks')
        item_key = key(item)
        require(item_key not in entries, 'Duplicate SHA-256 manifest path')
        entries[item_key] = {'path': str(item.resolve()), 'sha256': sha.upper()}
    require(entries, 'Empty SHA-256 manifest')
    return text, entries


def stable_sha256(path):
    """Read a file once and reject it if its identity or metadata changes during that read."""
    before = regular_identity(path)
    return read_stable_sha256(path, before), before


def verify_sha256_manifests(source_log, target_log, manifest):
    """Bind complete SHA-256 manifests to a current, stable source-to-target copy mapping."""
    source_text, sources = sha256_log_entries(source_log)
    target_text, targets = sha256_log_entries(target_log)
    expected_sources, expected_targets = {}, {}
    for item in manifest:
        source, target = item.get('source'), item.get('path')
        require(isinstance(source, str) and isinstance(target, str), 'Manifest needs source and path')
        require(Path(source).is_absolute() and Path(target).is_absolute(), 'Manifest paths must be absolute')
        require(not is_lrf_proxy(source) and not is_lrf_proxy(target),
                'LRF proxies are excluded from new transfers')
        require(type(item.get('size')) is int and item['size'] >= 0, 'Invalid manifest size')
        source_key, target_key = key(source), key(target)
        require(source_key not in expected_sources and target_key not in expected_targets,
                'Duplicate manifest source or destination')
        expected_sources[source_key] = item
        expected_targets[target_key] = item
    require(expected_sources and sources.keys() == expected_sources.keys() and targets.keys() == expected_targets.keys(),
            'SHA-256 manifests do not match the complete copy mapping')
    source_identities, target_identities, files = set(), set(), []
    for source_key, item in expected_sources.items():
        target_key = key(item['path'])
        source, target = sources[source_key], targets[target_key]
        require(not is_lrf_proxy(source['path']) and not is_lrf_proxy(target['path']),
                'LRF proxies are excluded from new transfers')
        source_path, target_path = Path(source['path']), Path(target['path'])
        source_actual, source_identity = stable_sha256(source_path)
        target_actual, target_identity = stable_sha256(target_path)
        require(source_actual == source['sha256'], 'Source SHA-256 manifest is stale or incorrect')
        require(target_actual == target['sha256'], 'Target SHA-256 manifest is stale or incorrect')
        require(source['sha256'] == target['sha256'], 'Source and target SHA-256 differ')
        require(source_identity['size'] == item['size'] == target_identity['size'],
                'Source or target size differs from manifest')
        source_identities.add((source_identity['device'], source_identity['inode']))
        target_identities.add((target_identity['device'], target_identity['inode']))
        files.append({'path': target['path'], 'size': target_identity['size'], 'sha256': target['sha256'],
                      'mtime_ns': target_identity['mtime_ns']})
    require(source_identities.isdisjoint(target_identities), 'Source and target sets must not share a file')
    return {'version': 1, 'kind': 'sha256-manifest',
            'source_log_sha256': digest(source_text.encode()), 'target_log_sha256': digest(target_text.encode()),
            'files': files}


def read_csv(raw):
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    require(reader.fieldnames == FIELDS, 'Unsupported index schema: adapt the shared tool, do not silently migrate')
    rows = list(reader)
    require(all(set(r) == set(FIELDS) and all(isinstance(v, str) for v in r.values()) for r in rows), 'Malformed CSV')
    return rows


def csv_bytes(rows):
    buf = io.StringIO(newline='')
    writer = csv.DictWriter(buf, FIELDS, lineterminator='\r\n')
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode('utf-8-sig')


def validate_rows(root, rows, touched, separator=None):
    paths = set()
    for number, row in enumerate(rows):
        require(set(row) == set(FIELDS) and all(isinstance(v, str) for v in row.values()), 'Invalid row fields')
        path = row['路径']
        if path:
            dest = relative(root, path)
            k = key(dest)
            require(k not in paths, f'Duplicate indexed path: {path}')
            paths.add(k)
        if number not in touched:
            continue
        require(not row['SHA256'] or re.fullmatch(r'[a-fA-F0-9]{64}', row['SHA256']), 'Invalid SHA256')
        require(not row['来源'] or row['来源'].startswith(('卡:', '素材:')), 'Unknown source prefix')
        if row['来源']:
            relative(root, row['来源'].split(':', 1)[1])  # Syntax only; source need not exist here.
        if path:
            require(row['大小'].isdigit() and dest.is_file() and dest.stat().st_size == int(row['大小']),
                    f'Current file missing/size mismatch: {path}')
        if re.search(r'SHA.?256|哈希一致', row['校验'], re.I):
            require(bool(row['SHA256']), 'Hash verification claim requires SHA256')
        for field in ('配套', '关联'):
            for ref in (row[field].split(separator) if separator else [row[field]]):
                if ref:
                    target = relative(root, ref)
                    require(target.exists(), f'Missing {field}: {ref}')


def check_evidence(root, operation, before, after):
    if not after['SHA256']:
        require(not before or not before['SHA256'], 'Do not discard a historical hash')
        return
    if before and all(before[f] == after[f] for f in ('大小', 'SHA256', '校验')):
        return  # Historical verification retained; this is not a new hash comparison.
    proof = operation.get('evidence')
    require(proof, 'New/changed SHA256 or verification claim requires a verified receipt')
    receipt = read_json(proof['receipt'])
    archive = receipt.get('kind') == 'dit-archive-receipt'
    if archive:
        require(receipt.get('version') == ARCHIVE_RECEIPT_VERSION and Path(receipt['root']) == root and
                directory_identity(root) == receipt['root_identity'], 'Archive receipt version or library does not match')
    else:
        require(receipt.get('method') is None and 'transfer' not in receipt and
                receipt.get('kind') in ('fastcopy-sha256', 'sha256-manifest'),
                'Use the relocation archive receipt for a DIT readback transfer')
    field = 'archive_path' if archive else 'path'
    require(Path(proof['path']).is_absolute(), 'Receipt evidence path must be absolute')
    candidates = [item for item in receipt['files'] if key(item[field]) == key(proof['path'])]
    require(len(candidates) == 1, 'Receipt path missing or duplicated')
    entry = candidates[0]
    require(entry['sha256'].upper() == after['SHA256'].upper() and entry['size'] == int(after['大小']),
            'Receipt hash/size does not match indexed file')
    require(after['路径'], 'Indexed file is missing')
    target = relative(root, after['路径'])
    if archive:
        require(str(target) == entry['archive_path'], 'Indexed path does not match the final archive path')
        check_video_extension(target, entry['source'], entry['path'])
        require_final_destinations([target], recorded_stages(receipt))
        actual, expected = regular_identity(target), entry['archive_identity']
        reliable = os.name != 'nt' and entry.get('usable_change_time') is True
        keys = actual if reliable else ('size', 'device', 'inode', 'mtime_ns')
        require(all(actual[name] == expected[name] for name in keys),
                'Indexed file identity differs from the final archive receipt')
        if not reliable:
            require(read_stable_sha256(target, actual) == entry['sha256'], 'Indexed file digest differs from archive receipt')
    else:
        require('identity' not in entry and target.stat().st_mtime_ns == entry['mtime_ns'],
                'Current file timestamp differs from verified legacy receipt')


def merge(root, rows, operations, separator=None):
    result = [dict(r) for r in rows]
    touched, used, moves = set(), set(), {}
    for operation in operations:
        before, after = operation['before'], operation['after']
        require(set(after) == set(FIELDS), 'Provide a complete after row')
        if before is None:
            if after in result:
                continue  # Exact re-application is harmless.
            target = len(result)
        else:
            found = [i for i, r in enumerate(rows) if r == before]
            require(len(found) == 1, 'Expected before row missing/ambiguous; re-read index')
            target = found[0]
            require(target not in used, 'Multiple edits to one row')
            used.add(target)
            require(all(before[f] == after[f] for f in ('原名', '来源')), 'Historical original/source must remain unchanged')
            if before['路径'] != after['路径']:
                require(before['路径'] and not relative(root, before['路径']).exists(),
                        'Complete the authorized media move/removal before changing index')
                moves[before['路径']] = after['路径']
                require(before['大小'] == after['大小'], 'Move/removal cannot change recorded size')
        check_evidence(root, operation, before, after)
        if target == len(result):
            result.append(dict(after))
        else:
            result[target] = dict(after)
        touched.add(target)
    for i, row in enumerate(result):
        for field in ('配套', '关联'):
            refs = row[field].split(separator) if separator else [row[field]]
            replaced = [moves.get(r, r) for r in refs]
            if replaced != refs:
                row[field] = separator.join(replaced) if separator else replaced[0]
                touched.add(i)
    validate_rows(root, result, touched, separator)
    return result, touched


def make_plan(root, index, operations, separator=None):
    root, index = Path(root).resolve(strict=True), Path(index).resolve(strict=True)
    require(index.is_relative_to(root), 'Index must reside within library root')
    original = index.read_bytes()
    rows, touched = merge(root, read_csv(original), operations, separator)
    return {'version': 1, 'root': str(root), 'index': str(index), 'separator': separator,
            'base_sha256': digest(original), 'result_sha256': digest(csv_bytes(rows)),
            'operations': operations, 'affected_rows': len(touched), 'total_rows': len(rows)}


def apply_plan(plan):
    root, index = Path(plan['root']).resolve(strict=True), Path(plan['index']).resolve(strict=True)
    require(index.is_relative_to(root), 'Index outside root')
    lock = index.with_name('.' + index.name + '.dit-lock')
    # Cooperating writers lock the same index. Unrelated programs must not edit it during publication.
    with lock.open('x', encoding='utf-8') as stream:
        stream.write(str(os.getpid()))
    temp = None
    try:
        raw = index.read_bytes()
        if digest(raw) == plan['result_sha256']:
            return {'already_applied': True}
        require(digest(raw) == plan['base_sha256'], 'Index changed since planning; regenerate plan')
        rows, touched = merge(root, read_csv(raw), plan['operations'], plan.get('separator'))
        result = csv_bytes(rows)
        require(digest(result) == plan['result_sha256'], 'Plan no longer reproducible')
        fd, name = tempfile.mkstemp(prefix='.' + index.name + '.', suffix='.tmp', dir=index.parent)
        temp = Path(name)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(result)
            stream.flush()
            os.fsync(stream.fileno())
        require(read_csv(temp.read_bytes()) == rows, 'CSV roundtrip failed')
        validate_rows(root, rows, touched, plan.get('separator'))
        require(index.read_bytes() == raw, 'Concurrent change detected; index not overwritten')
        os.chmod(temp, 0o644)  # mkstemp creates 0600; the published index must stay readable by other share accounts.
        os.replace(temp, index)
        require(index.read_bytes() == result, 'Published index changed unexpectedly')
        return {'affected_rows': len(touched), 'total_rows': len(rows)}
    finally:
        if temp is not None and temp.exists():
            temp.unlink()
        lock.unlink()


def file_identity(path):
    stat = path.stat()
    return {'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns,
            'device': stat.st_dev, 'inode': stat.st_ino}


def scoped(root, value):
    p = Path(value)
    require(p.is_absolute(), 'Relocation paths must be absolute')
    require('..' not in p.parts, 'Relocation path must not contain parent traversal')
    require(not p.is_symlink(), 'Symlink media is not supported')
    resolved = p.resolve()
    require(resolved.is_relative_to(root) and resolved != root, 'Relocation escapes library root')
    # macOS exposes /var through the /private/var alias; compare canonical paths
    # so a same-volume relocation does not fail merely because one input used it.
    relative(root, resolved.relative_to(root).as_posix())
    return resolved


def relocation_plan(root, mapping, receipt=None):
    root = Path(root).resolve(strict=True)
    proof = {}
    readback = False
    staged_roots = set()
    if receipt:
        data = read_json(receipt)
        readback = data.get('method') == READBACK
        require(data.get('kind') in ('fastcopy-sha256', 'sha256-manifest'), 'Unsupported receipt')
        proof = {key(f['path']): f for f in data['files']}
        require(len(proof) == len(data['files']), 'Duplicate receipt path')
        if readback:
            stage = Path(data['target_root'])
            staged_roots = recorded_stages(data)
            require(stage in staged_roots and directory_identity(stage) == data['target_identity'],
                    'Readback stage root or mounted volume changed')
    entries, sources, targets = [], set(), set()
    for item in mapping:
        src, dest = scoped(root, item['source']), scoped(root, item['destination'])
        require(src.is_file() and not dest.exists(), 'Source missing or destination already exists')
        identity = file_identity(src)
        require(key(src) not in sources and key(dest) not in targets, 'Duplicate relocation path')
        sources.add(key(src)); targets.add(key(dest))
        ancestor = dest.parent
        while not ancestor.exists(): ancestor = ancestor.parent
        require(src.anchor.casefold() == dest.anchor.casefold() and
                identity['device'] == ancestor.stat().st_dev, 'Cross-volume/share relocation forbidden')
        verified = proof.get(key(src), {})
        if receipt:
            require(verified and all(verified[k] == identity[k] for k in ('size', 'mtime_ns')),
                    'Receipt missing or staged file changed')
        check_video_extension(dest, src, verified.get('source'), verified.get('path'))
        entry = {'source': str(src), 'destination': str(dest), 'identity': identity}
        if readback:
            require(src.is_relative_to(stage) and str(src) == verified['path'] and
                    regular_identity(src) == verified['identity'], 'Staged file changed after verified readback')
            entry['verified'] = verified
        entries.append(entry)
    require(not sources.intersection(targets), 'Overlapping/cyclic relocations are not supported')
    require(entries, 'Empty relocation mapping')
    require_final_destinations((Path(entry['destination']) for entry in entries), staged_roots)
    plan = {'version': 1, 'kind': 'same-volume-relocation', 'root': str(root), 'files': entries}
    if readback:
        plan['staging_roots'] = sorted(map(str, staged_roots))
    return plan


def relocation_state(root, entry):
    src, dest = scoped(root, entry['source']), scoped(root, entry['destination'])
    verified = entry.get('verified', {})
    check_video_extension(dest, src, verified.get('source'), verified.get('path'))
    expected = entry['identity']
    if src.exists():
        require(src.is_file() and file_identity(src) == expected, 'Source changed since planning')
        if dest.exists():
            require(dest.samefile(src), 'Destination conflict; no overwrite')
            return src, dest, 'linked'
        ancestor = dest.parent
        while not ancestor.exists(): ancestor = ancestor.parent
        require(src.anchor.casefold() == dest.anchor.casefold() and
                ancestor.stat().st_dev == expected['device'], 'Cross-volume move forbidden')
        if 'verified' in entry:
            require(regular_identity(src) == entry['verified']['identity'], 'Staged file changed after readback')
        return src, dest, 'pending'
    require(dest.is_file() and file_identity(dest) == expected,
            'Neither original nor matching relocated file exists; inspect manually')
    return src, dest, 'complete'


def apply_relocation(plan, plan_path, out=None):
    require(plan.get('kind') == 'same-volume-relocation', 'Wrong relocation plan')
    root = Path(plan['root']).resolve(strict=True)
    entries = plan['files']
    sources = [key(e['source']) for e in entries]
    targets = [key(e['destination']) for e in entries]
    staged_roots = recorded_stages(plan) if any('verified' in entry for entry in entries) else ()
    if staged_roots:
        require(all('verified' in entry and entry['source'] == entry['verified']['path'] and
                    within_staging(Path(entry['source']), staged_roots) for entry in entries),
                'Relocation source does not match its staged-root evidence')
    require_final_destinations((scoped(root, entry['destination']) for entry in entries), staged_roots)
    if out:
        out = outside_roots(out, root)
        require(not out.exists() and entries and all('verified' in entry for entry in entries),
                'Use a new archive receipt path and a DIT readback receipt for every relocated file')
    require(len(set(sources)) == len(entries) == len(set(targets)) and
            not set(sources).intersection(targets), 'Duplicate/overlapping relocation paths')
    lock = Path(str(plan_path) + '.lock')
    with lock.open('x', encoding='utf-8') as stream: stream.write(str(os.getpid()))
    try:
        for entry in entries: relocation_state(root, entry)  # Full preflight before mutation.
        moved, archived = 0, []
        for entry in entries:
            src, dest, state = relocation_state(root, entry)
            if out and (state != 'pending' or not entry['verified'].get('usable_change_time')):
                # A previous run may have moved the file before it saved its post-move identity.
                existing = dest if state == 'complete' else src
                current = regular_identity(existing)
                require(read_stable_sha256(existing, current) == entry['verified']['sha256'],
                        'Relocation file does not match its readback digest')
            if state == 'complete':
                if out:
                    archived.append({**entry['verified'], 'archive_path': str(dest), 'archive_identity': current})
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            src, dest, state = relocation_state(root, entry)
            if state == 'pending':
                if os.name == 'nt':
                    os.rename(src, dest)  # Windows fails when destination exists; never copies.
                else:
                    # Atomic no-clobber creation; restart handles an interruption before unlink.
                    os.link(src, dest, follow_symlinks=False)
                    src.unlink()
            elif state == 'linked': src.unlink()
            require(file_identity(dest) == entry['identity'] and not src.exists(), 'Relocation postcheck failed')
            moved += 1
            if out:
                archived.append({**entry['verified'], 'archive_path': str(dest),
                                 'archive_identity': regular_identity(dest)})
        if out:
            require(all(regular_identity(item['archive_path']) == item['archive_identity'] for item in archived),
                    'An archived file changed before its relocation receipt was written')
            require_final_destinations((Path(item['archive_path']) for item in archived), staged_roots)
            save_json(out, {'version': ARCHIVE_RECEIPT_VERSION, 'kind': 'dit-archive-receipt',
                            'root': str(root), 'root_identity': directory_identity(root),
                            'staging_roots': sorted(map(str, staged_roots)), 'files': archived})
        return {'moved': moved, 'complete': len(entries)}
    finally:
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('snapshot'); p.add_argument('--root', required=True); p.add_argument('--out', required=True)
    p = sub.add_parser('check-source'); p.add_argument('--snapshot', required=True)
    p = sub.add_parser('photo-selection', help='Plan photo transfers from a full-card snapshot')
    p.add_argument('--snapshot', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--include-unmarked', action='append', default=[], metavar='GROUP',
                   help='Archive this confirmed unmarked group (repeat for more groups)')
    p.add_argument('--skip-remaining-unmarked', action='store_true',
                   help='Skip unmarked groups not explicitly included')
    p = sub.add_parser('verify-fastcopy')
    for arg in ('log', 'manifest', 'out'): p.add_argument('--' + arg, required=True)
    p.add_argument('--exit-code', required=True, type=int)
    p = sub.add_parser('verify-sha256-manifests')
    for arg in ('source-log', 'target-log', 'manifest', 'out'): p.add_argument('--' + arg, required=True)
    p = sub.add_parser('transfer-plan', help='Freeze approved paths and create a new owned stage')
    for arg in ('source-root', 'target-root', 'paths', 'out', 'files-from'):
        p.add_argument('--' + arg, required=True)
    p.add_argument('--list-format', choices=('rsync', 'fastcopy'), default='rsync')
    p = sub.add_parser('transfer-check', help='Check staged copy progress by size')
    p.add_argument('--plan', required=True)
    p = sub.add_parser('verify-transfer', help='Create a DIT receipt in one SHA-256 readback pass')
    p.add_argument('--plan', required=True); p.add_argument('--out', required=True)
    p.add_argument('--source-receipt'); p.add_argument('--progress', action='store_true')
    p = sub.add_parser('cleanup-plan', help='Preview cleanup of a DIT-owned stage after final archival proof')
    for arg in ('transfer-plan', 'receipt', 'archives', 'out'):
        p.add_argument('--' + arg, required=True)
    p = sub.add_parser('cleanup-apply', help='Apply an inspected cleanup preview')
    p.add_argument('--plan', required=True)
    p.add_argument('--confirm', action='store_true', required=True)
    p = sub.add_parser('card-clear-plan', help='Preview an explicitly scoped clear of a verified SD card')
    for arg in ('card-root', 'snapshot', 'out'):
        p.add_argument('--' + arg, required=True)
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument('--paths', help='Approved card-relative paths as a JSON array')
    scope.add_argument('--rejected-only', action='store_true', help='Propose all explicitly rejected photo groups')
    p.add_argument('--archives', help='Formal archive evidence for the selected non-rejected files')
    p = sub.add_parser('card-clear-apply', help='Confirm the exact card mount path interactively before deleting')
    p.add_argument('--plan', required=True)
    p.add_argument('--confirm', required=True, metavar='PLAN_SHA256', help='Reviewed plan digest; the terminal also asks for the card root')
    p.add_argument('--report', required=True, help='New off-card JSON Lines execution report')
    p = sub.add_parser('card-clear-check', help='Identify a card or reconcile it with a clear preview without writing')
    check = p.add_mutually_exclusive_group(required=True)
    check.add_argument('--card-root', help='Identify the current mounted SD card and summarize raw selection flags')
    check.add_argument('--plan', help='Reconcile the current card with an approved preview')
    p = sub.add_parser('index-plan')
    for arg in ('root', 'index', 'changes', 'out'): p.add_argument('--' + arg, required=True)
    p.add_argument('--separator', help='Only supply the separator already used by this library')
    p = sub.add_parser('index-apply'); p.add_argument('--plan', required=True)
    p = sub.add_parser('index-check'); p.add_argument('--root', required=True); p.add_argument('--index', required=True); p.add_argument('--separator')
    p = sub.add_parser('relocate-plan')
    for arg in ('root', 'mapping', 'out'): p.add_argument('--' + arg, required=True)
    p.add_argument('--receipt')
    p = sub.add_parser('relocate-apply'); p.add_argument('--plan', required=True)
    p.add_argument('--out', help='Save the archive identity receipt for a verified transfer')
    args = parser.parse_args()
    try:
        if args.command == 'snapshot':
            data = snapshot(args.root); save_json(args.out, data); result = {'files': len(data['files'])}
        elif args.command == 'check-source': result = verify_snapshot(args.snapshot)
        elif args.command == 'photo-selection':
            data = save_photo_selection(args.snapshot, args.out, args.include_unmarked,
                                        args.skip_remaining_unmarked)
            result = {k: data[k] for k in ('status', 'rule', 'counts')}
            if data['status'] == 'blocked':
                print(json.dumps(result, ensure_ascii=False))
                parser.exit(1, 'ERROR: Photo selection requires review; see the output issues.\n')
        elif args.command == 'verify-fastcopy':
            manifest = read_json(args.manifest)
            if isinstance(manifest, dict):
                owned_stage(manifest)
                manifest = manifest['files']
            data = verify_fastcopy(args.log, manifest, args.exit_code)
            save_json(args.out, data); result = {'verified_files': len(data['files'])}
        elif args.command == 'verify-sha256-manifests':
            data = verify_sha256_manifests(args.source_log, args.target_log, read_json(args.manifest))
            save_json(args.out, data); result = {'verified_files': len(data['files'])}
        elif args.command == 'transfer-plan':
            result = build_transfer(args.source_root, args.target_root, read_json(args.paths), args.out,
                                    args.files_from, args.list_format)
        elif args.command == 'transfer-check':
            result = transfer_progress(read_json(args.plan))
        elif args.command == 'verify-transfer':
            plan = read_json(args.plan)
            out = outside_roots(args.out, Path(plan['source_root']), Path(plan['target_root']))
            require(not out.exists(), 'Use a new transfer receipt path')
            previous = read_json(args.source_receipt) if args.source_receipt else None
            data = verify_transfer(plan, previous, args.progress)
            save_json(out, data)
            result = {'verified_files': len(data['files']), 'bytes_read': data['bytes_read'],
                      'reused_source_hashes': data['reused_source_hashes']}
        elif args.command == 'cleanup-plan':
            plan = read_json(args.transfer_plan)
            out = outside_roots(args.out, Path(plan['source_root']), Path(plan['target_root']))
            data = build_cleanup(plan, read_json(args.receipt), read_json(args.archives), read_csv)
            save_json(out, data)
            result = {'preview': True, 'entries': len(data['entries']), 'stage': plan['target_root']}
        elif args.command == 'cleanup-apply':
            data = read_json(args.plan)
            plan = data['transfer_plan']
            lock = outside_roots(args.plan + '.lock', Path(plan['source_root']), Path(plan['target_root']))
            with lock.open('x', encoding='utf-8') as stream:
                stream.write(str(os.getpid()))
            try:
                result = apply_cleanup(data, read_csv, args.plan + '.finalizing.json')
            finally:
                lock.unlink()
        elif args.command == 'card-clear-plan':
            root = Path(args.card_root)
            out = outside_roots(args.out, root.resolve())
            require(not out.exists(), 'Use a new card clear plan path')
            data = build_card_clear(root, read_json(args.snapshot), read_json(args.paths) if args.paths else None,
                                    args.archives, snapshot, read_csv)
            save_json(record_destination(out, root, data['archive_proofs']), data)
            result = clear_summary(data)
        elif args.command == 'card-clear-apply':
            result = apply_card_clear(read_json(args.plan), args.confirm, args.report, snapshot, read_csv,
                                      plan_path=args.plan)
        elif args.command == 'card-clear-check':
            result = (card_clear_status(read_json(args.plan), snapshot) if args.plan
                      else inspect_card(args.card_root, snapshot))
        elif args.command == 'index-plan':
            data = make_plan(args.root, args.index, read_json(args.changes), args.separator)
            save_json(args.out, data); result = {k: data[k] for k in ('affected_rows', 'total_rows')}
        elif args.command == 'index-apply': result = apply_plan(read_json(args.plan))
        elif args.command == 'relocate-plan':
            data = relocation_plan(args.root, read_json(args.mapping), args.receipt)
            save_json(args.out, data); result = {'planned_files': len(data['files'])}
        elif args.command == 'relocate-apply': result = apply_relocation(read_json(args.plan), args.plan, args.out)
        else:
            rows = read_csv(Path(args.index).read_bytes())
            validate_rows(Path(args.root).resolve(strict=True), rows, set(range(len(rows))), args.separator)
            result = {'checked_rows': len(rows)}
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(1, f'ERROR: {exc}\n')


if __name__ == '__main__':
    main()
