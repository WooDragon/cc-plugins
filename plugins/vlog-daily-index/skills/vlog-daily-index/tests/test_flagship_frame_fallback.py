"""Existing frame-evidence gates used when a host cannot receive native video.

Synthetic contract tests only; they do not claim a host or a live model watched video.
"""
import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import vlog_daily_index as cli
from vlog_index import analysis
from vlog_index.store import digest


class FlagshipFrameFallback(unittest.TestCase):
    def setUp(self):
        self.frames = [
            {'id': 'coarse', 'source_id': 's', 'time': 0.0},
            {'id': 'dense-a', 'source_id': 's', 'time': 2.0},
            {'id': 'dense-b', 'source_id': 's', 'time': 2.5},
        ]
        self.manifest = {
            'sources': [{'id': 's', 'duration': 10}],
            'frames': self.frames[:1],
            'supplemental_frames': self.frames[1:],
            'packages': [
                {'status': 'success', 'core_frame_ids': ['coarse']},
                {'status': 'success', 'core_frame_ids': ['dense-a', 'dense-b']},
            ],
            'transcription': {},
        }
        self.daily = {
            'summary': 'Two sampled poses, not continuous playback',
            'summary_evidence_ids': ['dense-a', 'dense-b'],
            'events': [{
                'title': 'Sampled subject positions', 'type': 'observation',
                'reason': 'The registered frames show different positions',
                'confidence': 'medium', 'priority': 'medium', 'needs_review': False,
                'clips': [{'source_id': 's', 'start': 2.0, 'end': 2.5,
                           'precision': 'sampled_frames',
                           'evidence_ids': ['dense-a', 'dense-b']}],
                'location': None,
            }],
            'interest_points': [],
        }

    def test_imported_supplemental_frames_use_existing_daily_contract(self):
        parsed = analysis.validate_daily(self.daily, self.manifest, [])
        self.assertEqual(parsed, self.daily)
        self.assertNotIn('video_observations', self.manifest)
        self.assertNotIn('video_requests', self.manifest)

    def test_prepared_frames_without_successful_analysis_cannot_be_cited(self):
        self.manifest['packages'][1]['status'] = 'pending'
        with self.assertRaisesRegex(ValueError, 'unknown or unanalysed evidence'):
            analysis.validate_daily(self.daily, self.manifest, [])

    def test_standalone_accepted_record_does_not_register_daily_frames(self):
        self.manifest['supplemental_frames'] = []
        self.manifest['packages'] = self.manifest['packages'][:1]
        # A standalone report/file is not the run's imported package registry.
        self.manifest['final_review_context'] = {
            'evidence_documents': [{'text': 'standalone accepted shot record'}]
        }
        with self.assertRaisesRegex(ValueError, 'unknown or unanalysed evidence'):
            analysis.validate_daily(self.daily, self.manifest, [])

    def test_registered_frames_cannot_claim_native_video_interval(self):
        self.daily['events'][0]['clips'][0]['precision'] = 'video_interval'
        with self.assertRaisesRegex(ValueError, 'Video interval requires actual visual observation'):
            analysis.validate_daily(self.daily, self.manifest, [])

    def test_frame_fallback_does_not_relax_canonical_video_counterevidence_gate(self):
        change = {'clip': {'source_id': 's', 'start': 2.0, 'end': 2.5}}
        daily = {
            'visual_changes': [{'review_id': 'old', 'change': change}],
            'visual_change_dispositions': [{
                'review_id': 'old', 'change_sha256': digest(change),
                'status': 'superseded', 'evidence_ids': ['dense-a', 'dense-b'],
                'reason': 'Sampled evidence is not native video counterevidence',
            }],
        }
        evidence = {f['id']: copy.deepcopy(f) for f in self.frames}
        with self.assertRaisesRegex(ValueError, 'requires successful video observation'):
            analysis.validate_change_dispositions(daily, self.manifest, evidence)


class ExplicitVideoContextUpdates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.request = {'id': 'request', 'source_id': 's', 'start': 2, 'end': 2.5,
                        'conclusion': 'Which visible movement is supported?',
                        'alternatives': ['Subject moves', 'Framing changes']}
        self.source = {'id': 's', 'duration': 10, 'audio': False,
                       'size': 100, 'mtime_ns': 123}
        self.prepared = {'status': 'prepared', 'source_id': 's', 'start': 2,
                         'end': 2.5, 'clip_offset': 2, 'path': 'synthetic.mp4'}
        self.manifest = {
            'state_dir': str(self.root), 'sources': [self.source],
            'video_requests': [{**self.request, 'prepared_clip': {
                'status': 'failed', 'error': 'Synthetic offline source'}}],
            'video_observations': [],
            'final_review_context': {'video_requests': [copy.deepcopy(self.request)]},
        }

    def attach(self, incoming):
        path = self.root/'incoming.json'; path.write_text(json.dumps(incoming))
        with patch.object(cli, 'load', return_value=self.manifest), \
                patch.object(cli, 'save'):
            return cli.attach_review_context(SimpleNamespace(context=str(path)))

    def test_notes_only_do_not_implicitly_retry_an_old_failed_request(self):
        before = copy.deepcopy(self.manifest['video_requests'])
        with patch('vlog_index.media.prepare_review_clip') as prepare:
            self.attach({'public_notes': ['Keep the narrower frame-based conclusion']})
        prepare.assert_not_called()
        self.assertEqual(self.manifest['video_requests'], before)

    def test_resubmitted_request_explicitly_retries_without_a_new_flag(self):
        with patch('vlog_index.media.prepare_review_clip', return_value=self.prepared) as prepare:
            self.attach({'video_requests': [self.request]})
        prepare.assert_called_once()
        self.assertEqual(len(self.manifest['video_requests']), 1)
        self.assertEqual(self.manifest['video_requests'][0]['prepared_clip'], self.prepared)

    def test_observation_only_update_uses_prior_request_and_preserves_audit(self):
        self.manifest['video_requests'][0]['prepared_clip'] = self.prepared
        observation = {'id': 'observed', 'request_id': 'request', 'source_id': 's',
                       'reviewer': 'ROOT', 'status': 'success',
                       'description': 'Synthetic host observation, not real footage',
                       'modalities': ['video'],
                       'observed_range': {'start': 2, 'end': 2.5,
                                          'domain': 'source_seconds'}}
        with patch('vlog_index.media.prepare_review_clip') as prepare, \
                patch('vlog_index.media.review_source', return_value=self.source):
            self.attach({'video_observations': [observation]})
            audit = copy.deepcopy(self.manifest['video_observations'])
            self.attach({'video_observations': [observation]})
            self.attach({'video_requests': [], 'video_observations': []})
            prepare.assert_not_called()
            self.assertEqual(self.manifest['video_observations'], audit)
            self.assertEqual(len(self.manifest['video_requests']), 1)
            with self.assertRaisesRegex(ValueError, 'identity reused'):
                self.attach({'video_observations': [{**observation, 'description': 'Changed'}]})
            self.assertEqual(self.manifest['video_observations'], audit)


if __name__ == '__main__':
    unittest.main()
