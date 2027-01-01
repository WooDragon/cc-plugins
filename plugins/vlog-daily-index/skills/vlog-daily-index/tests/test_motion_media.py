"""Source-clock motion samples share the regular video and audio extraction."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from vlog_index import media


FFMPEG = os.environ.get('VLOG_TEST_FFMPEG') or shutil.which('ffmpeg')
FFPROBE = os.environ.get('VLOG_TEST_FFPROBE') or shutil.which('ffprobe')
CPU = {'backend': 'cpu'}


@unittest.skipUnless(FFMPEG and FFPROBE, 'Media tools required for synthetic extraction')
class MotionBranchTests(unittest.TestCase):
    def test_combined_extraction_preserves_jpeg_and_wave_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / 'source.mp4'
            media.command([FFMPEG, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=160x90:r=30:d=3',
                           '-f', 'lavfi', '-i', 'sine=frequency=233:sample_rate=48000:duration=3',
                           '-c:v', 'mpeg4', '-c:a', 'aac', path])
            source = media.probe(path, FFPROBE, root)
            block = source['blocks'][0]
            raw = root / 'motion.gray'
            status = {}
            first = media.extract_block(FFMPEG, source, block, root / 'baseline', CPU,
                                        audio_output=root / 'baseline.wav', select_before_download=True)
            with patch.object(media, 'command', wraps=media.command) as command:
                second = media.extract_block(FFMPEG, source, block, root / 'combined', CPU,
                                             audio_output=root / 'combined.wav',
                                             select_before_download=True, motion_output=raw, motion_status=status)
            self.assertEqual(command.call_count, 1)
            self.assertTrue(status['complete'])
            self.assertEqual([row['pts'] for row in first], [row['pts'] for row in second])
            self.assertEqual([Path(row['path']).read_bytes() for row in first],
                             [Path(row['path']).read_bytes() for row in second])
            self.assertEqual((root / 'baseline.wav').read_bytes(), (root / 'combined.wav').read_bytes())
            inventory = json.loads(raw.with_suffix('.json').read_text())
            seconds = [int(row['pts']) * Fraction(inventory['time_base']) for row in inventory['samples']]
            self.assertEqual([round((b - a) * 30) for a, b in zip(seconds, seconds[1:7])],
                             [4, 4, 2, 2, 3, 3])
            self.assertEqual(raw.stat().st_size, 14400 * len(seconds))

            marker = raw.with_suffix('.json')
            unlink = Path.unlink

            def deny_motion_cleanup(path, *args, **kwargs):
                if path in (raw, marker):
                    raise PermissionError('Synthetic motion cleanup permission failure')
                return unlink(path, *args, **kwargs)

            with patch.object(Path, 'unlink', deny_motion_cleanup):
                denied = media.extract_block(FFMPEG, source, block, root / 'denied', CPU,
                                             audio_output=root / 'denied.wav',
                                             motion_output=raw, motion_status=status)
            self.assertEqual([row['pts'] for row in first], [row['pts'] for row in denied])
            self.assertEqual((root / 'baseline.wav').read_bytes(), (root / 'denied.wav').read_bytes())
            self.assertFalse(status['complete'])
            self.assertTrue(marker.is_file())

            recovered_dir = root / 'recovered'
            extra_frame = recovered_dir / '9999.jpg'
            run = media.command

            def run_with_extra_frame(argv):
                result = run(argv)
                if '-filter_complex' in argv:
                    extra_frame.write_bytes(b'incomplete')
                return result

            with patch.object(media, 'command', side_effect=run_with_extra_frame):
                recovered = media.extract_block(FFMPEG, source, block, recovered_dir, CPU,
                                                audio_output=root / 'recovered.wav', motion_output=raw)
            self.assertEqual([row['pts'] for row in first], [row['pts'] for row in recovered])
            self.assertEqual((root / 'baseline.wav').read_bytes(), (root / 'recovered.wav').read_bytes())
            self.assertFalse(extra_frame.exists())
            self.assertFalse(raw.exists())
            self.assertFalse(raw.with_suffix('.json').exists())

    def test_adjacent_vfr_blocks_keep_original_nonzero_pts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / 'portrait.mp4'
            media.command([FFMPEG, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=90x160:r=30:d=4',
                           '-vf', "select='not(eq(mod(n,5),2))'", '-fps_mode', 'passthrough',
                           '-c:v', 'mpeg4', '-output_ts_offset', '7', path])
            source = media.probe(path, FFPROBE, root)
            stream = source['probe']['streams'][0]
            self.assertEqual(float(stream['start_time']), 7)
            frames = json.loads(media.command([FFPROBE, '-v', 'error', '-select_streams', 'v:0',
                                '-show_frames', '-show_entries', 'frame=pts', '-of', 'json', path]).stdout)
            actual = {int(row['pts']) for row in frames['frames']}
            observed = []
            for index, (start, end) in enumerate(((0, 1.13), (1.13, 2.65))):
                block = {'index': index, 'start': start, 'end': end, 'samples': [start]}
                raw = root / f'block-{index}.gray'
                media.extract_block(FFMPEG, source, block, root / f'frames-{index}', CPU, motion_output=raw)
                inventory = json.loads(raw.with_suffix('.json').read_text())
                self.assertEqual((inventory['width'], inventory['height']), (90, 160))
                self.assertEqual(inventory['time_base'], stream['time_base'])
                pts = [int(row['pts']) for row in inventory['samples']]
                self.assertEqual(raw.stat().st_size, 14400 * len(pts))
                self.assertTrue(set(pts) <= actual)
                base = Fraction(inventory['time_base'])
                origin = int(stream['start_pts'])
                lo, hi = Fraction(str(start)), Fraction(str(end))
                self.assertTrue(all(lo <= (point - origin) * base < hi for point in pts))
                observed.extend(pts)
            self.assertEqual(observed, sorted(set(observed)))
