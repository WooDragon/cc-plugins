import json
import tempfile
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from vlog_index import analysis, asr, store


class ContractRegressions(unittest.TestCase):
    def test_legacy_prompt_change_preserves_existing_package(self):
        from test_concurrency import fixture, invoke
        for status in ('success','waiting_ai'):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as td:
                root=Path(td); m,state,_=fixture(root,count=1,slots=1)
                m['config'].update(prompt_version='5',visual_package_mode='legacy')
                m['frames']=[{'id':'s-b000-f000','source_id':'s','time':0,'path':str(root/'syn.jpg')}]
                store.dump(state/'manifest.json',m)
                invoke('packages','--state',state)
                m=store.read(state/'manifest.json'); old=m['packages'][0]['id']; m['packages'][0]['status']=status
                store.dump(state/'manifest.json',m)
                self.assertEqual(invoke('packages','--state',state),[])
                self.assertEqual([(p['id'],p['status']) for p in store.read(state/'manifest.json')['packages']],[(old,status)])

    def test_initial_schema_describes_dynamic_and_excludes_video(self):
        schema = analysis.initial_result_schema()
        self.assertNotIn('video_interval', schema['$defs']['Evidence']['properties']['precision']['enum'])
        self.assertIn('video_interval', analysis.DailyResult.model_json_schema()['$defs']['Evidence']['properties']['precision']['enum'])
        request = schema['properties']['supplemental_requests']['items']
        self.assertTrue({'purpose', 'question', 'reason', 'evidence_ids'} <= set(request['properties']))
        self.assertIn('question', request['allOf'][0]['then']['required'])

    def test_http_response_content_type_and_terminal_gate(self):
        cases = [
            ('application/json', b'{"text":"complete"}', None, True),
            ('application/x-ndjson', b'{"text":"partial"}\n', None, False),
            ('application/x-ndjson', b'{"type":"final","text":"complete"}\n', {'final_event':'final'}, True),
            ('application/x-ndjson', b'{"text":"partial"}\n{"text":"more"}\n', None, False),
            ('application/x-ndjson', b'{bad\n', None, False),
            ('application/json', b'{bad', None, False),
            ('application/json', b'[]', None, False),
            ('application/json', b'\xff', None, False),
            ('application/x-ndjson', b'{"type":"final","text":null}', {'final_event':'final'}, False),
            ('application/x-ndjson', b'{"type":"final","text":4}', {'final_event':'final'}, False),
            ('application/x-ndjson', b'{"type":"final","text":"incomplete"}\n{"type":"delta","text":"more"}', {'final_event':'final'}, False),
            ('application/x-ndjson', b'{"type":"final","text":"complete"}\n[DONE]', {'final_event':'final','done_sentinel':True}, True),
        ]
        for content_type, body, protocol, valid in cases:
            with self.subTest(content_type=content_type, body=body), tempfile.TemporaryDirectory() as td:
                root = Path(td); wav = root / 'test.wav'; wav.write_bytes(b'synthetic')
                class Handler(BaseHTTPRequestHandler):
                    def do_POST(self):
                        self.rfile.read(int(self.headers['Content-Length']))
                        self.send_response(200)
                        self.send_header('Content-Type', content_type)
                        self.send_header('Content-Length', str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    def log_message(self, *args): pass
                server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
                thread = Thread(target=server.serve_forever, daemon=True); thread.start()
                self.addCleanup(thread.join)
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                with patch.object(asr, 'host_data_root', return_value=root), patch.object(store, 'host_data_root', return_value=root):
                    client = asr.ASRClient(f'http://127.0.0.1:{server.server_port}', protocol=protocol)
                    stream_request = content_type != 'application/json'
                    if valid:
                        result = client.transcribe(wav, root/'raw.json', stream=stream_request)
                        self.assertEqual(result['text'], 'complete')
                        self.assertEqual(json.loads(client.gate.read_text())['status'], 'idle')
                    else:
                        with self.assertRaises(asr.UnknownServerState):
                            client.transcribe(wav, root/'raw.json', stream=stream_request)
                        self.assertEqual(json.loads(client.gate.read_text())['status'], 'unknown')
                        self.assertFalse(json.loads((root/'raw.json').read_text())['complete'])
