import hashlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from vlog_index import highlight_markers


def box(kind, data):
    return struct.pack('>I4s', 8 + len(data), kind) + data


def highlight_box(*milliseconds):
    entries = b''.join(struct.pack('<xI', value) for value in milliseconds)
    return box(b'free', b'data' + struct.pack('>I', 13 + len(entries)) + b'hglg' + bytes(5) + entries)


def fingerprint(path):
    info = path.stat()
    return {'path': str(path), 'size': info.st_size, 'mtime_ns': info.st_mtime_ns}


def sony_xml(capture='29.97p', playback='29.97p', recording='normal'):
    def packet(name, frame):
        label = name.encode('ascii')
        tagged = (bytes([len(label)]) + label).hex()
        return (f'<KlvPacket key="{highlight_markers._SONY_ESSENCE_KEY}" frameCount="{frame}" '
                f'lengthValue="{tagged}" status="spot"/>')

    return (f'<NonRealTimeMeta xmlns="urn:schemas-professionalDisc:nonRealTimeMeta:ver.2.20">'
            f'<VideoFormat><VideoFrame captureFps="{capture}" formatFps="{playback}"/></VideoFormat>'
            f'<Device manufacturer="Sony" modelName="ILCE-7CR"/><RecordingMode type="{recording}"/>'
            f'<KlvPacketTable>{packet("_RecStart", 0)}{packet("_ShotMark1", 30)}'
            f'{packet("_ShotMark2", 60)}{packet("_RecEnd", 299)}</KlvPacketTable></NonRealTimeMeta>').encode()


class HighlightMarkersTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'camera.mp4'
        self.ftyp = box(b'ftyp', b'mp42\x00\x00\x00\x00mp42isom')

    def source(self, dji=True):
        video = {'codec_type': 'video', 'time_base': '1/30000', 'start_pts': 120000,
                 'duration_ts': 300300, 'nb_frames': '300', 'avg_frame_rate': '30000/1001',
                 'r_frame_rate': '30000/1001'}
        tag = {'codec_type': 'data', 'codec_tag_string': 'djmd'}
        return {'id': 'registered-camera', 'status': 'ready', 'audio': True, 'duration': 10.01,
                **fingerprint(self.path), 'probe': {'streams': [video, tag] if dji else [video],
                                                   'format': {'start_time': '4.000000'}},
                'metadata': {} if dji else {'device_model': 'ILCE-7CR'}, 'sidecars': []}

    def register_xml(self, source, data):
        sidecar = self.path.with_name(self.path.stem + 'M01.XML')
        sidecar.write_bytes(data)
        source['sidecars'] = [{**fingerprint(sidecar), 'sha256': hashlib.sha256(data).hexdigest()}]
        return sidecar

    def test_reads_clip_relative_milliseconds_and_skips_media_payload(self):
        with self.path.open('wb') as stream:
            stream.write(self.ftyp)
            media_size = 370 * 1024 * 1024
            stream.write(struct.pack('>I4sQ', 1, b'mdat', media_size))
            stream.seek(len(self.ftyp) + media_size)
            stream.write(highlight_box(7876, 0, 3478, 3478))
        markers = highlight_markers.detect(self.source())
        self.assertEqual([item['time'] for item in markers], [0, 3.478, 7.876])
        self.assertEqual(markers[1], {'source_id': 'registered-camera', 'time': 3.478, 'kind': 'dji_highlight',
                                      'origin': 'dji_hglg', 'raw_value': 3478, 'raw_unit': 'milliseconds',
                                      'video_start_pts': '120000', 'video_time_base': '1/30000'})

    def test_rejects_ambiguous_dji_candidates_and_invalid_source_clock(self):
        for payload in (highlight_box(3478) + highlight_box(7876), box(b'mdat', highlight_box(3478)),
                        highlight_box(11000), highlight_box(), self.ftyp * 32 + highlight_box(3478),
                        highlight_box(3478)[:-1]):
            with self.subTest(payload=payload[:48]):
                self.path.write_bytes(self.ftyp + payload)
                self.assertEqual(highlight_markers.detect(self.source()), [])
        self.path.write_bytes(self.ftyp + highlight_box(3478))
        shifted = self.source()
        shifted['probe']['format']['start_time'] = '3.500000'
        self.assertEqual(highlight_markers.detect(shifted), [])
        stale = self.source()
        stale['size'] -= 1
        self.assertEqual(highlight_markers.detect(stale), [])

    def test_ordinary_or_silent_inputs_never_open_media(self):
        self.path.write_bytes(self.ftyp + highlight_box(3478))
        ordinary = self.source()
        ordinary['probe']['streams'].pop()
        ordinary['path'] = str(self.path.with_name('DJI_OA5P.mp4'))
        silent = {**self.source(), 'audio': False}
        with patch.object(Path, 'open', side_effect=AssertionError('Unexpected media read')):
            self.assertEqual(highlight_markers.detect(ordinary), [])
            self.assertEqual(highlight_markers.detect(silent), [])

    def test_sony_uses_registered_xml_and_verified_ntsc_rate(self):
        self.path.write_bytes(self.ftyp)
        source = self.source(dji=False)
        data = sony_xml()
        self.path.with_suffix('.xml').write_bytes(data)
        self.assertEqual(highlight_markers.detect(source), [])
        self.register_xml(source, data)
        markers = highlight_markers.detect(source)
        self.assertEqual([(item['kind'], item['raw_value'], item['time']) for item in markers],
                         [('sony_shot_mark_1', 30, 1.001), ('sony_shot_mark_2', 60, 2.002)])
        self.assertEqual(markers[0]['origin'], 'sony_nrt_klv')
        self.assertEqual(markers[0]['frame_rate'], '30000/1001')
        self.assertEqual(markers[0]['sidecar_sha256'], hashlib.sha256(data).hexdigest())
        self.assertEqual(markers[0]['video_start_pts'], '120000')

    def test_sony_rejects_sidecar_conflicts_and_unverified_video_rate(self):
        self.path.write_bytes(self.ftyp)
        source = self.source(dji=False)
        self.register_xml(source, sony_xml(capture='59.94p'))
        self.assertEqual(highlight_markers.detect(source), [])
        self.register_xml(source, sony_xml(recording='slowQuick'))
        self.assertEqual(highlight_markers.detect(source), [])
        data = sony_xml()
        self.register_xml(source, data)
        source['probe']['streams'][0]['duration_ts'] += 1
        self.assertEqual(highlight_markers.detect(source), [])
        source['probe']['streams'][0]['duration_ts'] -= 1
        ambiguous = {**source, 'sidecars': source['sidecars'] * 2}
        self.assertEqual(highlight_markers.detect(ambiguous), [])
        source['sidecars'][0]['sha256'] = '0' * 64
        self.assertEqual(highlight_markers.detect(source), [])
