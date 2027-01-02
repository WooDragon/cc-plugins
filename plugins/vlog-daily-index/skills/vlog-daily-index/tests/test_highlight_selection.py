"""Highlights reuse only source-bound ASR windows and require no media access."""

import copy
import unittest

from vlog_index.highlight_selection import plan


def source(source_id, **changes):
    return {'id': source_id, 'status': 'ready', 'role': 'camera', 'audio': True, 'duration': 66, **changes}


def segment(source_id, parent_id, start, end, text='有原始转写。'):
    return {'source_id': source_id, 'id': parent_id, 'start': start, 'end': end, 'text': text}


def clip(source_id, start, end, *parents):
    return {'source_id': source_id, 'start': start, 'end': end, 'evidence_ids': list(parents),
            'precision': 'decoded_frame_pts'}


def finding(*clips, priority='high'):
    return {'priority': priority, 'clips': list(clips)}


class HighlightSelection(unittest.TestCase):
    def setUp(self):
        self.manifest = {
            'sources': [source('s'), source('t'), source('mute', audio=False), source('drone', role='drone')],
            'transcription': {
                's': {'segments': [segment('s', 'a', 0, 31), segment('s', 'b', 29, 61), segment('s', 'c', 59, 66)]},
                't': {'segments': [segment('t', 'd', 0, 31)]},
                'mute': {'segments': [segment('mute', 'silent', 0, 31)]},
                'drone': {'segments': [segment('drone', 'air', 0, 31)]},
            },
        }
        self.ids = ('a', 'b', 'c', 'd', 'silent', 'air')

    def choose(self, daily=None, **options):
        return plan(self.manifest, daily, **({'eligible_parent_ids': self.ids} | options))

    def test_high_events_and_points_use_only_explicit_same_source_overlaps(self):
        daily = {'events': [finding(clip('s', 29.5, 31, 'a')), finding(clip('s', 31, 45, 'a'))],
                 'interest_points': [finding(clip('s', 30, 30, 'b', 'd')), finding(clip('s', 0, 66)),
                                     finding(clip('s', 61, 65, 'c'), priority='medium')]}
        result = self.choose(daily)
        self.assertEqual(result['parent_ids'], ['a', 'b'])
        self.assertEqual(result['targets'], {'s': [{'start': 0, 'end': 61}]})
        self.assertEqual(result['unlocalized_clips'], 2)

    def test_explicit_parent_chooses_one_without_padding_even_at_overlap(self):
        daily = {'events': [finding(clip('s', 29.5, 30.5, 'a'))]}
        self.assertEqual(self.choose(daily)['parent_ids'], ['a'])
        daily['events'][0]['clips'][0]['precision'] = 'chunk'
        self.assertEqual(self.choose(daily)['parent_ids'], ['a'])
        daily['events'][0]['clips'][0]['evidence_ids'] = ['d']
        self.assertEqual(self.choose(daily)['parent_ids'], [])

    def test_missing_legacy_receipt_does_not_transfer_to_a_neighbor(self):
        daily = {'events': [finding(clip('s', 29, 31, 'a'))]}
        result = self.choose(daily, eligible_parent_ids=['b'])
        self.assertEqual(result['parent_ids'], [])
        self.assertEqual(result['unavailable_parent_ids'], ['a'])
        self.assertEqual(result['uncovered'], {'s': [{'start': 0, 'end': 31}]})

    def test_clips_with_missing_time_and_invalid_parent_text_are_skipped(self):
        self.manifest['transcription']['s']['segments'][0]['text'] = ' 。 '
        daily = {'events': [finding(clip('s', None, 21, 'a'), clip('s', 4, 8, 'a'),
                                    clip('s', 31, 35, 'a'), clip('s', 32, 32, 'a'))]}
        result = self.choose(daily)
        self.assertEqual(result['parent_ids'], [])
        self.assertEqual(result['unlocalized_clips'], 4)

    def test_marker_padding_short_tail_and_two_windows_when_required(self):
        markers = [{'source_id': 's', 'time': 30}, {'source_id': 's', 'time': 65.5}, {'source_id': 's', 'time': 0}]
        result = self.choose(markers=markers)
        self.assertEqual(result['parent_ids'], ['a', 'b', 'c'])
        self.assertEqual(result['targets'], {'s': [{'start': 0, 'end': 5}, {'start': 25, 'end': 35},
                                                 {'start': 60.5, 'end': 66}]})
        self.assertEqual(result['uncovered'], {})

    def test_markers_on_padding_boundary_need_one_window_and_deduplicate(self):
        markers = [{'source_id': 's', 'time': 26}, {'source_id': 's', 'time': 25}, {'source_id': 's', 'time': 26}]
        result = self.choose(markers=markers)
        self.assertEqual(result['parent_ids'], ['a'])
        self.assertEqual(result['targets'], {'s': [{'start': 20, 'end': 31}]})
        self.assertEqual(self.choose(markers=reversed(markers)), result)

    def test_a_completed_window_needs_no_wav_or_additional_post(self):
        marker = {'source_id': 's', 'time': 32}
        result = self.choose(eligible_parent_ids=['b'], completed_parent_ids=['a'], markers=[marker])
        self.assertEqual((result['parent_ids'], result['reused_parent_ids']), (['b'], ['a']))
        result = self.choose(eligible_parent_ids=[], completed_parent_ids=['a', 'b'], markers=[marker])
        self.assertEqual((result['parent_ids'], result['reused_parent_ids']), ([], ['a', 'b']))
        self.assertEqual(result['uncovered'], {})

    def test_partial_marker_coverage_has_explicit_gap(self):
        result = self.choose(eligible_parent_ids=['b'], markers=[{'source_id': 's', 'time': 30}])
        self.assertEqual(result['parent_ids'], ['b'])
        self.assertEqual(result['uncovered'], {'s': [{'start': 25, 'end': 29}]})

    def test_no_media_candidates_for_empty_silent_or_unknown_sources(self):
        original = copy.deepcopy(self.manifest)
        markers = [{'source_id': key, 'time': 12} for key in ('mute', 'drone', 'missing')]
        markers.extend([{'source_id': 's', 'time': float('nan')}, {'source_id': 's', 'time': 66}])
        result = self.choose(markers=markers)
        self.assertEqual(result['parent_ids'], [])
        self.assertEqual(result['targets'], {})
        self.assertEqual(result['unlocalized_clips'], 2)
        self.assertEqual(self.choose()['parent_ids'], [])
        self.assertEqual(self.manifest, original)


if __name__ == '__main__':
    unittest.main()
