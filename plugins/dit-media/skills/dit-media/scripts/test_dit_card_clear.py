from concurrent.futures import CancelledError
import json
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import patch

import dit_tools as dit
from dit_card_clear import apply_card_clear, build_card_clear, card_clear_status, clear_summary, inspect_card
from dit_card_volume import mac_sd
from dit_fs import directory_identity, read_stable_sha256, record_digest, regular_identity, save_json
from dit_transfer import build_transfer, verify_transfer
from test_photo_selection import PHOTOMATE_DECLARATION, PHOTOMATE_STRUCTURE, XMP_START


@unittest.skipUnless(os.name == 'posix', 'The descriptor-based execution requires POSIX')
class CardClearTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dit-card-clear-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.card = self.root / 'card'
        self.card.mkdir()
        self.volume = {'root_identity': directory_identity(self.card), 'device_node': '/dev/mock-sd',
                       'volume_uuid': 'synthetic-volume'}
        probe = patch('dit_card_clear.card_volume', return_value=self.volume)
        self.volume_probe = probe.start()
        self.addCleanup(probe.stop)
        for name in ('card_clear_terminal', 'require_foreground_terminal', 'confirm_card_path'):
            terminal = patch(f'dit_card_clear.{name}')
            terminal.start()
            self.addCleanup(terminal.stop)
        self.report = self.root / 'clear.jsonl'

    def write(self, name, data=b'fixture'):
        path = self.card / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def rejected(self, group='DCIM/a'):
        names = [group + '.ARW', group + '.JPG', group + '.xmp']
        for name in names[:-1]:
            self.write(name)
        self.write(names[-1], (XMP_START + '<r:Description dm:pick="-1" n:Flag="-1"/></r:RDF>').encode())
        return names

    def preview(self, paths=None, archives=None):
        return build_card_clear(str(self.card), dit.snapshot(self.card), paths, archives, dit.snapshot, dit.read_csv)

    def apply(self, plan):
        return apply_card_clear(plan, record_digest(plan), self.report, dit.snapshot, dit.read_csv)

    def test_rejected_only_ignores_archive_input_and_protects_other_card_contents(self):
        names = self.rejected()
        additional = self.rejected('DCIM/sub/a')
        self.write('DCIM/unmarked.NEF')
        self.write('PRIVATE/kept.MP4')
        self.write('DCIM/orphan.xmp', (XMP_START + '<r:Description dm:pick="-1"/></r:RDF>').encode())
        self.write('DCIM/._unmarked.NEF')
        plan = self.preview(archives=str(self.root / 'nonexistent-archive.json'))
        self.assertEqual(set(plan['entries']), set(names + additional))
        self.assertEqual(clear_summary(plan)['without_backup_check'], 6)
        self.assertIsNone(plan['archives'])
        with self.assertRaisesRegex(ValueError, 'complete same-name photo group'):
            self.preview(names[:-1])
        with self.assertRaisesRegex(ValueError, 'published|formal archive evidence'):
            self.preview(['PRIVATE/kept.MP4'])
        limited = self.preview(names)
        with self.assertRaisesRegex(ValueError, 'Confirmation must match'):
            apply_card_clear(limited, 'yes', self.report, dit.snapshot, dit.read_csv)
        self.assertFalse(self.report.exists())
        self.assertEqual(self.apply(limited)['absent'], names)
        self.assertEqual(set(dit.snapshot(self.card)['files']), set(additional + [
            'DCIM/unmarked.NEF', 'PRIVATE/kept.MP4', 'DCIM/orphan.xmp', 'DCIM/._unmarked.NEF']))
        self.assertTrue((self.card / 'DCIM').is_dir())

    def test_nfs_apply_overlaps_readback_and_preserves_original_on_either_failure(self):
        name = 'PRIVATE/clip.MP4'
        source = self.write(name)
        archive = self.root / 'archive'
        archive.mkdir()
        target = archive / 'clip.MP4'
        target.write_bytes(source.read_bytes())
        identity = regular_identity(target)
        proofs = {name: {'path': str(target), 'root': str(archive), 'identity': identity,
                         'sha256': read_stable_sha256(target, identity),
                         'rebound_nfs_mount': {'point': str(archive), 'source': 'fixture:/archive'}}}
        receipt_spec = self.root / 'archive-spec.json'
        save_json(receipt_spec, [])
        with patch('dit_card_clear.archive_proofs', return_value=proofs):
            plan = self.preview([name], str(receipt_spec))

        for failure in ('card', 'archive', None):
            with self.subTest(failure=failure):
                overlap = Barrier(2, timeout=5)
                stopped = Event()
                peer_cancelled = Event()

                def digest(path, expected, advance):
                    try:
                        return read_stable_sha256(path, expected, advance)
                    except CancelledError:
                        peer_cancelled.set()
                        raise

                def read_card(path, expected, advance=None):
                    overlap.wait()
                    if failure == 'card':
                        raise ValueError('card readback failed')
                    if failure == 'archive':
                        self.assertTrue(stopped.wait(5))
                    return digest(path, expected, advance)

                def verify_archive(*_, verify_content=False, advance=None):
                    if verify_content:
                        overlap.wait()
                        if failure == 'archive':
                            raise ValueError('archive readback failed')
                        if failure == 'card':
                            self.assertTrue(stopped.wait(5))
                        self.assertEqual(digest(target, identity, advance), proofs[name]['sha256'])
                    return proofs

                with patch('dit_card_clear.Event', return_value=stopped), \
                        patch('dit_card_clear.read_stable_sha256', side_effect=read_card), \
                        patch('dit_card_clear.archive_proofs', side_effect=verify_archive):
                    if failure is None:
                        self.assertEqual(self.apply(plan)['absent'], [name])
                    else:
                        with self.assertRaisesRegex(ValueError, f'{failure} readback failed'):
                            self.apply(plan)
                        self.assertTrue(peer_cancelled.is_set())
                        self.assertTrue(source.is_file())
                        self.assertFalse(self.report.exists())
                self.assertTrue(target.is_file())

    def test_diagnostic_recognizes_empty_card_without_a_plan(self):
        names = self.rejected()
        self.assertEqual(inspect_card(str(self.card), dit.snapshot)['counts']['rejected'], 1)
        for name in names:
            (self.card / name).unlink()
        data = inspect_card(str(self.card), dit.snapshot)
        self.assertEqual(data['selection_status'], 'ready')
        self.assertEqual(data['counts']['archive_files'], 0)
        self.assertFalse(self.report.exists())

    def test_changed_flags_or_conflicting_database_block_before_deletion(self):
        names = self.rejected()
        database = self.card / 'DCIM' / 'photopicker.sqlite'
        with sqlite3.connect(database) as connection:
            connection.execute('CREATE TABLE images (baseName TEXT, pick INTEGER)')
            connection.execute('INSERT INTO images VALUES (?, ?)', ('a', 1))
        with self.assertRaisesRegex(ValueError, 'Resolve current XMP'):
            self.preview()
        with sqlite3.connect(database) as connection:
            connection.execute('UPDATE images SET pick=-1')
        plan = self.preview()
        xmp = self.card / names[-1]
        original = xmp.stat()
        xmp.write_bytes(xmp.read_bytes().replace(b'="-1"', b'="01"'))
        os.utime(xmp, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertEqual(dit.snapshot(self.card), plan['snapshot'])
        with self.assertRaisesRegex(ValueError, 'Resolve current XMP'):
            self.apply(plan)
        self.assertTrue(all((self.card / name).exists() for name in names))
        self.assertFalse(self.report.exists())

    def test_mount_replacement_or_link_blocks_before_deletion(self):
        names = self.rejected()
        plan = self.preview()
        self.volume_probe.return_value = {**self.volume, 'volume_uuid': 'another-card'}
        with self.assertRaisesRegex(ValueError, 'approved physical card or mount changed'):
            self.apply(plan)
        self.volume_probe.return_value = self.volume
        original = self.card / names[0]
        kept = self.root / 'outside.ARW'
        original.rename(kept)
        original.symlink_to(kept)
        with self.assertRaisesRegex(ValueError, 'Linked path'):
            self.apply(plan)
        self.assertEqual(kept.read_bytes(), b'fixture')
        self.assertFalse(self.report.exists())

    def test_exact_appledouble_is_only_passively_removed_and_unknown_type_blocks(self):
        names = self.rejected()
        hidden = 'DCIM/._a.ARW'
        self.write(hidden, b'ordinary hidden file')
        with self.assertRaisesRegex(ValueError, 'Unsafe same-name hidden companion'):
            self.preview()
        for records in ([(0, 38, 1)], [(1, 38, 1)], [(2, 50, 1), (2, 51, 1)],
                        [(9, 50, 32), (2, 51, 1)], [(9, 38, 1000)]):
            fake = struct.pack('>II16sH', 0x00051607, 0x00020000, b'Mac OS X', len(records))
            fake += b''.join(struct.pack('>III', *entry) for entry in records) + bytes(32)
            self.write(hidden, fake)
            with self.subTest(records=records), self.assertRaisesRegex(ValueError, 'AppleDouble'):
                self.preview()
        # Finder info followed by an empty resource fork, both in bounds.
        self.write(hidden, struct.pack('>II16sHIIIIII', 0x00051607, 0x00020000, b'Mac OS X', 2,
                                       9, 50, 32, 2, 82, 0) + bytes(32))
        plan = self.preview()
        self.assertEqual(clear_summary(plan)['possible_passive_appledouble'], 1)
        self.assertEqual(plan['entries'][names[0]]['possible_appledouble']['path'], hidden)
        actual_unlink = os.unlink
        requested = []

        def unlink_with_system_side_effect(name, *, dir_fd):
            requested.append(name)
            actual_unlink(name, dir_fd=dir_fd)
            if name == 'a.ARW':
                actual_unlink('._' + name, dir_fd=dir_fd)

        with patch('dit_card_clear.os.unlink', side_effect=unlink_with_system_side_effect):
            result = self.apply(plan)
        self.assertEqual(requested, ['a.ARW', 'a.JPG', 'a.xmp'])
        self.assertEqual(result['passive_appledouble_absent'], [hidden])
        self.assertEqual(result['unexpected'], [])

    def test_rejected_photo_cannot_waive_a_full_video_name_sidecar(self):
        self.write('DCIM/clip.MP4')
        collision = 'DCIM/clip.MP4'
        names = self.rejected(collision)
        with self.assertRaisesRegex(ValueError, 'Photo and video share the rejected group name'):
            self.preview()
        self.assertTrue(all((self.card / name).exists() for name in names))

    def test_casefold_collision_cannot_use_repaired_xmp_to_waive_archive(self):
        photo = 'DCIM/Straße.JPG'
        sidecar = 'DCIM/STRASSE.xmp'
        self.write(photo)
        xmp = self.write(sidecar, (XMP_START + '<r:Description dm:pick="-1">' + PHOTOMATE_STRUCTURE +
                                   '</r:Description>' + PHOTOMATE_DECLARATION + '</r:RDF>').encode())
        with self.assertRaisesRegex(ValueError, 'Resolve current XMP'):
            self.preview()

        old_selection = {'issues': [], 'groups': [{'group': 'DCIM/Straße', 'flag': 'rejected',
                                                    'files': [photo, sidecar]}]}
        with patch('dit_card_clear.plan_photo_selection', return_value=old_selection):
            old_plan = self.preview()
        with self.assertRaisesRegex(ValueError, 'Resolve current XMP'):
            self.apply(old_plan)
        self.assertTrue((self.card / photo).is_file() and xmp.is_file())
        self.assertFalse(self.report.exists())

        xmp.rename(self.card / 'DCIM/Straße.XMP')
        self.assertEqual(clear_summary(self.preview())['without_backup_check'], 2)

    def test_lightroom_flag_changed_during_prior_group_leaves_entire_next_group(self):
        first, second = self.rejected(), self.rejected('DCIM/b')
        plan = self.preview()
        xmp = self.card / second[-1]
        actual_unlink = os.unlink

        def change_next_group(name, *, dir_fd):
            actual_unlink(name, dir_fd=dir_fd)
            if name == 'a.xmp':
                xmp.write_bytes(xmp.read_bytes().replace(b'="-1"', b'=" 1"'))

        with patch('dit_card_clear.os.unlink', side_effect=change_next_group):
            with self.assertRaisesRegex(ValueError, 'Rejected XMP evidence changed|File changed before SHA-256'):
                self.apply(plan)
        self.assertTrue(all(not (self.card / name).exists() for name in first))
        self.assertTrue(all((self.card / name).exists() for name in second))
        self.assertEqual(json.loads(self.report.read_text().splitlines()[-1])['removed'], first)

    def test_photopicker_change_during_prior_group_leaves_next_group_intact(self):
        first, second = self.rejected(), self.rejected('DCIM/b')
        database = self.card / 'DCIM/photopicker.sqlite'
        with sqlite3.connect(database) as connection:
            connection.execute('CREATE TABLE images (baseName TEXT, pick INTEGER)')
            connection.executemany('INSERT INTO images VALUES (?, ?)', [('a', -1), ('b', -1)])
        plan = self.preview()
        actual_unlink = os.unlink

        def change_database(name, *, dir_fd):
            actual_unlink(name, dir_fd=dir_fd)
            if name == 'a.xmp':
                with sqlite3.connect(database) as connection:
                    connection.execute('UPDATE images SET pick=1 WHERE baseName="b"')

        with patch('dit_card_clear.os.unlink', side_effect=change_database):
            with self.assertRaisesRegex(ValueError, 'PhotoPicker evidence changed|Card directory changed'):
                self.apply(plan)
        self.assertTrue(all(not (self.card / name).exists() for name in first))
        self.assertTrue(all((self.card / name).exists() for name in second))

    def test_interrupted_clear_stops_preserves_flag_and_can_be_read_back(self):
        names = self.rejected()
        plan = self.preview()
        actual_unlink = os.unlink

        def fail_after_first(name, *, dir_fd):
            if name == 'a.JPG':
                raise OSError('synthetic busy entry')
            actual_unlink(name, dir_fd=dir_fd)

        with patch('dit_card_clear.os.unlink', side_effect=fail_after_first):
            with self.assertRaisesRegex(OSError, 'synthetic busy entry'):
                self.apply(plan)
        events = [json.loads(line) for line in self.report.read_text().splitlines()]
        self.assertEqual(events[-1], {'removed': [names[0]], 'event': 'stopped'})
        self.assertEqual(card_clear_status(plan, dit.snapshot)['retained'], names[1:])
        with self.assertRaisesRegex(ValueError, 'Card files changed since preview'):
            apply_card_clear(plan, record_digest(plan), self.root / 'retry.jsonl', dit.snapshot, dit.read_csv)

    def transfer(self, source, stage, names, label, prior=None):
        plan = self.root / (label + '-plan.json')
        build_transfer(source, stage, names, plan, self.root / (label + '.txt'), 'rsync')
        for name in names:
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, target)
        result = verify_transfer(dit.read_json(plan), prior)
        receipt = self.root / (label + '.json')
        save_json(receipt, result)
        return result, receipt

    def test_two_leg_archive_covers_video_and_exact_companion_without_touching_middle(self):
        names = ['PRIVATE/clip.MP4', 'PRIVATE/clipM01.XML']
        for name in names:
            self.write(name)
        middle = self.root / 'middle'
        first, first_path = self.transfer(self.card, middle, names, 'first')
        library = self.root / 'library'
        library.mkdir()
        stage = library / 'stage'
        final_transfer, final_path = self.transfer(middle, stage, names, 'second', first)
        destinations = [{'source': item['path'], 'destination': str(library / Path(item['path']).name)}
                        for item in final_transfer['files']]
        move = dit.relocation_plan(library, destinations, final_path)
        archive = self.root / 'archive.json'
        dit.apply_relocation(move, self.root / 'move.json', archive)
        primary = next(item for item in dit.read_json(archive)['files'] if item['archive_path'].endswith('.MP4'))
        index = library / 'index.csv'
        index.write_bytes(dit.csv_bytes([]))
        row = dict.fromkeys(dit.FIELDS, '')
        row.update(路径='clip.MP4', 大小=str(primary['size']), SHA256=primary['sha256'], 状态='已归档', 配套='clipM01.XML')
        dit.apply_plan(dit.make_plan(library, index, [{'before': None, 'after': row, 'evidence': {
            'receipt': str(archive), 'path': primary['archive_path']}}]))
        specs = self.root / 'archives.json'
        spec = {'receipt': str(archive), 'index': str(index)}
        save_json(specs, [spec])
        with self.assertRaisesRegex(ValueError, 'Missing formal archive evidence'):
            self.preview(names, specs)
        specs.unlink()
        save_json(specs, [{**spec, 'source_receipt': str(first_path)}])
        with self.assertRaisesRegex(ValueError, 'archive is on the original card volume'):
            self.preview(names, specs)
        # Both fixture trees share a filesystem. Only the separate-volume assertion is mocked here.
        with patch('dit_card_archive.require_separate_volume'):
            plan = self.preview(names, specs)
            summary = clear_summary(plan)
            self.assertEqual(summary['source_directories'], [{'path': str(self.card / 'PRIVATE'), 'basis': 'archive',
                                                               'files': 2, 'bytes': 14}])
            self.assertEqual(summary['formal_archive_directories'], [{'path': str(library), 'files': 2}])
            with self.assertRaisesRegex(ValueError, 'exact checked index link|exact verified companion link'):
                self.preview([names[1]], specs)
            original = Path(primary['archive_path'])
            moved = library / 'temporary-renamed.MP4'
            with patch('dit_card_clear.confirm_card_path', side_effect=lambda *_: original.rename(moved)):
                with self.assertRaises(FileNotFoundError):
                    self.apply(plan)
            self.assertTrue(all((self.card / name).exists() for name in names))
            self.assertFalse(self.report.exists())
            moved.rename(original)
            current = dit.read_json(archive)
            for item in current['files']:
                item['archive_identity'] = dit.regular_identity(item['archive_path'])
            archive.unlink()
            save_json(archive, current)
            plan = self.preview(names, specs)
            result = self.apply(plan)
        self.assertEqual(result['absent'], names)
        self.assertTrue(all((middle / name).exists() and (library / Path(name).name).exists() for name in names))

    def test_cli_rejects_ordinary_directory_without_test_mocks(self):
        self.rejected()
        baseline = self.root / 'card.json'
        save_json(baseline, dit.snapshot(self.card))
        result = subprocess.run([sys.executable, dit.__file__, 'card-clear-plan', '--snapshot', str(baseline),
                                 '--card-root', str(self.card), '--rejected-only', '--out', str(self.root / 'clear.json')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('canonical mount root', result.stderr)
        self.assertFalse((self.root / 'clear.json').exists())


class VolumeTests(unittest.TestCase):
    def test_macos_native_sd_partition_requires_matching_physical_parent_when_unspecified(self):
        root = Path('/Volumes/Synthetic Card')
        partition = {'MountPoint': str(root), 'BusProtocol': 'Secure Digital', 'WholeDisk': False,
                     'RemovableMedia': True, 'VolumeUUID': 'fixture-volume',
                     'DeviceNode': '/dev/disk42s1', 'ParentWholeDisk': 'disk42'}
        parent = {'DeviceIdentifier': 'disk42', 'BusProtocol': 'Secure Digital', 'WholeDisk': True,
                  'VirtualOrPhysical': 'Physical', 'RemovableMedia': True}
        with patch('dit_card_volume.mac_plist', side_effect=[partition, parent]) as diskutil:
            self.assertEqual(mac_sd(root), {'device_node': '/dev/disk42s1', 'volume_uuid': 'fixture-volume',
                                           'reader': 'native SD'})
            diskutil.assert_called_with(['/usr/sbin/diskutil', 'info', '-plist', 'disk42'])

        for change in ({'VirtualOrPhysical': 'Virtual'}, {'ParentWholeDisk': 'disk9'},
                       {'DeviceNode': '/dev/disk42'}, {'WholeDisk': True}):
            with self.subTest(partition=change), patch('dit_card_volume.mac_plist',
                                                        return_value={**partition, **change}) as diskutil:
                with self.assertRaises(ValueError):
                    mac_sd(root)
                diskutil.assert_called_once()
        for change in ({'VirtualOrPhysical': 'Virtual'}, {'DeviceIdentifier': 'disk9'}, {'WholeDisk': False},
                       {'BusProtocol': 'USB'}, {'RemovableMedia': False}):
            with self.subTest(parent=change), patch('dit_card_volume.mac_plist',
                                                     side_effect=[partition, {**parent, **change}]):
                with self.assertRaises(ValueError):
                    mac_sd(root)

    def test_macos_rejects_generic_usb_disk_image_and_unverified_card(self):
        root = Path('/Volumes/Synthetic Card')
        record = {'MountPoint': str(root), 'BusProtocol': 'Secure Digital', 'VirtualOrPhysical': 'Physical',
                  'RemovableMedia': True, 'VolumeReadOnly': False, 'MediaReadOnly': False,
                  'VolumeUUID': 'fixture-volume', 'DeviceNode': '/dev/disk42s1'}
        with patch('dit_card_volume.subprocess.run') as run:
            run.return_value.stdout = plistlib.dumps(record)
            self.assertEqual(mac_sd(root)['volume_uuid'], 'fixture-volume')
            self.assertEqual(run.call_args.args[0], ['/usr/sbin/diskutil', 'info', '-plist', str(root)])
            for change in ({'BusProtocol': 'USB'}, {'VirtualOrPhysical': 'Virtual'}, {'RemovableMedia': False},
                           {'MountPoint': '/Volumes/Other'}, {'VolumeUUID': ''}, {'VolumeReadOnly': True}):
                run.return_value.stdout = plistlib.dumps({**record, **change})
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'physical SD|known physical SD reader'):
                    mac_sd(root)

    def test_macos_usb_reader_must_own_the_exact_disk_and_have_camera_layout(self):
        with tempfile.TemporaryDirectory(prefix='dit-usb-reader-') as temp:
            root = Path(temp).resolve()
            record = {'MountPoint': str(root), 'BusProtocol': 'USB', 'RemovableMedia': True, 'Ejectable': True,
                      'Internal': False, 'WholeDisk': False, 'FilesystemType': 'exfat', 'VolumeUUID': 'fixture-volume',
                      'DeviceNode': '/dev/disk42s1', 'ParentWholeDisk': 'disk42'}
            parent = {'BusProtocol': 'USB', 'DeviceIdentifier': 'disk42', 'WholeDisk': True, 'Internal': False,
                      'VirtualOrPhysical': 'Physical', 'RemovableMedia': True, 'Ejectable': True}
            attached = {'idVendor': 0x21C4, 'idProduct': 0xB067,
                        'IORegistryEntryChildren': [{'IORegistryEntryChildren': [{'BSD Name': 'disk42'}]}]}
            with patch('dit_card_volume.mac_plist', side_effect=[record, parent, [attached]]):
                with self.assertRaises(FileNotFoundError):
                    mac_sd(root)
            (root / 'DCIM').mkdir()
            with patch('dit_card_volume.mac_plist', side_effect=[record, parent, [attached]]):
                self.assertEqual(mac_sd(root)['reader'], 'Lexar RW310')
            wrong_id = {**attached, 'idVendor': 0xffff}
            unrelated = {**attached, 'IORegistryEntryChildren': [{'BSD Name': 'disk1'}]}
            under_unknown_hub = {**attached, 'IORegistryEntryChildren': [wrong_id]}
            for tree in ([wrong_id], [unrelated, wrong_id], [under_unknown_hub]):
                with patch('dit_card_volume.mac_plist', side_effect=[record, parent, tree]):
                    with self.assertRaisesRegex(ValueError, 'not bound to a supported SD card reader'):
                        mac_sd(root)
