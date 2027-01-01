"""Small raw-gray branch of the normal block extraction, with original integer PTS."""
from __future__ import annotations

import math
import re
from fractions import Fraction

from .store import dump


SAMPLE_VERSION = 'ffmpeg_select_10fps_alt_block_v1'
_LOG = re.compile(r'^\[showinfo@motion [^\]]+\] (.+)', re.MULTILINE)
_CLOCK = re.compile(r'config in time_base:\s*(\d+/\d+),')
_FRAME = re.compile(
    r'^n:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:\S+\s+'
    r'(?:duration:\s*(\d+)\s+duration_time:\S+\s+)?[^\r\n]*?\bfmt:gray\b'
    r'[^\r\n]*?\bs:(\d+)x(\d+)\b')


def plan(source, block):
    video = next((stream for stream in source.get('probe', {}).get('streams', ())
                  if stream.get('codec_type') == 'video'), {})
    try:
        origin = int(str(video.get('start_pts')))
        time_base = Fraction(video['time_base'])
        fps = Fraction(video['r_frame_rate'])
    except (TypeError, ValueError, KeyError, ZeroDivisionError) as error:
        raise ValueError('Motion requires a verified video stream clock') from error
    if time_base <= 0 or fps <= 0:
        raise ValueError('Motion requires a positive video stream clock and frame rate')
    first = origin + math.ceil(Fraction(str(block['start'])) / time_base)
    last = origin + math.ceil(Fraction(str(block['end'])) / time_base)
    step = max(1, fps // 10)
    jitter = min(step - 1, 1)
    fps_expr = f'({fps.numerator}/{fps.denominator})'
    phase = 'mod(selected_n-1,6)'
    offset = f'if(lt({phase},2),{jitter},if(lt({phase},4),-{jitter},0))'
    cadence = f'({step}+{offset})/{fps_expr}'
    tolerance = f'min(t-prev_t,{step}/{fps_expr})/2'
    # Select source-clock points before scaling and retain the presentation order and time base.
    select = (f"select='gte(pts,{first})*lt(pts,{last})*"
              f"if(isnan(prev_selected_t),1,gte(t-prev_selected_t+0.000000001,{cadence}-{tolerance}))',")
    transform = ("scale=w='if(gte(iw,ih),160,90)':h='if(gte(iw,ih),90,160)':flags=area,"
                 'format=gray,showinfo@motion=checksum=0')
    return select, transform, time_base, first, last


def write_inventory(path, log, motion_plan):
    _, _, expected_base, first, last = motion_plan
    clocks = set()
    samples = []
    canvas = None
    previous = first - 1
    for match in _LOG.finditer(log):
        line = match[1]
        clock = _CLOCK.match(line)
        if clock:
            try:
                clocks.add(Fraction(clock[1]))
            except (ValueError, ZeroDivisionError) as error:
                raise ValueError('Invalid decoded motion time base') from error
        if not line.startswith('n:'):
            continue
        frame = _FRAME.match(line)
        if not frame:
            raise ValueError('Missing integer PTS or gray frame metadata')
        index, pts, duration, width, height = frame.groups()
        point = int(pts)
        shape = (int(width), int(height))
        if (int(index) != len(samples) or point <= previous or point >= last
                or shape not in ((160, 90), (90, 160)) or canvas not in (None, shape)):
            raise ValueError('Invalid motion frame index, PTS, or canvas')
        canvas, previous = shape, point
        samples.append({'pts': pts, 'duration_ticks': duration if duration and int(duration) > 0 else None})
    if not samples or clocks != {expected_base} or path.stat().st_size != 14400 * len(samples):
        raise ValueError('Incomplete motion frame bytes or source time base mismatch')
    width, height = canvas
    dump(path.with_suffix('.json'), {'width': width, 'height': height,
                                     'time_base': f'{expected_base.numerator}/{expected_base.denominator}',
                                     'samples': samples})


def remove_artifacts(path, *, best_effort=False):
    # Remove the commit marker first so an interrupted cleanup cannot present stale bytes.
    for artifact in (path.with_suffix('.json'), path, path.with_suffix('.json.tmp')):
        try:
            artifact.unlink(missing_ok=True)
        except OSError:
            if not best_effort:
                raise
