"""Coordinator recovery for optional inline-motion data at the disk high-water mark."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import vlog_daily_index as cli
from test_motion_inline import _FFMPEG, _VERSION
from vlog_index import media, motion, motion_inline
from vlog_index.store import dump, read


class MockASR:
    def __init__(self, *args, **kwargs):
        pass

    def preflight(self):
        pass

    def transcribe(self, *args, **kwargs):
        return {'text': 'fixture transcription'}


class MotionPressure(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.state = root / 'state'
        self.scratch = root / 'temp'
        self.source_dir = root / 'source'
        for directory in (self.state, self.scratch, self.source_dir):
            directory.mkdir()
        path = self.source_dir / 'camera.mp4'
        path.write_bytes(b'fixture source')
        st = path.stat()
        self.source = {
            'id': 'camera', 'path': str(path), 'relative_path': path.name, 'status': 'ready',
            'role': 'camera', 'audio': True, 'duration': 3.2, 'sidecars': [],
            'size': st.st_size, 'mtime_ns': st.st_mtime_ns,
            'sample_times': [0, 1.4],
            'blocks': [{'index': 0, 'start': 0, 'end': 1.4, 'samples': [0]},
                       {'index': 1, 'start': 1.4, 'end': 3.2, 'samples': [1.4]}],
            'probe': {'streams': [{'codec_type': 'video', 'start_pts': 0,
                                   'time_base': '1/1000', 'r_frame_rate': '30/1'}]},
        }
        self.manifest = {
            'state_dir': str(self.state), 'temp_dir': str(self.scratch), 'run_id': 'motion-pressure',
            'sources': [self.source], 'frames': [], 'packages': [], 'transcription': {},
            'temporary_artifacts': [], 'status': 'running',
            'config': {'source_root': str(self.source_dir), 'asr_service': 'http://fixture.invalid',
                       'asr_model': 'fixture', 'inline_motion': {'tool': sys.executable, 'args': []},
                       'ffmpeg': sys.executable, 'media_slots': [{'backend': 'cpu'}],
                       'visual_package_mode': 'block_visual_v1', 'temp_limit_bytes': 250000, 'min_free_bytes': 0},
        }
        self.requests = []
        self.prestarts = []
        self.invalid_attempt = None
        self.args = SimpleNamespace(state=str(self.state), gps=None, source_id=None, protocol=None)
        cli.save(self.manifest)

    def extract(self, ffmpeg, source, block, directory, candidate, *, audio_output=None,
                motion_output=None, motion_status=None, **options):
        self.requests.append((block['index'], motion_output is not None))
        directory.mkdir(parents=True, exist_ok=True)
        image = directory / 'fixture.jpg'
        image.write_bytes(b'original fixture JPEG')
        if audio_output:
            with wave.open(str(audio_output), 'wb') as audio:
                audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                audio.writeframes(bytes(2 * round((block['end'] - block['start']) * 16000)))
        if motion_output:
            motion_output.parent.mkdir(parents=True, exist_ok=True)
            motion_output.write_bytes(bytes(16 * 14400))
            # Structurally valid-looking files may survive when removing an earlier
            # optional branch fails. The per-attempt flag remains authoritative.
            start = round(block['start'] * 1000)
            dump(motion_output.with_suffix('.json'), {
                'width': 160, 'height': 90, 'time_base': '1/1000',
                'samples': [{'pts': str(start + offset), 'duration_ticks': '50'} for offset in range(0, 800, 50)],
            })
            if motion_status is not None:
                motion_status['complete'] = block['index'] != self.invalid_attempt
        return [{'id': f'{source["id"]}-b{block["index"]:03}-f000',
                 'source_id': source['id'], 'path': str(image)}]

    def run_day(self):
        with patch.object(cli.asr, 'ASRClient', MockASR), patch.object(cli, 'run_protocol', return_value={}), \
                patch.object(cli.analysis, 'validate_itinerary'), patch.object(cli, 'checked_preview', return_value=None), \
                patch.object(cli, 'stable_block_packages', return_value=[]), patch.object(cli, 'import_results'), \
                patch.object(media, 'extract_block', side_effect=self.extract), \
                patch.object(motion, '_version', return_value=_VERSION), \
                patch.object(motion, '_binary_identity', return_value=_FFMPEG), \
                patch.object(motion_inline.InlineMotion, 'prestart', side_effect=lambda: self.prestarts.append(True)), \
                patch.object(motion_inline.InlineMotion, '_submit',
                             side_effect=AssertionError('Incomplete motion evidence attempted a VP scan')):
            return cli._continue_day_parallel(self.args)

    def load(self):
        return read(self.state / 'manifest.json')

    def test_disk_pressure_defers_only_optional_samples_and_completes_base_media(self):
        result = self.run_day()
        self.assertEqual(result['status'], 'running')
        self.assertEqual(result['queue_state']['media_pending'], 0)
        self.assertEqual(self.requests, [(0, True), (1, False)])
        coverage = result['coverage']['motion']['sources'][0]
        self.assertEqual(coverage['status'], 'not_measured')
        self.assertEqual(coverage['reason'], 'inline_motion_deferred_for_disk_pressure')
        self.assertEqual(coverage['recovery_command'], 'measure-motion')
        current = self.load()
        self.assertIn('camera', current['motion_deferred'])
        self.assertEqual(current['transcription']['camera']['status'], 'success')
        self.assertEqual(len(current['frames']), 2)
        self.assertTrue(all(Path(frame['path']).is_file() for frame in current['frames']))
        self.assertTrue(all(Path(block['path']).is_file() for block in current['audio_blocks']['camera']))
        self.assertEqual(list((self.scratch / 'motion').iterdir()), [])
        self.assertEqual((self.source_dir / 'camera.mp4').read_bytes(), b'fixture source')
        self.run_day()
        self.assertEqual(self.requests, [(0, True), (1, False)])
        self.assertEqual(self.prestarts, [True])

    def test_after_interruption_deferral_is_durable_before_gray_cleanup(self):
        release = motion_inline.InlineMotion.release

        def interrupted(worker, task, *, registered_only=False):
            if registered_only:
                raise RuntimeError('fixture interruption before unlink')
            return release(worker, task, registered_only=registered_only)

        with patch.object(motion_inline.InlineMotion, 'release', interrupted):
            with self.assertRaisesRegex(RuntimeError, 'fixture interruption'):
                self.run_day()
        self.assertEqual(self.requests, [(0, True)])
        self.assertTrue(self.load()['motion_deferred'])
        self.assertEqual(len(list((self.scratch / 'motion').glob('*.gray'))), 1)
        result = self.run_day()
        self.assertEqual(result['queue_state']['media_pending'], 0)
        self.assertEqual(self.requests, [(0, True), (1, False)])
        self.assertEqual(list((self.scratch / 'motion').iterdir()), [])

    def test_gray_cannot_clear_pressure_from_original_audio_budget(self):
        self.manifest['config']['temp_limit_bytes'] = 40000
        cli.save(self.manifest)
        result = self.run_day()
        self.assertEqual(result['status'], 'paused_backpressure')
        self.assertEqual(result['queue_state']['media_pending'], 1)
        self.assertEqual(len(list((self.scratch / 'motion').glob('*.gray'))), 1)
        self.assertNotIn('motion_deferred', self.load())

    def test_orphan_from_interrupted_block_is_registered_and_reclaimed(self):
        with patch.object(motion, '_version', return_value=_VERSION), \
                patch.object(motion, '_binary_identity', return_value=_FFMPEG):
            worker = motion_inline.InlineMotion(self.manifest)
            task = worker.prepare_source(self.source)
        path = task.raw_paths[0]
        path.parent.mkdir()
        path.write_bytes(bytes(260000))
        path.with_suffix('.json.tmp').write_text('partial inventory')
        self.assertNotIn(str(path), self.load()['temporary_artifacts'])
        result = self.run_day()
        self.assertEqual(result['queue_state']['media_pending'], 0)
        self.assertEqual(self.requests, [(0, False), (1, False)])
        self.assertEqual(self.prestarts, [])
        self.assertFalse(path.exists())
        self.assertFalse(path.with_suffix('.json.tmp').exists())

    def test_failed_capture_cannot_reuse_surviving_sidecars_after_resume(self):
        self.manifest['config']['temp_limit_bytes'] = 1000000
        cli.save(self.manifest)
        self.invalid_attempt = 0
        with patch.object(motion_inline.InlineMotion, 'release'):
            result = self.run_day()
        self.assertEqual(self.requests, [(0, True), (1, True)])
        self.assertIn('not completed for block 0', result['coverage']['motion']['sources'][0]['reason'])
        self.assertEqual(len(list((self.scratch / 'motion').glob('*.gray'))), 2)
        result = self.run_day()
        self.assertEqual(self.requests, [(0, True), (1, True)])
        self.assertIn('not completed for block 0', result['coverage']['motion']['sources'][0]['reason'])
        self.assertEqual(list((self.scratch / 'motion').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
