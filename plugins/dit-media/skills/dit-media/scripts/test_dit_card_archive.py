import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch

from dit_card_archive import archive_proofs
from dit_cleanup import archive_root
from dit_fs import directory_identity, read_stable_sha256, regular_identity
from dit_tools import read_csv
from dit_transfer import ARCHIVE_RECEIPT_VERSION


class NfsArchiveProofTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.card = self.base / 'card'
        self.card.mkdir()
        self.mount = self.base / 'NFS Archive'
        self.mount.mkdir()
        self.old_device = directory_identity(self.mount)['device'] + 1
        self.card_device = self.old_device + 1
        self.export = 'nas.example.test:/archive'
        mount_table = patch('dit_card_archive.subprocess.run', side_effect=self.mount_information)
        self.mount_table = mount_table.start()
        self.addCleanup(mount_table.stop)
        for override in (patch('dit_card_archive.sys.platform', 'darwin'),
                         patch('dit_card_archive.os.path.ismount', side_effect=lambda path: path == self.mount)):
            override.start()
            self.addCleanup(override.stop)

    def mount_information(self, *args, **kwargs):
        return self.nfsstat_result({self.export: {'Mount Point': str(self.mount)}})

    def nfsstat_result(self, mounts):
        return subprocess.CompletedProcess([], 0, stdout=json.dumps(mounts).encode())

    def make_archive(self, library, names, *, remounted=True):
        root = self.mount / library
        root.mkdir()
        stage = root / 'completed-stage'
        root_identity = directory_identity(root)
        if remounted:
            root_identity['device'] = self.old_device
        data = {'kind': 'dit-archive-receipt', 'version': ARCHIVE_RECEIPT_VERSION, 'root': str(root),
                'root_identity': root_identity, 'staging_roots': [str(stage)], 'files': []}
        entries = {}
        for name in names:
            source, dest = self.card / name, root / name
            content = name.encode()
            source.write_bytes(content)
            dest.write_bytes(content)
            source_identity = {**regular_identity(source), 'device': self.card_device}
            entries[name] = {'identity': source_identity, 'kind': 'photo'}
            data['files'].append({'source': str(source), 'source_identity': source_identity, 'path': str(stage / name),
                                  'size': len(content), 'sha256': hashlib.sha256(content).hexdigest().upper(),
                                  'archive_path': str(dest), 'usable_change_time': True,
                                  'archive_identity': {**regular_identity(dest), 'device': root_identity['device']}})
        receipt = self.base / f'{library}.json'
        self.write_receipt(receipt, data)
        return data, entries, {'receipt': str(receipt), 'index': None}

    def write_receipt(self, path, data):
        Path(path).write_text(json.dumps(data), encoding='utf-8')

    def test_remount_checks_which_exact_paths_exist_then_reads_each_once(self):
        photo, entries, spec = self.make_archive('photos', ['one.ARW', 'two.JPG'])
        second, second_entries, second_spec = self.make_archive('other-photos', ['three.ARW'])
        entries.update(second_entries)
        with patch('dit_cleanup.read_stable_sha256', wraps=read_stable_sha256) as readback:
            preview = archive_proofs(self.card, entries, [spec, second_spec], read_csv)
            self.mount_table.assert_called_once_with(['/usr/bin/nfsstat', '-m', '-f', 'JSON'], check=True,
                                                     capture_output=True, timeout=15)
            readback.assert_not_called()
            self.mount_table.reset_mock()
            verified = archive_proofs(self.card, entries, [spec, second_spec], read_csv, verify_content=True)
            self.mount_table.assert_called_once()
            self.assertEqual(verified, preview)
            items = photo['files'] + second['files']
            expected_calls = [call(Path(item['archive_path']), regular_identity(item['archive_path']), None)
                              for item in items]
            self.assertEqual(readback.call_args_list, expected_calls)
        for item in items:
            dest = item['archive_path']
            proof = preview[Path(dest).name]
            self.assertEqual(proof['path'], dest)
            self.assertEqual(proof['identity'], regular_identity(dest))
            self.assertEqual(proof['rebound_nfs_mount'], {'point': str(self.mount), 'source': self.export})
        with self.assertRaisesRegex(ValueError, 'Archive root or volume changed'):
            archive_root(photo)

    def test_unchanged_volume_skips_mount_query_and_preserves_existing_checks(self):
        _, entries, spec = self.make_archive('photos', ['one.ARW'], remounted=False)
        with patch('dit_cleanup.read_stable_sha256') as readback:
            verified = archive_proofs(self.card, entries, [spec], read_csv, verify_content=True)
            readback.assert_not_called()
        self.mount_table.assert_not_called()
        self.assertNotIn('rebound_nfs_mount', verified['one.ARW'])

    def test_mount_table_fallback_and_unsupported_platform_fail_closed(self):
        _, entries, spec = self.make_archive('photos', ['one.ARW'])
        self.mount_table.side_effect = None
        self.mount_table.return_value = self.nfsstat_result({})
        with self.assertRaisesRegex(ValueError, 'no active NFS mount'):
            archive_proofs(self.card, entries, [spec], read_csv)
        self.mount_table.return_value = self.nfsstat_result({self.export: {'Mount Point': str(self.mount)}})
        with patch('dit_card_archive.os.path.ismount', return_value=False), \
                self.assertRaisesRegex(ValueError, 'NFS mount differs'):
            archive_proofs(self.card, entries, [spec], read_csv)
        self.mount_table.reset_mock()
        with patch('dit_card_archive.sys.platform', 'linux'), \
                self.assertRaisesRegex(ValueError, 'Archive root or volume changed'):
            archive_proofs(self.card, entries, [spec], read_csv)
        self.mount_table.assert_not_called()

    def test_rejects_replaced_root_file_symlink_and_other_device(self):
        archive, entries, spec = self.make_archive('photos', ['one.ARW'])
        original = archive['files'][0]['archive_identity'].copy()
        archive['root_identity']['inode'] += 1
        self.write_receipt(spec['receipt'], archive)
        with self.assertRaisesRegex(ValueError, 'Archive root or volume changed'):
            archive_proofs(self.card, entries, [spec], read_csv)
        archive['root_identity']['inode'] -= 1
        for field, reason in [('device', 'Archived file crossed a volume'), ('inode', 'Archived file changed'),
                              ('mtime_ns', 'Archived file changed'), ('ctime_ns', 'Archived file changed')]:
            with self.subTest(field=field):
                archive['files'][0]['archive_identity'] = {**original, field: original[field] + 10}
                self.write_receipt(spec['receipt'], archive)
                with self.assertRaisesRegex(ValueError, reason):
                    archive_proofs(self.card, entries, [spec], read_csv)
        archive['files'][0]['archive_identity'] = original
        self.write_receipt(spec['receipt'], archive)
        formal = Path(archive['files'][0]['archive_path'])
        moved = formal.with_name('other.ARW')
        formal.rename(moved)
        with self.assertRaises(FileNotFoundError):
            archive_proofs(self.card, entries, [spec], read_csv)
        formal.symlink_to(moved)
        with self.assertRaisesRegex(ValueError, 'Archive is outside its library'):
            archive_proofs(self.card, entries, [spec], read_csv)

    def test_source_identity_and_formal_digest_must_still_match(self):
        archive, entries, spec = self.make_archive('photos', ['one.ARW'])
        rebased = archive_proofs(self.card, entries, [spec], read_csv)
        self.export = 'another-nas.example.test:/archive'
        other_export = archive_proofs(self.card, entries, [spec], read_csv)
        self.assertNotEqual(rebased, other_export)
        item = archive['files'][0]
        item['sha256'] = hashlib.sha256(b'wrong data').hexdigest().upper()
        self.write_receipt(spec['receipt'], archive)
        with self.assertRaisesRegex(ValueError, 'Archived file digest changed'):
            archive_proofs(self.card, entries, [spec], read_csv, verify_content=True)
        entries['one.ARW']['identity']['inode'] += 1
        with self.assertRaisesRegex(ValueError, 'does not bind the card file'):
            archive_proofs(self.card, entries, [spec], read_csv)
