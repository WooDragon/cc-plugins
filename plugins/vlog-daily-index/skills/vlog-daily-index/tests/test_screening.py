"""Visual screening contracts using synthetic evidence and the real import/render paths."""
import copy
import math
from pathlib import Path
import tempfile
import unittest

from test_fixed_workflow import invoke
from fixture_helpers import final_context
from vlog_index import analysis, report
from vlog_index.store import dump, read


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.video = {
            'codec_type': 'video', 'width': 3840, 'height': 2160,
            'avg_frame_rate': '30000/1001', 'r_frame_rate': '30/1',
            'side_data_list': [{'side_data_type': 'Display Matrix', 'rotation': -90}],
        }
        self.source = {
            'id': 'camera', 'path': 'vertical.mp4', 'relative_path': 'vertical.mp4',
            'status': 'ready', 'role': 'camera', 'duration': 20, 'metadata': {},
            'start_pts': 0.123,
            'probe': {'streams': [{'codec_type': 'audio'}, self.video]},
            'sample_times': [0, 10],
        }
        self.frames = [
            {'id': f'frame-{i}', 'source_id': 'camera', 'planned_time': planned,
             'time': actual, 'pts': actual + 0.123, 'precision': 'decoded_frame_pts', 'path': f'{i}.jpg'}
            for i, (planned, actual) in enumerate([(0, 0), (10, 10.042)])
        ]
        self.package = analysis.make_packages(self.source, self.frames, [], self.root/'pack')[0]
        self.task = read(self.package['path'])

    def result(self, task=None):
        task = task or self.task
        return {
            'package_id': task['package_id'], 'analysed_frame_ids': [f['id'] for f in task['frames']],
            'observations': [{'source_id': f['source_id'], 'start': f['time'], 'end': f['time'],
                              'description': 'Synthetic observation', 'evidence_ids': [f['id']]}
                             for f in task['frames']],
            'events': [], 'interest_points': [], 'supplemental_requests': [], 'summary': 'Synthetic fixture',
        }

    def label(self, **overrides):
        return {'frame_id': 'frame-1', 'kind': 'readable_text', 'status': 'observed',
                'description': '牌上字迹可读', 'visible_text': '松林', **overrides}

    def test_package_freezes_screening_and_derives_rotated_display(self):
        self.assertEqual(self.task['screening_contract'], analysis.SCREENING_CONTRACT)
        schema = self.task['result_schema']
        self.assertIn('screening', schema['properties'])
        self.assertNotIn('screening', schema['required'])
        self.assertNotIn('title', schema['properties']['screening'])
        roi_schema = schema['$defs']['Screening']['properties']['roi']['anyOf'][0]
        self.assertEqual((roi_schema['minItems'], roi_schema['maxItems']), (4, 4))
        self.assertEqual(self.task['source']['display'], {
            'width': 2160, 'height': 3840, 'rotation': -90,
            'playback_fps': 30000/1001, 'playback_fps_basis': 'avg_frame_rate',
        })
        self.assertNotIn('display', self.source)
        self.assertEqual(self.task['source']['start_pts'], self.source['start_pts'])

    def test_display_rate_fallback_and_missing_or_untrusted_rotation(self):
        self.video.pop('side_data_list')
        self.video['avg_frame_rate'] = '0/0'
        self.video['tags'] = {'rotate': '270'}
        self.assertEqual(analysis.source_display(self.source), {
            'width': 2160, 'height': 3840, 'rotation': 270,
            'playback_fps': 30.0, 'playback_fps_basis': 'r_frame_rate',
        })
        self.video['tags']['rotate'] = '45'
        self.assertIsNone(analysis.source_display(self.source))
        self.video.pop('tags')
        self.video['r_frame_rate'] = 'NaN/1'
        self.assertEqual(analysis.source_display(self.source), {'width': 3840, 'height': 2160, 'rotation': 0})
        self.assertIsNone(analysis.source_display({'width': 3840, 'height': 2160}))

    def test_old_canonical_result_and_missing_field_are_unchanged(self):
        result = self.result()
        self.assertEqual(analysis.validate_result(self.task, result), result)
        legacy = {key: value for key, value in self.task.items() if key != 'screening_contract'}
        self.assertEqual(analysis.validate_result(legacy, result), result)
        with self.assertRaisesRegex(ValueError, 'no matching screening contract'):
            analysis.validate_result(legacy, {**result, 'screening': [self.label()]})
        self.assertEqual(analysis.validate_result(self.task, {**result, 'screening': []})['screening'], [])
        self.assertIsNone(report.published_screening([result], self.frames, [self.source]))

    def test_rejects_invalid_roi_or_unbacked_text(self):
        bad = [
            self.label(roi=[0, 0, float('nan'), 0.2]),
            self.label(roi=[0, 0, float('inf'), 0.2]),
            self.label(roi=[0, 0, 0.2]),
            self.label(roi=[False, 0, 0.2, 0.2]),
            self.label(roi=[0.9, 0, 0.2, 0.2]),
            self.label(roi=[0.9, 0, 0, 0.2]),
            self.label(visible_text=None),
            self.label(visible_text='  '),
            self.label(kind='face_detail'),
            self.label(status='issue'),
            self.label(status='not_detected', roi=[0, 0, 0.2, 0.2], visible_text=None),
            self.label(description='\n '),
            self.label(time=10),  # Source time is derived by the program.
        ]
        for label in bad:
            with self.subTest(label=label), self.assertRaises(ValueError):
                analysis.validate_result(self.task, {**self.result(), 'screening': [label]})

    def test_rejects_boundary_unknown_cross_source_and_unobserved_frames(self):
        boundary = analysis.make_packages(self.source, self.frames, [], self.root/'boundary', size=1)[1]
        boundary_task = read(boundary['path'])
        self.assertEqual([f['id'] for f in boundary_task['frames']], ['frame-0', 'frame-1'])
        cases = [(boundary_task, self.result(boundary_task), self.label(frame_id='frame-0')),
                 (self.task, self.result(), self.label(frame_id='unknown-frame'))]
        for key, value in [('source_id', 'wrong'), ('precision', 'sampled_frames'), ('time', float('nan'))]:
            invalid = copy.deepcopy(self.task)
            invalid['frames'][1][key] = value
            cases.append((invalid, self.result(), self.label()))
        not_observed = self.result()
        not_observed['observations'].pop()
        cases.append((self.task, not_observed, self.label()))
        for task, result, label in cases:
            with self.subTest(task=task, label=label), self.assertRaises(ValueError):
                analysis.validate_result(task, {**result, 'screening': [label]})

    def test_requires_original_pts_and_excludes_the_source_end(self):
        for frame_change in ({'pts': None}, {'pts': float('inf')}, {'pts': False}, {'time': self.source['duration']}):
            task = copy.deepcopy(self.task)
            task['frames'][1].update(frame_change)
            result = {**self.result(task), 'screening': [self.label()]}
            with self.subTest(frame_change=frame_change), self.assertRaisesRegex(ValueError, 'valid source PTS'):
                analysis.validate_result(task, result)

    def test_screening_requires_a_consistent_clock_when_source_has_an_origin(self):
        task = copy.deepcopy(self.task)
        frame = task['frames'][1]
        result = {**self.result(task), 'screening': [self.label()]}
        frame['pts'] += 0.5e-9
        analysis.validate_result(task, result)
        frame['pts'] += 5e-9
        with self.assertRaisesRegex(ValueError, 'valid source PTS'):
            analysis.validate_result(task, result)
        task['source'].pop('start_pts')
        analysis.validate_result(task, result)

        source = {key: value for key, value in self.source.items() if key != 'start_pts'}
        self.video['start_time'] = '0.123'
        self.assertFalse(analysis.screening_frame_matches_source(frame, source))
        source['start_pts'] = float(2**32)
        expected = frame['time'] + source['start_pts']
        self.assertTrue(analysis.screening_frame_matches_source({**frame, 'pts': expected + 2 * math.ulp(expected)}, source))
        self.assertFalse(analysis.screening_frame_matches_source({**frame, 'pts': expected + 8 * math.ulp(expected)}, source))

    def test_same_kind_can_cite_multiple_objects_but_not_contradict_absence(self):
        result = {**self.result(), 'screening': [self.label(), self.label(visible_text='西门'), self.label()]}
        self.assertEqual(analysis.validate_result(self.task, result)['screening'], result['screening'][:2])
        result['screening'].append(self.label(status='not_detected', visible_text=None))
        with self.assertRaisesRegex(ValueError, 'both absent and detected'):
            analysis.validate_result(self.task, result)

    def test_report_rejects_duplicate_ids_and_changed_frame_source(self):
        canonical = analysis.validate_result(self.task, {**self.result(), 'screening': [self.label()]})
        other_source = {**self.source, 'id': 'other-camera'}
        sources = [self.source, other_source]
        conflicting = {**self.frames[1], 'source_id': other_source['id'], 'time': 12.345}
        with self.assertRaisesRegex(ValueError, 'duplicate frame evidence IDs'):
            report.published_screening([canonical], [*self.frames, conflicting], sources)
        with self.assertRaisesRegex(ValueError, 'registered, observed source frame'):
            report.published_screening([canonical], [self.frames[0], conflicting], sources)

    def test_import_and_report_keep_actual_playback_pts_and_unknown(self):
        state = self.root/'state'
        manifest = {
            'run_id': 'screening-fixture', 'sources': [self.source], 'frames': self.frames,
            'packages': [self.package], 'transcription': {'camera': {'status': 'no_audio'}},
            'temporary_artifacts': [], 'temp_dir': str(self.root/'temp'),
            'config': {'asr_model': None, 'date': '2030-01-02', 'timezone': 'Asia/Shanghai'},
        }
        daily = final_context(manifest, state)
        raw = {**self.result(), 'screening': [
            self.label(roi=[0.25, 0.5, 0.25, 0.125]),
            self.label(kind='face_detail', status='unknown', visible_text=None, description='脸部太小'),
            self.label(kind='edge_intrusion', status='not_detected', visible_text=None, description='检查画面四边未见'),
        ]}
        dump(state/'manifest.json', manifest)
        dump(self.package['result_path'], raw)
        imported = invoke('import-results', '--state', state)
        self.assertEqual(imported, {'imported': [self.package['id']], 'errors': []})
        current = read(state/'manifest.json')
        canonical = read(state/'analysis'/f'{self.package["id"]}.json')
        final = state/'final'
        self.assertEqual(report.render(current, [canonical], final, daily)['status'], 'complete')
        event = report.validate_group(final)
        self.assertEqual(event['screening'][0], {**raw['screening'][0], 'source_id': 'camera',
                                                'time': 10.042, 'precision': 'decoded_frame_pts'})
        self.assertEqual(event['screening'][1]['status'], 'unknown')
        self.assertNotIn('visible_text', event['screening'][1])
        self.assertEqual(event['sources'][0]['display'], self.task['source']['display'])
        markdown = (final/report.NAMES[2]).read_text(encoding='utf-8')
        self.assertIn('[待复核] `vertical.mp4` 00:00:10.042 脸部清晰度', markdown)
        self.assertIn('可读文字：松林', markdown)
        self.assertIn('已检查但未见的单帧记录共 1 条', markdown)
        self.assertNotIn('display', current['sources'][0])

        semantic = invoke('daily-package', '--state', state)
        semantic_record, = read(semantic['path'])['validated_records']
        self.assertEqual(semantic_record, {key: value for key, value in canonical.items() if key != 'screening'})
        dump(state/'daily.validated.json', daily)
        gps = state/'synthetic-gps.json'
        dump(gps, {'quality': {}, 'stops': [], 'gaps': []})
        gps_review = invoke('gps-review-package', '--state', state, '--gps', gps, '--reason', 'Synthetic fixture')
        self.assertEqual(read(gps_review['path'])['validated_records'], [semantic_record])
        self.assertEqual(read(state/'analysis'/f'{self.package["id"]}.json'), canonical)


if __name__ == '__main__':
    unittest.main()
