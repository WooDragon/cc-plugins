import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from vlog_index.media import _balanced_select_sum, extract_block


class BalancedSelectTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg required')
    def test_long_predicate_matches_independent_small_predicates(self):
        terms = [f'eq(n,{n})' for n in range(220)]

        def render(expression):
            result = subprocess.run([
                'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                'testsrc=duration=8:size=32x32:rate=30', '-vf',
                f"select='{expression}'", '-fps_mode', 'passthrough',
                '-f', 'framemd5', '-'], check=True, capture_output=True, text=True)
            return [line for line in result.stdout.splitlines() if not line.startswith('#')]

        actual = render(_balanced_select_sum(terms))
        expected = sum((render('+'.join(terms[n:n+20])) for n in range(0, len(terms), 20)), [])
        self.assertEqual(len(actual), 220)
        self.assertEqual(actual, expected)

    def test_empty_predicate_selects_nothing(self):
        self.assertEqual(_balanced_select_sum([]), '0')

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg required')
    def test_rounded_first_point_matches_arithmetic_interval_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'source.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'testsrc=duration=2:size=32x32:rate=30', '-c:v',
                            'mpeg4', str(src)], check=True, capture_output=True)
            source = {'id': 'test', 'path': str(src), 'fps': 30, 'start_pts': 0}
            block = {'index': 0, 'start': 0.10000000000000002, 'end': 1.8,
                     'samples': [0.1, 0.6, 1.1, 1.6]}
            frames = extract_block('ffmpeg', source, block, Path(tmp) / 'frames',
                                   {'backend': 'cpu'})
            self.assertEqual([f['planned_time'] for f in frames], block['samples'])
            self.assertEqual(len({f['pts'] for f in frames}), 4)
