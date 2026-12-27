"""Synthetic coverage for non-stream NDJSON and the legacy saved-sample repair."""
import json
from email import policy
from email.parser import BytesParser
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

import httpx

from test_fixed_workflow import invoke
from test_geography import itinerary
from test_reliability import PROTOCOL, Stream, wav_file
from vlog_index import asr, media, store


COMPLETE = {'text': '合成转写', 'segments': [], 'language': 'zh',
            'generation_tokens': 5, 'total_time': 0.1}
STREAM = [['message', json.dumps({'text': COMPLETE['text'], 'is_final': False})],
          ['message', '{"text":"","is_final":true}']]


class NonstreamResponse(unittest.TestCase):
    def test_nonstream_request_accepts_one_complete_ndjson_record_after_eof(self):
        for content_type in asr.NDJSON_TYPES:
            with self.subTest(content_type=content_type), tempfile.TemporaryDirectory() as td, \
                 patch.dict(os.environ, {'LOCALAPPDATA': td}):
                root = Path(td)
                wav = root/'sample.wav'; wav_file(wav, 0.1)
                body = json.dumps(COMPLETE, ensure_ascii=False).encode('utf-8')
                split = body.index('合'.encode('utf-8')) + 1
                incoming = Stream([body[:split], body[split:] + b'\r\n', b'\n'])

                def respond(request):
                    self.assertIn(b'name="stream"\r\n\r\nfalse\r\n', request.read())
                    return httpx.Response(200, headers={'content-type': content_type+'; charset=UTF-8'},
                                          stream=incoming)

                client = asr.ASRClient('http://asr.invalid', protocol=PROTOCOL)
                with httpx.Client(transport=httpx.MockTransport(respond)) as client.client:
                    result = client.transcribe(wav, root/'raw.json', stream=False)
                self.assertEqual(result['raw_final'], COMPLETE)
                self.assertEqual((result['transport'], result['content_type']), ('json', content_type))
                self.assertEqual((incoming.consumed, incoming.closed), (3, True))
                self.assertTrue(store.read(root/'raw.json')['complete'])
                self.assertEqual(store.read(client.gate)['status'], 'idle')

    def test_bad_nonstream_responses_and_aggregate_on_stream_keep_gate_closed(self):
        body = json.dumps(COMPLETE).encode()
        fixtures = [
            (200, b'', False), (200, b'\n', False), (200, body[:-1], False),
            (200, body + b'\n' + body + b'\n', False), (200, b'{"text":"partial"}\n', False),
            (200, b'{"text":"partial","is_final":false}\n', False),
            (200, json.dumps({**COMPLETE, 'is_final': False}).encode(), False),
            (200, b'{"text":"partial","is_final":true}\n', False),
            (200, json.dumps({**COMPLETE, 'segments': None}).encode(), False),
            (200, body.replace(b'zh', b'\xff', 1), False),
            (202, body, False), (206, body, False), (200, body + b'\n', True),
        ]
        for code, payload, stream in fixtures:
            with self.subTest(code=code, payload=payload, stream=stream), tempfile.TemporaryDirectory() as td, \
                 patch.dict(os.environ, {'LOCALAPPDATA': td}):
                root = Path(td)
                wav = root/'sample.wav'; wav_file(wav, 0.1)

                def respond(request):
                    return httpx.Response(code, headers={'content-type': 'application/x-ndjson'}, content=payload)

                client = asr.ASRClient('http://asr.invalid', protocol=PROTOCOL)
                with httpx.Client(transport=httpx.MockTransport(respond)) as client.client:
                    with self.assertRaises(asr.UnknownServerState):
                        client.transcribe(wav, root/'raw.json', stream=stream)
                    with self.assertRaisesRegex(asr.UnknownServerState, 'prior server task'):
                        client.transcribe(wav, root/'retry.json')
                self.assertEqual(store.read(client.gate)['status'], 'unknown')
                self.assertFalse(store.read(root/'raw.json')['complete'])
                self.assertFalse((root/'retry.json').exists())

    def test_http_disconnect_after_result_or_terminal_is_not_eof(self):
        class Disconnect(httpx.SyncByteStream):
            def __init__(self, payload): self.payload = payload
            def __iter__(self):
                yield self.payload
                raise httpx.ReadError('Synthetic disconnect before EOF')

        for stream, body in [(False, json.dumps(COMPLETE)), (True, STREAM[-1][1])]:
            with self.subTest(stream=stream), tempfile.TemporaryDirectory() as td, \
                 patch.dict(os.environ, {'LOCALAPPDATA': td}):
                root = Path(td)
                wav = root/'sample.wav'; wav_file(wav, 0.1)

                def respond(request):
                    return httpx.Response(200, headers={'content-type': 'application/x-ndjson'},
                                          stream=Disconnect(body.encode() + b'\n'))

                client = asr.ASRClient('http://asr.invalid', protocol=PROTOCOL)
                with httpx.Client(transport=httpx.MockTransport(respond)) as client.client:
                    with self.assertRaisesRegex(asr.UnknownServerState, 'before EOF'):
                        client.transcribe(wav, root/'raw.json', stream=stream)
                self.assertFalse(store.read(root/'raw.json')['complete'])
                self.assertEqual(store.read(client.gate)['status'], 'unknown')

    def test_json_acceptance_or_partial_status_is_not_completed_transcription(self):
        for code in (202, 206):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as td, \
                 patch.dict(os.environ, {'LOCALAPPDATA': td}):
                root = Path(td)
                wav = root/'sample.wav'; wav_file(wav, 0.1)
                client = asr.ASRClient('http://asr.invalid')
                transport = httpx.MockTransport(lambda request: httpx.Response(code, json={'text':'partial'}))
                with httpx.Client(transport=transport) as client.client:
                    with self.assertRaises(asr.UnknownServerState):
                        client.transcribe(wav, root/'raw.json', stream=False)
                self.assertEqual(store.read(client.gate)['status'], 'unknown')

    def test_equal_length_sources_send_their_own_wav(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {'LOCALAPPDATA': td}):
            root = Path(td)
            state, temp = root/'state', root/'temp'
            base = {'status':'ready', 'role':'camera', 'audio':True, 'duration':2}
            sources = [{**base, 'id':name, 'relative_path':name+'.mp4'} for name in ('first','second')]
            store.dump(state/'manifest.json', {'state_dir':str(state), 'temp_dir':str(temp),
                'sources':sources, 'transcription':{}, 'temporary_artifacts':[], 'itinerary':{'data':itinerary()},
                'config':{'asr_model':'mock/model', 'asr_service':'http://asr.invalid', 'ffmpeg':'unused'}})
            legacy = temp/'asr-verification'/'sample.wav'
            legacy.parent.mkdir(parents=True)
            wav_file(legacy, 2, value=99)
            sent = []
            extracted = []

            def extract(ffmpeg, source, start, end, wav):
                extracted.append(source['id'])
                wav_file(wav, end-start, value={'first':100,'second':200}[source['id']])

            def respond(request):
                if request.method == 'GET': return httpx.Response(200, json={'data':[{'id':'mock/model'}]})
                header = ('Content-Type: '+request.headers['content-type']+'\r\n\r\n').encode()
                form = BytesParser(policy=policy.default).parsebytes(header+request.read())
                upload = next(part for part in form.iter_parts() if part.get_filename())
                with wave.open(io.BytesIO(upload.get_payload(decode=True))) as data:
                    actual = int.from_bytes(data.readframes(1), 'little', signed=True)
                sent.append(actual)
                result = {**COMPLETE,'text':f'Synthetic sample {actual}'}
                return httpx.Response(200, headers={'content-type':'application/x-ndjson'},
                                      content=json.dumps(result)+'\n')

            transport = httpx.MockTransport(respond)
            real_client = httpx.Client
            with patch.object(httpx, 'Client', side_effect=lambda **kw: real_client(transport=transport)), \
                 patch.object(media, 'extract_audio', side_effect=extract):
                first = invoke('asr-json-sample', '--state', state, '--source-id', 'first')
                second = invoke('asr-json-sample', '--state', state, '--source-id', 'second')
            self.assertEqual(sent, [100, 200])
            self.assertEqual(extracted, ['first', 'second'])
            self.assertEqual(len({str(legacy), first['wav'], second['wav']}), 3)
            store.dump(root/'protocol.json', PROTOCOL)
            invoke('adopt-json-sample', '--state', state, '--protocol', root/'protocol.json',
                   '--reason', 'Synthetic protocol verification')
            saved=store.read(state/'manifest.json')['transcription']['second']['segments']
            self.assertEqual(saved[0]['text'], 'Synthetic sample 200')


class SavedSampleRecovery(unittest.TestCase):
    def fixture(self, root):
        state, temp = root/'state', root/'temp'
        source = {'id': 'camera', 'status': 'ready', 'relative_path': 'camera.mp4',
                  'role': 'camera', 'audio': True, 'duration': 2}
        chunk = asr.audio_plan(source)['chunks'][0]
        discover_key = asr.chunk_key('camera', chunk, 'mock/model', None)
        stream_wav = temp/'audio'/'camera'/(discover_key+'.wav')
        stream_raw = stream_wav.with_suffix('.stream.json')
        nonstream_wav = temp/'asr-verification'/'sample.wav'
        nonstream_wav.parent.mkdir(parents=True)
        wav_file(nonstream_wav, 2, value=50)
        manifest = {'state_dir':str(state), 'temp_dir':str(temp), 'transcription':{},
                    'sources':[source, {**source, 'id':'other', 'relative_path':'other.mp4'}],
                    'temporary_artifacts':list(map(str, (nonstream_wav, stream_wav, stream_raw))),
                    'config':{'asr_model':'mock/model', 'asr_service':'http://asr.invalid'}}
        store.dump(state/'manifest.json', manifest)
        raw = state/'asr-json-sample.json'
        record = {'events':[['message', json.dumps(COMPLETE)]], 'complete':False,
                  'error':asr.MISSING_STREAM_FINAL}
        store.dump(raw, record)
        stream_wav.parent.mkdir(parents=True)
        wav_file(stream_wav, 2, value=50)
        self.record_stream(state, stream_raw, discover_key, STREAM)
        store.dump(root/'protocol.json', PROTOCOL)
        return manifest, raw, discover_key, stream_raw, chunk

    def record_stream(self, state, raw_path, key, events):
        content_type = 'application/x-ndjson'
        store.dump(raw_path, {'events':events, 'content_type':content_type, 'complete':False, 'seconds':0.1})
        cache = store.State(state)
        try:
            cache.put(key, 'asr', 'protocol_pending', {'discovery':True, 'events':events,
                      'content_type':content_type, 'raw_output':str(raw_path)})
        finally: cache.close()

    def adopt(self, root, digest, source='camera'):
        return invoke('adopt-json-sample', '--state', root/'state', '--source-id', source,
                      '--protocol', root/'protocol.json', '--reason', 'Synthetic terminal and source proof',
                      '--recover-raw-sha256', digest)

    def test_recovery_keeps_raw_evidence_and_reuses_existing_cache_identity(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {'LOCALAPPDATA': td}):
            root = Path(td)
            manifest, raw, discovery_key, stream_raw, chunk = self.fixture(root)
            state = root/'state'
            gate_client = asr.ASRClient(manifest['config']['asr_service'])
            store.dump(gate_client.gate, {'status':'idle', 'recovery_evidence':'Synthetic acknowledgment'})
            gate = gate_client.gate.read_bytes()
            gate_client.client.close()
            saved_hash, stream_hash = store.file_hash(raw), store.file_hash(stream_raw)
            with patch.object(httpx, 'Client', side_effect=AssertionError('Recovery contacted ASR')), \
                 patch.object(media, 'extract_audio', side_effect=AssertionError('Recovery extracted audio')):
                first = self.adopt(root, saved_hash)
                second = self.adopt(root, saved_hash)
            expected_key = asr.chunk_key('camera', chunk, 'mock/model', PROTOCOL)
            self.assertEqual(first, {'adopted':expected_key, 'asr_requests':0})
            self.assertEqual(first, second)
            completed = store.read(state/'manifest.json')
            sample = completed['asr_json_sample']
            self.assertTrue(sample['complete'])
            self.assertEqual(sample['recovery_evidence']['raw_sha256'], saved_hash)
            self.assertEqual(sample['recovery_evidence']['stream_sha256'], stream_hash)
            self.assertNotIn('service', sample)
            self.assertEqual(sample['recovery_evidence']['configured_service'], manifest['config']['asr_service'])
            self.assertEqual(len(completed['transcription']['camera']['segments']), 1)
            self.assertEqual((store.file_hash(raw), store.file_hash(stream_raw)), (saved_hash, stream_hash))
            self.assertEqual(gate_client.gate.read_bytes(), gate)
            cache = store.State(state)
            try:
                self.assertEqual(cache.get(discovery_key)['status'], 'protocol_pending')
                self.assertEqual(cache.get(expected_key)['payload']['text'], COMPLETE['text'])
            finally: cache.close()

    def test_recovery_rejects_later_wavs_with_identical_text_and_upload_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            manifest, raw, discovery_key, stream_raw, chunk = self.fixture(root)
            original_hash = store.file_hash(raw)
            # A later non-stream request replaced the shared WAV, then returned
            # HTTP 404 before rewriting the original failing response.
            sample_wav, stream_wav = map(Path, manifest['temporary_artifacts'][:2])
            for wav in (sample_wav, stream_wav): wav_file(wav, 2, value=200)
            self.assertEqual(store.file_hash(sample_wav), store.file_hash(stream_wav))
            self.record_stream(root/'state', stream_raw, discovery_key, STREAM)
            with self.assertRaisesRegex(ValueError, 'original request order'):
                self.adopt(root, original_hash)
            self.assertEqual(store.file_hash(raw), original_hash)
            self.assertEqual(store.read(root/'state'/'manifest.json'), manifest)

    def test_recovery_rejects_mismatched_missing_or_incomplete_proof(self):
        cases = ['sha256', 'source', 'model', 'chunk', 'wav', 'unregistered', 'sidecar-eof',
                 'sidecar-mismatch', 'terminal', 'protocol', 'text-mismatch', 'empty-sample', 'delta']
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                manifest, raw, discovery_key, stream_raw, chunk = self.fixture(root)
                state = root/'state'
                if case == 'model': manifest['config']['asr_model'] = 'mock/other'
                if case == 'chunk': manifest['sources'][0]['duration'] = 3
                if case == 'wav': wav_file(Path(manifest['temporary_artifacts'][0]), 2, value=51)
                if case == 'unregistered': manifest['temporary_artifacts'].pop()
                if case in ('model', 'chunk', 'unregistered'): store.dump(state/'manifest.json', manifest)
                if case in ('sidecar-eof', 'sidecar-mismatch'):
                    sidecar = store.read(stream_raw)
                    if case == 'sidecar-eof': sidecar.pop('seconds')
                    else: sidecar['events'] = STREAM[:1]
                    store.dump(stream_raw, sidecar)
                if case == 'terminal': self.record_stream(state, stream_raw, discovery_key, STREAM[:1])
                if case == 'protocol': store.dump(root/'protocol.json', {**PROTOCOL, 'terminal_field':'other'})
                raw_record = store.read(raw)
                if case == 'text-mismatch': raw_record['events'][0][1] = json.dumps({**COMPLETE, 'text':'different'})
                if case == 'empty-sample': raw_record['events'] = []
                if case == 'delta': raw_record['events'] = STREAM[:1]
                if case in ('text-mismatch', 'empty-sample', 'delta'):
                    original = raw.stat()
                    store.dump(raw, raw_record)
                    os.utime(raw, ns=(original.st_atime_ns, original.st_mtime_ns))
                checksum = '0' * 64 if case == 'sha256' else store.file_hash(raw)
                with patch.object(httpx, 'Client', side_effect=AssertionError('Recovery contacted ASR')), \
                     self.assertRaises((ValueError, asr.UnknownServerState)):
                    self.adopt(root, checksum, source='other' if case == 'source' else 'camera')
                self.assertEqual(store.read(state/'manifest.json'), manifest)
                cache = store.State(state)
                try: self.assertIsNone(cache.get(asr.chunk_key('camera', chunk, 'mock/model', PROTOCOL)))
                finally: cache.close()
