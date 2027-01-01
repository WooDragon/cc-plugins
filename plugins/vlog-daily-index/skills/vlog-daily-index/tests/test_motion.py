"""Motion measurement subprocess, cache, source-clock, and publication contracts."""
import argparse
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import vlog_daily_index as cli
from fixture_helpers import final_context, root_review
from vlog_index import analysis, motion, report
from vlog_index.store import dump, read


_TOOL = """\
import json
import sys
from pathlib import Path

config_path = Path(sys.argv[1])
config = json.loads(config_path.read_text())
version = config['measurement']
if '--version' in sys.argv:
    print(json.dumps(version))
    sys.exit(0)

request = json.load(sys.stdin)
assert request['schema_version'] == 1
assert sys.argv[2:4] == ['motion', '--scan']
assert '--ndjson' in sys.argv
with config_path.with_suffix('.log').open('a') as log:
    print(json.dumps({'sources': request['sources'], 'argv': sys.argv[2:]}), file=log)
for source in request['sources']:
    source_id = source['source_id']
    if source_id == config.get('stop_before'):
        sys.exit(2)
    if source_id == config.get('change_while_measuring'):
        Path(source['path']).write_bytes(b'updated unexpectedly')
    print(json.dumps({'schema_version': 1, 'measure_version': version['measure_version'],
                      'record': config['records'][source_id]}), flush=True)
"""

_VERSION = {'schema_version': 1, 'measure_version': 'motion-scan-v1',
            'target_sample_fps': 10, 'sample_jitter_frames': 1}
_FFMPEG = {'path': '/fixture/ffmpeg', 'version': 'ffmpeg version fixture\noptions fixture', 'sha256': 'example'}
_MOTION = {'dx': 0.2, 'dy': 0.03, 'scale': 1.0, 'rotation': 0.0}


def bounds(start, stop, end):
    return {'start': (start - 1000) / 1000, 'end': (end - 1000) / 1000 if end is not None else None,
            'start_pts': str(start), 'last_observed_pts': str(stop),
            'end_pts_exclusive': str(end) if end is not None else None}


def segment(start, stop, end, pairs, kind='pan'):
    return {**bounds(start, stop, end), 'kind': kind, 'acceleration': 'steady',
            'translation_px960_per_second': 18, 'scale_px960_per_second': 0.2,
            'roll_deg_per_second': 0.1, 'jitter_p95_px960_per_sample': 0.15,
            'direction_consistency': 0.96, 'valid_pairs': pairs, 'total_pairs': pairs}


def record(source_id, *, gap=False):
    pts = (1000, 1600, 2400, 3100, 4100)
    if gap:
        intervals = [segment(1000, 1600, 1600, 1, 'still'), segment(2400, 4100, None, 2)]
        gaps = [{**bounds(1600, 2400, 2400), 'reason': 'pts_gap', 'pairs': 1}]
        motions = [_MOTION, None, _MOTION, _MOTION]
        duration = None
    else:
        intervals = [segment(1000, 4100, 4200, 4)]
        gaps = []
        motions = [_MOTION] * 4
        duration = '100'
    return {
        'source_id': source_id, 'status': 'partial' if gap else 'measured',
        'reason': 'coverage_gaps' if gap else None, 'time_base': '1/1000', 'stream_start_pts': '1000',
        'src_fps': '30', 'sample_step': 3, 'sampled_frames': len(pts),
        'observed_start': 0.0, 'observed_end': 3.1, 'valid_pairs': 3 if gap else 4, 'total_pairs': 4,
        'samples': [{'pts': str(point), 'duration_ticks': '100' if index < 4 else duration}
                    for index, point in enumerate(pts)],
        'motions': motions, 'segments': intervals, 'gaps': gaps,
    }


class MotionIngest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.source_dir = self.directory / 'sources'
        self.source_dir.mkdir()
        self.state = self.directory / 'state'
        self.state.mkdir()
        self.tool = self.directory / 'motion-tool.py'
        self.tool.write_text(_TOOL, encoding='utf-8')
        self.config = self.directory / 'tool-config.json'
        self.tool_data = {'measurement': copy.deepcopy(_VERSION), 'records': {'a': record('a', gap=True), 'b': record('b')}}
        self.write_tool()
        sources = []
        for source_id in ('a', 'b'):
            media = self.source_dir / f'{source_id}.mp4'
            media.write_bytes(b'simulated source, never decoded by the test stub')
            sources.append({'id': source_id, 'path': str(media), 'relative_path': media.name,
                            'status': 'ready', 'duration': 3.2, 'size': media.stat().st_size,
                            'mtime_ns': media.stat().st_mtime_ns, 'sidecars': [],
                            'probe': {'streams': [{'codec_type': 'video', 'start_pts': 1000,
                                                   'time_base': '1/1000', 'r_frame_rate': '30/1'}]}})
        self.manifest = {'run_id': 'motion-fixture', 'state_dir': str(self.state), 'sources': sources,
                         'frames': [], 'packages': [], 'transcription': {
                             s['id']: {'status': 'no_audio', 'segments': []} for s in sources},
                         'config': {'source_root': str(self.source_dir), 'ffmpeg': sys.executable,
                                    'ffprobe': sys.executable, 'asr_model': 'fixture', 'date': '2030-01-02'}}
        self.daily = final_context(self.manifest, self.state)
        cli.save(self.manifest)

    def write_tool(self):
        dump(self.config, self.tool_data)

    def call(self, *selection, ffmpeg=None):
        arguments = argparse.Namespace(state=str(self.state), motion_tool=sys.executable,
                                       motion_tool_arg=[str(self.tool), str(self.config)],
                                       source_id=list(selection), ffmpeg=None, ffprobe=None)
        with patch.object(motion, '_binary_identity', return_value=ffmpeg or _FFMPEG):
            return motion.measure(cli.load(arguments), arguments, cli.save)

    def calls(self):
        return [json.loads(line) for line in self.config.with_suffix('.log').read_text().splitlines()]

    def load(self):
        return read(self.state / 'manifest.json')

    def render(self, manifest):
        final = self.state / 'final'
        manifest['final'] = report.render(manifest, [], final, daily=self.daily)
        manifest['status'] = manifest['final']['status']
        cli.save(manifest)
        return final

    def approve(self, manifest, final):
        review = root_review(manifest, self.daily)
        report.approve_final(manifest, final, 'ROOT', 'Motion publication fixture approved', review)
        cli.save(manifest)

    def test_targeted_cache_and_existing_publication_gate(self):
        final = self.render(self.manifest)
        legacy = report.validate_group(final)
        self.assertNotIn('technical_intervals', legacy)
        self.assertNotIn('motion', legacy['coverage'])
        self.approve(self.manifest, final)

        self.assertEqual(self.call('a.mp4')['failed'], 0)
        updated = self.load()
        self.assertEqual(updated['geography'], self.manifest['geography'])
        self.assertNotIn('root_final_review', updated)
        self.assertNotIn('final_review_package', updated)
        self.assertNotIn('final', updated)
        with self.assertRaisesRegex(ValueError, 'Rendered motion intervals are stale'):
            report.publish(updated, final, self.source_dir)

        self.render(updated)
        self.approve(updated, final)
        original_binding = analysis.final_review_bindings(updated, self.daily)
        self.assertIn('motion_sha256', original_binding)
        self.assertEqual(self.call('a')['cached'], 1)
        unchanged = self.load()
        self.assertEqual(unchanged, updated)
        self.assertEqual(len(self.calls()), 1)

        accepted = report.publish(unchanged, final, self.source_dir)
        self.assertEqual(accepted['hashes'], unchanged['final']['hashes'])
        index = report.validate_group(self.source_dir)
        motion_coverage = index['coverage']['motion']
        self.assertEqual([row['status'] for row in motion_coverage['sources']], ['partial', 'not_measured'])
        first, second = index['technical_intervals']
        self.assertEqual((first['start'], first['end'], first['last_observed_pts']), (0.0, 0.6, '1600'))
        self.assertEqual((second['end'], second['last_observed_time'], second['endpoint_semantics']),
                         (None, 3.1, 'observed_point_only'))
        self.assertEqual(motion_coverage['sources'][0]['gaps'][0]['reason'], 'pts_gap')
        self.assertEqual(motion_coverage['sources'][0]['unobserved_ranges'][0]['reason'],
                         'unknown_terminal_presentation_end')
        self.assertNotIn('samples', index['technical_intervals'][0])
        self.assertNotIn('motions', motion_coverage['sources'][0])
        cache = list((self.state / 'motion').glob('*.json'))
        self.assertEqual(len(cache), 1)
        self.assertEqual(read(cache[0])['record']['samples'][-1]['pts'], '4100')

    def test_batch_failure_preserves_checkpoint_and_retries_only_missing_sources(self):
        self.tool_data['stop_before'] = 'b'
        self.write_tool()
        outcome = self.call()
        self.assertEqual([row['status'] for row in outcome['sources']], ['partial', 'failed'])
        self.assertTrue(outcome['tool_errors'])
        del self.tool_data['stop_before']
        self.write_tool()

        # Exercise recovery from a cache checkpoint before any manifest write.
        cli.save(self.manifest)
        outcome = self.call()
        self.assertEqual(outcome['cached'], 1)
        self.assertEqual(outcome['failed'], 0)
        self.assertEqual([[source['source_id'] for source in call['sources']] for call in self.calls()],
                         [['a', 'b'], ['b']])
        self.assertEqual(len(list((self.state / 'motion').glob('*.json'))), 2)

    def test_wrong_source_or_invalid_pair_coverage_is_never_published(self):
        self.tool_data['records']['a']['segments'][0] = segment(1000, 2400, 2400, 2)
        self.tool_data['records']['b']['source_id'] = 'foreign-id'
        self.write_tool()
        outcome = self.call()
        self.assertEqual(outcome['failed'], 2)
        self.assertIn('invalid pair', outcome['sources'][0]['reason'])
        self.assertTrue(any('unexpected' in error for error in outcome['tool_errors']))
        self.assertEqual(motion.publication(self.load())['technical_intervals'], [])
        self.assertEqual(list((self.state / 'motion').glob('*.json')), [])

    def test_changed_source_parameters_and_ffmpeg_remeasure_only_affected_entries(self):
        self.assertEqual(self.call()['failed'], 0)
        before = self.load()
        path = Path(before['sources'][0]['path'])
        path.write_bytes(b'new source fingerprint')
        self.assertEqual(self.call()['failed'], 1)
        self.assertEqual(len(self.calls()), 1)

        changed = self.load()
        changed['sources'][0].update(size=path.stat().st_size, mtime_ns=path.stat().st_mtime_ns)
        cli.save(changed)
        self.assertEqual(self.call()['cached'], 1)
        self.assertEqual([row['source_id'] for row in self.calls()[-1]['sources']], ['a'])

        self.tool_data['measurement']['sample_jitter_frames'] = 2
        self.write_tool()
        self.assertEqual(self.call()['cached'], 0)
        self.assertEqual(self.call()['cached'], 2)
        changed_binary = {**_FFMPEG, 'sha256': 'different ffmpeg binary'}
        self.assertEqual(self.call(ffmpeg=changed_binary)['cached'], 0)
        self.assertEqual(self.call(ffmpeg=changed_binary)['cached'], 2)

    def test_stream_clock_mismatch_and_source_mutation_fail_independently(self):
        self.tool_data['records']['a']['src_fps'] = '25'
        self.tool_data['change_while_measuring'] = 'b'
        self.write_tool()
        outcome = self.call()
        self.assertIn('registered stream', outcome['sources'][0]['reason'])
        self.assertIn('changed', outcome['sources'][1]['reason'])
        self.assertEqual(motion.publication(self.load())['technical_intervals'], [])

    def test_probe_fallback_skips_unnecessary_source_probes(self):
        self.manifest['sources'][0]['probe']['streams'][0].pop('start_pts')
        cli.save(self.manifest)
        self.assertEqual(self.call()['failed'], 0)
        batch = self.calls()[0]
        self.assertEqual(set(batch['sources'][0]), {'source_id', 'path'})
        self.assertEqual(batch['sources'][1]['start_pts'], '1000')
        self.assertIn('--ffprobe', batch['argv'])
        self.assertEqual(self.call()['cached'], 2)


if __name__ == '__main__':
    unittest.main()
