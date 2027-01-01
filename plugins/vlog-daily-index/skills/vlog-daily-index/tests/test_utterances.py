"""Check sentence backreferences, source time, and overlapping ASR evidence."""

import unittest

from vlog_index.utterances import derive_utterances, parse_alignment_items, reconcile_utterances


def item(text, start, end):
    return {'text': text, 'start_time': start, 'end_time': end}


def parent(text, id='a', source_id='source', start=0, end=31, core_start=0, core_end=30):
    return {'id': id, 'source_id': source_id, 'start': start, 'end': end, 'core_start': core_start,
            'core_end': core_end, 'text': text}


def derive(chunk, items, **clock):
    mapping = {'sample_rate': 16000, 'start_sample': int(chunk['start'] * 16000),
               'sample_count': int((chunk['end'] - chunk['start']) * 16000)}
    return derive_utterances(chunk, items, **(mapping | clock))


class AlignmentContract(unittest.TestCase):
    def test_items_have_numeric_ordered_endpoints_or_explicit_double_null(self):
        timed = item('两', 0, 0.8)
        null = item('个', None, None)
        last = item('字', 0.8, 2)
        self.assertEqual(parse_alignment_items({'items': [timed, null, last]}, 2), [timed, null, last])
        point = item('个', 0.8, 0.8)
        self.assertEqual(parse_alignment_items({'items': [timed, point, last]}, 2), [timed, null, last])
        self.assertEqual(point['start_time'], .8)
        invalid = (
            [item('两', True, 0.8)], [item('两', '0.2', 0.8)], [item('两', float('nan'), 0.8)],
            [item('两', 0.2, float('inf'))], [item('两', -0.2, 0.8)], [item('两', 0, 2.1)],
            [item('两', 0.8, 0.7)], [item('两', 0, None)], [{'text': '两', 'start_time': None}],
            [item('', 0.2, 0.8)], [last, timed], [timed, item('两', 0.7, 0.9)],
            [timed, item('个', 0.7, 0.7)], [item('个', 1.2, 1.2), last], [item('个', 2.1, 2.1)],
        )
        for items in invalid:
            with self.subTest(items=items), self.assertRaises(ValueError):
                parse_alignment_items({'items': items}, 2)
        for payload in [[], {}, {'items': {}}, {'items': [], 'extra': False}]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                parse_alignment_items(payload, 2)


class SentenceEvidence(unittest.TestCase):
    def test_repeated_phrase_consumes_distinct_ordered_items(self):
        chunk = parent('他飞走了。他飞走了！', start=3, end=7.5)
        items = [item('他', .6, .8), item('飞', .8, 1.0), item('走', 1.0, 1.2), item('了', 1.2, 1.4),
                 item('他', 2.9, 3.1), item('飞', 3.1, 3.3), item('走', 3.3, 3.5), item('了', 3.5, 3.7)]
        rows = derive(chunk, items)
        self.assertEqual([row['id'] for row in rows], ['a:utterance-v1:1', 'a:utterance-v1:2'])
        self.assertEqual([row['text'] for row in rows], ['他飞走了。', '他飞走了！'])
        self.assertEqual([(row['start'], row['end']) for row in rows], [(3.6, 4.4), (5.9, 6.7)])
        self.assertTrue(all(row['precision'] == 'service_segment' and row['text_status'] == 'unverified'
                            for row in rows))

    def test_preserves_original_mixed_language_decimals_case_and_quotes(self):
        text = '“Ａ７ＣＲ 录了１２.５秒！” Then use Dr. Li’s clip.'
        rows = derive(parent(text), [item('a7cr', 1, 1.4), item('录了', 1.4, 2), item('12.5', 2, 3),
                                    item('秒', 3, 3.2), item('then use Dr', 4, 5), item("Li's clip", 5, 6)])
        self.assertEqual([row['text'] for row in rows], ['“Ａ７ＣＲ 录了１２.５秒！”', 'Then use Dr. Li’s clip.'])
        self.assertEqual([(row['start'], row['end']) for row in rows], [(1, 3.2), (4, 6)])

    def test_sample_time_includes_audio_clock_offset(self):
        chunk = parent('起飞。', start=29, end=61)
        row, = derive(chunk, [item('起飞', 1.25, 1.75)], start_sample=464004, source_audio_offset=.03975)
        self.assertEqual((row['start'], row['end']), (30.29, 30.79))
        fallback, = derive(chunk, [item('起飞', 1.25, 1.75)], source_audio_offset=None)
        self.assertEqual((fallback['precision'], fallback['start'], fallback['end']), ('chunk', 29, 61))
        self.assertEqual(fallback['review_reasons'], ['source_time_unverified'])
        preroll, = derive(parent('起飞。'), [item('起飞', .3, .6)], start_sample=-1600)
        self.assertEqual((preroll['start'], preroll['end']), (.2, .5))

    def test_a_double_null_affects_only_its_own_sentence(self):
        chunk = parent('他飞走了。他飞走了。')
        for missing_time in (None, 1.4):
            with self.subTest(missing_time=missing_time):
                rows = derive(chunk, [item('他飞', 1, 1.4), item('走了', missing_time, missing_time),
                                      item('他飞走了', 3.3, 4.1)])
                self.assertEqual([(row['precision'], row['start'], row['end']) for row in rows],
                                 [('chunk', 0, 31), ('service_segment', 3.3, 4.1)])
                self.assertEqual(rows[0]['review_reasons'], ['alignment_missing_time'])
                self.assertEqual(rows[1]['review_reasons'], [])
                self.assertEqual(rows[0]['anchors'], [dict(text='他飞', char_start=0, char_end=2, start=1, end=1.4)])
                self.assertNotIn('anchors', rows[1])

    def test_partial_anchors_keep_exact_original_spans_on_both_sides_of_a_missing_word(self):
        text = '看Ａ７ＣＲ，鸟飞了。'
        row, = derive(parent(text, start=29, end=61, core_start=30, core_end=60),
                      [item('看', .8, 1), item('a7cr', 1, 1.4), item('鸟', None, None),
                       item('飞', 3.25, 3.36), item('了', 3.36, 3.5)])
        self.assertEqual((row['text'], row['start'], row['end'], row['precision']), (text, 29, 61, 'chunk'))
        self.assertEqual(row['anchors'], [
            dict(text='看Ａ７ＣＲ', char_start=0, char_end=5, start=29.8, end=30.4),
            dict(text='飞了', char_start=7, char_end=9, start=32.25, end=32.5),
        ])

    def test_anchor_mapping_keeps_combining_groups_intact(self):
        combined, = derive(parent('E\u0301去了。'), [item('é', 1, 2), item('去了', None, None)])
        self.assertEqual(combined['anchors'], [dict(text='E\u0301', char_start=0, char_end=2, start=1, end=2)])
        expanded, = derive(parent('ß去了。'), [item('s', 1, 2), item('s', None, None), item('去了', 3, 4)])
        self.assertEqual(expanded['anchors'], [dict(text='去了', char_start=1, char_end=3, start=3, end=4)])

    def test_partial_anchors_skip_unmapped_times_and_break_across_large_gaps(self):
        row, = derive(parent('他飞走了。', start=1, end=10), [item('他', 0, .2), item('飞', 1, 1.3),
                                                          item('走', 1.7, 1.9), item('了', None, None)],
                      start_sample=0, source_audio_offset=.5)
        self.assertEqual(row['anchors'], [
            dict(text='飞', char_start=1, char_end=2, start=1.5, end=1.8),
            dict(text='走', char_start=2, char_end=3, start=2.2, end=2.4),
        ])

    def test_partial_missing_extra_changed_or_invalid_alignment_preserves_parent_text(self):
        text = '他飞走了。 他飞走了。\n'
        first = item('他飞走了', 1, 2)
        second = item('他飞走了', 3, 4)
        fixtures = (
            (None, 'alignment_unavailable'), ([], 'alignment_text_mismatch'),
            ([first], 'alignment_text_mismatch'), ([first, second, item('走', 5, 5.5)], 'alignment_text_mismatch'),
            ([first, item('他不走了', 3, 4)], 'alignment_text_mismatch'),
            ([second, first], 'invalid_alignment'), ([first, item('他飞走了', 3, 32)], 'invalid_alignment'),
        )
        for items, reason in fixtures:
            with self.subTest(reason=reason, items=items):
                row, = derive(parent(text), items)
                self.assertEqual((row['id'], row['text'], row['precision']), ('a:utterance-v1:0', text, 'chunk'))
                self.assertEqual(row['review_reasons'], [reason])

    def test_only_sentences_touched_by_a_crossing_item_lose_timestamps(self):
        rows = derive(parent('起飞。落地。随后下雨。'), [item('起', 1, 1.3), item('飞落', 1.3, 2),
                                                      item('地', 2, 2.3), item('随后下雨', 3, 4)])
        self.assertEqual([row['precision'] for row in rows], ['chunk', 'chunk', 'service_segment'])
        self.assertTrue(all('alignment_item_crosses_sentence' in row['review_reasons'] for row in rows[:2]))

    def test_incomplete_or_edge_touched_text_stays_at_chunk_precision(self):
        chunk = parent('起飞。然后', start=29, end=31)
        rows = derive(chunk, [item('起飞', 0, .5), item('然后', .7, 1.4)])
        self.assertEqual([row['review_reasons'] for row in rows],
                         [['alignment_at_window_boundary'], ['incomplete_sentence']])
        row, = derive(parent('到站。'), [item('到站', 30, 31)])
        self.assertEqual(row['review_reasons'], ['alignment_at_window_boundary'])
        row, = derive(parent('到站。'), [item('到站', 1, 2)], source_audio_offset=-1.01)
        self.assertEqual(row['review_reasons'], ['source_time_outside_parent'])


class WindowOverlap(unittest.TestCase):
    def setUp(self):
        self.left = parent('他飞走了。他飞走了。')
        self.right = parent('他飞走了。', id='b', start=29, end=61, core_start=30, core_end=60)

    def test_merges_only_cross_window_duplicate_and_keeps_real_repeat(self):
        left = derive(self.left, [item('他飞走了', 28.3, 29.2), item('他飞走了', 29.6, 30.48)])
        right = derive(self.right, [item('他飞走了', .68, 1.56)])
        rows = reconcile_utterances(right + left)
        self.assertEqual([row['text'] for row in rows], ['他飞走了。', '他飞走了。'])
        self.assertEqual(rows[0]['parent_ids'], ['a'])
        self.assertEqual(rows[1]['parent_ids'], ['b', 'a'])
        self.assertEqual((rows[1]['id'], rows[1]['start'], rows[1]['end']), ('b:utterance-v1:1', 29.68, 30.56))
        self.assertEqual(reconcile_utterances(rows), rows)
        self.assertEqual(left[1]['parent_ids'], ['a'])
        self.assertEqual(right[0]['parent_ids'], ['b'])

    def test_reviews_conflicting_text_and_keeps_both_source_records(self):
        left = derive({**self.left, 'text': '他飞走了。'}, [item('他飞走了', 29.6, 30.48)])
        right = derive({**self.right, 'text': '他不走了！'}, [item('他不走了', .68, 1.56)])
        rows = reconcile_utterances(left + right)
        self.assertEqual([row['text_status'] for row in rows], ['needs_review', 'needs_review'])
        self.assertEqual([row['review_reasons'] for row in rows], [['transcript_variant'], ['transcript_variant']])
        self.assertEqual(rows[0]['alternate_texts'], ['他不走了！'])
        self.assertEqual(rows[1]['alternate_text_evidence'], [{'text': '他飞走了。', 'parent_id': 'a'}])

    def test_merges_each_repeated_occurrence_once_when_both_windows_capture_both(self):
        left = derive(self.left, [item('他飞走了', 29.16, 29.74), item('他飞走了', 30, 30.56)])
        right = derive({**self.right, 'text': self.left['text']},
                       [item('他飞走了', .2, .76), item('他飞走了', 1.04, 1.60)])
        rows = reconcile_utterances(right + left)
        self.assertEqual([(row['id'], row['start'], row['end'], row['parent_ids']) for row in rows],
                         [('a:utterance-v1:1', 29.16, 29.74, ['a', 'b']),
                          ('b:utterance-v1:2', 30.04, 30.6, ['b', 'a'])])

    def test_reviews_partial_overlap_without_collapsing_boundaries(self):
        left = derive({**self.left, 'text': '他飞走了。'}, [item('他飞走了', 29.6, 30.48)])
        right = derive(self.right, [item('他飞走了', 1.1, 2)])
        rows = reconcile_utterances(left + right)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row['review_reasons'] == ['alignment_timing_conflict'] for row in rows))

    def test_coarse_and_different_source_evidence_cannot_establish_a_duplicate(self):
        left = derive({**self.left, 'text': '他飞走了。'}, [item('他飞走了', 29.6, 30.48)])
        other_source = derive({**self.right, 'source_id': 'other'}, [item('他飞走了', .68, 1.56)])
        coarse = derive({**self.right, 'id': 'c'}, [item('他飞走了', None, None)])
        rows = reconcile_utterances(other_source + left + coarse)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(len(row['parent_ids']) == 1 for row in rows))


if __name__ == '__main__':
    unittest.main()
