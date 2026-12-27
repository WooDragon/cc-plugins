"""Bind card originals to current formal archives for an authorized card clear."""
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys

from dit_cleanup import check_archived_file, check_index, checked_archive_root
from dit_fs import directory_identity, read_json, require
from dit_transfer import (SHA256, check_video_extension, outside_roots, receipt_files, recorded_stages,
                          require_final_destinations, within_staging)


def intermediate_files(root, spec, stages):
    if not spec.get('source_receipt'):
        return {}
    receipt = read_json(outside_roots(spec['source_receipt'], root))
    target = Path(receipt['target_root'])
    earlier_stages = recorded_stages(receipt)
    require(receipt['version'] == 1 and not receipt['previous_receipt_sha256'] and
            target in earlier_stages and earlier_stages <= stages and not root.is_relative_to(target),
            'First-leg receipt does not belong to the archive staging chain')
    entries = receipt_files(receipt)
    require(all(Path(name).is_relative_to(target) for name in entries), 'Invalid first-leg receipt path')
    return entries


def require_separate_volume(archived, original):
    require(archived['device'] != original['device'], 'The final archive is on the original card volume')


def nfs_mounts():
    # The legacy receipts have no server/export ID. The live table can only attest to the current NFS mount.
    require(sys.platform == 'darwin', 'Archive root or volume changed')
    try:
        mount_info = subprocess.run(['/usr/bin/nfsstat', '-m', '-f', 'JSON'], check=True, capture_output=True,
                                    timeout=15).stdout
        return {source: Path(info['Mount Point']) for source, info in json.loads(mount_info).items()}
    except (AttributeError, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError('Cannot verify the current NFS archive mounts') from exc


def archive_mount(root, device, mounts):
    matching = [(point, source) for source, point in mounts.items() if root.is_relative_to(point)]
    require(matching, 'Archive root or volume changed: no active NFS mount')
    point, source = max(matching, key=lambda pair: len(pair[0].parts))
    require(sum(path == point for path, _ in matching) == 1 and os.path.ismount(point) and
            directory_identity(point)['device'] == device, 'Archive root or volume changed: NFS mount differs')
    return {'point': str(point), 'source': source}


def archive_proofs(card, entries, specs, read_csv, verify_content=False, *, advance=None):
    """Check only approved non-waived originals, without opening any staging media."""
    if not entries:
        return {}
    require(isinstance(specs, list) and specs, 'Non-rejected originals require formal archive evidence')
    originals = {str(card / name): (name, entry) for name, entry in entries.items()}
    found, archived_paths = {}, set()
    mounts = None
    for spec in specs:
        proof_path = outside_roots(spec['receipt'], card)
        receipt = read_json(proof_path)
        root, root_identity = checked_archive_root(receipt)
        recorded_root = receipt['root_identity']
        stages = recorded_stages(receipt)
        require(not root.is_relative_to(card) and not card.is_relative_to(root),
                'The archive library and original card must be disjoint')
        mount = None
        if root_identity != recorded_root:
            require(root_identity == {**recorded_root, 'device': root_identity['device']},
                    'Archive root or volume changed')
            if mounts is None:
                mounts = nfs_mounts()
            mount = archive_mount(root, root_identity['device'], mounts)
        earlier = intermediate_files(card, spec, stages)
        items, videos, destinations = [], set(), {}
        for item in receipt['files']:
            medium = earlier.get(item['source'])
            origin = medium['source'] if medium else item['source']
            if origin not in originals:
                continue
            name, entry = originals[origin]
            require(name not in found and item['size'] == entry['identity']['size'] and
                    SHA256.fullmatch(item['sha256']), f'Duplicate or invalid archive evidence for {name}')
            if medium:
                require(medium['identity'] == item['source_identity'] and medium['sha256'] == item['sha256'],
                        f'Intermediate receipt differs from final archive evidence for {name}')
            source_id = medium['source_identity'] if medium else item['source_identity']
            require(source_id == entry['identity'], f'Archive evidence does not bind the card file {name}')
            dest = Path(item['archive_path'])
            require(dest.is_relative_to(root) and dest != root and dest.resolve(strict=True) == dest and
                    within_staging(Path(item['path']), stages) and dest not in archived_paths,
                    f'Archive is outside its library or duplicated: {dest}')
            identity = item['archive_identity']
            require_separate_volume(identity, source_id)
            if mount:
                require(identity['device'] == recorded_root['device'], f'Archived file crossed a volume: {dest}')
                identity = {**identity, 'device': root_identity['device']}
                require_separate_volume(identity, source_id)
                item = {**item, 'archive_identity': identity, 'usable_change_time': False}
            if check_video_extension(dest, origin, item['source'], item['path']):
                videos.add(dest)
            check_archived_file(root, dest, item, verify_content, advance=advance)
            archived_paths.add(dest)
            destinations[dest.relative_to(root).as_posix()] = name
            found[name] = {'path': str(dest), 'root': str(root), 'sha256': item['sha256'], 'receipt': str(proof_path),
                           'identity': identity}
            if mount:
                found[name]['rebound_nfs_mount'] = mount
            items.append(item)
        if not items:
            continue
        require_final_destinations((Path(item['archive_path']) for item in items), stages)
        index = spec['index']
        require(index or not videos, 'A video archive requires its published index for card clear')
        companions = check_index(root, index, items, videos, spec.get('separator'), read_csv) if index else {}
        for destination, name in destinations.items():
            if entries[name]['kind'] != 'video-companion':
                continue
            links = companions.get(destination, set())
            require(len(links) == 1 and all(entries[destinations[link]]['kind'] == 'video' and
                                            PurePosixPath(destinations[link]).parent == PurePosixPath(name).parent
                                            for link in links),
                    f'Video companion needs an exact checked index link to its selected source video: {name}')
        if mount:
            require(directory_identity(root) == root_identity, 'Archive root or volume changed during verification')
    require(found.keys() == entries.keys(), 'Missing formal archive evidence for one or more non-rejected originals')
    return found
