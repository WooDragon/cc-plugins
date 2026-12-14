"""ROOT fallback uses real package/import gates; authored facts are test fixtures."""
import copy, os, subprocess, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import test_flagship_review as flagship
from test_fixed_workflow import invoke
from test_shot_pipeline import fake_extract
from vlog_index import analysis, media, review_frames, report
from vlog_index.store import read, dump, digest


class ReviewFrameImport(unittest.TestCase):
    def setUp(self):
        self.case=flagship.FlagshipReview('runTest');self.case.setUp();self.addCleanup(self.case.doCleanups)
        self.m=self.case.m;self.state=self.case.state;self.root=self.case.root
        original=self.root/'original';original.mkdir();source=self.m['sources'][0]
        target=original/'source.bin';Path(source['path']).rename(target);source['path']=str(target)
        self.m['config']['source_root']=str(original);source['fps']=25
        self.request={'id':'review-movement','source_id':'s','start':2,'end':4,
                      'conclusion':'What visible movement supports retrieval?',
                      'alternatives':['Subject moved','Framing changed']}
        self.case.save()

    def prepare(self,request=None):
        def extract(*args,**kwargs):
            frames=fake_extract(*args,**kwargs)
            for f,t in zip(frames,args[2]['samples']):f['planned_time']=t
            return frames
        with patch.object(media,'extract_block',side_effect=extract),patch.object(media,'prepare_review_clip',side_effect=AssertionError('No redundant MP4')):
            result=review_frames.prepare(self.m,request or self.request,'ROOT','Explicit bounded retrieval question')
        dump(self.state/'manifest.json',self.m)
        return result

    def observe(self,p):
        task=read(p['path']);frames=task['frames']
        result={'package_id':p['id'],'analysed_frame_ids':[f['id'] for f in frames],
                'observations':[{'source_id':'s','start':f['time'],'end':f['time'],
                                 'description':'Synthetic visible pose, not an actual model observation',
                                 'evidence_ids':[f['id']]} for f in frames],
                'events':[],'interest_points':[],'supplemental_requests':[],
                'summary':'Synthetic test facts; sampled frames only'}
        dump(p['result_path'],result);return result

    def test_prepare_import_revision_invalidates_geo_and_keeps_coarse_plan(self):
        coarse=copy.deepcopy(self.m['frames']);sources=copy.deepcopy(self.m['sources'])
        self.case.geography(self.case.prior);self.m['root_final_review']={'approved':True};self.m['published_verified']=True
        result=self.prepare();p=result['packages'][0]
        self.assertNotIn('geography',self.m);self.assertNotIn('root_final_review',self.m)
        self.assertFalse(self.m['published_verified']);self.assertNotIn('supplemental_round',self.m)
        self.assertEqual(self.m['frames'],coarse);self.assertEqual(self.m['sources'],sources)
        self.assertNotIn('video_observations',self.m) if 'video_observations' not in self.m else self.assertEqual(self.m['video_observations'],[])
        frames=read(p['path'])['frames'];item=flagship.finding('Sampled movement',frames[0]['id'],frames[0]['time'],frames[-1]['time'])
        item['clips'][0]['evidence_ids']=[f['id'] for f in frames]
        candidate={**self.case.prior,'events':[item]}
        with self.assertRaises(ValueError):analysis.validate_daily(candidate,self.m,self.case.results)
        self.observe(p)
        imported=invoke('import-results','--state',self.state);self.assertFalse(imported['errors'])
        self.m=read(self.state/'manifest.json');self.case.m=self.m
        self.assertEqual(analysis.validate_daily(candidate,self.m,self.case.results),candidate)
        invalid=copy.deepcopy(candidate);invalid['events'][0]['clips'][0]['start']=0
        with self.assertRaisesRegex(ValueError,'PTS envelope'):analysis.validate_daily(invalid,self.m,self.case.results)
        self.case.attach({'review_revision':self.case.revision([item])})
        self.assertEqual(self.case.m['revision'],2)
        with self.assertRaises(ValueError):report.render(self.case.m,self.case.results,self.root/'stale',candidate)
        self.case.geography(candidate)
        self.assertEqual(report.render(self.case.m,self.case.results,self.root/'new',candidate)['status'],'complete')

    def test_same_request_and_overlap_reuse_preparation_and_successful_facts(self):
        first=self.prepare();count=len(self.m['packages'])
        with patch.object(media,'extract_block',side_effect=AssertionError('Do not decode twice')):
            again=review_frames.prepare(self.m,self.request,'ROOT','Repeat ROOT review')
            overlap=review_frames.prepare(self.m,{**self.request,'id':'overlap'},'ROOT','Same bounded question')
        self.assertTrue(again['reused']);self.assertEqual(overlap['new_frames'],0)
        self.assertEqual(len(self.m['packages']),count)
        for p in first['packages']:self.observe(p)
        dump(self.state/'manifest.json',self.m);self.assertFalse(invoke('import-results','--state',self.state)['errors'])
        self.m=read(self.state/'manifest.json')
        self.m['revision']=2  # Existing imported facts remain evidence across revisions.
        with patch.object(media,'extract_block',side_effect=AssertionError('Successful frames reused')):
            result=review_frames.prepare(self.m,{**self.request,'id':'success-reuse'},'ROOT','Existing actual frame facts')
        self.assertTrue(all(p['status']=='success' for p in result['packages']))
        with patch.object(media,'extract_block',side_effect=AssertionError('Repeat new-baseline question stays idempotent')):
            self.assertTrue(review_frames.prepare(self.m,{**self.request,'id':'success-reuse'},'ROOT','Repeat')['reused'])

    def test_unseen_mixed_source_outside_pts_and_recursive_results_rejected(self):
        p=self.prepare()['packages'][0];value=self.observe(p);task=read(p['path'])
        for change in ('unseen','order','source','range','recursive','video'):
            bad=copy.deepcopy(value)
            if change=='unseen':bad['analysed_frame_ids']=[]
            elif change=='order':bad['analysed_frame_ids'].reverse()
            elif change=='source':bad['observations'][0]['source_id']='other'
            elif change=='range':bad['observations'][0]['end']+=0.1
            elif change=='recursive':bad['supplemental_requests']=[{'purpose':'dynamic'}]
            else:
                f=task['frames'][0];bad['events']=[flagship.finding('Fake video',f['id'],f['time'],f['time'],'video_interval')]
            with self.subTest(change=change),self.assertRaises(ValueError):analysis.validate_result(task,bad)

    def test_stale_baseline_request_tampering_image_change_and_missing_source_fail(self):
        p=self.prepare()['packages'][0];snapshot=copy.deepcopy(self.m)
        self.m['revision']=2
        with self.assertRaisesRegex(ValueError,'stale'):review_frames.prepare(self.m,self.request,'ROOT','Retry stale')
        self.m=copy.deepcopy(snapshot);self.m['video_requests'][0]['end']=5
        with self.assertRaises(ValueError):review_frames.check_package(self.m,p)
        self.m=copy.deepcopy(snapshot);frame=read(p['path'])['frames'][0];Path(frame['path']).write_bytes(b'changed')
        with self.assertRaises(ValueError):review_frames.check_package(self.m,p)
        Path(self.m['sources'][0]['path']).unlink()
        with self.assertRaises(FileNotFoundError):review_frames.prepare(self.m,self.request,'ROOT','Offline')

    def test_request_contract_and_native_video_path_remain_explicit(self):
        for change in ({'source_id':'unknown'},{'start':-1},{'end':11},{'end':2},{'path':'unregistered.mp4'}):
            with self.subTest(change=change),self.assertRaises(ValueError):self.prepare({**self.request,**change})
        self.prepare()
        clip={'status':'prepared','path':'test-only.mp4','start':2,'end':4,'clip_offset':2}
        with patch.object(media,'prepare_review_clip',return_value=clip) as encode:
            analysis.register_video_context(self.m,{'video_requests':[self.request]})
        encode.assert_called_once();self.assertIn('prepared_frames',self.m['video_requests'][0])

    def test_real_ffmpeg_frames_have_source_pts_and_cli_import_gate(self):
        ff=os.environ.get('VLOG_TEST_FFMPEG');fp=os.environ.get('VLOG_TEST_FFPROBE')
        if not ff or not fp:self.skipTest('Explicit FFmpeg/ffprobe required')
        path=Path(self.m['sources'][0]['path']).with_suffix('.mp4')
        subprocess.run([ff,'-hide_banner','-loglevel','error','-f','lavfi','-i',
                        'testsrc2=size=64x48:rate=25:duration=5','-an','-c:v','libx264',str(path)],check=True,capture_output=True)
        source=media.probe(path,fp,path.parent);source.update(id='s',role='camera')
        self.m['sources']=[source];self.m['config'].update(ffmpeg=ff,ffprobe=fp)
        dump(self.state/'manifest.json',self.m);request=self.root/'request.json';dump(request,self.request)
        result=invoke('review-frames','--state',self.state,'--request',request,'--reviewer','ROOT','--reason','Synthetic exact source PTS check')
        self.m=read(self.state/'manifest.json');frames=read(result['packages'][0]['path'])['frames']
        self.assertTrue(all(f['precision']=='decoded_frame_pts' and 2<=f['time']<=4 for f in frames))
        self.assertEqual([f['time'] for f in frames],[2,2.52,3,3.52,3.96])
        self.assertTrue(all(f['sha256'] for f in frames));self.assertEqual(self.m['video_observations'],[])

    def test_real_terminal_thresholds_coalesce_only_at_same_decoded_pts(self):
        ff=os.environ.get('VLOG_TEST_FFMPEG');fp=os.environ.get('VLOG_TEST_FFPROBE')
        if not ff or not fp:self.skipTest('Explicit FFmpeg/ffprobe required')
        path=Path(self.m['sources'][0]['path']).with_suffix('.mp4')
        subprocess.run([ff,'-hide_banner','-loglevel','error','-f','lavfi','-i',
                        'testsrc2=size=32x24:rate=25:duration=12','-an','-c:v','libx264',str(path)],check=True,capture_output=True)
        source=media.probe(path,fp,path.parent);source.update(id='s',role='camera')
        self.m['sources']=[source];self.m['config'].update(ffmpeg=ff,ffprobe=fp)
        request={**self.request,'start':2.24,'end':11.8}
        result=review_frames.prepare(self.m,request,'ROOT','Reproduce terminal threshold collision')
        frames=[f for f in self.m['supplemental_frames'] if f['id'] in result['frames']]
        self.assertEqual(len(frames),20)
        self.assertAlmostEqual(frames[-1]['time'],11.76)
        self.assertEqual(frames[-1]['planned_times'],[11.74,11.76])
        self.assertEqual(sum(len(f.get('planned_times',[f['planned_time']])) for f in frames),21)
        block={'index':0,'start':2.24,'end':11.84,'samples':analysis.dynamic_sample_times(source,2.24,11.8)}
        with self.assertRaises(media.SamplingPlanError):
            media.extract_block(ff,source,block,self.root/'legacy-strict',self.m['hardware']['selected'])

    def test_missing_decoded_selection_or_eof_cannot_be_filled_by_coalescing(self):
        from PIL import Image
        for samples,selected in (([0,.04],[0,.08]),([0,.12],[0])):
            with self.subTest(samples=samples):
                directory=self.root/('missing-'+str(len(selected)));directory.mkdir()
                def command(arguments,*args):
                    for i,_ in enumerate(selected):Image.new('L',(16,16)).save(directory/f'{i:04d}.jpg')
                    stderr='\n'.join(f'[Parsed_showinfo_0 @ input] n: {i} pts_time:{t}' for i,t in enumerate([0,.04,.08]))
                    stderr+='\n'+'\n'.join(f'[Parsed_showinfo_2 @ output] n: {i} pts_time:{t}' for i,t in enumerate(selected))
                    return subprocess.CompletedProcess(arguments,0,stdout='',stderr=stderr)
                with patch.object(media,'command',side_effect=command),self.assertRaises(media.SamplingPlanError):
                    media.extract_block('ffmpeg',self.m['sources'][0],{'index':0,'start':0,'end':1,'samples':samples},directory,self.m['hardware']['selected'],coalesce_requests=True)

    def test_vfr_forward_selected_frame_at_exclusive_request_end_is_rejected(self):
        ff=os.environ.get('VLOG_TEST_FFMPEG');fp=os.environ.get('VLOG_TEST_FFPROBE')
        if not ff or not fp:self.skipTest('Explicit FFmpeg/ffprobe required')
        path=Path(self.m['sources'][0]['path']).with_suffix('.mp4')
        subprocess.run([ff,'-hide_banner','-loglevel','error','-f','lavfi','-i',
                        'testsrc2=size=32x24:rate=10:duration=1','-vf',
                        'select=eq(n\\,0)+eq(n\\,1)+eq(n\\,9)','-fps_mode','vfr',
                        '-an','-c:v','libx264',str(path)],check=True,capture_output=True)
        source=media.probe(path,fp,path.parent);source.update(id='s',role='camera')
        self.m['sources']=[source];self.m['config'].update(ffmpeg=ff,ffprobe=fp)
        with self.assertRaisesRegex(ValueError,'outside request'):
            review_frames.prepare(self.m,{**self.request,'start':0,'end':.9},'ROOT','Half-open VFR boundary')


if __name__=='__main__':unittest.main()
