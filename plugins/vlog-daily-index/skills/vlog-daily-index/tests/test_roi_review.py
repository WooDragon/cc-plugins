"""Isolated registered-frame tests with synthetic source pixels and clocks."""
import copy
from fractions import Fraction
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from vlog_index import media, roi_review, store


class RoiValidation(unittest.TestCase):
    def test_invalid_rectangles_are_never_clipped_or_resized(self):
        display = {'width': 2160, 'height': 3840}
        for box in (
            ['0.8', '0', '0.200000000000000000001', '0.1'],
            ['-0.1', '0', '0.2', '0.1'], ['0', '0', '0', '0.1'],
            ['NaN', '0', '.1', '.1'], ['0', '0', '.5', '.5'],
        ):
            with self.subTest(box=box), self.assertRaises(ValueError):
                roi_review._rectangle(box, display)
        self.assertEqual(
            roi_review._rectangle(['.99', '.99', '.01', '.01'], display)[1],
            [2138, 3801, 22, 39],
        )

    def test_decoded_neighbor_inside_legacy_time_rounding_is_ambiguous(self):
        log = '\n'.join([
            '[Parsed_showinfo_0 @ x] config in time_base: 1/30000',
            '[Parsed_showinfo_0 @ x] n: 0 pts: 30000000 pts_time:1000 sar:1/1 s:64x48',
            '[Parsed_showinfo_0 @ x] n: 1 pts: 30000001 pts_time:1000.000033 sar:1/1 s:64x48',
        ])
        with patch.object(media, 'command', return_value=SimpleNamespace(stderr=log)):
            with self.assertRaisesRegex(ValueError, 'unique registered PTS'):
                roi_review._decode(
                    'ffmpeg', Path('synthetic.mp4'), Path('temp'),
                    {'width': 64, 'height': 48}, [0, 0, 32, 24],
                    {}, (Fraction(1, 30000), 30000000, .005, 999.5), 1000,
                )


class RealRoiReview(unittest.TestCase):
    def setUp(self):
        self.ffmpeg = os.environ.get('VLOG_TEST_FFMPEG')
        self.ffprobe = os.environ.get('VLOG_TEST_FFPROBE')
        if not self.ffmpeg or not self.ffprobe:
            self.skipTest('Explicit FFmpeg/ffprobe required')
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.originals = self.root / 'original'
        self.originals.mkdir()
        encoded = self.root / 'coded.mp4'
        self.ff('-f', 'lavfi', '-i', 'testsrc2=size=1100x660:rate=10:duration=1.3',
                '-vf', r'select=not(mod(n\,3))+eq(n\,4)', '-fps_mode', 'vfr',
                '-c:v', 'libx264', '-preset', 'ultrafast', '-an', encoded)
        self.path = self.originals / '20270101_OA5P_DLOGM.mp4'
        self.ff('-display_rotation', '-90', '-i', encoded, '-c:v', 'copy',
                '-output_ts_offset', '7.125', self.path)
        self.source = media.probe(self.path, self.ffprobe, self.originals)
        self.source_hash = store.file_hash(self.path)
        self.lut = self.root / 'synthetic.cube'
        # Invert the red channel; preserve the other two channels.
        self.lut.write_text(
            'LUT_3D_SIZE 2\n1 0 0\n0 0 0\n1 1 0\n0 1 0\n1 0 1\n0 0 1\n1 1 1\n0 1 1\n',
            encoding='ascii',
        )
        self.preview = media.preview_spec(self.source, {'OA5P:DLOGM': str(self.lut)})
        self.assertTrue(self.preview['applied'])
        temp = self.root / 'temp' / 'synthetic'
        self.frames = media.extract_block(
            self.ffmpeg, self.source, {'start': 0, 'end': 1, 'samples': [.4], 'index': 0},
            temp / 'coarse', {'backend': 'cpu'}, preview=self.preview,
        )
        self.frame = self.frames[0]
        self.assertAlmostEqual(self.source['start_pts'], 7.125)
        self.assertAlmostEqual(self.frame['time'], .4)
        self.manifest = {
            'run_id': 'synthetic', 'frames': self.frames, 'sources': [self.source],
            'temp_dir': str(temp), 'packages': [],
            'revision': 3, 'status': 'complete', 'published_verified': True,
            'root_final_review': {'approved': True},
            'config': {'ffmpeg': self.ffmpeg, 'source_root': str(self.originals)},
        }
        self.coordinates = ['.105', '.211', '.166', '.118']

    def ff(self, *args):
        subprocess.run(
            [self.ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-n', *map(str, args)],
            check=True, capture_output=True, timeout=30,
        )

    def retrieve(self, coordinates=None, frame_id=None):
        return roi_review.retrieve(
            self.manifest, frame_id or self.frame['id'], coordinates or self.coordinates,
            'ROOT', 'Inspect synthetic detail in the sampled portrait frame',
        )

    def test_vfr_rotated_offset_lut_crop_matches_native_pixels_including_odd_edges(self):
        before = copy.deepcopy(self.manifest)
        result = self.retrieve()
        record = result['roi_review']
        binding = record['binding']
        self.assertEqual(binding['display'], {'width': 660, 'height': 1100, 'rotation': -90})
        self.assertEqual(binding['roi_pixels'], [69, 232, 110, 130])
        self.assertAlmostEqual(binding['registered_pts'], 7.525)
        self.assertEqual(binding['preview']['lut_sha256'], store.file_hash(self.lut))
        self.assertIn('source_identity_sha256', binding)
        self.assertIsNone(binding['registered_frame_sha256'])
        self.assertEqual(record['thumbnail']['readback_sha256'], store.file_hash(self.frame['path']))
        self.assertEqual(record['thumbnail']['status'], 'readback_of_unfrozen_thumbnail')
        self.assertEqual(store.file_hash(record['path']), record['sha256'])

        # Independently index the third decoded VFR frame, explicitly transpose
        # the coded raster, and crop the resulting full-size PNG with Pillow.
        full = self.root / 'reference.png'
        filters = rf'select=eq(n\,2),transpose=clock,{self.preview["filter"]},format=rgb24'
        self.ff('-noautorotate', '-i', self.path, '-vf', filters,
                '-frames:v', '1', '-c:v', 'png', '-update', '1', full)
        with Image.open(full) as native, Image.open(record['path']) as crop:
            self.assertEqual(native.size, (660, 1100))
            self.assertEqual(crop.size, (110, 130))
            self.assertEqual(crop.tobytes(), native.crop((69, 232, 179, 362)).tobytes())
        self.assertEqual(store.file_hash(self.path), self.source_hash)
        self.assertEqual({k: self.manifest[k] for k in before}, before)
        with patch.object(media, 'command', side_effect=AssertionError('Identical ROI must be reused')):
            self.assertTrue(self.retrieve(['.1050', '.211', '.166', '.118'])['reused'])
        self.assertEqual(store.cleanup_registered(self.manifest['temp_dir'], self.manifest), [record['path']])
        self.assertIsNotNone(self.retrieve()['roi_review'])
        self.assertEqual(self.manifest['roi_reviews'], [record])

    def test_between_vfr_frames_returns_no_derived_evidence(self):
        self.frame['pts'] += .01
        self.frame['time'] += .01
        with self.assertRaisesRegex(ValueError, 'unique registered PTS'):
            self.retrieve()
        self.assertNotIn('roi_reviews', self.manifest)
        self.assertNotIn('temporary_artifacts', self.manifest)
        self.assertFalse(list(Path(self.manifest['temp_dir']).rglob('*.png')))

    def test_source_lut_geometry_and_existing_crop_are_checked_before_decode(self):
        record = self.retrieve()['roi_review']
        video = self.source['probe']['streams'][0]
        with patch.object(media, 'command', side_effect=AssertionError('Invalid ROI must not decode')):
            with self.assertRaisesRegex(ValueError, 'uniquely registered frame'):
                self.retrieve(frame_id='arbitrary-frame')
            video['sample_aspect_ratio'] = '2:1'
            with self.assertRaisesRegex(ValueError, 'square-pixel'):
                self.retrieve()
            video['sample_aspect_ratio'] = '1:1'
            Path(record['path']).write_bytes(b'changed inspection image')
            with self.assertRaisesRegex(ValueError, 'ROI image changed'):
                self.retrieve()
            self.lut.write_text('changed LUT', encoding='ascii')
            with self.assertRaisesRegex(ValueError, 'Original frame LUT'):
                self.retrieve()
            self.path.write_bytes(b'changed source')
            with self.assertRaisesRegex(ValueError, 'changed since registration'):
                self.retrieve()

    def test_outputs_refuse_temp_links_and_different_existing_bytes(self):
        temp = Path(self.manifest['temp_dir'])
        directory = temp / 'roi-review'
        try:
            directory.symlink_to(self.originals, target_is_directory=True)
        except OSError:
            self.skipTest('Local directory symlinks unavailable')
        with patch.object(media, 'command', side_effect=AssertionError('Unsafe temp must not decode')):
            with self.assertRaisesRegex(ValueError, 'link or junction'):
                self.retrieve()
        directory.unlink()
        clean = copy.deepcopy(self.manifest)
        record = self.retrieve()['roi_review']
        Path(record['path']).write_bytes(b'different bytes at a preexisting path')
        self.manifest = clean
        with self.assertRaisesRegex(ValueError, 'Refusing to overwrite'):
            self.retrieve()
        self.assertEqual(Path(record['path']).read_bytes(), b'different bytes at a preexisting path')
        self.assertNotIn('roi_reviews', self.manifest)

    def test_frozen_thumbnail_hash_is_bound_when_registered(self):
        thumbnail = Path(self.frame['path'])
        self.frame['sha256'] = store.file_hash(thumbnail)
        record = self.retrieve()['roi_review']
        self.assertEqual(record['binding']['registered_frame_sha256'], self.frame['sha256'])
        self.assertEqual(record['thumbnail']['status'], 'verified_registered_hash')
        thumbnail.write_bytes(b'changed registered thumbnail')
        with patch.object(media, 'command', side_effect=AssertionError('Changed thumbnail must not decode')):
            with self.assertRaisesRegex(ValueError, 'thumbnail bytes changed'):
                self.retrieve()
        thumbnail.unlink()
        self.assertTrue(self.retrieve()['reused'])


if __name__ == '__main__':
    unittest.main()
