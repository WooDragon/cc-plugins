from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import dit_tools as dit
from dit_cleanup import apply_cleanup, build_cleanup
from dit_transfer import MARKER, build_transfer, transfer_progress, verify_transfer


class TransferTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='dit-transfer-test-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.card = self.root / 'card'
        self.records = self.root / 'records'
        self.records.mkdir()
        self.photo = 'DCIM/机身 A/#照相.JPG'
        self.video = 'PRIVATE/电影.MP4'
        self.media = {self.photo: b'photo bytes', self.video: b'video bytes'}
        for name, data in self.media.items():
            self.write(self.card / name, data)

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def plan(self, source, dest, names, label, format='rsync'):
        plan, whitelist = (self.records / f'{label}.{ext}' for ext in ('json', 'txt'))
        build_transfer(source, dest, names, plan, whitelist, format)
        return dit.read_json(plan), whitelist

    def copy(self, plan):
        for item in plan['files']:
            self.write(Path(item['path']), Path(item['source']).read_bytes())

    def receipt(self, plan, label, previous=None):
        receipt = verify_transfer(plan, previous)
        path = self.records / f'{label}-receipt.json'
        dit.save_json(path, receipt)
        return receipt, path

    def archive(self, plan, receipt, library, label, use_index=False):
        destinations = [{'source': item['path'], 'destination': str(library / 'archive' / item['relative'])}
                        for item in plan['files']]
        relocation = dit.relocation_plan(library, destinations, receipt)
        proof_path = self.records / f'{label}-archive.json'
        dit.apply_relocation(relocation, self.records / f'{label}-move.json', proof_path)
        proof = dit.read_json(proof_path)
        index_path = library / 'index.csv'
        if use_index:
            index_path.write_bytes(dit.csv_bytes([]))
            changes = []
            for item in proof['files']:
                name = Path(item['archive_path']).relative_to(library).as_posix()
                row = dict.fromkeys(dit.FIELDS, '')
                row.update(路径=name, 原名=Path(name).name, 来源='卡:' + name, 大小=str(item['size']),
                           SHA256=item['sha256'], 校验='SHA256', 状态='已归档')
                changes.append({'before': None, 'after': row,
                                'evidence': {'receipt': str(receipt), 'path': item['path']}})
            dit.apply_plan(dit.make_plan(library, index_path, changes))
        return {'receipt': str(proof_path), 'index': str(index_path) if use_index else None}, proof['files']

    def test_whitelist_progress_and_single_pass_readback(self):
        stage = self.root / 'stage'
        plan, whitelist = self.plan(self.card, stage, list(self.media), 'direct')
        self.assertEqual(whitelist.read_text().splitlines(), [f'./{name}' for name in sorted(self.media)])
        self.assertEqual(transfer_progress(plan)['size_matched_files'], 0)
        self.copy(plan)
        self.assertEqual(transfer_progress(plan)['size_matched_files'], 2)
        stderr = io.StringIO()
        with patch('dit_transfer.read_stable_sha256', wraps=dit.read_stable_sha256) as reads, redirect_stderr(stderr):
            receipt = verify_transfer(plan, progress=True)
        self.assertCountEqual([call.args[0] for call in reads.call_args_list],
                              [self.card / p for p in self.media] + [stage / p for p in self.media])
        self.assertEqual(receipt['bytes_read'], 2 * sum(map(len, self.media.values())))
        self.assertEqual(json.loads(stderr.getvalue().splitlines()[-1])['verified_files'], 2)

    def test_same_size_corruption_and_transfer_replacement_cannot_form_receipt(self):
        plan, _ = self.plan(self.card, self.root / 'stage', list(self.media), 'direct')
        self.copy(plan)
        path = self.root / 'stage' / self.photo
        original = path.read_bytes()
        path.write_bytes(b'x' * len(original))
        with self.assertRaisesRegex(ValueError, 'SHA-256 differs'):
            verify_transfer(plan)
        path.write_bytes(original)
        reads = dit.read_stable_sha256

        def mutate(after_path, identity, advance):
            data = reads(after_path, identity, advance)
            if after_path == self.root / 'stage' / self.video:
                path.write_bytes(b'x' * len(original))
            return data

        with patch('dit_transfer.read_stable_sha256', side_effect=mutate):
            with self.assertRaisesRegex(ValueError, 'changed after readback'):
                verify_transfer(plan)

    def test_split_receipts_only_reuse_exact_unchanged_approved_subset(self):
        middle = self.root / 'middle'
        with patch('dit_transfer.usable_change_time', return_value=True):
            first, _ = self.plan(self.card, middle, list(self.media), 'first')
        self.copy(first)
        previous = verify_transfer(first)
        second, _ = self.plan(middle, self.root / 'second', [self.photo], 'second')
        self.copy(second)
        receipt = verify_transfer(second, previous)
        expected = 0 if os.name == 'nt' else 1
        self.assertEqual(receipt['reused_source_hashes'], expected)
        self.assertEqual(receipt['bytes_read'], len(self.media[self.photo]) * (2 - expected))
        cold = verify_transfer(second, {**previous, 'usable_change_time': False})
        self.assertEqual(cold['bytes_read'], 2 * len(self.media[self.photo]))
        self.write(middle / 'not-approved.jpg', b'additional bytes')
        expansion, _ = self.plan(middle, self.root / 'expansion', [self.photo, 'not-approved.jpg'], 'expansion')
        self.copy(expansion)
        with patch('dit_transfer.read_stable_sha256') as read:
            with self.assertRaisesRegex(ValueError, 'omitted this source'):
                verify_transfer(expansion, previous)
            read.assert_not_called()

    def test_same_size_and_mtime_replacement_blocks_chain_and_relocation(self):
        middle = self.root / 'middle'
        first, _ = self.plan(self.card, middle, list(self.media), 'first')
        self.copy(first)
        previous, proof = self.receipt(first, 'first')
        original = middle / self.photo
        replacement = original.with_name('replacement')
        info = original.stat()
        replacement.write_bytes(original.read_bytes())
        os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
        replacement.replace(original)
        second, _ = self.plan(middle, self.root / 'second', [self.photo], 'second')
        self.copy(second)
        with self.assertRaisesRegex(ValueError, 'identity changed'):
            verify_transfer(second, previous)
        with self.assertRaisesRegex(ValueError, 'changed after verified readback'):
            dit.relocation_plan(self.root, [{'source': str(original), 'destination': str(self.root / 'final.jpg')}], proof)

    def test_portable_manifest_and_fastcopy_list(self):
        plan, whitelist = self.plan(self.card, self.root / 'fastcopy-stage', [self.photo], 'win', 'fastcopy')
        self.assertEqual(whitelist.read_text(), str(self.card / self.photo) + '\n')
        self.copy(plan)
        with (self.root / 'fastcopy-stage' / MARKER).open('r', encoding='utf-8') as marker:
            self.assertEqual(json.load(marker)['id'], plan['id'])
        for group in ([self.photo, self.photo], ['../escape'], ['C:/foreign.jpg'], ['clip.LRF'],
                      ['._metadata.JPG'], ['dir/a.jpg', 'DIR/b.jpg'], ['bad\nrecord.jpg']):
            with self.subTest(group=group), self.assertRaises(ValueError):
                self.plan(self.card, self.root / 'rejected', group, 'bad')
        self.assertFalse((self.root / 'rejected').exists())

    def test_split_cleanup_requires_both_archives_and_published_configured_index(self):
        middle = self.root / 'middle'
        first, _ = self.plan(self.card, middle, list(self.media), 'first')
        self.copy(first)
        prior, _ = self.receipt(first, 'first')
        proofs, finals = [], []
        for label, name in [('photos', self.photo), ('videos', self.video)]:
            library = self.root / label
            library.mkdir()
            stage = library / 'stage'
            plan, _ = self.plan(middle, stage, [name], label)
            self.copy(plan)
            receipt, path = self.receipt(plan, label, prior)
            spec, file = self.archive(plan, path, library, label, use_index=label == 'videos')
            stage_plan = build_cleanup(plan, receipt, [spec], dit.read_csv)
            self.assertTrue(stage.is_dir())
            self.assertTrue(apply_cleanup(stage_plan, dit.read_csv)['stage_removed'])
            proofs.append(spec)
            finals.extend(file)
        with self.assertRaisesRegex(ValueError, 'Missing final archive proof'):
            build_cleanup(first, prior, proofs[:1], dit.read_csv)
        index = Path(proofs[1]['index'])
        original_index = index.read_bytes()
        index.write_bytes(dit.csv_bytes([]))
        with self.assertRaisesRegex(ValueError, 'not present in configured index'):
            build_cleanup(first, prior, proofs, dit.read_csv)
        index.write_bytes(original_index)
        preview = build_cleanup(first, prior, proofs, dit.read_csv)
        self.assertEqual(apply_cleanup(preview, dit.read_csv)['removed_files'], 2)
        self.assertFalse(middle.exists())
        self.assertTrue(all(Path(item['archive_path']).exists() for item in finals))
        self.assertEqual({p: (self.card / p).read_bytes() for p in self.media}, self.media)

    def test_known_auxiliary_is_cleaned_and_unknown_or_changed_items_block(self):
        library = self.root / 'library'
        library.mkdir()
        stage = library / 'stage'
        plan, _ = self.plan(self.card, stage, [self.photo], 'direct')
        self.copy(plan)
        receipt, receipt_path = self.receipt(plan, 'direct')
        spec, _ = self.archive(plan, receipt_path, library, 'direct')
        relative = Path(self.photo)
        apple = self.write(stage / relative.parent / ('._' + relative.name), b'\x00\x05\x16\x07resource')
        thumb = self.write(stage / relative.parent / '@eaDir' / relative.name / 'SYNOPHOTO_THUMB_M.jpg', b'\xff\xd8\xffjpg')
        scan = build_cleanup(plan, receipt, [spec], dit.read_csv)
        self.assertTrue(apple.is_file() and thumb.is_file())
        unknown = self.write(stage / relative.parent / 'unexpected.bin', b'preserve me')
        with self.assertRaisesRegex(ValueError, 'Unknown cleanup entry'):
            apply_cleanup(scan, dit.read_csv)
        self.assertTrue(unknown.is_file() and apple.is_file() and thumb.is_file())
        unknown.unlink()
        thumb.write_bytes(b'\xff\xd8\xffmodified')
        with self.assertRaisesRegex(ValueError, 'changed after cleanup preview'):
            apply_cleanup(scan, dit.read_csv)
        fresh = build_cleanup(plan, receipt, [spec], dit.read_csv)
        self.assertEqual(apply_cleanup(fresh, dit.read_csv)['removed_files'], 2)
        self.assertFalse(stage.exists())

    def test_stage_ownership_and_final_identity_refuse_cleanup(self):
        library = self.root / 'library'
        library.mkdir()
        stage = library / 'stage'
        plan, _ = self.plan(self.card, stage, [self.photo], 'direct')
        self.copy(plan)
        receipt, receipt_path = self.receipt(plan, 'direct')
        spec, files = self.archive(plan, receipt_path, library, 'direct')
        preview = build_cleanup(plan, receipt, [spec], dit.read_csv)
        final = Path(files[0]['archive_path'])
        original = final.read_bytes()
        final.write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'Archived file changed'):
            apply_cleanup(preview, dit.read_csv)
        self.assertTrue(stage.exists())
        final.write_bytes(original)
        (stage / MARKER).write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Stage ownership'):
            build_cleanup(plan, receipt, [spec], dit.read_csv)

    def test_cleanup_refuses_a_mount_identity_change_and_a_link(self):
        library = self.root / 'library'
        library.mkdir()
        stage = library / 'stage'
        plan, _ = self.plan(self.card, stage, [self.photo], 'direct')
        self.copy(plan)
        receipt, receipt_path = self.receipt(plan, 'direct')
        spec, _ = self.archive(plan, receipt_path, library, 'direct')
        preview = build_cleanup(plan, receipt, [spec], dit.read_csv)
        directory_identity = dit.directory_identity

        def remounted(path):
            current = directory_identity(path)
            if path == stage:
                current['device'] += 1
            return current

        with patch('dit_transfer.directory_identity', side_effect=remounted):
            with self.assertRaisesRegex(ValueError, 'mounted volume changed'):
                apply_cleanup(preview, dit.read_csv)
        self.assertTrue((stage / MARKER).is_file())
        link = stage / 'link'
        try:
            link.symlink_to(self.card, target_is_directory=True)
        except OSError as exc:
            if os.name == 'nt' and exc.winerror == 1314:
                self.skipTest('Windows test account cannot create links')
            raise
        with self.assertRaisesRegex(ValueError, 'Link or reparse point'):
            apply_cleanup(preview, dit.read_csv)
        self.assertTrue(link.is_symlink())
        self.assertEqual((self.card / self.photo).read_bytes(), self.media[self.photo])

    @unittest.skipUnless(shutil.which('rsync'), 'rsync is unavailable')
    def test_real_rsync_reads_the_portable_list_and_leaves_originals_unmodified(self):
        stage = self.root / 'stage'
        command = [sys.executable, dit.__file__]
        self.write(self.card / 'DCIM/unselected.JPG', b'not authorized')
        snapshot = dit.snapshot(self.card)
        _, whitelist = self.plan(self.card, stage, [self.photo], 'rsync')
        subprocess.run(['rsync', '-rt', '--files-from=' + str(whitelist), str(self.card) + '/', str(stage) + '/'], check=True)
        receipt = self.records / 'rsync-receipt.json'
        result = subprocess.check_output(command + ['verify-transfer', '--plan', str(self.records / 'rsync.json'),
                                                   '--out', str(receipt)], text=True)
        self.assertEqual(json.loads(result)['verified_files'], 1)
        self.assertTrue((stage / self.photo).is_file())
        self.assertFalse((stage / 'DCIM/unselected.JPG').exists())
        self.assertEqual(dit.snapshot(self.card), snapshot)


if __name__ == '__main__':
    unittest.main()
