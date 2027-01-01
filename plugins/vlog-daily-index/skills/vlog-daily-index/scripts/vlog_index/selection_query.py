"""Validate published motion evidence and compose bounded, source-local selections."""
from collections import defaultdict
from fractions import Fraction
from math import isfinite, ulp
import re
from sys import float_info

MOTION_KINDS = ('still', 'pan', 'tilt', 'push', 'pull', 'roll', 'handheld')
ACCELERATIONS = ('steady', 'accelerating', 'decelerating')
ASPECTS = ('landscape', 'portrait', 'square', 'unknown')
SCREENING_KINDS = ('readable_text', 'foreground_person', 'edge_intrusion', 'subject_detail', 'face_detail')
SCREENING_STATUSES = ('not_detected', 'unknown', 'observed', 'issue')
SPEECH_TIMING_REVIEW = {'alignment_timing_conflict', 'ambiguous_overlap'}
METRICS = ('translation_px960_per_second', 'scale_px960_per_second', 'roll_deg_per_second',
           'jitter_p95_px960_per_sample', 'direction_consistency')
SPAN_FIELDS = ('start', 'end', 'last_observed_time', 'start_pts', 'last_observed_pts',
               'end_pts_exclusive', 'endpoint_semantics')
SOURCE_STATUSES = ('measured', 'partial', 'insufficient', 'unmeasurable', 'failed', 'not_measured')
CLOCK_EPSILON = 1e-5


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _seconds(value):
    return type(value) in (int, float) and 0 <= value <= float_info.max


def _tick(value):
    _require(isinstance(value, str) and re.fullmatch(r'-?[0-9]{1,20}', value), 'Invalid published motion PTS')
    return int(value)


def _rate(value):
    _require(isinstance(value, str) and re.fullmatch(r'[0-9]{1,20}(/[0-9]{1,20})?', value),
             'Invalid published motion time base')
    try:
        rate = Fraction(value)
    except ZeroDivisionError as error:
        raise ValueError('Invalid published motion time base') from error
    _require(rate > 0, 'Invalid published motion time base')
    return rate


def _clock(row):
    return _rate(row.get('time_base')), _tick(row.get('stream_start_pts'))


def _span(row, clock, duration):
    _require(isinstance(row, dict), 'Invalid published motion span')
    start, observed, end = row.get('start'), row.get('last_observed_time'), row.get('end')
    _require(_seconds(start) and _seconds(observed) and _seconds(duration)
             and start < observed <= duration + CLOCK_EPSILON, 'Published motion span exceeds source time')
    rate, origin = clock
    first, last = _tick(row.get('start_pts')), _tick(row.get('last_observed_pts'))
    _require(first < last and abs(start - (first - origin) * rate) <= CLOCK_EPSILON
             and abs(observed - (last - origin) * rate) <= CLOCK_EPSILON, 'Published motion span PTS mismatch')
    exclusive = row.get('end_pts_exclusive')
    if row.get('endpoint_semantics') == 'observed_point_only':
        _require(end is None and exclusive is None, 'Unverified motion end must remain null')
    else:
        _require(row.get('endpoint_semantics') == 'half_open' and _seconds(end)
                 and start < end <= duration + CLOCK_EPSILON and observed <= end,
                 'Invalid published half-open motion span')
        exclusive_tick = _tick(exclusive)
        _require(last <= exclusive_tick and abs(end - (exclusive_tick - origin) * rate) <= CLOCK_EPSILON,
                 'Published motion span end PTS mismatch')
    return first, last


def _verified_motion_duration(coverage, nominal):
    presented = coverage.get('last_sample_presentation_end')
    observed = coverage.get('observed_end')
    _require(presented is None or (_seconds(presented) and _seconds(observed) and presented > observed),
             'Invalid motion terminal presentation bound')
    tail = presented if presented is not None else observed
    beyond = _seconds(nominal) and _seconds(tail) and tail > nominal + CLOCK_EPSILON
    _require(coverage.get('observed_exceeds_registered_duration', False) is beyond,
             'Motion terminal observation contradicts the registered duration')
    if not beyond:
        return nominal
    rate, origin = _clock(coverage)
    observed_pts = _tick(coverage.get('last_observed_pts'))
    _require(_seconds(observed) and abs(observed - (observed_pts - origin) * rate) <= CLOCK_EPSILON,
             'Motion tail observation has no matching source PTS')
    step = coverage.get('sample_step')
    _require(type(step) is int and step > 0 and tail <= nominal + (step + 2) / _rate(coverage.get('src_fps')) + CLOCK_EPSILON,
             'Motion terminal observation exceeds the allowed source cadence')
    return tail


def motion_publication(index, sources):
    """Only a coherent technical ledger is admitted to the derived cache."""
    coverage = index.get('coverage', {})
    has_coverage = isinstance(coverage, dict) and 'motion' in coverage
    if 'technical_intervals' not in index and not has_coverage:
        return [], {}
    intervals, motion = index.get('technical_intervals'), coverage.get('motion') if has_coverage else None
    _require(isinstance(intervals, list) and isinstance(motion, dict) and isinstance(motion.get('sources'), list)
             and motion.get('time_basis') == 'source_playback_seconds'
             and motion.get('observed_end_semantics') == 'last_observed_point'
             and motion.get('missing_means') == 'not_measured'
             and motion.get('status') in ('measured', 'partial', 'not_measured'), 'Invalid published motion contract')
    coverage_by_source = {}
    durations = {}
    for row in motion['sources']:
        _require(isinstance(row, dict) and isinstance(row.get('source_id'), str)
                 and row['source_id'] in sources and row['source_id'] not in coverage_by_source,
                 'Invalid published motion coverage source')
        source_id = row['source_id']
        coverage_by_source[source_id] = row
        durations[source_id] = _verified_motion_duration(row, sources[source_id][0].get('duration'))
    _require(coverage_by_source.keys() == sources.keys(), 'Published motion coverage does not account for every source')
    by_source = defaultdict(dict)
    seen = set()
    for row in intervals:
        _require(isinstance(row, dict) and isinstance(row.get('source_id'), str)
                 and row['source_id'] in sources and isinstance(row.get('id'), str) and row['id'].strip()
                 and row['id'] not in seen, 'Invalid published motion interval source or ID')
        source_id = row['source_id']
        _require(row.get('precision') == 'decoded_frame_pts' and row.get('kind') in MOTION_KINDS
                 and row.get('acceleration') in ACCELERATIONS, 'Invalid published motion interval classification')
        for metric in METRICS:
            value = row[metric]
            _require(value is None or (_seconds(value) and (metric != 'direction_consistency' or value <= 1)),
                     'Invalid published motion metric')
        count = row.get('valid_pairs')
        _require(type(count) is int and count > 0 and row.get('total_pairs') == count,
                 'Published motion interval must account for its valid pairs')
        _span(row, _clock(row), durations[source_id])
        by_source[source_id][row['id']] = row
        seen.add(row['id'])
    for source_id, row in coverage_by_source.items():
        _validate_coverage(row, by_source[source_id], sources[source_id][0], durations[source_id])
    statuses = {row['status'] for row in coverage_by_source.values()}
    expected = 'measured' if statuses == {'measured'} else 'partial'
    if not statuses or statuses == {'not_measured'}:
        expected = 'not_measured'
    _require(motion['status'] == expected, 'Published motion day status conflicts with source coverage')
    return intervals, coverage_by_source


def _validate_coverage(row, intervals, source, duration):
    windows, gaps, unobserved = row.get('windows'), row.get('gaps'), row.get('unobserved_ranges')
    status = row.get('status')
    _require(all(isinstance(parts, list) for parts in (windows, gaps, unobserved)) and status in SOURCE_STATUSES,
             'Invalid published motion coverage status or ranges')
    _require(row.get('requested_start') == 0 and row.get('requested_end') == source.get('duration'),
             'Published motion coverage differs from the source bounds')
    _require((status in ('measured', 'partial') or not intervals)
             and (status != 'measured' or (intervals and not gaps))
             and (source.get('status') == 'ready' or status == 'failed'),
             'Published motion coverage status contradicts its measurements')
    valid_pairs, total_pairs = row.get('valid_pairs'), row.get('total_pairs')
    _require(type(valid_pairs) is int and type(total_pairs) is int and 0 <= valid_pairs <= total_pairs,
             'Invalid published motion coverage counts')
    spans, window_ids = [], set()
    valid_count = gap_count = 0
    if windows or gaps:
        clock = _clock(row)
    for window in windows:
        interval_id = window.get('interval_id') if isinstance(window, dict) else None
        _require(isinstance(interval_id, str) and interval_id in intervals and interval_id not in window_ids,
                 'Published motion coverage references unknown or repeated intervals')
        motion = intervals[interval_id]
        _require(all(window[key] == motion[key] for key in (*SPAN_FIELDS, 'valid_pairs')) and clock == _clock(motion),
                 'Published motion window disagrees with its technical interval')
        spans.append((_tick(motion['start_pts']), _tick(motion['last_observed_pts']), motion))
        window_ids.add(interval_id)
        valid_count += motion['valid_pairs']
    for gap in gaps:
        spans.append((*_span(gap, clock, duration), gap))
        count, reason = gap.get('pairs'), gap.get('reason')
        _require(type(count) is int and count > 0 and isinstance(reason, str) and reason.strip(),
                 'Invalid published motion gap')
        gap_count += count
    _require(window_ids == intervals.keys() and valid_count == valid_pairs and valid_count + gap_count == total_pairs,
             'Published motion coverage totals do not reconcile')
    spans.sort(key=lambda span: span[:2])
    _require(all(left[1] == right[0] for left, right in zip(spans, spans[1:])),
             'Published motion ranges overlap or leave unaccounted sampled PTS')
    for _, last, span in spans[:-1]:
        _require(span['end_pts_exclusive'] is not None and _tick(span['end_pts_exclusive']) == last,
                 'Only the terminal motion range may exceed or withhold the last sample PTS as its right bound')
    if spans and 'last_sample_presentation_end' in row:
        terminal = spans[-1][2]
        _require(terminal['end'] == row['last_sample_presentation_end'] and terminal['last_observed_time'] == row['observed_end'],
                 'Terminal motion range contradicts the last sampled presentation evidence')
    for gap in unobserved:
        _require(isinstance(gap, dict) and _seconds(gap.get('start')) and _seconds(gap.get('end'))
                 and _seconds(duration) and gap['start'] < gap['end'] <= duration + CLOCK_EPSILON
                 and isinstance(gap.get('reason'), str) and gap['reason'].strip(), 'Invalid unobserved motion range')


def screening_publication(index, sources, frames):
    """Screening findings can attest only to one registered decoded-frame point."""
    for source, _ in sources.values():
        if 'display' not in source:
            continue
        display = source['display']
        _require(isinstance(display, dict) and all(type(display.get(key)) is int and display[key] > 0
                 for key in ('width', 'height')), 'Invalid published display dimensions')
        if 'rotation' in display:
            _require(type(display['rotation']) is int and display['rotation'] % 90 == 0,
                     'Invalid published display rotation')
        if 'playback_fps' in display:
            fps = display['playback_fps']
            _require(_seconds(fps) and fps > 0, 'Invalid published playback frame rate')
        if 'playback_fps_basis' in display:
            _require('playback_fps' in display and display['playback_fps_basis'] in ('avg_frame_rate', 'r_frame_rate'),
                     'Invalid published playback frame-rate basis')
    rows = index.get('screening', [])
    _require(isinstance(rows, list), 'Invalid published screening array')
    frame_states = defaultdict(set)
    origins = {}
    validated = []
    for row in rows:
        _require(isinstance(row, dict) and isinstance(row.get('source_id'), str)
                 and row['source_id'] in sources and isinstance(row.get('frame_id'), str),
                 'Invalid published screening source or frame ID')
        source = sources[row['source_id']][0]
        frame = frames.get(row['frame_id'], {})
        time, pts, duration = row.get('time'), frame.get('pts'), source.get('duration')
        _require(source.get('status') == 'ready' and row['source_id'] == frame.get('source_id')
                 and row.get('precision') == frame.get('precision') == 'decoded_frame_pts'
                 and _seconds(time) and frame.get('time') == time and _seconds(duration) and time < duration
                 and type(pts) in (int, float) and _seconds(abs(pts)),
                 'Published screening must match a registered frame with valid source seconds')
        if row['source_id'] not in origins:
            origins[row['source_id']] = _screening_origin(source)
        origin = origins[row['source_id']]
        if origin is not None:
            # Frame `pts` is FFmpeg's pts_time in seconds, not the stream's integer tick.
            _require(_compare_time(pts, time + origin) == 0, 'Published screening frame PTS disagrees with source seconds')
        kind, status, description = row.get('kind'), row.get('status'), row.get('description')
        _require(kind in SCREENING_KINDS and status in SCREENING_STATUSES
                 and isinstance(description, str) and description.strip(), 'Invalid published screening observation')
        possible = frame_states[(row['frame_id'], kind)]
        possible.add(status)
        _require('not_detected' not in possible or len(possible) == 1, 'Published screening contradicts the same frame')
        _validate_screening_details(row, kind, status)
        validated.append({**row, 'source_clock_verified': origin is not None})
    return validated


def _screening_origin(source):
    origin = source.get('start_pts')
    if origin is not None:
        _require(type(origin) in (int, float) and _seconds(abs(origin)), 'Invalid registered screening source clock')
        return origin
    probe = source.get('probe')
    streams = probe.get('streams') if isinstance(probe, dict) else None
    if not isinstance(streams, list):
        return None
    video = next((stream for stream in streams if isinstance(stream, dict) and stream.get('codec_type') == 'video'), {})
    start_time = video.get('start_time')
    try:
        origin = float(start_time) if type(start_time) in (int, float, str) else None
    except (ValueError, OverflowError):
        return None
    return origin if origin is not None and isfinite(origin) else None


def _validate_screening_details(row, kind, status):
    roi, text = row.get('roi'), row.get('visible_text')
    if roi is not None:
        _require(isinstance(roi, list) and len(roi) == 4 and all(_seconds(value) for value in roi),
                 'Invalid published screening ROI')
        x, y, width, height = roi
        _require(0 < width and 0 < height and x + width <= 1 and y + height <= 1,
                 'Published screening ROI exceeds the display frame')
    if text is not None:
        _require(kind == 'readable_text' and isinstance(text, str) and text.strip(), 'Invalid published screening text')
    _require(status != 'not_detected' or (roi is None and text is None), 'A screened absence cannot cite an object ROI or text')
    if kind == 'readable_text':
        _require(status != 'issue' and (status != 'observed' or text is not None), 'Invalid readable-text screening status')


def _intersect(left, right):
    if left is None:
        return right
    if right is None:
        return left
    if left['end'] is None or right['end'] is None:
        point, window = (left, right) if left['end'] is None else (right, left)
        at_start = _compare_time(point['start'], window['start'])
        contains = at_start == 0 if window['end'] is None else (
            at_start >= 0 and _compare_time(point['start'], window['end']) < 0)
        return point if contains else None
    start, end = max(left['start'], right['start']), min(left['end'], right['end'])
    return {'start': start, 'end': end} if _compare_time(start, end) < 0 else None


def _compare_time(left, right):
    # Subtracting a nonzero stream origin can also lose a few digits near zero.
    if left == right or (isfinite(left) and isfinite(right)
                         and abs(left - right) <= max(1e-9, 4 * max(ulp(left), ulp(right)))):
        return 0
    return -1 if left < right else 1


def _shorter_than(window, minimum):
    return window is not None and window['end'] is not None and _compare_time(
        window['end'], window['start'] + minimum) < 0


def _motion_window(row):
    start = row['last_observed_time'] if row['end'] is None else row['start']
    return {'start': start, 'end': row['end']}


def _review_gaps(coverage, scope):
    if coverage is None or scope is None:
        return [{'window': scope, 'reason': 'motion_not_measured'}]
    windows = sorted((window for window in coverage['windows'] if window['end'] is not None),
                     key=lambda window: window['start'])
    missing = []
    if scope['end'] is None:
        if not any(_intersect(window, scope) is not None for window in windows):
            missing.append(scope)
    else:
        start = scope['start']
        for window in windows:
            inside = _intersect(window, scope)
            if inside is None:
                continue
            if _compare_time(start, inside['start']) < 0:
                missing.append({'start': start, 'end': inside['start']})
            start = max(start, inside['end'])
        if _compare_time(start, scope['end']) < 0:
            missing.append({'start': start, 'end': scope['end']})
    evidence = [(_motion_window(row), row['reason']) for row in coverage['gaps']]
    evidence.extend((row, row['reason']) for row in coverage['unobserved_ranges'])
    return [{'window': window, 'reason': coverage.get('reason') or 'motion_coverage_unknown',
             'details': [{'window': intersection, 'reason': reason} for bound, reason in evidence
                         if (intersection := _intersect(bound, window)) is not None]} for window in missing]


def _display_aspect(display):
    if not isinstance(display, dict):
        return 'unknown'
    width, height = display.get('width'), display.get('height')
    if not (_seconds(width) and _seconds(height) and width > 0 and height > 0):
        return 'unknown'
    return 'square' if width == height else 'portrait' if width < height else 'landscape'


def _screening_reasons(rows, filters, reasons):
    for kind, expected in filters.items():
        observations = [row for row in rows if row['kind'] == kind]
        statuses = {row['status'] for row in observations if row.get('source_clock_verified') is True}
        clock_unknown = any(row.get('source_clock_verified') is not True for row in observations)
        if clock_unknown:
            reasons.append(f'screening_frame_clock_unknown:{kind}')
        if expected not in statuses and statuses and 'unknown' not in statuses and not clock_unknown:
            return False
        if expected == 'unknown' and expected in statuses:
            reasons.append(f'screening_unknown:{kind}')
        elif expected not in statuses:
            reasons.append(f'screening_unresolved:{kind}')
        elif expected == 'not_detected':
            if statuses & {'observed', 'issue'}:
                reasons.append(f'screening_conflicting_points:{kind}')
            if 'unknown' in statuses:
                reasons.append(f'screening_unresolved:{kind}')
    return True


def _point(time):
    return {'start': time, 'end': None}


def select_source(source, intervals, coverage, speech, *, window=None, motions=None,
                  acceleration=None, min_seconds=0, aspect=None, min_fps=None, text=None,
                  max_jitter=None, min_direction=None, screening=(), screening_filters=None):
    """A retained exact sentence/point is evidence only within its source-local candidate."""
    duration, display = source['duration'], source['display']
    if coverage is not None and coverage.get('observed_exceeds_registered_duration'):
        duration = coverage.get('last_sample_presentation_end') or coverage['observed_end']
    source_window = {'start': 0, 'end': duration} if _seconds(duration) and duration > 0 else None
    scope = _intersect(source_window, window)
    if source_window is not None and window is not None and scope is None:
        if (window['end'] is None and _compare_time(window['start'], duration) == 0
                and coverage is not None and coverage.get('observed_end') == duration):
            scope = window
        else:
            return None
    if _shorter_than(scope, min_seconds):
        return None
    source_reasons = []
    if source['stale']:
        source_reasons.append('snapshot_stale')
    if source['analysis_status'] != 'ready':
        source_reasons.append('source_not_ready')
    orientation = _display_aspect(display)
    if aspect is not None and orientation != aspect:
        if orientation != 'unknown':
            return None
        source_reasons.append('display_orientation_unknown')
    if min_fps is not None:
        fps = display.get('playback_fps') if isinstance(display, dict) else None
        if not _seconds(fps) or fps <= 0:
            source_reasons.append('playback_fps_unknown')
        elif fps < min_fps:
            return None
    screening_filters = screening_filters or {}
    using_motion = not screening_filters or any(value is not None for value in (motions, acceleration, max_jitter, min_direction))
    review_gaps = _review_gaps(coverage, scope) if using_motion else []
    if using_motion:
        candidates = [(_motion_window(motion), motion) for motion in intervals
                      if (motions is None or motion['kind'] in motions)
                      and (acceleration is None or motion['acceleration'] == acceleration)]
    else:
        speech_windows = [{'start': row['start'], 'end': row['end']} for row in speech
                          if row['end'] > row['start'] and _intersect(row, scope) is not None]
        if speech_windows:
            candidates = [(bound, None) for bound in speech_windows]
        else:
            times = {row['time'] for row in screening if row['kind'] in screening_filters
                     and _intersect(_point(row['time']), scope) is not None}
            candidates = [(_point(time), None) for time in sorted(times)] or [(scope, None)]
    matches, review = [], []
    for original, motion in candidates:
        clipped = _intersect(original, scope)
        if (clipped is None and motion is not None and original['end'] is None and scope is not None and scope['end'] is not None
                and scope['end'] == duration and _compare_time(original['start'], duration) == 0
                and _intersect(original, window) is not None):
            clipped = original
        if clipped is None and original is not None and scope is not None:
            continue
        reasons = source_reasons.copy()
        if motion is not None and motion['end'] is None:
            reasons.append('motion_end_unknown')
        elif (clipped is None or clipped['end'] is None) and min_seconds > 0:
            reasons.append('window_duration_unknown')
        elif _shorter_than(clipped, min_seconds):
            continue
        if motion is not None:
            jitter = motion['jitter_p95_px960_per_sample']
            directional = motion['kind'] in ('pan', 'tilt')
            direction = motion['direction_consistency'] if directional else None
            if (max_jitter is not None and jitter is not None and jitter > max_jitter) or (
                    min_direction is not None and direction is not None and direction < min_direction):
                continue
            if max_jitter is not None and jitter is None:
                reasons.append('motion_jitter_unknown')
            if min_direction is not None and direction is None:
                reasons.append('motion_direction_unknown' if directional else 'motion_direction_not_applicable')
        timed_speech = [row for row in speech if _intersect(row, clipped) is not None] if text is not None else []
        if text is not None:
            if not timed_speech:
                if source['speech_status'] in ('success', 'no_audio'):
                    continue
                reasons.append('speech_coverage_unknown')
            elif not any(row['kind'] == 'utterance' and row['precision'] == 'service_segment'
                         and row.get('text_status') != 'needs_review'
                         and SPEECH_TIMING_REVIEW.isdisjoint(row.get('review_reasons', ()))
                         for row in timed_speech):
                reasons.append('speech_timing_or_text_needs_review')
        points = [row for row in screening if _intersect(_point(row['time']), clipped) is not None]
        if not _screening_reasons(points, screening_filters, reasons):
            continue
        result = {'window': original, 'search_window': clipped, 'motion': motion, 'screening': points,
                  'utterances': timed_speech, 'review_reasons': reasons}
        if screening_filters:
            result['screening_scope'] = 'sampled_points'
        (review if reasons else matches).append(result)
    return {'aspect': orientation, 'motion_coverage': coverage, 'matches': matches, 'review': review,
            'review_gaps': review_gaps}
