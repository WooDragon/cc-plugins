"""DuckDB readers retain evidence points and combine screening with precise source intervals."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_query import duckdb, publish, query
from test_selection_query import motion_index, replace_event
from test_utterance_query import update_transcript, utterance_fixture
from vlog_index.selection_query import _intersect
from vlog_index.store import PUBLICATION_NAMES, read


def screening_index(day):
    index = read(day / PUBLICATION_NAMES[1])
    rows = [
        dict(frame_id='f-lower', source_id='s', time=2.5024999999999995, precision='decoded_frame_pts',
             kind='edge_intrusion', status='not_detected', description='Inspected edges, no rig in this frame'),
        dict(frame_id='f-face', source_id='s', time=3.7, precision='decoded_frame_pts',
             kind='face_detail', status='observed', description='Subject facial features visible', roi=[0.2, 0.3, 0.4, 0.5]),
        dict(frame_id='f-later', source_id='s', time=6.0, precision='decoded_frame_pts',
             kind='edge_intrusion', status='unknown', description='Foreground edge obscured in thumbnail'),
        dict(frame_id='f-right', source_id='s', time=8.0, precision='decoded_frame_pts',
             kind='edge_intrusion', status='issue', description='Rig at edge of this frame', roi=[0.0, 0.0, 0.1, 1.0]),
    ]
    index['evidence_frames'] = [dict(id=row['frame_id'], pts=row['time'] - 0.5, **{
        key: row[key] for key in ('source_id', 'time', 'precision')}) for row in rows]
    index['screening'] = rows
    index['sources'][0]['start_pts'] = -0.5
    index['sources'][0]['display'].update(rotation=-90, playback_fps_basis='avg_frame_rate')
    replace_event(day, index)
    return index


@unittest.skipUnless(duckdb, 'Install the optional DuckDB query dependency')
class ScreeningSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'library'
        self.day = self.root / 'day'
        publish(self.day)
        update_transcript(self.day, *utterance_fixture())
        motion_index(self.day)
        self.index = screening_index(self.day)
        self.cache = self.root.parent / 'screening.duckdb'
        self.config = {'schema': 1, 'libraries': [{'root': str(self.root), 'publications': ['day']}]}
        self.db = query.connect(self.cache)
        self.addCleanup(self.db.close)
        self.assertFalse(query.refresh(self.db, self.config)[0]['stale'])

    def test_cli_combines_motion_multiple_points_and_exact_sentence(self):
        self.db.close()
        script = Path(__file__).resolve().parents[1] / 'scripts' / 'query_index.py'
        run = subprocess.run([sys.executable, '-B', str(script), 'select', '--db', str(self.cache),
                              '--date', '2030-01-02', '--source', 's', '--range', '2:5', '--motion', 'pan', '--min-seconds', '3',
                              '--aspect', 'portrait', '--min-fps', '29', '--screening',
                              'edge_intrusion:not_detected,face_detail:observed', '--text', '他飞走了'],
                             capture_output=True, check=True, text=True)
        source, = json.loads(run.stdout)
        candidate, = source['matches']
        self.assertEqual(source['original_path'], str(self.day / 'clip.mp4'))
        self.assertEqual(candidate['search_window'], {'start': 2, 'end': 5})
        self.assertEqual(candidate['screening_scope'], 'sampled_points')
        self.assertEqual([row['frame_id'] for row in candidate['screening']], ['f-lower', 'f-face'])
        self.assertEqual(candidate['utterances'][0]['id'], 'p0:utterance-v1:1')

    def test_mixed_negative_and_unknown_is_held_for_review_with_right_open_bounds(self):
        result, = query.select(self.db, motions={'pan'}, source_id='s', screening='edge_intrusion:not_detected',
                               time_window={'start': 2, 'end': 8})
        self.assertEqual(result['matches'], [])
        review, = result['review']
        self.assertIn('screening_unresolved:edge_intrusion', review['review_reasons'])
        self.assertNotIn('f-right', [row['frame_id'] for row in review['screening']])
        result, = query.select(self.db, motions={'pan'}, source_id='s', screening='edge_intrusion:not_detected',
                               time_window={'start': 2, 'end': 9})
        self.assertIn('screening_conflicting_points:edge_intrusion', result['review'][0]['review_reasons'])
        result, = query.select(self.db, motions={'pan'}, source_id='s', screening='edge_intrusion:not_detected',
                               time_window={'start': 4, 'end': 5})
        self.assertIn('screening_unresolved:edge_intrusion', result['review'][0]['review_reasons'])

    def test_standalone_screening_is_an_exact_point_without_motion_side_effects(self):
        self.index.pop('technical_intervals')
        self.index['coverage'].pop('motion')
        replace_event(self.day, self.index)
        self.assertFalse(query.refresh(self.db, self.config)[0]['stale'])
        result, = query.select(self.db, source_id='s', screening={'edge_intrusion': 'not_detected'},
                               time_window={'start': 2.5025, 'end': None})
        candidate, = result['matches']
        self.assertIsNone(candidate['motion'])
        self.assertEqual(candidate['window'], {'start': 2.5024999999999995, 'end': None})
        self.assertEqual(candidate['screening'][0]['frame_id'], 'f-lower')
        self.assertEqual(result['review_gaps'], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM screening WHERE kind='edge_intrusion'").fetchone()[0], 3)

    def test_invalid_point_and_display_do_not_replace_last_same_scope_results(self):
        for changes in ({'time': 2.6}, {'source_id': 'unmatched'}, {'status': 'bad'}, {'roi': [0.0, 0.0, 2.0, 0.5]}):
            with self.subTest(changes=changes):
                index = copy.deepcopy(self.index)
                index['screening'][0].update(changes)
                replace_event(self.day, index)
                self.assertTrue(query.refresh(self.db, self.config)[0]['stale'])
                self.assertEqual(self.db.execute('SELECT count(*) FROM screening WHERE stale').fetchone()[0], 4)
        index = copy.deepcopy(self.index)
        index['sources'][0]['display']['rotation'] = 23
        replace_event(self.day, index)
        self.assertTrue(query.refresh(self.db, self.config)[0]['stale'])

    def test_old_day_marks_screening_unknown_even_with_repeated_source_id(self):
        old = self.root / 'old'
        publish(old)
        self.config['libraries'][0]['publications'].append('old')
        self.assertFalse(any(row['stale'] for row in query.refresh(self.db, self.config)))
        first, second = query.select(self.db, source_id='s', screening='edge_intrusion:not_detected',
                                     time_window={'start': 2, 'end': 5})
        self.assertEqual(first['publication'], str(self.day))
        self.assertEqual(len(first['matches']), 1)
        self.assertEqual(second['publication'], str(old))
        self.assertEqual(second['matches'], [])
        self.assertIn('screening_unresolved:edge_intrusion', second['review'][0]['review_reasons'])

    def test_nonzero_stream_origin_numeric_noise_preserves_half_open_point_rules(self):
        observed = {'start': 2.51 - 2.5, 'end': None}
        self.assertEqual(_intersect(observed, {'start': 0.01, 'end': None}), observed)
        self.assertIsNone(_intersect(observed, {'start': 0., 'end': 0.01}))

    def test_screening_time_cannot_move_without_its_registered_pts(self):
        index = copy.deepcopy(self.index)
        index['evidence_frames'][0]['time'] = index['screening'][0]['time'] = 5.95
        replace_event(self.day, index)
        result, = query.refresh(self.db, self.config)
        self.assertTrue(result['stale'])
        self.assertIn('frame PTS disagrees with source seconds', result['error'])
        times = self.db.execute("SELECT time_s,stale FROM screening WHERE frame_id='f-lower'").fetchall()
        self.assertEqual(times, [(2.5024999999999995, True)])

    def test_missing_screening_clock_keeps_review_evidence_and_probe_origin_recovers_it(self):
        index = copy.deepcopy(self.index)
        source = index['sources'][0]
        source.pop('start_pts')
        replace_event(self.day, index)
        self.assertFalse(query.refresh(self.db, self.config)[0]['stale'])
        options = dict(source_id='s', motions={'pan'}, screening='edge_intrusion:not_detected',
                       time_window={'start': 2.0, 'end': 5.0})
        result, = query.select(self.db, **options)
        self.assertEqual(result['matches'], [])
        candidate, = result['review']
        self.assertIn('screening_frame_clock_unknown:edge_intrusion', candidate['review_reasons'])
        self.assertFalse(candidate['screening'][0]['source_clock_verified'])
        source['probe'] = {'streams': [{'codec_type': 'audio', 'start_time': '0'},
                                       {'codec_type': 'video', 'start_time': '-0.5'}]}
        replace_event(self.day, index)
        self.assertFalse(query.refresh(self.db, self.config)[0]['stale'])
        result, = query.select(self.db, **options)
        self.assertTrue(result['matches'][0]['screening'][0]['source_clock_verified'])

    def test_sentence_with_known_timing_conflict_cannot_confirm_a_combined_candidate(self):
        sources, utterances = utterance_fixture()
        options = dict(source_id='s', motions={'pan'}, acceleration='steady', min_seconds=4,
                       screening='edge_intrusion:not_detected,face_detail:observed', text='他飞走了',
                       time_window={'start': 2.0, 'end': 6.0})
        # The fixture has an unknown edge frame at the right boundary, outside [2, 6).
        result, = query.select(self.db, **options)
        self.assertEqual(len(result['matches']), 1)
        for issue in ('alignment_timing_conflict', 'ambiguous_overlap'):
            with self.subTest(issue=issue):
                utterances['s'][0]['review_reasons'] = [issue]
                update_transcript(self.day, sources, utterances)
                self.assertFalse(query.refresh(self.db, self.config)[0]['stale'])
                result, = query.select(self.db, **options)
                self.assertEqual(result['matches'], [])
                candidate, = result['review']
                self.assertIn('speech_timing_or_text_needs_review', candidate['review_reasons'])
                self.assertEqual(candidate['utterances'][0]['review_reasons'], [issue])

    def test_partly_aligned_repeated_text_retains_parent_in_later_motion_range(self):
        original, sentences = utterance_fixture()
        sentences['s'].remove(sentences['s'][1])
        update_transcript(self.day, original, sentences)
        self.assertFalse(query.refresh(self.db, self.config)[0]['stale'])
        result, = query.select(self.db, source_id='s', motions={'pan'}, text='他飞走了',
                               time_window={'start': 5.0, 'end': 8.0})
        self.assertEqual(result['matches'], [])
        review, = result['review']
        parent, = review['utterances']
        self.assertEqual((parent['kind'], parent['id'], parent['start'], parent['end']), ('transcript', 'p0', 0, 31))
        self.assertIn('speech_timing_or_text_needs_review', review['review_reasons'])
