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

    def cleanup(self, preview):
        state = self.records / (preview['transfer_plan']['id'] + '.finalizing.json')
        return apply_cleanup(preview, dit.read_csv, state)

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
                                'evidence': {'receipt': str(proof_path), 'path': item['archive_path']}})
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
            self.assertTrue(self.cleanup(stage_plan)['stage_removed'])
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
        self.assertEqual(self.cleanup(preview)['removed_files'], 2)
        self.assertFalse(middle.exists())
        self.assertTrue(all(Path(item['archive_path']).exists() for item in finals))
        self.assertEqual({p: (self.card / p).read_bytes() for p in self.media}, self.media)

    def test_direct_video_relocation_preserves_extension_at_plan_and_apply(self):
        sidecar = 'PRIVATE/电影M01.XML'
        self.write(self.card / sidecar, b'<metadata/>')
        library = self.root / 'library'
        library.mkdir()
        stage = library / 'stage'
        transfer, _ = self.plan(self.card, stage, [self.video, sidecar], 'direct')
        self.copy(transfer)
        staged, receipt = self.receipt(transfer, 'direct')
        mapping = [{'source': str(stage / self.video), 'destination': str(library / 'published/movie.mp4')},
                   {'source': str(stage / sidecar), 'destination': str(library / 'published/movie.xml')}]
        move = dit.relocation_plan(library, mapping, receipt)
        proof = self.records / 'archive.json'
        for name in ('movie.MOV', 'movie', 'movie.MP4.tmp'):
            destination = str(library / 'published' / name)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, r'must keep the \.mp4 extension'):
                dit.relocation_plan(library, [{**mapping[0], 'destination': destination}, mapping[1]], receipt)
        changed = {**move, 'files': [{**move['files'][0], 'destination': destination}, move['files'][1]]}
        with self.assertRaisesRegex(ValueError, r'must keep the \.mp4 extension'):
            dit.apply_relocation(changed, self.records / 'move.json', proof)
        self.assertTrue((stage / self.video).exists() and (stage / sidecar).exists())
        self.assertFalse((library / 'published').exists() or proof.exists())

        dit.apply_relocation(move, self.records / 'move.json', proof)
        self.assertEqual((library / 'published/movie.mp4').read_bytes(), self.media[self.video])
        self.assertEqual((library / 'published/movie.xml').read_bytes(), b'<metadata/>')
        with self.assertRaisesRegex(ValueError, 'requires its published index'):
            build_cleanup(transfer, staged, [{'receipt': str(proof), 'index': None}], dit.read_csv)

    def test_split_cleanup_rejects_previous_receipt_with_changed_video_extension(self):
        middle = self.root / 'middle'
        first, _ = self.plan(self.card, middle, [self.video], 'first')
        self.copy(first)
        prior, _ = self.receipt(first, 'first')
        library = self.root / 'library'
        library.mkdir()
        second, _ = self.plan(middle, library / 'stage', [self.video], 'second')
        self.copy(second)
        staged, receipt = self.receipt(second, 'second', prior)
        item = staged['files'][0]
        destination = library / 'movie.MP4.tmp'
        with self.assertRaisesRegex(ValueError, r'must keep the \.mp4 extension'):
            dit.relocation_plan(library, [{'source': item['path'], 'destination': str(destination)}], receipt)

        # Reproduce a receipt issued before the video extension check existed.
        Path(item['path']).rename(destination)
        old_proof = self.records / 'previous-archive.json'
        dit.save_json(old_proof, {'version': dit.ARCHIVE_RECEIPT_VERSION, 'kind': 'dit-archive-receipt',
                                 'root': str(library), 'root_identity': dit.directory_identity(library),
                                 'staging_roots': staged['staging_roots'], 'files': [
                                     {**item, 'archive_path': str(destination),
                                      'archive_identity': dit.regular_identity(destination)}]})
        with self.assertRaisesRegex(ValueError, r'must keep the \.mp4 extension'):
            build_cleanup(first, prior, [{'receipt': str(old_proof), 'index': None}], dit.read_csv)
        self.assertTrue((middle / self.video).exists())
        self.assertEqual(destination.read_bytes(), self.media[self.video])

    def test_video_cleanup_requires_exact_primary_and_companion_on_that_verified_row(self):
        sidecar = 'PRIVATE/电影M01.XML'
        self.write(self.card / sidecar, b'<metadata/>')
        middle = self.root / 'middle'
        first, _ = self.plan(self.card, middle, [self.video, sidecar], 'first')
        self.copy(first)
        prior, _ = self.receipt(first, 'first')
        library = self.root / 'library'
        library.mkdir()
        transfer, _ = self.plan(middle, library / 'stage', [self.video, sidecar], 'second')
        self.copy(transfer)
        _, receipt = self.receipt(transfer, 'second', prior)
        spec, items = self.archive(transfer, receipt, library, 'second')
        with self.assertRaisesRegex(ValueError, 'requires its published index'):
            build_cleanup(first, prior, [spec], dit.read_csv)

        index = self.write(library / 'index.csv', dit.csv_bytes([]))
        spec['index'] = str(index)
        unrelated = self.write(library / 'archive/unrelated.MP4', b'other')
        other = dict.fromkeys(dit.FIELDS, '')
        other.update(路径=unrelated.relative_to(library).as_posix(), 大小='5', 状态='已归档', 配套='archive')
        dit.apply_plan(dit.make_plan(library, index, [{'before': None, 'after': other}]))
        with self.assertRaisesRegex(ValueError, 'Archive file not present'):
            build_cleanup(first, prior, [spec], dit.read_csv)

        video = next(item for item in items if item['archive_path'].endswith('.MP4'))
        attachment = Path(next(item for item in items if item['archive_path'].endswith('.XML'))['archive_path'])
        association = attachment.relative_to(library).as_posix()
        primary = dict(other, 路径=Path(video['archive_path']).relative_to(library).as_posix(),
                       大小=str(video['size']), SHA256=video['sha256'], 配套='')
        changes = [{'before': other, 'after': dict(other, 配套=association)},
                   {'before': None, 'after': primary,
                    'evidence': {'receipt': spec['receipt'], 'path': video['archive_path']}}]
        dit.apply_plan(dit.make_plan(library, index, changes))
        with self.assertRaisesRegex(ValueError, 'exact verified companion link'):
            build_cleanup(first, prior, [spec], dit.read_csv)
        self.assertTrue((middle / self.video).exists() and (middle / sidecar).exists())
        dit.apply_plan(dit.make_plan(library, index, [{'before': primary, 'after': dict(primary, 配套=association)}]))
        self.assertEqual(self.cleanup(build_cleanup(first, prior, [spec], dit.read_csv))['removed_files'], 2)
        self.assertTrue(attachment.exists() and unrelated.exists())

    def test_archive_rejects_own_and_other_chain_stages_even_without_a_live_marker(self):
        library = self.root / 'library'
        library.mkdir()
        middle, second = library / 'middle', library / 'stage'
        first, _ = self.plan(self.card, middle, [self.photo], 'first')
        self.copy(first)
        prior, _ = self.receipt(first, 'first')
        transfer, _ = self.plan(middle, second, [self.photo], 'second')
        self.copy(transfer)
        staged, receipt = self.receipt(transfer, 'second', prior)
        self.assertEqual(set(staged['staging_roots']), {str(middle), str(second)})
        uploaded = second / self.photo
        unrelated_stage = library / 'other-stage'
        self.plan(self.card, unrelated_stage, [self.photo], 'unrelated')
        for destination in (second / 'renamed.jpg', middle / 'renamed.jpg', unrelated_stage / 'renamed.jpg',
                            library / 'STAGE' / 'renamed.jpg'):
            with self.subTest(destination=destination), self.assertRaisesRegex(ValueError, 'inside a DIT staging tree'):
                dit.relocation_plan(library, [{'source': str(uploaded), 'destination': str(destination)}], receipt)
        plan = dit.relocation_plan(library, [{'source': str(uploaded), 'destination': str(library / 'final.jpg')}], receipt)
        plan['files'][0]['destination'] = str(second / 'renamed.jpg')
        with self.assertRaisesRegex(ValueError, 'inside a DIT staging tree'):
            dit.apply_relocation(plan, self.records / 'altered-move.json', self.records / 'bad-archive.json')
        self.assertTrue(uploaded.exists())

        nested = second / 'renamed.jpg'
        uploaded.rename(nested)  # Reproduce a false archive produced by the old implementation.
        false_archive = {'version': 1, 'kind': 'dit-archive-receipt', 'root': str(library),
                         'root_identity': dit.directory_identity(library), 'files': [
                             {**staged['files'][0], 'archive_path': str(nested),
                              'archive_identity': dit.regular_identity(nested)}]}
        old = self.records / 'old-archive.json'
        dit.save_json(old, false_archive)
        with self.assertRaisesRegex(ValueError, 'predates the staging boundary'):
            build_cleanup(first, prior, [{'receipt': str(old), 'index': None}], dit.read_csv)
        (second / MARKER).unlink()
        forged = self.records / 'bad-new-archive.json'
        dit.save_json(forged, {**false_archive, 'version': 2, 'staging_roots': staged['staging_roots']})
        with self.assertRaisesRegex(ValueError, 'inside a DIT staging tree'):
            build_cleanup(first, prior, [{'receipt': str(forged), 'index': None}], dit.read_csv)
        self.assertTrue(nested.exists() and (middle / self.photo).exists())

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
            self.cleanup(scan)
        self.assertTrue(unknown.is_file() and apple.is_file() and thumb.is_file())
        unknown.unlink()
        thumb.write_bytes(b'\xff\xd8\xffmodified')
        with self.assertRaisesRegex(ValueError, 'changed after cleanup preview'):
            self.cleanup(scan)
        fresh = build_cleanup(plan, receipt, [spec], dit.read_csv)
        self.assertEqual(self.cleanup(fresh)['removed_files'], 2)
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
            self.cleanup(preview)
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
                self.cleanup(preview)
        self.assertTrue((stage / MARKER).is_file())
        link = stage / 'link'
        try:
            link.symlink_to(self.card, target_is_directory=True)
        except OSError as exc:
            if os.name == 'nt' and exc.winerror == 1314:
                self.skipTest('Windows test account cannot create links')
            raise
        with self.assertRaisesRegex(ValueError, 'Link or reparse point'):
            self.cleanup(preview)
        self.assertTrue(link.is_symlink())
        self.assertEqual((self.card / self.photo).read_bytes(), self.media[self.photo])

    def test_index_requires_final_archive_receipt_and_blocks_same_size_changed_bytes(self):
        library = self.root / 'library'
        library.mkdir()
        plan, _ = self.plan(self.card, library / 'stage', [self.photo], 'direct')
        self.copy(plan)
        _, staged_receipt = self.receipt(plan, 'direct')
        spec, files = self.archive(plan, staged_receipt, library, 'direct')
        item = files[0]
        final = Path(item['archive_path'])
        index = self.write(library / 'index.csv', dit.csv_bytes([]))
        row = dict.fromkeys(dit.FIELDS, '')
        row.update(路径=final.relative_to(library).as_posix(), 原名=final.name, 来源='卡:sample.JPG',
                   大小=str(item['size']), SHA256=item['sha256'], 校验='SHA256', 状态='已归档')
        staged = {'before': None, 'after': row, 'evidence': {'receipt': str(staged_receipt), 'path': item['path']}}
        with self.assertRaisesRegex(ValueError, 'relocation archive receipt'):
            dit.make_plan(library, index, [staged])
        verified = {'before': None, 'after': row, 'evidence': {'receipt': spec['receipt'], 'path': str(final)}}
        published_plan = dit.make_plan(library, index, [verified])
        before = final.stat()
        final.write_bytes(b'x' * before.st_size)
        os.utime(final, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(final.stat().st_mtime_ns, before.st_mtime_ns)
        with self.assertRaisesRegex(ValueError, 'Indexed file (identity|digest) differs'):
            dit.apply_plan(published_plan)
        untrusted_stamp = dit.read_json(spec['receipt'])
        untrusted_stamp['files'][0]['usable_change_time'] = False
        cautious = self.records / 'archive-without-change-time.json'
        dit.save_json(cautious, untrusted_stamp)
        verified['evidence']['receipt'] = str(cautious)
        with self.assertRaisesRegex(ValueError, 'Indexed file digest differs'):
            dit.make_plan(library, index, [verified])
        self.assertEqual(index.read_bytes(), dit.csv_bytes([]))

    def test_cleanup_can_resume_a_frozen_empty_root_after_rmdir_fails(self):
        library = self.root / 'library'
        library.mkdir()
        stage = library / 'stage'
        plan, _ = self.plan(self.card, stage, [self.photo], 'direct')
        self.copy(plan)
        receipt, path = self.receipt(plan, 'direct')
        spec, _ = self.archive(plan, path, library, 'direct')
        preview = build_cleanup(plan, receipt, [spec], dit.read_csv)
        original = Path.rmdir

        def refuse_final(path):
            if path == stage:
                raise PermissionError('simulated stage parent write permission loss')
            return original(path)

        with patch.object(Path, 'rmdir', refuse_final):
            with self.assertRaisesRegex(PermissionError, 'parent write permission'):
                self.cleanup(preview)
        self.assertEqual(list(stage.iterdir()), [])
        unrelated = self.write(stage / 'unexpected.bin', b'unapproved')
        with self.assertRaisesRegex(ValueError, 'no longer the frozen empty root'):
            self.cleanup(preview)
        self.assertEqual(unrelated.read_bytes(), b'unapproved')
        unrelated.unlink()
        self.assertTrue(self.cleanup(preview)['stage_removed'])
        self.assertFalse(stage.exists())
        self.assertTrue(self.cleanup(preview)['stage_removed'])

    def test_cleanup_refuses_missing_marker_without_any_frozen_finalization(self):
        library = self.root / 'library'
        library.mkdir()
        stage = library / 'stage'
        plan, _ = self.plan(self.card, stage, [self.photo], 'direct')
        self.copy(plan)
        receipt, path = self.receipt(plan, 'direct')
        spec, _ = self.archive(plan, path, library, 'direct')
        preview = build_cleanup(plan, receipt, [spec], dit.read_csv)
        (stage / MARKER).unlink()
        with self.assertRaisesRegex(ValueError, 'no frozen cleanup finalization'):
            self.cleanup(preview)
        self.assertTrue(stage.is_dir())

    def test_invalid_output_and_incomplete_plan_write_leave_no_owned_artifacts(self):
        stage = self.root / 'stage'
        out, whitelist = self.records / 'plan.json', self.records / 'list.txt'
        for bad_out, bad_list in [(self.root / 'missing' / 'plan.json', whitelist),
                                  (out, self.root / 'missing' / 'list.txt')]:
            with self.assertRaises(FileNotFoundError):
                build_transfer(self.card, stage, [self.photo], bad_out, bad_list, 'rsync')
            self.assertFalse(stage.exists() or out.exists() or whitelist.exists())
        original_dump = json.dump

        def partial_dump(data, stream, **kwargs):
            if data.get('kind') == 'dit-transfer-plan':
                stream.write('{')
                raise OSError('simulated failure writing plan data')
            return original_dump(data, stream, **kwargs)

        with patch('dit_transfer.json.dump', side_effect=partial_dump):
            with self.assertRaisesRegex(OSError, 'failure writing plan data'):
                build_transfer(self.card, stage, [self.photo], out, whitelist, 'rsync')
        self.assertFalse(stage.exists() or out.exists() or whitelist.exists())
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
