"""Persistent VP bridge validation without requiring a VP installation."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from test_motion import _FFMPEG, _VERSION, record
from vlog_index import motion, motion_inline
from vlog_index.store import dump


_WORKER = """\
import json
import os
from pathlib import Path
import sys
import time

config_path = Path(sys.argv[1])
config = json.loads(config_path.read_text())
version = config['version']
if '--sampled-version' in sys.argv:
    print(json.dumps(version))
    sys.exit(0)
assert sys.argv[4:] == ['--sampled-manifest', '-', '--ndjson', '--stream-input']
for line in sys.stdin:
    [source] = json.loads(line)['sources']
    source_id = source['source_id']
    with config_path.with_suffix('.log').open('a') as log:
        print(json.dumps({'pid': os.getpid(), 'source_id': source_id}), file=log)
    if source_id == config.get('timeout'):
        time.sleep(2)
    print(json.dumps({'schema_version': 1, 'measure_version': version['measure_version'],
                      'record': config['records'][source_id]}), flush=True)
"""

_VERSION = {**_VERSION, 'measure_version': 'motion-sampled-v1',
            'sample_jitter_cycle': [1, 1, -1, -1, 0, 0]}


class InlineMotion(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        for name in ('state', 'sources', 'temp'):
            (root / name).mkdir()
        script = root / 'worker.py'
        script.write_text(_WORKER, encoding='utf-8')
        self.config = root / 'config.json'
        self.data = {'version': copy.deepcopy(_VERSION), 'records': {key: record(key) for key in ('a', 'b')}}
        dump(self.config, self.data)
        self.manifest = {
            'state_dir': str(root / 'state'), 'temp_dir': str(root / 'temp'), 'temporary_artifacts': [],
            'config': {'source_root': str(root / 'sources'), 'ffmpeg': sys.executable,
                       'inline_motion': {'tool': sys.executable, 'args': [str(script), str(self.config)]}},
            'sources': [],
        }
        for source_id in ('a', 'b'):
            path = root / 'sources' / (source_id + '.mp4')
            path.write_bytes(b'fixture source')
            stat = path.stat()
            self.manifest['sources'].append({
                'id': source_id, 'path': str(path), 'relative_path': path.name, 'status': 'ready',
                'duration': 3.2, 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns,
                'blocks': [{'index': 0, 'start': 0, 'end': 1.4}, {'index': 1, 'start': 1.4, 'end': 3.2}],
                'probe': {'streams': [{'codec_type': 'video', 'start_pts': 1000, 'time_base': '1/1000',
                                       'r_frame_rate': '30/1'}]},
            })

    def worker(self):
        with patch.object(motion, '_binary_identity', return_value=_FFMPEG):
            worker = motion_inline.InlineMotion(self.manifest)
        self.addCleanup(worker.close)
        return worker

    def work(self, worker, source, missing=()):
        task = worker.prepare_source(source)
        samples = record(source['id'])['samples']
        for block, chunk in zip(source['blocks'], (samples[:2], samples[2:])):
            if block['index'] in missing:
                self.assertIsNone(worker.plan_block(task, block, reusable=True))
                continue
            path = worker.plan_block(task, block, reusable=False)
            worker.start_block(path)
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(bytes(len(chunk) * 14400))
            dump(path.with_suffix('.json'), {'width': 160, 'height': 90, 'time_base': '1/1000', 'samples': chunk})
            task.pending_blocks -= 1
        return task

    def worker_calls(self):
        return [json.loads(line) for line in self.config.with_suffix('.log').read_text().splitlines()]

    def test_mismatched_interior_pts_is_rejected_and_worker_continues(self):
        self.data['records']['a']['samples'][1]['pts'] = '1601'
        dump(self.config, self.data)
        worker = self.worker()
        expected = self.manifest['sources']
        for source in expected:
            task = self.work(worker, source)
            row, keep = worker.scan(task)
            motion_inline.commit(self.manifest, source, row)
            self.assertFalse(keep)
            worker.release(task)
        calls = self.worker_calls()
        self.assertEqual([row['source_id'] for row in calls], ['a', 'b'])
        self.assertEqual(calls[0]['pid'], calls[1]['pid'])
        summary = motion.publication(self.manifest)
        self.assertEqual([row['status'] for row in summary['coverage']['sources']], ['failed', 'measured'])
        self.assertIn('submitted sample inventory', summary['coverage']['sources'][0]['reason'])
        self.assertEqual([row['source_id'] for row in summary['technical_intervals']], ['b'])
        self.assertEqual(self.manifest['temporary_artifacts'], [])
        self.assertEqual(list(worker.work_dir.iterdir()), [])
        self.assertIsNone(worker.prepare_source(expected[1]))
        self.assertEqual(len(self.worker_calls()), 2)

    def test_cached_visual_block_without_samples_does_not_request_a_second_decode(self):
        worker = self.worker()
        source = self.manifest['sources'][0]
        task = self.work(worker, source, missing=(0,))
        row, keep = worker.scan(task)
        self.assertFalse(keep)
        self.assertIn('already extracted block', row['coverage']['reason'])
        self.assertFalse(self.config.with_suffix('.log').exists())

    def test_incompatible_sampling_cycle_is_rejected_before_capture(self):
        self.data['version']['sample_jitter_cycle'] = [1, -1]
        dump(self.config, self.data)
        with self.assertRaisesRegex(ValueError, 'block capture cadence'):
            self.worker()
        self.assertFalse(self.config.with_suffix('.log').exists())

    def test_worker_timeout_keeps_inputs_and_later_source_can_finish(self):
        self.data['timeout'] = 'a'
        dump(self.config, self.data)
        worker = self.worker()
        a, b = self.manifest['sources']
        first = self.work(worker, a)
        with patch.object(motion_inline, '_REPLY_TIMEOUT_SECONDS', 0.35):
            failed, keep = worker.scan(first)
        self.assertTrue(keep)
        self.assertEqual(failed['coverage']['status'], 'failed')
        self.assertIn('timed out', failed['coverage']['reason'])
        self.assertTrue(all(path.is_file() for path in first.raw_paths.values()))
        second = self.work(worker, b)
        measured, keep = worker.scan(second)
        self.assertFalse(keep)
        self.assertEqual(measured['coverage']['status'], 'measured')
        self.assertEqual([row['source_id'] for row in self.worker_calls()], ['a', 'b'])
        self.assertNotEqual(*[row['pid'] for row in self.worker_calls()])

    def test_prestart_process_is_reused_and_closed(self):
        worker = self.worker()
        worker.prestart()
        process = worker._process
        task = self.work(worker, self.manifest['sources'][0])
        measured, keep = worker.scan(task)
        self.assertFalse(keep)
        self.assertEqual(measured['coverage']['status'], 'measured')
        self.assertEqual(self.worker_calls()[0]['pid'], process.pid)
        worker.close()
        self.assertEqual(process.returncode, 0)
        self.assertIsNone(worker._process)

    def test_failed_prestart_can_retry_at_the_first_real_request(self):
        worker = self.worker()
        with patch.object(motion_inline.subprocess, 'Popen', side_effect=OSError('fixture launch failure')):
            worker.prestart()
        self.assertIsNone(worker._process)
        self.assertIsNone(worker._errors)
        task = self.work(worker, self.manifest['sources'][0])
        measured, keep = worker.scan(task)
        self.assertFalse(keep)
        self.assertEqual(measured['coverage']['status'], 'measured')


if __name__ == '__main__':
    unittest.main()
