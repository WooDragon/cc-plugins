"""Sentence publication and optional DuckDB cache over invented transcript evidence."""
import copy
from pathlib import Path
import tempfile
import unittest

from test_query import duckdb, publish, query
from fixture_helpers import final_context, root_review
from vlog_index import analysis, report
from vlog_index.store import PUBLICATION_NAMES, digest, dump, file_hash, publication_snapshot, read


def utterance_fixture():
    segments = [
        dict(id='p0', source_id='s', start=0, end=31, precision='chunk',
             text='他飞走了。他飞走了。等等，先留在这里。'),
        dict(id='p1', source_id='s', start=29, end=45, precision='chunk',
             text='他飞走了。还有旧块关键词。'),
    ]
    shared = dict(source_id='s', parent_id='p0', text='他飞走了。', precision='service_segment',
                  text_status='unverified', review_reasons=[])
    rows = [
        dict(shared, id='p0:utterance-v1:1', start=3.2, end=4.4),
        dict(shared, id='p0:utterance-v1:2', start=29.4, end=30.6, parent_ids=['p0', 'p1']),
        dict(shared, id='p0:utterance-v1:3', text='等等，先留在这里。', start=0, end=31, precision='chunk',
             review_reasons=['alignment_missing_time'],
             anchors=[dict(text='先留', char_start=3, char_end=5, start=22.04, end=22.6)]),
    ]
    return {'s': {'status': 'success', 'segments': segments}}, {'s': rows}


def update_transcript(day, sources, utterances=None):
    """Create independently hashed three-file inputs, including deliberately invalid fixtures."""
    audio_path, index_path, marker_path = (day / name for name in PUBLICATION_NAMES)
    previous_index_hash = file_hash(index_path)
    transcript = read(audio_path)
    transcript['sources'] = sources
    if utterances is None:
        transcript.pop('utterances', None)
    else:
        transcript['utterances'] = utterances
    dump(audio_path, transcript)
    index = read(index_path)
    index['transcript_sha256'] = file_hash(audio_path)
    dump(index_path, index)
    marker = marker_path.read_text(encoding='utf-8').replace(previous_index_hash, file_hash(index_path))
    marker_path.write_text(marker, encoding='utf-8')


class UtterancePublicationTests(unittest.TestCase):
    def test_render_approve_publish_and_read_back_exact_sentence_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            archive = root / 'archive'
            archive.mkdir()
            media = archive / 'fixture.mp4'
            media.write_bytes(b'source sentinel; rendering reads metadata only')
            stat = media.stat()
            transcription, utterances = utterance_fixture()
            manifest = {
                'run_id': 'sentence-fixture',
                'sources': [dict(id='s', status='ready', path=str(media), relative_path=media.name,
                                 duration=45, size=stat.st_size, mtime_ns=stat.st_mtime_ns, sidecars=[])],
                'transcription': transcription,
                'config': {'source_root': str(archive), 'asr_model': 'fixture', 'date': '2030-01-02'},
            }
            daily = final_context(manifest, root / 'state')
            final = root / 'state' / 'final'
            report.render(manifest, [], final, daily=daily)
            self.assertNotIn('utterances', publication_snapshot(final)['transcript'])
            self.assertNotIn('utterance_sha256', analysis.final_review_bindings(manifest, daily))
            manifest['utterances'] = utterances
            manifest['status'] = report.render(manifest, [], final, daily=daily)['status']
            review = root_review(manifest, daily)
            self.assertEqual(analysis.final_review_bindings(manifest, daily)['utterance_sha256'], digest(utterances))
            report.approve_final(manifest, final, 'ROOT', 'Fixture review passed', review)
            approved = publication_snapshot(final)['hashes']
            manifest['utterances'] = copy.deepcopy(utterances)
            manifest['utterances']['s'][0]['source_id'] = 'unmatched'
            with self.assertRaisesRegex(ValueError, 'mismatched source'):
                report.render(manifest, [], final, daily=daily)
            self.assertEqual(publication_snapshot(final)['hashes'], approved)
            manifest['utterances'] = copy.deepcopy(utterances)
            manifest['utterances']['s'][1]['end'] = 30.7
            with self.assertRaisesRegex(ValueError, 'Rendered utterances are stale'):
                report.approve_final(manifest, final, 'ROOT', 'Fixture review passed', root_review(manifest, daily))
            with self.assertRaisesRegex(ValueError, 'Rendered utterances are stale'):
                report.publish(manifest, final, archive)
            self.assertEqual(list(archive.iterdir()), [media])
            manifest['utterances'] = utterances
            report.approve_final(manifest, final, 'ROOT', 'Fixture review passed', root_review(manifest, daily))
            result = report.publish(manifest, final, archive)
            published = publication_snapshot(archive)
            self.assertEqual(published['hashes'], result['hashes'])
            self.assertEqual(published['transcript']['sources'], transcription)
            self.assertEqual(published['transcript']['utterances'], utterances)
            self.assertEqual(published['index']['schema_version'], '1')
            self.assertEqual(media.read_bytes(), b'source sentinel; rendering reads metadata only')

    def test_invalid_timing_identity_and_text_are_rejected_despite_valid_file_hashes(self):
        with tempfile.TemporaryDirectory() as td:
            day = Path(td).resolve() / 'day'
            publish(day)
            transcription, utterances = utterance_fixture()
            cases = [
                {'id': 'p0'}, {'start': True}, {'end': 31.1}, {'start': 4.4},
                {'start': 0.1, 'precision': 'chunk'}, {'start': 0, 'end': 31, 'precision': 'chunk'},
                {'source_id': 'unmatched'}, {'parent_id': 'p1'}, {'parent_ids': ['p0', 'unknown']},
                {'parent_ids': ['p0', 'p1']}, {'parent_start': 10},
                {'text': '未曾说过。'}, {'text_status': 'verified'},
                {'alternate_texts': ['还有旧块关键词。'], 'text_status': 'needs_review'},
                {'anchors': [dict(text='他', char_start=0, char_end=1, start=3.2, end=3.4)]},
            ]
            for changes in cases:
                with self.subTest(changes=changes):
                    bad = copy.deepcopy(utterances)
                    bad['s'][0].update(changes)
                    update_transcript(day, transcription, bad)
                    with self.assertRaises(ValueError):
                        publication_snapshot(day)
            for changes in ({'text': '改写'}, {'char_end': 10}, {'end': 32}, {'start': 22.6}):
                with self.subTest(changes=changes):
                    bad = copy.deepcopy(utterances)
                    bad['s'][2]['anchors'][0].update(changes)
                    update_transcript(day, transcription, bad)
                    with self.assertRaisesRegex(ValueError, 'Partial listening anchor'):
                        publication_snapshot(day)


@unittest.skipUnless(duckdb, 'Install requirements-query.txt for real DuckDB regression')
class UtteranceQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'library'
        self.day = self.root / 'day'
        publish(self.day)
        self.dbfile = self.root.parent / 'query.duckdb'
        self.config = {'schema': 1, 'libraries': [{'root': str(self.root), 'publications': ['day']}]}

    def test_precise_hits_retain_repetitions_and_do_not_repeat_parent_results(self):
        transcription, utterances = utterance_fixture()
        update_transcript(self.day, transcription, utterances)
        db = query.connect(self.dbfile)
        try:
            self.assertTrue(query.refresh(db, self.config)[0]['changed'])
            self.assertFalse(query.refresh(db, self.config)[0]['changed'])
            self.assertEqual(db.execute('SELECT count(*) FROM transcriptions').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM utterances').fetchone()[0], 3)
        finally:
            db.close()
        db = query.connect(self.dbfile, readonly=True)
        try:
            results = query.search(db, '他飞走了', kind='transcript', path='clip.mp4', date='2030-01-02')
            self.assertEqual([(r['kind'], r['start_s'], r['end_s']) for r in results],
                             [('utterance', 3.2, 4.4), ('utterance', 29.4, 30.6)])
            self.assertEqual(results[1]['evidence'], ['p0', 'p1'])
            self.assertEqual(results[1]['original_path'], str(self.day / 'clip.mp4'))
            self.assertEqual(results[1]['publication'], str(self.day))
            self.assertEqual(results[1]['utterance_id'], 'p0:utterance-v1:2')
            self.assertEqual(results[1]['parent_id'], 'p0')
            self.assertEqual(results[1]['text_status'], 'unverified')
            self.assertEqual(query.search(db, '他飞走了'), results)
            self.assertEqual(query.search(db, '他飞走了', kind='utterance'), results)
            fallback = query.search(db, '留在这里', kind='transcript')[0]
            self.assertEqual((fallback['precision'], fallback['start_s'], fallback['end_s']), ('chunk', 0, 31))
            self.assertEqual(fallback['review_reasons'], ['alignment_missing_time'])
            self.assertEqual(fallback['anchors'], utterances['s'][2]['anchors'])
            legacy = query.search(db, '旧块关键词', kind='transcript')[0]
            self.assertEqual((legacy['kind'], legacy['evidence']), ('transcript', ['p1']))
            self.assertEqual(query.search(db, '旧块关键词', kind='utterance'), [])
        finally:
            db.close()

    def test_conflicting_text_has_same_source_alternate_provenance_without_duplicate_hits(self):
        transcription, utterances = utterance_fixture()
        transcription['s']['segments'][1]['text'] = '他不走了。'
        original = utterances['s'][1]
        original.pop('parent_ids')
        alternate = dict(original, id='p1:utterance-v1:1', parent_id='p1', text='他不走了。')
        utterances['s'].append(alternate)
        for row, other in ((original, alternate), (alternate, original)):
            row.update(text_status='needs_review', review_reasons=['overlap_text_conflict'],
                       alternate_texts=[other['text']],
                       alternate_text_evidence=[{'text': other['text'], 'parent_id': other['parent_id']}])
        update_transcript(self.day, transcription, utterances)
        db = query.connect(self.dbfile)
        try:
            query.refresh(db, self.config)
            result, = query.search(db, '他不走了', kind='transcript')
            self.assertEqual(result['text_status'], 'needs_review')
            self.assertEqual(result['alternate_text_evidence'], [{'text': '他飞走了。', 'parent_id': 'p0'}])
        finally:
            db.close()

    def test_scope_separation_and_invalid_refresh_keep_current_utterances_stale(self):
        transcription, utterances = utterance_fixture()
        update_transcript(self.day, transcription, utterances)
        other = self.root / 'other'
        publish(other)
        update_transcript(other, transcription)
        self.config['libraries'][0]['publications'].append('other')
        db = query.connect(self.dbfile)
        try:
            query.refresh(db, self.config)
            hits = query.search(db, '他飞走了', kind='transcript')
            self.assertEqual([(r['publication'], r['kind']) for r in hits],
                             [(str(self.day), 'utterance')] * 2 + [(str(other), 'transcript')] * 2)
            for malformed in ([transcription['s']], {'s': []}, {'s': {'segments': 'bad'}}):
                update_transcript(self.day, malformed, utterances)
                self.assertEqual([r['location'] for r in query.refresh(db, self.config) if r['stale']], [str(self.day)])
                self.assertEqual([r['stale'] for r in query.search(db, '他飞走了', kind='transcript')],
                                 [True, True, False, False])
            self.config['libraries'][0]['publications'].remove('day')
            query.refresh(db, self.config)
            self.assertEqual(db.execute('SELECT count(*) FROM utterances').fetchone()[0], 0)
        finally:
            db.close()

    def test_exact_sentence_ranks_before_other_parent_when_limit_is_one(self):
        transcription, utterances = utterance_fixture()
        utterances['s'].remove(utterances['s'][1])
        update_transcript(self.day, transcription, utterances)
        db = query.connect(self.dbfile)
        try:
            query.refresh(db, self.config)
            first, = query.search(db, '他飞走了', kind='transcript', limit=1)
            self.assertEqual((first['kind'], first['start_s'], first['precision']), ('utterance', 3.2, 'service_segment'))
            rows = query.search(db, '他飞走了', kind='transcript')
            self.assertEqual([row['evidence'] for row in rows], [['p0'], ['p0'], ['p1']])
            self.assertEqual([row['precision'] for row in rows], ['service_segment', 'chunk', 'chunk'])
        finally:
            db.close()

    def test_legacy_cache_stays_searchable_until_additive_refresh(self):
        db = query.connect(self.dbfile)
        try:
            query.refresh(db, self.config)
            db.execute('DROP VIEW utterances')
            db.execute('DROP TABLE transcript_utterances')
        finally:
            db.close()
        db = query.connect(self.dbfile, readonly=True)
        try:
            self.assertEqual(query.search(db, 'Hello', kind='transcript')[0]['evidence'], ['t1'])
            self.assertEqual(query.search(db, 'Hello', kind='utterance'), [])
        finally:
            db.close()
        transcription, utterances = utterance_fixture()
        update_transcript(self.day, transcription, utterances)
        db = query.connect(self.dbfile)
        try:
            old_digest = digest(['query-parser-visual-v2', publication_snapshot(self.day)['digest']])
            db.execute('UPDATE snapshots SET digest=?', [old_digest])
            self.assertTrue(query.refresh(db, self.config)[0]['changed'])
            self.assertEqual(len(query.search(db, '他飞走了', kind='utterance')), 2)
        finally:
            db.close()
