"""Regression coverage for the independent forced-alignment queue and sample clock."""
import copy
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

import httpx

from test_reliability import PROTOCOL, cli, wav_file
from vlog_index import alignment, asr, media, store


def form(request):
    header=('Content-Type: '+request.headers['content-type']+'\r\n\r\n').encode()
    return {part.get_param('name',header='content-disposition'):part.get_payload(decode=True)
            for part in BytesParser(policy=policy.default).parsebytes(header+request.read()).iter_parts()}


def with_transport(transport):
    real_client=httpx.Client
    return patch.object(httpx,'Client',side_effect=lambda **options:real_client(transport=transport))


def answer(text='他飞走了',missing=False):
    return {'items':[{'text':ch,'start_time':None if missing else (i+1)/10,
                      'end_time':None if missing else (i+2)/10} for i,ch in enumerate(text)]}


def ndjson(value):
    return httpx.Response(200,content=json.dumps(value)+'\n',headers={'content-type':'application/x-ndjson'})


class AlignmentFlow(unittest.TestCase):
    def fixture(self,root,count=1):
        source={'id':'s','status':'ready','role':'camera','relative_path':'OA5P.mp4'}
        parents=[{'id':f'w{i}','source_id':'s','start':i,'end':i+1,'core_start':i,'core_end':i+1,
                  'text':'他飞走了。','precision':'chunk'} for i in range(count)]
        manifest={'config':{'asr_service':'http://asr.invalid','align_asr':True},
                  'state_dir':str(root/'state'),'temp_dir':str(root/'temp'),'temporary_artifacts':[],
                  'sources':[source],'transcription':{'s':{'status':'success','segments':parents}}}
        (root/'temp').mkdir()
        for i,parent in enumerate(parents):
            wav=root/'temp'/(parent['id']+'.wav'); wav_file(wav,1)
            with wav.open('rb') as audio: signature=asr.upload_signature(audio)
            clock={'start_sample':16000*i,'sample_rate':16000,'sample_count':16000,
                   'track_index':1,'source_audio_offset':0}
            alignment.record_upload(manifest,parent,wav,{'upload':signature},clock)
        return manifest,parents

    def test_cold_model_list_only_checks_shape_and_posts_selected_id(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'LOCALAPPDATA':folder}):
            root=Path(folder); wav=root/'input.wav'; wav_file(wav,1)
            requests=[]
            def respond(request):
                if request.method=='GET': return httpx.Response(200,json={'data':[]})
                fields=form(request); requests.append(fields)
                return ndjson({'text':'他飞走了。','is_final':True})
            protocol={**PROTOCOL,'text_mode':'final'}
            with with_transport(httpx.MockTransport(respond)):
                client=asr.ASRClient('http://asr.invalid',protocol=protocol,model='configured/authorized')
                self.assertEqual(client.preflight()['data'],[])
                result=client.transcribe(wav,root/'raw.json',capture_upload=True)
                client.client.close()
            self.assertEqual([p['model'] for p in requests],[b'configured/authorized'])
            self.assertEqual(result['upload']['wav_sha256'],store.file_hash(wav))
            with with_transport(httpx.MockTransport(lambda request:httpx.Response(200,json={'data':[{}]}))):
                with self.assertRaisesRegex(ValueError,'model-list'):
                    client=asr.ASRClient('http://asr.invalid'); client.preflight()

    def test_complete_batch_pins_parent_and_wav_and_replays_without_network(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'LOCALAPPDATA':folder}):
            manifest,parents=self.fixture(Path(folder),2); original=copy.deepcopy(parents)
            calls=[]
            def respond(request):
                if request.method=='GET': return httpx.Response(200,json={'data':[{'id':asr.MODEL}]})
                calls.append(form(request))
                return ndjson(answer(missing=len(calls)==2))
            with with_transport(httpx.MockTransport(respond)):
                result=alignment.run(manifest)
            self.assertEqual((result['requests'],result['precise_utterances'],result['coarse_utterances']),(2,1,1))
            self.assertEqual(parents,original)
            self.assertEqual((calls[0]['model'],calls[0]['language'],calls[0]['diarize'],calls[0]['stream']),
                             (asr.ALIGNMENT_MODEL.encode(),b'Chinese',b'false',b'false'))
            self.assertEqual(calls[0]['text'].decode(),parents[0]['text'])
            self.assertEqual(calls[0]['file'],(Path(manifest['temp_dir'])/'w0.wav').read_bytes())
            rows=manifest['utterances']['s']
            self.assertEqual([(row['parent_id'],row['start'],row['end'],row['precision']) for row in rows],
                             [('w0',0.1,0.5,'service_segment'),('w1',1,2,'chunk')])
            # Emulate a crash after dumping the HTTP reply and before committing its SQLite slot.
            state=store.State(manifest['state_dir'])
            state.db.execute('DELETE FROM tasks WHERE key=?',(alignment._slot(manifest,parents[0]),))
            state.db.commit(); state.close()
            manifest.pop('utterances')
            with patch.object(httpx,'Client',side_effect=AssertionError('unexpected HTTP')):
                result=alignment.run(manifest)
                alignment.require_finished(manifest)
            self.assertEqual(result['requests'],0)
            self.assertEqual(manifest['utterances']['s'],rows)

    def test_disconnect_blocks_both_models_until_terminal_acknowledgement(self):
        class Disconnect(httpx.SyncByteStream):
            def __iter__(self):
                yield json.dumps(answer()).encode()+b'\n'
                raise httpx.ReadError('disconnect before EOF')
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'LOCALAPPDATA':folder}):
            root=Path(folder); manifest,_=self.fixture(root,2); posts=[]
            def respond(request):
                if request.method=='GET': return httpx.Response(200,json={'data':[]})
                posts.append(form(request)['model'])
                return httpx.Response(200,stream=Disconnect(),headers={'content-type':'application/x-ndjson'})
            with with_transport(httpx.MockTransport(respond)):
                self.assertEqual(alignment.run(manifest)['status'],'unknown')
                self.assertNotIn('utterances',manifest)
                ordinary=asr.ASRClient('http://asr.invalid',protocol=PROTOCOL)
                with self.assertRaisesRegex(asr.UnknownServerState,'prior server task'):
                    ordinary.transcribe(root/'temp'/'w0.wav',root/'ordinary.json')
                self.assertEqual(store.read(ordinary.gate)['operation'],'align')
                ordinary.acknowledge_terminal('synthetic independent service termination confirmation')
                ordinary.client.close()
            self.assertEqual(posts,[asr.ALIGNMENT_MODEL.encode()])
            with self.assertRaisesRegex(ValueError,'Finish'):
                alignment.require_finished(manifest)

    def test_legacy_without_verified_wav_keeps_coarse_search_and_does_not_open_client(self):
        with tempfile.TemporaryDirectory() as folder:
            manifest,_=self.fixture(Path(folder))
            manifest['config'].pop('align_asr'); manifest.pop('asr_uploads')
            with patch.object(httpx,'Client',side_effect=AssertionError('unexpected HTTP')):
                with self.assertRaisesRegex(ValueError,'requires --parent-id'):
                    alignment.run(manifest,reacquire=True)
                result=alignment.run(manifest)
            self.assertEqual(result['coarse_utterances'],1)
            self.assertEqual(manifest['utterances']['s'][0]['review_reasons'],
                             ['original_wav_or_source_clock_unavailable'])

    def test_changed_receipt_cannot_reuse_prior_times_and_rejected_window_does_not_stop_next(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'LOCALAPPDATA':folder}):
            manifest,_=self.fixture(Path(folder),2)
            posted=[]
            def respond(request):
                if request.method=='GET': return httpx.Response(200,json={'data':[]})
                posted.append(request.url.path)
                return httpx.Response(422,json={'detail':'first window rejected'}) if len(posted)==1 else ndjson(answer())
            with with_transport(httpx.MockTransport(respond)):
                first=alignment.run(manifest)
                self.assertEqual((first['requests'],first['precise_utterances'],first['coarse_utterances']),(2,1,1))
                manifest['asr_uploads']['w1']['wav_sha256']='f'*64
                second=alignment.run(manifest,parent_ids=['w1'])
            self.assertEqual(second['requests'],0)
            self.assertEqual((second['precise_utterances'],second['coarse_utterances']),(0,2))
            self.assertTrue(all(row['precision']=='chunk' for row in manifest['utterances']['s']))

    def test_prepared_same_length_wav_replacement_loses_clock_and_cannot_upload(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'LOCALAPPDATA':folder}):
            root=Path(folder); manifest,parents=self.fixture(root)
            wav=root/'temp'/'w0.wav'; parent=parents[0]
            manifest['asr_prepared_clocks']={'w0':{'wav_sha256':store.file_hash(wav),'clock':{}}}
            self.assertTrue(cli.ready_asr_wav(manifest,'w0',wav,parent))
            wav_file(wav,1,value=1234)
            self.assertFalse(cli.ready_asr_wav(manifest,'w0',wav,parent))
            with with_transport(httpx.MockTransport(lambda request: self.fail('unexpected POST'))):
                client=asr.ASRClient('http://asr.invalid')
                with self.assertRaisesRegex(ValueError,'changed before upload'):
                    client.transcribe(wav,root/'asr.json',**cli.transcribe_options(manifest,'w0'))
                self.assertFalse(client.gate.exists())
                client.client.close()

    def test_legacy_non_common_origin_is_ineligible_for_reacquisition(self):
        with tempfile.TemporaryDirectory() as folder:
            manifest,_=self.fixture(Path(folder))
            manifest.pop('asr_uploads')
            manifest['sources'][0]['probe']={'format':{'start_time':'0.0'},'streams':[
                {'codec_type':'audio','start_time':'0.0'},{'codec_type':'video','start_time':'0.24'}]}
            with patch.object(media,'extract_audio',side_effect=AssertionError('unexpected source read')):
                result=alignment.run(manifest,parent_ids=['w0'],reacquire=True)
            self.assertEqual(result['requests'],0)
            self.assertEqual(manifest['utterances']['s'][0]['review_reasons'],['source_reacquisition_unverified'])

    def test_cross_block_clock_uses_actual_placement_and_refuses_gaps(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); blocks=[]
            for i in range(2):
                path=root/f'{i}.wav'; wav_file(path,1)
                blocks.append({'path':path,'start':i,'end':1+i,
                               'audio_clock':{'start_sample':16000*i+8000,'sample_rate':16000,
                                              'track_index':1,'sample_count':16000,'source_audio_offset':-0.5}})
            clock={}
            self.assertTrue(media.cut_audio_blocks(blocks,0.25,1.75,root/'chunk.wav',audio_clock=clock))
            self.assertEqual(clock,{'start_sample':12000,'sample_rate':16000,'sample_count':24000,
                                    'track_index':1,'source_audio_offset':-0.5})
            blocks[1]['audio_clock']['start_sample']+=800
            clock={}
            self.assertTrue(media.cut_audio_blocks(blocks,0.25,1.75,root/'chunk.wav',audio_clock=clock))
            self.assertEqual(clock,{})

    @unittest.skipUnless(os.environ.get('VLOG_TEST_FFMPEG') and os.environ.get('VLOG_TEST_FFPROBE'),
                         'requires fixed FFmpeg tools for the synthetic timestamp test')
    def test_audio_clock_keeps_video_pts_and_pcm_across_three_parallel_jobs(self):
        ffmpeg=os.environ['VLOG_TEST_FFMPEG']; ffprobe=os.environ['VLOG_TEST_FFPROBE']
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); video=root/'OA5P.mp4'
            media.command([ffmpeg,'-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc2=s=320x240:d=45:r=24',
                           '-f','lavfi','-i','sine=frequency=400:sample_rate=48000:duration=45',
                           '-c:a','aac','-c:v','mpeg4',video])
            source=media.probe(video,ffprobe,root); block=source['blocks'][0]
            def extract(i,trace=True):
                wav=root/f'{i}.wav'; clock={}
                frames=media.extract_block(ffmpeg,source,block,root/f'frames-{i}',{'backend':'cpu','adapter':None},
                                           audio_output=wav,**({'audio_clock':clock} if trace else {}))
                with wave.open(str(wav),'rb') as pcm: samples=pcm.readframes(pcm.getnframes())
                return [frame['pts'] for frame in frames],samples,clock
            baseline=extract(0,trace=False)
            with ThreadPoolExecutor(max_workers=3) as executor:
                for pts,samples,clock in executor.map(extract,range(1,4)):
                    self.assertEqual((pts,samples),baseline[:2])
                    self.assertEqual((clock['start_sample'],clock['sample_count']),(0,45*media.AUDIO_RATE))


if __name__=='__main__': unittest.main()
