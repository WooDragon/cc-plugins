"""Synthetic flagship receipts; no model calls or actual host capability claims.

The comparison samples freeze the coarse frames, ASR and original draft. They
test evidence and revision contracts, not the semantic quality of a live model.
"""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_concurrency import fixture
from test_fixed_workflow import invoke
from test_query import query
from test_shot_pipeline import fake_extract
from vlog_index import analysis, media, report
from vlog_index.store import digest, dump, read, PUBLICATION_NAMES, published_video_evidence


COMPARISON_SAMPLES = (
    {'case': 'temporal_ambiguity', 'draft': '海边日落',
     'frames_only': '海边傍晚画面', 'video': '海边镜头转向阴影区域',
     'positive': '镜头转向阴影', 'negative': '日落'},
    {'case': 'brief_omission', 'draft': '有人喊出来了',
     'frames_only': '有人喊出来了', 'video': '太阳从云后露出',
     'positive': '太阳从云后露出', 'negative': '日出'},
    {'case': 'split_merge', 'draft': '步行和远处车辆',
     'frames_only': '步行和远处车辆', 'video': '步行者经过，随后车辆驶离',
     'positive': '车辆驶离', 'negative': '同一主体'},
    {'case': 'static_sufficient', 'draft': '静态山体画面',
     'frames_only': '静态山体画面', 'video': '静态山体画面',
     'positive': '静态山体', 'negative': '山体移动'},
    {'case': 'source_unavailable', 'draft': '有人喊出来了',
     'frames_only': '有人喊出来了', 'video': '有人喊出来了',
     'positive': '有人喊', 'negative': '太阳出现'},
)


def finding(title, evidence='s-b000-f000', start=0, end=0,
            precision='sampled_frames'):
    return {'title': title, 'type': 'event', 'reason': title,
            'confidence': 'medium', 'priority': 'medium', 'needs_review': False,
            'clips': [{'source_id': 's', 'start': start, 'end': end,
                       'precision': precision, 'evidence_ids': [evidence]}],
            'location': None}


class FlagshipReview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.m, self.state, _ = fixture(self.root, count=1)
        self.m['config']['timezone'] = 'UTC'
        source = self.m['sources'][0]
        frames = fake_extract('', source, source['blocks'][0], self.root/'frames', None)
        self.m['frames'] = frames
        package = analysis.make_packages(source, frames, [], self.root/'packages')[0]
        result = {'package_id': package['id'], 'analysed_frame_ids': [f['id'] for f in frames],
                  'observations': [{'source_id': 's', 'start': 0, 'end': 0,
                                    'description': 'Synthetic coarse frame',
                                    'evidence_ids': [frames[0]['id']]}],
                  'events': [], 'interest_points': [], 'supplemental_requests': [],
                  'summary': 'Synthetic coarse scan'}
        package['status'] = 'success'; self.m['packages'] = [package]
        dump(package['result_path'], result)
        dump(self.state/'analysis'/(package['id']+'.json'), result)
        self.m['transcription'] = {'s': {'status': 'no_audio', 'segments': []}}
        self.prior = {'summary': 'Synthetic coarse day', 'summary_evidence_ids': [frames[0]['id']],
                      'events': [finding('海边日落')], 'interest_points': []}
        self.prior = analysis.validate_daily(self.prior, self.m, [result])
        self.results = [result]
        self.m['revision'] = 1
        dump(self.state/'daily.validated.json', self.prior)
        self.save()

    def save(self):
        dump(self.state/'manifest.json', self.m)

    def attach(self, context):
        path = self.root/'context.json'; dump(path, context)
        result = invoke('attach-review-context', '--state', self.state, '--context', path)
        self.m = read(self.state/'manifest.json')
        return result

    def revision(self, replacements=None, **extra):
        return {'id': 'synthetic-merged-review', 'reviewer': 'ROOT',
                'base_revision': 1, 'base_daily_sha256': digest(self.prior),
                'operations': [{'category': 'events', 'number': 1,
                                'expected_sha256': digest(self.prior['events'][0]),
                                'replacements': replacements or [finding('海边傍晚画面')]}],
                'unresolved': [], **extra}

    def geography(self, daily):
        self.m['itinerary']['sha256'] = digest(self.m['itinerary']['data'])
        self.m['map_evidence'] = {'records': [], 'sha256': digest([])}
        self.m['geography_package'] = {'package_id': 'synthetic-geo'}
        rows = []
        for category, items in [('event', daily['events']), ('interest_point', daily['interest_points'])]:
            for number, item in enumerate(items, 1):
                rows.append({'finding_key': analysis.finding_key(category, number, item),
                             'status': 'unresolved', 'region': None, 'place_name': None,
                             'subject_kind': 'unknown', 'confidence': 'low',
                             'reason': 'Synthetic unknown location', 'evidence_refs': [],
                             'alternatives': [], 'subject_landmarks': []})
        data = {'package_id': 'synthetic-geo', 'associations': rows}
        self.m['geography'] = {'data': data, 'sha256': digest(data),
                               'package_id': 'synthetic-geo',
                               'input_digests': analysis.geography_bindings(self.m, daily)}

    def request(self, ident='r1', start=2, end=8):
        return {'id': ident, 'source_id': 's', 'start': start, 'end': end,
                'conclusion': 'Does this retrieval describe sunset or a camera turn?',
                'alternatives': ['Sun descends', 'Camera turns into shade']}

    def observation(self, ident='v1', modalities=None, **extra):
        return {'id': ident, 'request_id': 'r1', 'source_id': 's', 'status': 'success',
                'reviewer': 'ROOT', 'description': 'Synthetic temporal observation',
                'modalities': modalities or ['video'],
                'observed_range': {'start': 1, 'end': 3, 'domain': 'clip_seconds'}, **extra}

    def add_video(self, observation=None):
        request = self.request()
        clip = {'status': 'prepared', 'source_id': 's', 'start': 2, 'end': 8,
                'clip_offset': 2, 'path': str(self.root/'synthetic.mp4'), 'sha256': 'fixture'}
        with patch.object(media, 'prepare_review_clip', return_value=clip):
            return self.attach({'video_requests': [request],
                                'video_observations': [observation or self.observation()]})

    def test_legacy_snapshot_still_validates_without_video_fields(self):
        self.assertEqual(analysis.validate_daily(self.prior, self.m, self.results), self.prior)
        self.assertNotIn('video_observations', self.m)
        self.geography(self.prior)
        final = self.root/'legacy'; rendered = report.render(self.m, self.results, final, self.prior)
        self.assertEqual(rendered['status'], 'complete')
        db = query.connect(self.root/'legacy.duckdb'); self.addCleanup(db.close)
        self.assertFalse(query.refresh(db, {'schema': 1, 'libraries': [
            {'root': str(self.root), 'publications': ['legacy']} ]})[0]['stale'])
        self.assertTrue(query.search(db, '海边日落'))

    def test_revision_replay_preserves_one_round_and_exposes_prior_daily(self):
        context = {'public_notes': [], 'review_revision': self.revision()}
        self.attach(context)
        first = copy.deepcopy(self.m)
        self.attach(context)
        self.assertEqual(self.m, first, 'Identical replay must not duplicate revision/evidence')
        metadata = invoke('daily-package', '--state', self.state)
        payload = read(metadata['path'])
        self.assertEqual(payload['prior_daily'], self.prior)
        self.assertTrue(payload['revision_scope'])
        changed = copy.deepcopy(context); changed['review_revision']['id'] = 'second-full-round'
        with self.assertRaises(ValueError): self.attach(changed)

    def test_stale_revision_and_changed_target_fail_without_mutating_state(self):
        baseline = read(self.state/'manifest.json')
        for field, value in [('base_revision', 0), ('base_daily_sha256', 'stale')]:
            with self.subTest(field=field):
                revision = self.revision(**{field: value})
                with self.assertRaises(ValueError):
                    self.attach({'review_revision': revision})
                self.assertEqual(read(self.state/'manifest.json'), baseline)
        revision = self.revision()
        revision['operations'][0]['expected_sha256'] = 'wrong target content'
        with self.assertRaises(ValueError): self.attach({'review_revision': revision})
        self.assertEqual(read(self.state/'manifest.json'), baseline)

    def test_text_only_context_retains_fast_path_and_existing_hard_gates(self):
        self.attach({'public_notes': ['Synthetic text-only review; no visual confirmation'],
                     'finding_text_corrections': [{'category': 'event', 'number': 1,
                         'expected_title': '海边日落', 'reason': '证据仅支持海边傍晚画面',
                         'reviewer': 'ROOT'}]})
        self.assertEqual(self.m.get('revision', 1), 1)
        self.assertEqual(read(self.state/'daily.validated.json'), self.prior)
        self.geography(self.prior)
        final = self.root/'text'; self.m['final'] = report.render(self.m, self.results, final, self.prior)
        self.m['status'] = self.m['final']['status']
        self.assertIn('证据仅支持', (final/PUBLICATION_NAMES[2]).read_text())
        with self.assertRaises(ValueError): report.approve_final(self.m, final, 'ROOT', 'Unreviewed')

    def test_actual_partial_coverage_and_visual_modality_gate_video_only_fact(self):
        self.add_video()
        evidence = analysis.validated_video_evidence(self.m)['v1']
        self.assertEqual((evidence['start'], evidence['end']), (3, 5))
        daily = copy.deepcopy(self.prior)
        daily['events'] = [finding('镜头转向阴影', 'v1', 3, 5, 'video_interval')]
        self.assertEqual(analysis.validate_daily(daily, self.m, self.results), daily)
        for field, value in [('start', 2), ('end', 6), ('evidence_ids', ['missing'])]:
            with self.subTest(field=field):
                invalid = copy.deepcopy(daily); invalid['events'][0]['clips'][0][field] = value
                with self.assertRaises(ValueError): analysis.validate_daily(invalid, self.m, self.results)
        audio = copy.deepcopy(self.m); audio['video_observations'][0]['modalities'] = ['audio']
        with self.assertRaises(ValueError): analysis.validate_daily(daily, audio, self.results)
        for precision in ('sampled_frames', 'decoded_frame_pts'):
            with self.subTest(precision=precision):
                invalid = copy.deepcopy(daily); invalid['events'][0]['clips'][0]['precision'] = precision
                with self.assertRaises(ValueError): analysis.validate_daily(invalid, self.m, self.results)
        published = {**daily, 'schema_version': '2', 'sources': self.m['sources'],
                     'evidence_frames': self.m['frames'], 'video_requests': self.m['video_requests'],
                     'video_observations': self.m['video_observations']}
        self.assertIn('v1', published_video_evidence(published))
        for change in ('modalities', 'precision', 'range', 'reference'):
            invalid = copy.deepcopy(published)
            if change == 'modalities': invalid['video_observations'][0]['modalities'] = ['audio']
            elif change == 'precision': invalid['events'][0]['clips'][0]['precision'] = 'sampled_frames'
            elif change == 'range': invalid['events'][0]['clips'][0]['end'] = 6
            else: invalid['events'][0]['clips'][0]['evidence_ids'] = ['missing']
            with self.subTest(published_change=change), self.assertRaises(ValueError):
                published_video_evidence(invalid)

    def test_missing_coverage_failed_decode_and_unregistered_paths_never_create_success(self):
        baseline = read(self.state/'manifest.json')
        missing = self.observation(); missing.pop('observed_range')
        with self.assertRaises(ValueError): self.add_video(missing)
        self.assertEqual(read(self.state/'manifest.json'), baseline)
        for patch_request in ({'source_id': 'unknown'}, {'path': '/unregistered.mp4'},
                              {'source_id': 'https://unregistered.invalid/a.mp4'},
                              {'start': -1}, {'end': 11}, {'end': 2},
                              {'alternatives': ['Just look again']}):
            request = {**self.request(), **patch_request}
            with self.subTest(patch_request=patch_request), self.assertRaises(ValueError):
                self.attach({'video_requests': [request]})
        with patch.object(media, 'prepare_review_clip', side_effect=RuntimeError('Synthetic decoder failure')):
            self.attach({'video_requests': [self.request()], 'video_observations': [
                self.observation(status='failed', error='Host cannot read video', modalities=[])]})
        self.assertEqual(analysis.validated_video_evidence(self.m), {})
        self.assertIn('Synthetic decoder failure', self.m['video_requests'][0]['prepared_clip']['error'])
        with self.assertRaises(ValueError): self.attach({'video_observations': [self.observation(ident='v2')]})

    def test_pts_mapping_nonzero_origin_vfr_and_boundary_clamping(self):
        source = copy.deepcopy(self.m['sources'][0]); source['fps'] = 937
        source['probe'] = {'streams': [{'codec_type': 'video', 'time_base': '1/90000', 'start_pts': 450000}]}
        request = self.request()
        observed = {'domain': 'pts', 'start': 720000, 'end': 900000,
                    'time_base': '1/90000', 'first_pts': 450000}
        self.assertEqual(media.observed_source_range(observed, request, source), (3, 5))
        self.assertEqual(media.observed_source_range(
            {'domain': 'source_seconds', 'start': 2-1e-7, 'end': 8+1e-7}, request, source), (2, 8))
        for changed in ({'first_pts': 0}, {'time_base': '1/25'}, {'start': 450000},
                        {'start': float('nan')}, {'domain': 'frame_number'}, {'end': 720000}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                media.observed_source_range({**observed, **changed}, request, source)

    def test_source_identity_rejects_offline_changed_and_root_escape(self):
        source = self.m['sources'][0]
        self.assertEqual(media.review_source(self.m, 's'), source)
        invalid = copy.deepcopy(self.m); invalid['sources'][0]['path'] = str(self.root.parent/'escape.mp4')
        with self.assertRaises(ValueError): media.review_source(invalid, 's')
        Path(source['path']).unlink()
        with self.assertRaises(FileNotFoundError): media.review_source(self.m, 's')
        Path(source['path']).write_bytes(b'changed')
        with self.assertRaises(ValueError): media.review_source(self.m, 's')

    def test_structural_correction_geography_approval_publication_and_search(self):
        self.geography(self.prior)
        self.m['root_final_review'] = {'approved': True}; self.m['published_verified'] = True
        self.save(); self.add_video()
        corrected = finding('海边镜头转向阴影区域', 'v1', 3, 5, 'video_interval')
        self.attach({'review_revision': self.revision([corrected])})
        self.assertEqual(self.m['revision'], 2)
        self.assertFalse(self.m.get('published_verified'))
        self.assertFalse(self.m.get('root_final_review', {}).get('approved'))
        candidate = read(self.state/'review-revision.daily.json')
        with self.assertRaises(ValueError): report.render(self.m, self.results, self.root/'stale', candidate)
        metadata = invoke('daily-package', '--state', self.state)
        self.assertEqual(read(metadata['path'])['prior_daily'], self.prior)
        wrong = copy.deepcopy(candidate); wrong['events'].append(finding('Unrequested invented event'))
        with self.assertRaises(ValueError): analysis.validate_daily(wrong, self.m, self.results)
        daily_path = self.root/'corrected.json'; dump(daily_path, candidate)
        geo = invoke('geography-package', '--state', self.state, '--daily', daily_path)
        geo_payload = read(geo['path'])
        self.assertEqual(len(geo_payload['findings']), 1)
        response = read(self.state/'geography.template.json')
        response['notes'] = 'Synthetic full geography rebuild'
        for row in response['associations']: row['reason'] = 'Location remains unknown in synthetic evidence'
        geo_result = self.root/'geo.result.json'; dump(geo_result, response)
        invoke('import-geography', '--state', self.state, '--result', geo_result)
        invoke('render', '--state', self.state, '--daily', daily_path)
        metadata = invoke('final-review-package', '--state', self.state)
        result = read(metadata['result_template'])
        result.update(conclusion='approved', reason='Synthetic six-dimensional review completed',
                      checked_dimensions=sorted(analysis.REVIEW_DIMENSIONS), blocking_remaining=0,
                      issues=[], remaining_unknowns=[])
        review_path = self.root/'review.result.json'; dump(review_path, result)
        invoke('approve-final', '--state', self.state, '--reviewer', 'ROOT',
               '--reason', 'Synthetic final reviewed', '--review-result', review_path)
        invoke('publish', '--state', self.state)
        self.m = read(self.state/'manifest.json')
        self.assertTrue(self.m['published_verified'])
        final = self.state/'final'
        index = read(final/PUBLICATION_NAMES[1])
        self.assertEqual(index['revision'], 2)
        self.assertEqual(index['events'], [corrected])
        text = (final/PUBLICATION_NAMES[2]).read_text()
        self.assertIn('镜头转向阴影', text)
        db = query.connect(self.root/'corrected.duckdb'); self.addCleanup(db.close)
        config = {'schema': 1, 'libraries': [{'root': str(self.state), 'publications': ['final']}]}
        self.assertFalse(query.refresh(db, config)[0]['stale'])
        rows = query.search(db, '镜头转向阴影')
        self.assertEqual(rows[0]['precision'], 'video_interval')
        self.assertFalse(query.search(db, '日落'))
        index['events'][0]['title'] = 'Half-written replacement'; dump(final/PUBLICATION_NAMES[1], index)
        self.assertTrue(query.refresh(db, config)[0]['stale'])
        self.assertTrue(query.search(db, '镜头转向阴影')[0]['stale'])
        self.assertFalse(query.search(db, 'Half-written replacement'))

    def test_synthetic_ffmpeg_clip_is_cached_and_does_not_claim_host_observation(self):
        ff = os.environ.get('VLOG_TEST_FFMPEG'); fp = os.environ.get('VLOG_TEST_FFPROBE')
        if not ff or not fp: self.skipTest('Explicit FFmpeg/ffprobe required')
        video = self.root/'controlled.mp4'
        subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=size=160x90:rate=25:duration=10', '-an', '-c:v',
                        'libx264', str(video)], check=True, capture_output=True)
        source = media.probe(video, fp, self.root); source.update(id='s', role='camera')
        self.m['sources'] = [source]; self.m['config'].update(ffmpeg=ff, ffprobe=fp)
        request = self.request(); first = media.prepare_review_clip(self.m, request)
        self.assertTrue(Path(first['path']).is_file())
        with patch.object(media, 'command', side_effect=AssertionError('Successful exact clip must be reused')):
            self.assertEqual(media.prepare_review_clip(self.m, request), first)
        self.assertEqual(analysis.validated_video_evidence(self.m), {})
        self.assertEqual((first['clip_offset'], first['start'], first['end']), (2, 2, 8))

    def test_canonical_conflict_preserves_audit_and_requires_related_visual_range(self):
        self.add_video()
        canonical = {'review_id': 'canonical-review', 'change': {
            'topic': 'lighting', 'claim_type': 'visible_change', 'description': 'Synthetic sunset claim',
            'clip': {'source_id': 's', 'start': 3, 'end': 5, 'precision': 'sampled_frames',
                     'evidence_ids': ['a', 'b']}, 'confidence': 'medium',
            'limits': ['Sampled only'], 'needs_playback': True}}
        daily = {**self.prior, 'visual_changes': [canonical], 'visual_change_dispositions': [{
            'review_id': 'canonical-review', 'change_sha256': digest(canonical['change']),
            'status': 'superseded', 'evidence_ids': ['v1'], 'reason': 'Video shows a camera turn'}]}
        frozen = copy.deepcopy(canonical)
        evidence = analysis.validated_video_evidence(self.m)
        analysis.validate_change_dispositions(daily, self.m, evidence)
        self.assertEqual(analysis.active_visual_changes(daily), [])
        self.assertEqual(daily['visual_changes'][0], frozen)
        unrelated = copy.deepcopy(daily)
        unrelated['visual_changes'][0]['change']['clip'].update(start=0, end=1)
        unrelated['visual_change_dispositions'][0]['change_sha256'] = digest(unrelated['visual_changes'][0]['change'])
        with self.assertRaises(ValueError): analysis.validate_change_dispositions(unrelated, self.m, evidence)
        audio = copy.deepcopy(evidence); audio['v1']['modalities'] = ['audio']
        with self.assertRaises(ValueError): analysis.validate_change_dispositions(daily, self.m, audio)

    def test_split_merge_delete_and_insert_preserve_untargeted_entries(self):
        self.prior['events'].append(finding('Unchanged static observation'))
        self.prior['interest_points'] = [finding('Old point')]
        dump(self.state/'daily.validated.json', self.prior)
        split = [finding('First subject'), finding('Second subject')]
        revision = self.revision(split)
        revision['operations'].extend([
            {'category': 'interest_points', 'number': 1,
             'expected_sha256': digest(self.prior['interest_points'][0]), 'replacements': []},
            {'category': 'interest_points', 'number': 0,
             'expected_sha256': None, 'replacements': [finding('New point')]}])
        self.attach({'review_revision': revision})
        candidate = read(self.state/'review-revision.daily.json')
        self.assertEqual([x['title'] for x in candidate['events']],
                         ['First subject', 'Second subject', 'Unchanged static observation'])
        self.assertEqual([x['title'] for x in candidate['interest_points']], ['New point'])
        self.assertEqual(analysis.validate_daily(candidate, self.m, self.results), candidate)
        wrong = copy.deepcopy(candidate); wrong['events'][-1]['title'] = 'Drifted unrelated fact'
        with self.assertRaises(ValueError): analysis.validate_daily(wrong, self.m, self.results)

    def test_five_frozen_samples_across_original_frames_and_video_capabilities(self):
        """Contract comparison only: the expected model outputs are authored fixtures."""
        baseline = copy.deepcopy(self.m)
        db = query.connect(self.root/'comparison.duckdb'); self.addCleanup(db.close)
        for sample in COMPARISON_SAMPLES:
            for group in ('original', 'enhanced_frames', 'enhanced_video'):
                with self.subTest(sample=sample['case'], group=group):
                    self.m = copy.deepcopy(baseline); self.save()
                    needs_video = (group == 'enhanced_video' and
                                   sample['case'] not in ('static_sufficient', 'source_unavailable'))
                    if needs_video:
                        self.add_video()
                        title = sample['video']; item = finding(title, 'v1', 3, 5, 'video_interval')
                    else:
                        self.attach({'public_notes': ['Frozen synthetic capability comparison']})
                        title = sample['draft'] if group == 'original' else sample['frames_only']
                        item = finding(title)
                    self.assertEqual(bool(self.m.get('video_observations')), needs_video)
                    daily = {**self.prior, 'events': [item]}
                    daily = analysis.validate_daily(daily, self.m, self.results)
                    self.geography(daily)
                    name = sample['case']+'-'+group; final = self.root/name
                    report.render(self.m, self.results, final, daily)
                    config = {'schema': 1, 'libraries': [{'root': str(self.root), 'publications': [name]}]}
                    self.assertFalse(query.refresh(db, config)[0]['stale'])
                    self.assertTrue(query.search(db, title))
                    if group != 'original':
                        self.assertFalse(query.search(db, sample['negative']))
                    if group == 'enhanced_video':
                        self.assertTrue(query.search(db, sample['positive']))

    def test_overlapping_requests_reuse_actual_success_and_extract_only_unseen_spans(self):
        self.add_video()
        with patch.object(media, 'prepare_review_clip', side_effect=AssertionError('Covered video must be reused')):
            self.attach({'video_requests': [self.request('covered', 3, 5)]})
        reused = self.m['video_requests'][-1]
        self.assertEqual(reused['prepared_clip']['status'], 'reused_observation')
        self.assertEqual(reused['reused_evidence_ids'], ['v1'])
        spans = []
        def prepare(manifest, request):
            spans.append((request['start'], request['end']))
            return {'status': 'prepared', 'start': request['start'], 'end': request['end'],
                    'clip_offset': request['start'], 'path': str(self.root/'span.mp4'),
                    'source_id': 's', 'sha256': 'synthetic'}
        with patch.object(media, 'prepare_review_clip', side_effect=prepare):
            self.attach({'video_requests': [self.request('partial', 2, 6)]})
        self.assertEqual(spans, [(2, 3), (5, 6)])
        observed = self.observation('v2', request_id='partial', observed_range={
            'start': 0, 'end': 1, 'domain': 'clip_seconds', 'clip_offset': 5})
        self.attach({'video_observations': [observed]})
        self.assertEqual((self.m['video_observations'][-1]['start'],
                          self.m['video_observations'][-1]['end']), (5, 6))

    def test_replay_checks_current_revision_and_draft_before_reusing_receipt(self):
        context = {'review_revision': self.revision()}; self.attach(context)
        baseline = copy.deepcopy(self.m)
        self.m['revision'] = 3; self.save()
        with self.assertRaises(ValueError): self.attach(context)
        self.m = baseline; self.save()
        draft = copy.deepcopy(self.prior); draft['events'][0]['title'] = 'Externally changed draft'
        dump(self.state/'daily.validated.json', draft)
        with self.assertRaises(ValueError): self.attach(context)

    def test_real_clip_video_and_audio_origins_differ_by_five_seconds(self):
        ff = os.environ.get('VLOG_TEST_FFMPEG'); fp = os.environ.get('VLOG_TEST_FFPROBE')
        if not ff or not fp: self.skipTest('Explicit FFmpeg/ffprobe required')
        video = self.root/'offset-av.mp4'
        subprocess.run([ff, '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=25:duration=10',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=15',
                        '-vf', 'setpts=PTS+5/TB', '-fps_mode', 'vfr',
                        '-c:v', 'libx264', '-c:a', 'aac', str(video)],
                       check=True, capture_output=True)
        source = media.probe(video, fp, self.root); source.update(id='s', role='camera')
        streams = source['probe']['streams']
        v = next(s for s in streams if s['codec_type'] == 'video')
        a = next(s for s in streams if s['codec_type'] == 'audio')
        self.assertAlmostEqual(float(v['start_time'])-float(a['start_time']), 5, delta=0.05)
        self.m['sources'] = [source]; self.m['config'].update(ffmpeg=ff, ffprobe=fp)
        clip = media.prepare_review_clip(self.m, self.request())
        output = subprocess.run([fp, '-v', 'error', '-show_streams', '-of', 'json', clip['path']],
                                check=True, capture_output=True, text=True)
        result = json.loads(output.stdout)
        video_track = next(s for s in result['streams'] if s['codec_type'] == 'video')
        audio_track = next(s for s in result['streams'] if s['codec_type'] == 'audio')
        self.assertEqual(int(video_track['nb_frames']), 150)
        self.assertAlmostEqual(float(video_track['start_time']), 0, delta=0.05)
        self.assertAlmostEqual(float(video_track['duration']), 6, delta=0.08)
        self.assertAlmostEqual(float(audio_track['start_time']), 0, delta=0.05)
        self.assertAlmostEqual(float(audio_track['duration']), 6, delta=0.08)
        self.assertAlmostEqual(clip['container_seek'], 7, delta=0.05)
        self.assertEqual(clip['clip_offset'], 2)

    def test_real_rotated_clip_bakes_display_orientation_and_keeps_optional_audio(self):
        ff = os.environ.get('VLOG_TEST_FFMPEG'); fp = os.environ.get('VLOG_TEST_FFPROBE')
        if not ff or not fp: self.skipTest('Explicit FFmpeg/ffprobe required')
        source_path = self.root/'landscape.mp4'; rotated = self.root/'portrait.mp4'
        subprocess.run([ff, '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=25:duration=10',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=10',
                        '-c:v', 'libx264', '-c:a', 'aac', str(source_path)],
                       check=True, capture_output=True)
        # FFmpeg 9 uses display_rotation; earlier versions accept rotate metadata.
        help_text = subprocess.run([ff, '-hide_banner', '-h', 'full'],
                                  check=True, capture_output=True, text=True).stdout
        rotation = (['-display_rotation:v:0', '90', '-i', str(source_path)]
                    if '-display_rotation' in help_text else
                    ['-i', str(source_path), '-metadata:s:v:0', 'rotate=90'])
        subprocess.run([ff, '-hide_banner', '-loglevel', 'error', *rotation,
                        '-map', '0', '-c', 'copy', str(rotated)], check=True, capture_output=True)
        source = media.probe(rotated, fp, self.root); source.update(id='s', role='camera')
        original = next(s for s in source['probe']['streams'] if s['codec_type'] == 'video')
        self.assertTrue(any(abs(abs(s.get('rotation', 0))-90) < 0.1
                            for s in original.get('side_data_list', [])))
        self.m['sources'] = [source]; self.m['config'].update(ffmpeg=ff, ffprobe=fp)
        clip = media.prepare_review_clip(self.m, self.request('rotation', 2, 4))
        result = json.loads(subprocess.run([fp, '-v', 'error', '-show_streams', '-of',
                                           'json', clip['path']], check=True,
                                          capture_output=True, text=True).stdout)
        video = next(s for s in result['streams'] if s['codec_type'] == 'video')
        audio = next(s for s in result['streams'] if s['codec_type'] == 'audio')
        self.assertEqual((video['width'], video['height']), (90, 160))
        self.assertFalse(any(s.get('rotation', 0) for s in video.get('side_data_list', [])))
        self.assertEqual(int(video['nb_frames']), 50)
        self.assertAlmostEqual(float(audio['duration']), 2, delta=0.08)

    def test_nonempty_audio_only_decode_is_not_a_prepared_video(self):
        self.m['config']['ffprobe'] = 'synthetic-ffprobe'
        def command(arguments, *args):
            if '-show_streams' in arguments:
                return subprocess.CompletedProcess(arguments, 0,
                    stdout=json.dumps({'streams': [{'codec_type': 'audio', 'duration': '6'}],
                                       'format': {'duration': '6'}}), stderr='')
            Path(arguments[-1]).write_bytes(b'Nonempty container with no video frames')
            return subprocess.CompletedProcess(arguments, 0, stdout='', stderr='')
        with patch.object(media, 'command', side_effect=command), self.assertRaises(ValueError):
            media.prepare_review_clip(self.m, self.request())
        self.assertEqual(list((Path(self.m['temp_dir'])/'review-video').glob('*.mp4')), [])

    def test_normalized_optional_finding_fields_do_not_break_revision_replay(self):
        replacement = finding('Narrow corrected static observation'); replacement.pop('location')
        context = {'review_revision': self.revision([replacement])}
        self.attach(context)
        normalized = read(self.state/'review-revision.daily.json')
        self.assertIsNone(normalized['events'][0]['location'])
        dump(self.state/'daily.validated.json', normalized)
        before = copy.deepcopy(self.m)
        self.assertTrue(self.attach(context)['replayed'])
        self.assertEqual(self.m, before)

    def test_truncated_extracted_video_cannot_support_requested_but_unread_seconds(self):
        request = self.request()
        request['prepared_clip'] = {'status': 'prepared', 'start': 2, 'end': 8,
                                    'clip_offset': 2, 'video_duration': 1}
        source = self.m['sources'][0]
        self.assertEqual(media.observed_source_range(
            {'domain': 'clip_seconds', 'start': 0, 'end': 1}, request, source), (2, 3))
        for domain, start, end in [('clip_seconds', 0, 2), ('source_seconds', 2, 4)]:
            with self.subTest(domain=domain), self.assertRaises(ValueError):
                media.observed_source_range({'domain': domain, 'start': start, 'end': end}, request, source)

    def test_real_vfr_review_clip_preserves_nonuniform_source_frame_pts(self):
        ff = os.environ.get('VLOG_TEST_FFMPEG'); fp = os.environ.get('VLOG_TEST_FFPROBE')
        if not ff or not fp: self.skipTest('Explicit FFmpeg/ffprobe required')
        video = self.root/'vfr.mp4'
        subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=size=32x32:rate=10:duration=1',
                        '-vf', r'select=eq(n\,0)+eq(n\,1)+eq(n\,9)',
                        '-fps_mode', 'vfr', '-c:v', 'libx264', str(video)],
                       check=True, capture_output=True)
        def times(path):
            result = subprocess.run([fp, '-v', 'error', '-select_streams', 'v:0',
                                     '-show_frames', '-of', 'json', str(path)],
                                    check=True, capture_output=True, text=True)
            return [float(f['best_effort_timestamp_time']) for f in json.loads(result.stdout)['frames']]
        expected = times(video)
        self.assertEqual(expected, [0, 0.1, 0.9])
        source = media.probe(video, fp, self.root); source.update(id='s', role='camera')
        self.m['sources'] = [source]; self.m['config'].update(ffmpeg=ff, ffprobe=fp)
        clip = media.prepare_review_clip(self.m, self.request('vfr', 0, 1))
        self.assertEqual(times(clip['path']), expected)




