"""End-to-end fixtures for source-scoped motion and sentence selection."""
from pathlib import Path
import tempfile
import unittest

from test_query import duckdb, publish, query
from test_utterance_query import update_transcript, utterance_fixture
from vlog_index.selection_query import _intersect
from vlog_index.store import PUBLICATION_NAMES, dump, file_hash, read


def span(start, observed, end):
    return dict(start=start, last_observed_time=observed, end=end, start_pts=str(round(start * 1000)),
                last_observed_pts=str(round(observed * 1000)),
                end_pts_exclusive=None if end is None else str(round(end * 1000)),
                endpoint_semantics='observed_point_only' if end is None else 'half_open')


def motion_index(directory, *, terminal_end=None, first_start=2.0):
    first = span(first_start, 10.0, 10.0)
    middle = span(10.0, 20.0, 20.0)
    terminal = span(20.0, 44.0, terminal_end)
    metrics = dict(translation_px960_per_second=8.5, scale_px960_per_second=0.0, roll_deg_per_second=0.0,
                   jitter_p95_px960_per_sample=0.3, direction_consistency=0.9)
    clock = dict(time_base='1/1000', stream_start_pts='0')
    interval_common = dict(source_id='s', precision='decoded_frame_pts', kind='pan', acceleration='steady', **metrics, **clock)
    intervals = [dict(first, id='move-a', valid_pairs=8, total_pairs=8, **interval_common),
                 dict(terminal, id='move-b', valid_pairs=10, total_pairs=10, **interval_common)]
    coverage = dict(status='partial', time_basis='source_playback_seconds', observed_end_semantics='last_observed_point',
                    missing_means='not_measured', sources=[
                        dict(source_id='s', status='partial', reason=None, requested_start=0.0, requested_end=45.0,
                             observed_start=first_start, observed_end=44.0, first_observed_pts=str(round(first_start * 1000)),
                             last_observed_pts='44000', last_sample_presentation_end=terminal_end,
                             observed_exceeds_registered_duration=False, src_fps='30', sample_step=1,
                             valid_pairs=18, total_pairs=20,
                             windows=[dict(first, interval_id='move-a', valid_pairs=8),
                                      dict(terminal, interval_id='move-b', valid_pairs=10)],
                             gaps=[dict(middle, pairs=2, reason='registration_unavailable')],
                             unobserved_ranges=[dict(start=0.0, end=first_start, reason='before_first_sample'),
                                                dict(start=44.0 if terminal_end is None else terminal_end, end=45.0,
                                                     reason='terminal_not_observed')], **clock),
                        dict(source_id='unmatched', status='failed', reason='source_not_readable',
                             requested_start=0.0, requested_end=None, valid_pairs=0, total_pairs=0,
                             windows=[], gaps=[], unobserved_ranges=[]),
                    ])
    index = read(directory / PUBLICATION_NAMES[1])
    index['sources'][0].update(duration=45.0, status='ready', display={'width': 1080, 'height': 1920, 'playback_fps': 30.0})
    index.update(technical_intervals=intervals, coverage={'motion': coverage})
    replace_event(directory, index)


def replace_event(directory, index):
    event, marker = (directory / name for name in PUBLICATION_NAMES[1:])
    old = file_hash(event)
    dump(event, index)
    marker.write_text(marker.read_text(encoding='utf-8').replace(old, file_hash(event)), encoding='utf-8')


@unittest.skipUnless(duckdb, 'Install the optional DuckDB query dependency')
class MotionSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'library'
        self.day = self.root / 'day'
        publish(self.day)
        update_transcript(self.day, *utterance_fixture())
        motion_index(self.day)
        self.cache = self.root.parent / 'cache.duckdb'
        self.config = {'schema': 1, 'libraries': [{'root': str(self.root), 'publications': ['day']}]}
        self.db = query.connect(self.cache)
        self.addCleanup(self.db.close)
        self.assertFalse(any(row['stale'] for row in query.refresh(self.db, self.config)))

    def test_motion_publication_keeps_the_three_fields_consumed_by_shot_review(self):
        checksum, (index, transcript, sources) = query.publication_rows(self.root, self.day)
        cache_checksum, cache_rows = query.publication_rows(self.root, self.day, include_selection=True)

        self.assertEqual(cache_checksum, checksum)
        self.assertEqual(cache_rows[:3], (index, transcript, sources))
        self.assertEqual([row['id'] for row in cache_rows[3]], ['move-a', 'move-b'])
        self.assertEqual(cache_rows[4]['s']['status'], 'partial')

    def test_closed_end_speech_exclusion_and_scope_clipped_minimum(self):
        self.db.close()
        db = query.connect(self.cache, readonly=True)
        try:
            options = dict(motions={'pan'}, acceleration='steady', source_id='s', aspect='portrait', text='他飞走了')
            selected, = query.select(db, **options, time_window={'start': 2.0, 'end': 6.0}, min_seconds=4)
            match, = selected['matches']
            self.assertEqual(match['search_window'], {'start': 2.0, 'end': 6.0})
            self.assertEqual(match['window'], {'start': 2.0, 'end': 10.0})
            self.assertEqual(match['utterances'][0]['id'], 'p0:utterance-v1:1')
            self.assertEqual(selected['original_path'], str(self.day / 'clip.mp4'))
            self.assertEqual(selected['publication'], str(self.day))
            self.assertEqual(query.select(db, **options, time_window={'start': 2.0, 'end': 3.0}, min_seconds=4), [])
            self.assertEqual(query.select(db, **options, time_window={'start': 4.4, 'end': 8.4}, min_seconds=4), [])
            self.assertEqual(len(db.execute('SELECT * FROM technical_intervals').fetchall()), 2)
        finally:
            db.close()

    def test_gap_only_source_and_unknown_end_survive_queries(self):
        gap, = query.select(self.db, motions={'pan'}, source_id='s', time_window={'start': 10.0, 'end': 19.0})
        self.assertEqual(gap['matches'], [])
        self.assertEqual(gap['review_gaps'][0]['details'][0]['reason'], 'registration_unavailable')
        unknown, = query.select(self.db, motions={'pan'}, source_id='s', time_window={'start': 44.0, 'end': None})
        candidate, = unknown['review']
        self.assertEqual(candidate['search_window'], {'start': 44.0, 'end': None})
        self.assertIn('motion_end_unknown', candidate['review_reasons'])
        self.assertEqual(unknown['matches'], [])

    def test_chunk_remains_provisional_and_does_not_expand_to_anchor(self):
        source, = query.select(self.db, source_id='s', motions={'pan'}, text='留在这里',
                               time_window={'start': 2.0, 'end': 6.0}, min_seconds=3)
        self.assertEqual(source['matches'], [])
        candidate, = source['review']
        self.assertIn('speech_timing_or_text_needs_review', candidate['review_reasons'])
        self.assertEqual(candidate['utterances'][0]['precision'], 'chunk')
        self.assertEqual(candidate['utterances'][0]['anchors'][0]['start'], 22.04)

    def test_old_same_source_ids_do_not_inherit_another_publications_measurements(self):
        old = self.root / 'old'
        publish(old)
        self.config['libraries'][0]['publications'].append('old')
        self.assertFalse(any(row['stale'] for row in query.refresh(self.db, self.config)))
        current, legacy = query.select(self.db, source_id='s', motions={'pan'})
        self.assertEqual(current['publication'], str(self.day))
        self.assertEqual(legacy['publication'], str(old))
        self.assertEqual(legacy['matches'], [])
        self.assertIsNone(legacy['motion_coverage'])
        self.assertEqual(legacy['review_gaps'][0]['reason'], 'motion_not_measured')

    def test_bad_half_open_time_rejects_new_snapshot(self):
        changed = read(self.day / PUBLICATION_NAMES[1])
        changed['technical_intervals'][0]['end_pts_exclusive'] = '9999'
        replace_event(self.day, changed)
        self.assertTrue(query.refresh(self.db, self.config)[0]['stale'])
        result, = query.select(self.db, source_id='s', motions={'pan'}, time_window={'start': 2.0, 'end': 6.0})
        self.assertEqual(result['matches'], [])
        self.assertIn('snapshot_stale', result['review'][0]['review_reasons'])

    def test_float_point_and_nominal_four_seconds_remain_exact(self):
        earlier = {'start': 2.5024999999999995, 'end': None}
        self.assertEqual(_intersect(earlier, {'start': 2.5025, 'end': None}), earlier)
        self.assertIsNone(_intersect(earlier, {'start': 2.0, 'end': 2.5025}))
        motion_index(self.day, first_start=0.1)
        self.assertFalse(query.refresh(self.db, self.config)[0]['stale'])
        result, = query.select(self.db, source_id='s', motions='pan,tilt', acceleration='steady', min_seconds=4,
                               time_window={'start': 0.1, 'end': 4.1}, max_jitter=0.3, min_direction=0.9)
        self.assertEqual(result['matches'][0]['search_window'], {'start': 0.1, 'end': 4.1})
        self.assertEqual(query.select(self.db, source_id='s', motions='pan', max_jitter=0.29,
                                      time_window={'start': 0.1, 'end': 4.1}), [])
        changed = read(self.day / PUBLICATION_NAMES[1])
        changed['technical_intervals'][0]['kind'] = 'roll'
        replace_event(self.day, changed)
        self.assertFalse(query.refresh(self.db, self.config)[0]['stale'])
        result, = query.select(self.db, source_id='s', motions='roll', min_direction=0.8,
                               time_window={'start': 0.1, 'end': 4.1})
        self.assertEqual(result['review'][0]['review_reasons'], ['motion_direction_not_applicable'])

    def test_verified_vfr_tail_does_not_stop_at_nominal_duration(self):
        motion_index(self.day, terminal_end=44.02)
        changed = read(self.day / PUBLICATION_NAMES[1])
        changed['sources'][0]['duration'] = 43.95
        source_motion = changed['coverage']['motion']['sources'][0]
        source_motion.update(requested_end=43.95, observed_exceeds_registered_duration=True)
        source_motion['unobserved_ranges'].pop()
        replace_event(self.day, changed)
        self.assertFalse(query.refresh(self.db, self.config)[0]['stale'])
        result, = query.select(self.db, source_id='s', motions='pan', time_window={'start': 44.01, 'end': None})
        self.assertEqual(result['matches'][0]['window']['end'], 44.02)
        self.assertEqual(result['duration'], 43.95)
