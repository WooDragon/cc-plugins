"""Local fixtures for highlight-triggered alignment in the normal rendering path."""
from argparse import Namespace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

import test_alignment_flow as flow
from fixture_helpers import final_context
from test_reliability import cli
from vlog_index import alignment, analysis, asr, highlight_markers, store


class AutoAlignment(unittest.TestCase):
    def fixture(self, root, *, priority='high'):
        manifest,parents=flow.AlignmentFlow().fixture(root,2)
        manifest.update(run_id='auto-test',frames=[],packages=[])
        manifest['config'].update(alignment_mode='auto',source_root=str(root),asr_model=asr.MODEL)
        source=manifest['sources'][0]
        source_file=root/source['relative_path']; source_file.write_bytes(b'registered synthetic source')
        status=source_file.stat()
        source.update(audio=True,duration=2,path=str(source_file),size=status.st_size,mtime_ns=status.st_mtime_ns,
                      sidecars=[],metadata={},probe={'streams':[
                          {'codec_type':'video','start_time':'0','start_pts':0,'time_base':'1/1000'},
                          {'codec_type':'audio','index':1}]})
        state=Path(manifest['state_dir']); daily=final_context(manifest,state)
        daily.update(summary_evidence_ids=['w0'],events=[{
            'title':'Synthetic dialogue','type':'event','reason':'Fixture', 'confidence':'high','priority':priority,
            'needs_review':False,'clips':[{
                'source_id':'s','start':0,'end':1,'precision':'chunk','evidence_ids':['w0']}]}])
        daily=analysis.validate_daily(daily,manifest,[])
        geography=manifest['geography']
        key=analysis.finding_key('event',1,daily['events'][0])
        geography['data']['associations']=[analysis.GeographyAssociation(
            finding_key=key,status='unresolved',subject_kind='unknown',confidence='low',reason='Synthetic fixture').model_dump()]
        geography['sha256']=store.digest(geography['data'])
        manifest['geography']['input_digests']=analysis.geography_bindings(manifest,daily)
        store.dump(state/'manifest.json',manifest); store.dump(state/'daily.json',daily)
        return manifest,daily,Namespace(state=str(state),daily=str(state/'daily.json'))

    def test_render_selects_direct_highlight_and_cache_only_resume(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'LOCALAPPDATA':folder}):
            manifest,_,args=self.fixture(Path(folder))
            posts=[]
            def respond(request):
                if request.method=='GET': return httpx.Response(200,json={'data':[]})
                posts.append(flow.form(request)['file'])
                return flow.ndjson(flow.answer())
            with flow.with_transport(httpx.MockTransport(respond)):
                first=cli.render(args)['alignment']
                self.assertEqual(first['selected_parent_ids'],['w0'])
                self.assertEqual((first['status'],first['requests'],first['reused']),('complete',1,0))
            # Neither cached alignment nor no-target rendering constructs an HTTP client or stats source media.
            with patch.object(asr,'ASRClient',side_effect=AssertionError('unexpected client')), \
                 patch.object(alignment,'_current_source_matches',side_effect=AssertionError('unexpected source check')):
                second=cli.render(args)['alignment']
            self.assertEqual((second['requests'],second['reused'],len(posts)),(0,1,1))
            self.assertEqual(cli.status(args)['alignment']['mode'],'auto')

    def test_no_target_and_stale_geography_never_create_http_client(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'LOCALAPPDATA':folder}):
            manifest,daily,args=self.fixture(Path(folder),priority='medium')
            with patch.object(asr,'ASRClient',side_effect=AssertionError('unexpected client')):
                result=cli.render(args)['alignment']
                self.assertEqual((result['status'],result['selected_windows']),('no_targets',0))
                daily['events'][0]['priority']='high'; store.dump(args.daily,daily)
                with self.assertRaisesRegex(ValueError,'Geography'):
                    cli.render(args)

    def test_cached_rate_limit_remains_visible_without_reposting(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'LOCALAPPDATA':folder}):
            _,_,args=self.fixture(Path(folder))
            def respond(request):
                if request.method=='GET': return httpx.Response(200,json={'data':[]})
                return httpx.Response(429,json={'detail':'synthetic rate limit'})
            with flow.with_transport(httpx.MockTransport(respond)):
                first=cli.render(args)['alignment']
            with patch.object(asr,'ASRClient',side_effect=AssertionError('rate-limited result must not repost')):
                replay=cli.render(args)['alignment']
            self.assertEqual((first['status'],first['requests'],first['fallbacks']),('coarse_only',1,1))
            self.assertEqual((replay['status'],replay['requests'],replay['fallbacks']),('coarse_only',0,1))
            self.assertEqual(replay['uncovered'],{'s':[{'start':0,'end':1}]})
            self.assertTrue(replay['coarse_windows'][0]['retryable'])

    def test_changed_or_foreign_marker_does_not_schedule_a_parent(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'LOCALAPPDATA':folder}):
            root=Path(folder); manifest,_,args=self.fixture(root,priority='medium')
            source=manifest['sources'][0]; xml=root/'OA5P.XML'
            xml.write_text('<recorded/>'); status=xml.stat(); sha=store.file_hash(xml)
            source['sidecars']=[{'path':str(xml),'sha256':sha,'size':status.st_size,'mtime_ns':status.st_mtime_ns}]
            source['highlight_markers']=[{
                'source_id':'foreign','time':0.5,'origin':'sony_nrt_klv','sidecar_sha256':sha,
                'video_start_pts':'0','video_time_base':'1/1000'}]
            state=Path(manifest['state_dir']); store.dump(state/'manifest.json',manifest)
            with patch.object(asr,'ASRClient',side_effect=AssertionError('unexpected client')):
                self.assertEqual(cli.render(args)['alignment']['selected_windows'],0)
                source['highlight_markers'][0]['source_id']='s'
                xml.write_text('<changed-after-probe/>')
                store.dump(state/'manifest.json',manifest)
                progress=cli.render(args)['alignment']
            self.assertEqual((progress['selected_windows'],progress['invalidated_markers']),(0,1))

    def test_configuring_unknown_source_as_camera_discovers_once_and_drone_clears(self):
        with tempfile.TemporaryDirectory() as folder:
            manifest,_,_=self.fixture(Path(folder))
            source=manifest['sources'][0]; source['role']='unknown'
            state=Path(manifest['state_dir']); store.dump(state/'manifest.json',manifest)
            args=Namespace(state=str(state),source_id=['s'],reason='synthetic verification',role='camera',
                           capture_time=None,unverified_clock=False,normal_speed=False,unknown_speed=False)
            with patch.object(highlight_markers,'detect',return_value=[{'source_id':'s','time':0.5}]) as detect:
                cli.configure_source(args); cli.configure_source(args)
                self.assertEqual(detect.call_count,1)
                args.role='drone'; cli.configure_source(args)
            self.assertNotIn('highlight_markers',store.read(state/'manifest.json')['sources'][0])


if __name__=='__main__': unittest.main()
