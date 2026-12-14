"""Old silent runs must earn the probe marker without changing source evidence."""
import argparse
import copy
import importlib.util
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from vlog_index import media, store

spec = importlib.util.spec_from_file_location('legacy_silent_cli', Path(__file__).resolve().parents[1] / 'scripts/vlog_daily_index.py')
cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)


class LegacySilentStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name); self.source_root = self.root / 'originals'; self.source_root.mkdir()
        self.state = self.root / 'state'; self.state.mkdir()
        sources = []
        for name in ('a.mp4', 'b.mp4'):
            path = self.source_root / name; path.write_bytes(b'synthetic identity fixture')
            stat = path.stat()
            identity = {'relative_path': name, 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns, 'sidecars': []}
            sources.append({**identity, 'id': store.digest(identity)[:20], 'path': str(path),
                            'status': 'ready', 'audio': False})
        self.manifest = {'state_dir': str(self.state), 'sources': sources,
                         'config': {'source_root': str(self.source_root), 'ffprobe': 'unused', 'asr_disabled': True}}

    def probe(self, path, _ffprobe, root):
        self.assertEqual(root, self.source_root)
        return copy.deepcopy(next(s for s in self.manifest['sources'] if s['path'] == str(path)))

    def test_all_registered_sources_rechecked_once_without_replacing_evidence(self):
        before = copy.deepcopy(self.manifest['sources'])
        with patch.object(media, 'probe', side_effect=self.probe) as probe, \
             patch.object(media, 'extract_block', side_effect=AssertionError('no extraction')), \
             patch.object(cli.asr, 'ASRClient', side_effect=AssertionError('no ASR')):
            self.assertTrue(cli.no_asr_mode(self.manifest, argparse.Namespace(source_id=[before[0]['id']])))
            self.assertEqual(probe.call_count, 2)
            self.assertTrue(cli.no_asr_mode(self.manifest))
            self.assertEqual(probe.call_count, 2)
        self.assertEqual(self.manifest['sources'], before)
        self.assertIs(self.manifest['config']['no_asr_probe_complete'], True)

    def test_explicit_incomplete_probe_marker_is_not_a_legacy_run(self):
        for value in (False, None, 1, 'true'):
            with self.subTest(value=value):
                self.manifest['config']['no_asr_probe_complete'] = value
                with patch.object(media, 'probe') as probe, self.assertRaisesRegex(ValueError, 'complete probing'):
                    cli.no_asr_mode(self.manifest)
                probe.assert_not_called()

    def test_new_probe_rejects_audio_unreadable_and_identity_changes_atomically(self):
        for replacement in ({'audio': True}, {'status': 'failed'}, {'id': 'changed'}):
            with self.subTest(replacement=replacement):
                calls = []
                def probe(path, ffprobe, root):
                    result = self.probe(path, ffprobe, root); calls.append(str(path))
                    return {**result, **replacement} if len(calls) == 2 else result
                with patch.object(media, 'probe', side_effect=probe), self.assertRaisesRegex(ValueError, 'legacy verification failed'):
                    cli.no_asr_mode(self.manifest)
                self.assertEqual(len(calls), 2)
                self.assertNotIn('no_asr_probe_complete', self.manifest['config'])

    def test_offline_changed_and_escaped_source_rejected_before_probe(self):
        for mode in ('missing', 'changed', 'escape', 'duplicate'):
            with self.subTest(mode=mode):
                manifest = copy.deepcopy(self.manifest); source = manifest['sources'][0]
                if mode == 'missing': source['path'] = str(self.source_root / 'missing.mp4')
                elif mode == 'changed': source['size'] += 1
                elif mode == 'escape': source['path'] = str(self.root / 'outside.mp4')
                else: manifest['sources'].append(copy.deepcopy(source))
                with patch.object(media, 'probe') as probe, self.assertRaises((ValueError, FileNotFoundError)):
                    cli.no_asr_mode(manifest)
                probe.assert_not_called()
                self.assertNotIn('no_asr_probe_complete', manifest['config'])

    def test_source_mutated_during_probe_does_not_get_completion_marker(self):
        def probe(path, ffprobe, root):
            result = self.probe(path, ffprobe, root); path.write_bytes(b'changed during probing'); return result
        with patch.object(media, 'probe', side_effect=probe), self.assertRaisesRegex(ValueError, 'legacy verification failed'):
            cli.no_asr_mode(self.manifest)
        self.assertNotIn('no_asr_probe_complete', self.manifest['config'])

    def test_earlier_source_mutated_while_later_source_is_probed_is_rejected(self):
        def probe(path, ffprobe, root):
            result = self.probe(path, ffprobe, root)
            if path.name == 'b.mp4': Path(self.manifest['sources'][0]['path']).write_bytes(b'changed during later probe')
            return result
        with patch.object(media, 'probe', side_effect=probe), self.assertRaisesRegex(ValueError, 'changed during probing'):
            cli.no_asr_mode(self.manifest)
        self.assertNotIn('no_asr_probe_complete', self.manifest['config'])

    def test_incomplete_or_audible_old_registration_is_not_guessed(self):
        for change in ({'audio': True}, {'audio': None}, {'status': 'failed'}):
            with self.subTest(change=change):
                manifest = copy.deepcopy(self.manifest); manifest['sources'][0].update(change)
                with patch.object(media, 'probe') as probe, self.assertRaisesRegex(ValueError, 'complete probing'):
                    cli.no_asr_mode(manifest)
                probe.assert_not_called()

    def test_copied_state_fails_before_writes_and_resolved_alias_is_valid(self):
        store.dump(self.state / 'manifest.json', self.manifest)
        duplicate = self.root / 'duplicate'; shutil.copytree(self.state, duplicate)
        before = {p: p.read_bytes() for d in (self.state, duplicate) for p in d.rglob('*') if p.is_file()}
        with self.assertRaisesRegex(ValueError, 'State path differs'):
            cli.render(argparse.Namespace(state=str(duplicate), daily=None))
        self.assertEqual(before, {p: p.read_bytes() for d in (self.state, duplicate) for p in d.rglob('*') if p.is_file()})
        alias = self.root / 'alias'; alias.symlink_to(self.state, target_is_directory=True)
        self.assertEqual(cli.load(argparse.Namespace(state=str(alias))), self.manifest)

    def test_vision_work_rejects_unrelocated_copy_before_native_dispatch(self):
        store.dump(self.state / 'manifest.json', self.manifest)
        duplicate = self.root / 'duplicate'; shutil.copytree(self.state, duplicate)
        before = {p: p.read_bytes() for d in (self.state, duplicate) for p in d.rglob('*') if p.is_file()}
        argv = ['vlog_daily_index.py', 'vision-work', '--state', str(duplicate), '--available-workers', '1']
        with patch.object(sys, 'argv', argv), patch.object(cli.vision_work, 'run') as dispatch:
            with self.assertRaisesRegex(ValueError, 'State path differs'):
                cli.main()
        dispatch.assert_not_called()
        self.assertFalse((duplicate / 'vision-dispatch').exists())
        self.assertEqual(before, {p: p.read_bytes() for d in (self.state, duplicate) for p in d.rglob('*') if p.is_file()})


if __name__ == '__main__': unittest.main()
