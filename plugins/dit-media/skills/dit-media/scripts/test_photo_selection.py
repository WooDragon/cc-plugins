import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

import dit_tools as d
from dit_transfer import approved_names
from photo_selection import readonly_sqlite_uri


XMP_START = (
    '<r:RDF xmlns:r="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
    'xmlns:dm="http://ns.adobe.com/xmp/1.0/DynamicMedia/" '
    'xmlns:n="http://com.gentlemencoders/xmp/nitro/1.0/" '
    'xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:other="urn:unsupported">'
)
PHOTOMATE_STRUCTURE = ('<photomate:Structure property="label &gt; 0">'
                       '<!-- <dm:pick>-1</dm:pick> '
                       '<ignored xmlns:photomate="urn:fake"/> -->'
                       '</photomate:Structure>')
PHOTOMATE_DECLARATION = '<r:Description xmlns:photomate="urn:photomate"><photomate:Value/></r:Description>'


class PhotoSelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dit-photo-selection-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'card'
        self.root.mkdir()
        self.snapshot = self.root.parent / 'source.json'
        self.out = self.root.parent / 'selection.json'

    def write(self, name, text='synthetic fixture'):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def photo(self, name, xmp=None, extensions=('ARW', 'JPG')):
        for suffix in extensions:
            self.write(f'{name}.{suffix}')
        if xmp is not None:
            self.write(f'{name}.xmp', XMP_START + xmp + '</r:RDF>')

    def database(self, directory, rows):
        path = self.root / directory / 'photopicker.sqlite'
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
        try:
            connection.execute('CREATE TABLE images (baseName TEXT, pick INTEGER)')
            connection.executemany('INSERT INTO images VALUES (?, ?)', rows)
            connection.commit()
        finally:
            connection.close()
        return path

    def plan(self):
        d.save_json(self.snapshot, d.snapshot(self.root))
        return d.save_photo_selection(self.snapshot, self.out, (), False)

    def command(self, *args):
        return subprocess.run([sys.executable, d.__file__, 'photo-selection', '--snapshot', str(self.snapshot),
                               '--out', str(self.out), *args], capture_output=True, text=True)

    def test_card_wide_pick_excludes_cross_directory_rejects_assets_and_caches(self):
        self.photo('DCIM/100MSDCF/同名', '<r:Description dm:good=" TRUE " n:Flag="1"/>')
        self.photo('DCIM/101MSDCF/同名', '<r:Description><dm:good>false</dm:good><n:Flag>-1</n:Flag></r:Description>')
        self.photo('DCIM/101MSDCF/unmarked', '<r:Description dm:good="" n:Flag="0" xmp:Rating="5"/>')
        self.photo('DCIM/102MSDCF/without-sidecar', extensions=('CR3',))
        self.database('', [])
        self.database('DCIM', [])
        self.database('DCIM/100MSDCF', [('同名', 1)])
        self.database('DCIM/101MSDCF', [('同名', -1), ('unmarked', 0)])
        self.write('DCIM/100MSDCF/._同名.xmp', 'AppleDouble fixture is deliberately not XML')
        self.write('PRIVATE/M4ROOT/THMBNL/C0001T01.JPG')
        self.write('PRIVATE/M4ROOT/CLIP/C0001.MP4')
        self.write('PRIVATE/M4ROOT/CLIP/C0001M01.XML')
        self.write('.Trashes/999/old.JPG')
        plan = self.plan()
        self.assertEqual((plan['rule'], plan['status']), ('picked', 'pending'))
        self.assertEqual(plan['counts'], {'picked': 1, 'rejected': 1, 'unmarked': 2, 'unknown': 0,
                                         'archive_groups': 1, 'skip_groups': 1, 'confirm_groups': 2,
                                         'archive_files': 3})
        self.assertEqual(plan['archive_files'], ['DCIM/100MSDCF/同名.' + ext for ext in ('ARW', 'JPG', 'xmp')])
        self.assertEqual({item['group']: item['action'] for item in plan['groups']}, {
            'DCIM/100MSDCF/同名': 'archive', 'DCIM/101MSDCF/同名': 'skip',
            'DCIM/101MSDCF/unmarked': 'confirm', 'DCIM/102MSDCF/without-sidecar': 'confirm',
        })
        self.assertEqual(d.verify_snapshot(self.snapshot)['unchanged_files'], len(d.snapshot(self.root)['files']))

    def test_no_picks_archives_only_non_rejected_photos_without_video_thumbnails(self):
        self.photo('DCIM/100MSDCF/a', '<r:Description dm:pick="-1"/>')
        self.photo('DCIM/200MSDCF/b', '<r:Description><dm:pick>0</dm:pick></r:Description>')
        self.photo('loose/c', extensions=('NEF',))
        self.write('private/m4root/thmbnl/thumb.jpg')
        self.database('DCIM/100MSDCF', [('a', -1)])
        plan = self.plan()
        self.assertEqual((plan['rule'], plan['status']), ('non_rejected', 'ready'))
        self.assertEqual((plan['counts']['rejected'], plan['counts']['unmarked']), (1, 2))
        self.assertEqual(plan['archive_files'], [
            'DCIM/200MSDCF/b.ARW', 'DCIM/200MSDCF/b.JPG', 'DCIM/200MSDCF/b.xmp', 'loose/c.NEF',
        ])

    def test_all_rejected_is_ready_with_no_archive_candidates(self):
        self.photo('DCIM/a', '<r:Description dm:pick="-1" n:Flag="-1"/>')
        self.photo('Photos/b', '<r:Description dm:good="false"/>')
        d.save_json(self.snapshot, d.snapshot(self.root))
        result = self.command()
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = d.read_json(self.out)
        self.assertEqual((plan['rule'], plan['status'], plan['archive_files']), ('non_rejected', 'ready', []))
        self.assertEqual({group['action'] for group in plan['groups']}, {'skip'})
        with self.assertRaisesRegex(ValueError, 'nonempty array'):
            approved_names(plan, self.root.resolve())
        old = {**plan, 'version': 1, 'archive_files': plan['groups'][0]['files']}
        with self.assertRaisesRegex(ValueError, 'ready photo selection'):
            approved_names(old, self.root.resolve())
        with self.assertRaisesRegex(ValueError, 'rejected photo'):
            approved_names({**old, 'version': plan['version']}, self.root.resolve())

    def test_no_selection_ignores_stars_opaque_tags_and_empty_database(self):
        self.database('', [])
        self.photo('DCIM/a', '<r:Description xmp:Rating="-1" other:good="true" other:Tagged="True"/>')
        self.photo('DCIM/b')
        plan = self.plan()
        self.assertEqual((plan['rule'], plan['status']), ('non_rejected', 'ready'))
        self.assertEqual(plan['counts']['unmarked'], 2)
        self.assertEqual(plan['counts']['archive_files'], 5)

    def test_lightroom_pick_supports_element_and_confirms_named_groups(self):
        self.photo('DCIM/123ABC/a', '<r:Description><dm:pick>1</dm:pick></r:Description>')
        self.photo('DCIM/123ABC/b')
        self.photo('DCIM/123ABC/c')
        d.save_json(self.snapshot, d.snapshot(self.root))
        result = self.command('--include-unmarked', 'DCIM/123ABC/b', '--skip-remaining-unmarked')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'ready')
        plan = d.read_json(self.out)
        self.assertEqual([item['action'] for item in plan['groups']], ['archive', 'archive', 'skip'])
        self.assertEqual(len(plan['archive_files']), 5)

    def test_confirmation_cannot_override_reject_or_reuse_changed_source(self):
        self.photo('a', '<r:Description dm:pick="1"/>')
        self.photo('b', '<r:Description dm:pick="-1"/>')
        self.photo('c')
        d.save_json(self.snapshot, d.snapshot(self.root))
        rejected = self.command('--include-unmarked', 'b')
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('matching unmarked group paths', rejected.stderr)
        self.assertFalse(self.out.exists())
        self.photo('a', '<r:Description dm:pick="0"/>')
        changed = self.command('--include-unmarked', 'c')
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn('Source files/size/mtime changed', changed.stderr)
        self.assertFalse(self.out.exists())

    def test_fresh_preview_reads_flags_even_when_snapshot_metadata_is_unchanged(self):
        self.photo('a', '<r:Description dm:pick="1"/>')
        self.photo('b')
        before = self.plan()
        sidecar = self.root / 'a.xmp'
        info = sidecar.stat()
        self.photo('a', '<r:Description dm:pick="0"/>', extensions=())
        os.utime(sidecar, ns=(info.st_atime_ns, info.st_mtime_ns))
        after = d.save_photo_selection(self.snapshot, self.out.with_name('fresh.json'), (), False)
        self.assertEqual((before['rule'], after['rule']), ('picked', 'non_rejected'))
        self.assertNotEqual(before['groups'], after['groups'])
        self.assertNotEqual(before['archive_files'], after['archive_files'])

    def test_missing_or_conflicting_database_evidence_blocks_cli(self):
        self.photo('a')
        self.photo('b', '<r:Description dm:good="false"/>')
        self.database('', [('a', 1), ('b', 1)])
        d.save_json(self.snapshot, d.snapshot(self.root))
        result = self.command()
        self.assertEqual(result.returncode, 1)
        plan = d.read_json(self.out)
        self.assertEqual((plan['rule'], plan['status'], plan['archive_files']), ('review', 'blocked', []))
        self.assertIn('marked PhotoPicker record has no usable XMP flag', {e['reason'] for e in plan['issues']})
        self.assertIn('PhotoPicker record and XMP flag disagree', {e['reason'] for e in plan['issues']})

    def test_unmarked_database_without_flag_sidecars_still_archives_everything(self):
        self.photo('a', '<r:Description xmp:Rating="5"/>')
        self.photo('b')
        self.database('', [('a', 0), ('b', 0)])
        plan = self.plan()
        self.assertEqual((plan['rule'], plan['status']), ('non_rejected', 'ready'))
        self.assertEqual(plan['counts']['archive_files'], 5)

    def test_removed_database_history_is_ignored_but_live_orphan_xmp_is_not(self):
        self.photo('DCIM/new')
        self.database('DCIM', [('removed', -1), ('old-pick', 1)])
        plan = self.plan()
        self.assertEqual((plan['rule'], plan['status']), ('non_rejected', 'ready'))
        self.assertEqual(plan['archive_files'], ['DCIM/new.ARW', 'DCIM/new.JPG'])
        self.write('DCIM/old-pick.xmp', XMP_START + '<r:Description dm:pick="1"/></r:RDF>')
        self.snapshot.unlink()
        self.out.unlink()
        plan = self.plan()
        self.assertEqual(plan['status'], 'blocked')
        self.assertIn('picked XMP has no matching photo group', {item['reason'] for item in plan['issues']})

    def test_orphan_pick_blocks_without_counting_video_and_unflagged_sidecars(self):
        self.photo('DCIM/rejected', '<r:Description dm:pick="-1"/>')
        self.write('DCIM/deleted.xmp', XMP_START + '<r:Description dm:pick="1"/></r:RDF>')
        self.write('DCIM/loose.xmp', XMP_START + '<r:Description xmp:Rating="5"/></r:RDF>')
        self.write('DCIM/clip.MOV')
        self.write('DCIM/clip.xmp', XMP_START + '<r:Description dm:pick="1"/></r:RDF>')
        self.write('DCIM/clip.MOV.xmp', XMP_START + '<r:Description dm:pick="1"/></r:RDF>')
        plan = self.plan()
        self.assertEqual(plan['status'], 'blocked')
        self.assertEqual(plan['archive_files'], [])
        self.assertEqual([item['path'] for item in plan['issues']], ['DCIM/deleted.xmp'])

    def test_corrupted_or_conflicting_xmp_preserves_no_copy_candidate(self):
        self.photo('a', '<r:Description dm:good="true" n:Flag="-1"/>')
        self.photo('b', '<r:Description dm:pick="2"/>')
        self.photo('c')
        self.write('c.xmp', '<invalid')
        self.photo('d', '<r:Description n:Flag="1"/>')
        self.photo('e')
        self.write('e.xmp', '<foo/>')
        plan = self.plan()
        self.assertEqual(plan['status'], 'blocked')
        self.assertEqual(plan['archive_files'], [])
        self.assertEqual(plan['counts']['picked'], 1)
        self.assertEqual(plan['counts']['unknown'], 4)
        self.assertEqual(len(plan['issues']), 4)

    def test_photomate_structure_recovers_unique_binding_with_original_xmp_unchanged(self):
        self.photo('a', '<r:Description dm:pick="1">' + PHOTOMATE_STRUCTURE + '</r:Description>' +
                   PHOTOMATE_DECLARATION)
        self.database('', [('a', 1)])
        sidecar = self.root / 'a.xmp'
        before = sidecar.read_bytes()

        plan = self.plan()

        self.assertEqual((plan['rule'], plan['status']), ('picked', 'ready'))
        self.assertEqual(plan['archive_files'], ['a.ARW', 'a.JPG', 'a.xmp'])
        self.assertEqual(sidecar.read_bytes(), before)

    def test_photomate_structure_does_not_override_ambiguous_bindings_or_flag_conflicts(self):
        for name, body in {
            'ambiguous': PHOTOMATE_STRUCTURE + PHOTOMATE_DECLARATION +
            '<r:Description xmlns:photomate="urn:other"/>',
            'comment-only': PHOTOMATE_STRUCTURE,
            'another-prefix': PHOTOMATE_STRUCTURE + PHOTOMATE_DECLARATION + '<missing:Field/>',
            'another-element': '<photomate:Unexpected/>' + PHOTOMATE_DECLARATION,
            'flag-namespace': '<photomate:Structure><photomate:pick>-1</photomate:pick></photomate:Structure>' +
            '<r:Description xmlns:photomate="http://ns.adobe.com/xmp/1.0/DynamicMedia/"/>',
            'conflicting-flags': '<r:Description dm:pick="1" n:Flag="-1"/>' +
            PHOTOMATE_STRUCTURE + PHOTOMATE_DECLARATION,
            'conflicting-database': '<r:Description dm:pick="1"/>' + PHOTOMATE_STRUCTURE + PHOTOMATE_DECLARATION,
        }.items():
            self.photo(name, body)
        self.database('', [('conflicting-database', -1)])

        plan = self.plan()

        self.assertEqual((plan['status'], plan['archive_files']), ('blocked', []))
        self.assertEqual(plan['counts']['unknown'], 6)
        self.assertEqual(plan['counts']['rejected'], 0)
        self.assertIn({'path': 'conflicting-flags', 'reason': 'conflicting XMP flags'}, plan['issues'])
        self.assertIn({'path': 'photopicker.sqlite', 'group': 'conflicting-database',
                       'reason': 'PhotoPicker record and XMP flag disagree'}, plan['issues'])

    def test_accepts_xmpmeta_with_rdf_and_standalone_rdf_description(self):
        self.photo('a')
        self.write('a.xmp', '<?xpacket begin=""?><x:xmpmeta xmlns:x="adobe:ns:meta/">' +
                   XMP_START + '<r:Description dm:pick="1"/></r:RDF></x:xmpmeta><?xpacket end="w"?>')
        self.photo('b')
        self.write('b.xmp', '<r:Description xmlns:r="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
                   'xmlns:d="http://ns.adobe.com/xmp/1.0/DynamicMedia/" d:good="false"/>')
        plan = self.plan()
        self.assertEqual((plan['rule'], plan['status']), ('picked', 'ready'))
        self.assertEqual([item['flag'] for item in plan['groups']], ['picked', 'rejected'])

    def test_nonempty_journal_blocks_without_sqlite_writer_side_effects(self):
        self.photo('a', '<r:Description n:Flag="1"/>')
        self.database('', [('a', 1)])
        self.write('photopicker.sqlite-wal')
        before = d.snapshot(self.root)
        plan = self.plan()
        self.assertEqual(plan['status'], 'blocked')
        self.assertIn('nonempty SQLite journal', plan['issues'][0]['reason'])
        self.assertEqual(d.snapshot(self.root), before)

    def test_selection_output_cannot_modify_source_or_overwrite_report(self):
        self.photo('a')
        self.plan()
        original = self.out.read_bytes()
        with self.assertRaises(FileExistsError):
            d.save_photo_selection(self.snapshot, self.out, (), False)
        self.assertEqual(self.out.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, 'outside the source'):
            d.save_photo_selection(self.snapshot, self.root / 'selection.json', (), False)

    def test_database_sqlite_uri_treats_unc_share_as_path_not_authority(self):
        unc = Mock()
        unc.as_uri.return_value = 'file://nas/share/Card%20%231/photopicker.sqlite'
        self.assertEqual(readonly_sqlite_uri(unc),
                         'file:////nas/share/Card%20%231/photopicker.sqlite?mode=ro&immutable=1')


if __name__ == '__main__':
    unittest.main()
