"""Opt-in VP measurement and source-clock summaries for daily publication."""
from __future__ import annotations

import json
import math
import re
import shutil
import stat
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from . import media
from .store import digest, dump, file_hash, read

_SCHEMA = 1
_CACHE_SCHEMA = 1
_KINDS = {'still', 'pan', 'tilt', 'push', 'pull', 'roll', 'handheld'}
_ACCELERATIONS = {'steady', 'accelerating', 'decelerating'}
_STATUSES = {'measured', 'partial', 'insufficient', 'unmeasurable', 'failed'}
_METRICS = (
    'translation_px960_per_second',
    'scale_px960_per_second',
    'roll_deg_per_second',
    'jitter_p95_px960_per_sample',
    'direction_consistency',
)
_CLOCK_EPSILON = 1e-5   # ffprobe prints decimal durations rounded to microseconds.


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _integer(value):
    _require(isinstance(value, str) and re.fullmatch(r'-?[0-9]{1,20}', value),
             'Invalid integer PTS')
    return int(value)


def _rate(value):
    _require(isinstance(value, str) and re.fullmatch(r'[0-9]{1,20}(/[0-9]{1,20})?', value),
             'Invalid rational time base or frame rate')
    try:
        rate = Fraction(value)
    except ZeroDivisionError as error:
        raise ValueError('Invalid rational time base or frame rate') from error
    _require(rate > 0, 'Invalid nonpositive time base or frame rate')
    return rate


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _count(value):
    _require(type(value) is int and value >= 0, 'Invalid measurement count')
    return value


def _fingerprint(source):
    return {key: source.get(key) for key in ('id', 'size', 'mtime_ns')}


def _file_stamp(path):
    info = path.stat()
    return [info.st_size, info.st_mtime_ns]


def _registered_source(root, source):
    path = Path(source['path']).resolve()
    _require(path != root and path.is_relative_to(root)
             and path == (root / source['relative_path']).resolve(),
             'Source path escapes the registered day or differs from its relative path')
    info = path.stat()
    _require(stat.S_ISREG(info.st_mode) and
             (info.st_size, info.st_mtime_ns) == (source.get('size'), source.get('mtime_ns')),
             'Source changed since registration or is not a regular file')
    return path, (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size)


def _probe_hints(source):
    video = next((row for row in source.get('probe', {}).get('streams', [])
                  if row.get('codec_type') == 'video'), {})
    hints = {}
    for key, value, parse in (
        ('start_pts', str(video.get('start_pts')), _integer),
        ('time_base', video.get('time_base'), _rate),
        ('src_fps', video.get('r_frame_rate'), _rate),
    ):
        try:
            hints[key] = str(parse(value))
        except ValueError:
            continue
    return hints


def _source_context(source):
    return {'fingerprint': _fingerprint(source), 'probe_hints': _probe_hints(source),
            'duration': source.get('duration')}


def _executable(value):
    path = shutil.which(value)
    if path is None:
        raise FileNotFoundError(f'Motion executable unavailable: {value}')
    # Keep the invoked path for wrappers that use argv[0] or their sibling binaries.
    return str(Path(path).absolute())


def _binary_identity(path):
    version = media.command([path, '-version'], 30).stdout.strip()
    _require(bool(version), f'Missing version output from {path}')
    return {'path': path, 'version': version, 'sha256': file_hash(path)}


def _version(command, flag='--version'):
    value = json.loads(media.command([*command, flag], 30).stdout)
    _require(isinstance(value, dict) and type(value.get('schema_version')) is int
             and value['schema_version'] == _SCHEMA
             and isinstance(value.get('measure_version'), str) and bool(value['measure_version'].strip()),
             'Unsupported VP motion scan version')
    return value


def _streams(command, requests, version, state):
    # Supply the whole manifest without a competing stdin pipe. Keep stderr
    # off stdout and avoid unbounded RAM when a tool is unusually noisy.
    with tempfile.TemporaryFile(mode='w+t', encoding='utf-8', dir=state) as request_file, \
         tempfile.TemporaryFile(mode='w+t', encoding='utf-8', dir=state) as errors:
        json.dump({'schema_version': _SCHEMA, 'sources': requests}, request_file, ensure_ascii=False)
        request_file.seek(0)
        with subprocess.Popen(command, stdin=request_file, stdout=subprocess.PIPE,
                              stderr=errors, text=True, encoding='utf-8', errors='replace') as process:
            try:
                for line in process.stdout:
                    try:
                        message = json.loads(line)
                        _require(isinstance(message, dict) and type(message.get('schema_version')) is int
                                 and message['schema_version'] == _SCHEMA
                                 and message.get('measure_version') == version
                                 and isinstance(message.get('record'), dict),
                                 'Invalid VP motion scan record envelope')
                        yield message['record'], None
                    except ValueError as error:
                        yield None, str(error)
            except BaseException:
                if process.poll() is None:
                    process.terminate()
                raise
            if process.wait():
                errors.seek(0)
                raise RuntimeError(f'VP motion scan exited {process.returncode}: {errors.read(600).strip()}')


def _empty_summary(source, status, reason):
    return {
        'source_id': source['id'],
        'status': status,
        'reason': reason,
        'observed_start': None,
        'observed_end': None,
        'requested_start': 0.0,
        'requested_end': source.get('duration'),
        'sampled_frames': 0,
        'valid_pairs': 0,
        'total_pairs': 0,
        'windows': [],
        'gaps': [],
        'unobserved_ranges': [],
    }


def _failed(source, reason):
    return {'source_context': _source_context(source), 'coverage': _empty_summary(source, 'failed', reason),
            'intervals': []}


def _span(row, indices, seconds, duration_ticks):
    start_tick = _integer(row['start_pts'])
    last_tick = _integer(row['last_observed_pts'])
    start_index, last_index = indices.get(start_tick), indices.get(last_tick)
    _require(start_index is not None and last_index is not None and start_index < last_index,
             'Coverage range does not use ordered observed frames')
    end_tick = row['end_pts_exclusive']
    end_tick = _integer(end_tick) if end_tick is not None else None
    expected_end = last_tick
    if last_index == len(indices) - 1:
        expected_end = last_tick + duration_ticks if duration_ticks else None
    _require(end_tick == expected_end, 'Coverage end is not a verified presentation boundary')
    start = seconds(start_tick, row['start'])
    end = seconds(end_tick, row['end']) if end_tick is not None else None
    _require(end_tick is not None or row['end'] is None, 'Unknown coverage end must be null')
    return {
        'start': start,
        'end': end,
        'last_observed_time': seconds(last_tick),
        'start_pts': str(start_tick),
        'last_observed_pts': str(last_tick),
        'end_pts_exclusive': str(end_tick) if end_tick is not None else None,
        'endpoint_semantics': 'half_open' if end_tick is not None else 'observed_point_only',
    }, start_index, last_index


def _normalize(source, identity, record):
    _require(record.get('source_id') == source['id'], 'VP motion scan source identity mismatch')
    status, reason = record.get('status'), record.get('reason')
    _require(status in _STATUSES and (reason is None or isinstance(reason, str)),
             'Invalid VP motion scan status/reason')
    samples, motions = record['samples'], record['motions']
    segments, gaps = record['segments'], record['gaps']
    _require(all(isinstance(rows, list) for rows in (samples, motions, segments, gaps)),
             'Invalid VP motion scan array')
    frame_count, total_pairs, valid_pairs = (_count(record[key]) for key in
                                             ('sampled_frames', 'total_pairs', 'valid_pairs'))
    _require(frame_count == len(samples) and total_pairs == len(motions) == max(0, frame_count - 1),
             'VP motion scan frame/pair totals do not reconcile')
    if status == 'failed':
        _require(not (samples or motions or segments or gaps or valid_pairs) and bool(reason),
                 'A failed motion record must have a reason and no sampled evidence')
        return _failed(source, reason[:1000])

    time_base = _rate(record['time_base'])
    origin = _integer(record['stream_start_pts'])
    fps = _rate(record['src_fps'])
    clock = {'time_base': str(time_base), 'start_pts': str(origin), 'src_fps': str(fps)}
    _require(all(clock[key] == value for key, value in identity['source']['probe_hints'].items()),
             'VP motion scan clock differs from the registered stream')
    duration = source['duration']
    _require(_finite(duration) and duration > 0, 'Source has no usable registered duration')
    step = _count(record['sample_step'])
    target = _count(identity['measurement'].get('target_sample_fps'))
    _require(target > 0 and step == max(1, fps // target), 'Invalid VP motion scan sample step')
    # Some VFR muxers round the declared duration down by a sample. Bound the
    # discrepancy using the selected cadence and retain the actual PTS below.
    pts_limit = duration + float((step + 2) / fps) + _CLOCK_EPSILON

    def seconds(ticks, reported=...):
        value = float((ticks - origin) * time_base)
        _require(0 <= value <= pts_limit, 'Motion PTS lies outside the registered source and sampling tolerance')
        if reported is not ...:
            _require(_finite(reported) and abs(value - reported) <= _CLOCK_EPSILON,
                     'Motion seconds disagree with its original stream PTS')
        return value

    timestamps = [_integer(item['pts']) for item in samples]
    _require(all(left < right for left, right in zip(timestamps, timestamps[1:])),
             'VP motion scan sample PTS are not strictly increasing')
    indices = {pts: index for index, pts in enumerate(timestamps)}
    duration_ticks = samples[-1]['duration_ticks'] if samples else None
    if duration_ticks is not None:
        duration_ticks = _integer(duration_ticks)
        _require(duration_ticks > 0, 'Last sampled frame duration is not positive')
    _require(all(row is None or (isinstance(row, dict) and all(_finite(row.get(key)) for key in
                 ('dx', 'dy', 'scale', 'rotation'))) for row in motions),
             'VP motion scan includes invalid raw motion metrics')
    _require(valid_pairs == sum(row is not None for row in motions), 'VP motion scan valid pairs do not reconcile')
    observed_start = observed_end = None
    if timestamps:
        observed_start = seconds(timestamps[0], record['observed_start'])
        observed_end = seconds(timestamps[-1], record['observed_end'])
    else:
        _require(record['observed_start'] is None and record['observed_end'] is None,
                 'No observed bounds without sampled frames')

    coverage_rows = []
    intervals = []
    windows = []
    missing = []
    for rows, classified in ((segments, True), (gaps, False)):
        for row in rows:
            span, first, last = _span(row, indices, seconds, duration_ticks)
            pairs = last - first
            coverage_rows.append((first, last))
            if classified:
                _require(row['kind'] in _KINDS and row['acceleration'] in _ACCELERATIONS
                         and _count(row['valid_pairs']) == _count(row['total_pairs']) == pairs
                         and all(motion is not None for motion in motions[first:last]),
                         'Classified motion crosses an invalid pair or has invalid labels/counts')
                metrics = {key: row[key] for key in _METRICS}
                _require(all(value is None or (_finite(value) and value >= 0) for value in metrics.values())
                         and (metrics['direction_consistency'] is None or metrics['direction_consistency'] <= 1),
                         'Invalid VP motion scan segment metrics')
                interval_id = 'motion-' + digest([source['id'], identity['measurement'], span,
                                                    row['kind'], row['acceleration']])[:24]
                windows.append({**span, 'interval_id': interval_id, 'valid_pairs': pairs})
                intervals.append({**span, **metrics, 'id': interval_id, 'source_id': source['id'],
                                  'time_base': str(time_base), 'stream_start_pts': str(origin),
                                  'precision': 'decoded_frame_pts', 'kind': row['kind'],
                                  'acceleration': row['acceleration'], 'valid_pairs': pairs, 'total_pairs': pairs})
            else:
                _require(_count(row['pairs']) == pairs and isinstance(row['reason'], str)
                         and bool(row['reason'].strip()), 'Invalid VP motion gap counts/reason')
                missing.append({**span, 'pairs': pairs, 'reason': row['reason']})

    covered = 0
    for first, last in sorted(coverage_rows):
        _require(first == covered, 'VP motion scan coverage has overlapping or unaccounted pairs')
        covered = last
    _require(covered == total_pairs, 'VP motion scan did not account for all sampled pairs')
    _require(status in ('measured', 'partial') or not intervals, 'Motion status contradicts classified coverage')
    _require(status != 'measured' or bool(intervals), 'Measured motion record has no classified coverage')
    _require(status != 'measured' or not missing, 'Measured motion record contains explicit coverage gaps')
    unobserved = []
    last_end = None
    if observed_start is not None and observed_start > _CLOCK_EPSILON:
        unobserved.append({'start': 0.0, 'end': observed_start, 'reason': 'before_first_sample'})
    if observed_end is None:
        unobserved.append({'start': 0.0, 'end': duration, 'reason': 'no_sampled_frames'})
    else:
        last_end = seconds(timestamps[-1] + duration_ticks) if duration_ticks and total_pairs else None
        if last_end is None and observed_end < duration:
            unobserved.append({'start': observed_end, 'end': duration, 'start_inclusive': False,
                               'reason': 'unknown_terminal_presentation_end'})
        elif last_end is not None and last_end < duration - _CLOCK_EPSILON:
            unobserved.append({'start': last_end, 'end': duration, 'reason': 'after_last_sample'})
    ffmpeg = identity['ffmpeg']
    return {
        'source_context': identity['source'],
        'coverage': {
            'source_id': source['id'], 'status': status, 'reason': reason,
            'observed_start': observed_start, 'observed_end': observed_end,
            'requested_start': 0.0, 'requested_end': duration, 'time_base': str(time_base), 'stream_start_pts': str(origin),
            'last_sample_presentation_end': last_end,
            'observed_exceeds_registered_duration': (last_end or observed_end or 0) > duration + _CLOCK_EPSILON,
            'first_observed_pts': str(timestamps[0]) if timestamps else None,
            'last_observed_pts': str(timestamps[-1]) if timestamps else None,
            'src_fps': str(fps), 'sample_step': step, 'sampled_frames': frame_count,
            'valid_pairs': valid_pairs, 'total_pairs': total_pairs, 'windows': windows, 'gaps': missing,
            'unobserved_ranges': unobserved,
            'measurement': identity['measurement'],
            'ffmpeg': {'version': ffmpeg['version'].splitlines()[0], 'sha256': ffmpeg['sha256']},
        },
        'intervals': intervals,
    }


def _reuse(path, key, previous, source, identity):
    try:
        stamp = _file_stamp(path)
        if previous.get('cache_key') == key and previous.get('cache_stamp') == stamp:
            return previous
        saved = read(path)
        _require(saved['cache_key'] == key and saved['identity'] == identity,
                 'Unexpected motion cache identity')
        summary = _normalize(source, identity, saved['record'])
        _require(summary['coverage']['status'] != 'failed', 'Motion failures are retryable')
        return {**summary, 'cache_key': key, 'cache_stamp': stamp}
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return None


def publication(manifest):
    """Return stable optional index fields, using only the registered source identities."""
    if 'motion' not in manifest:
        return {}
    records = manifest['motion']
    intervals, sources = [], []
    for source in manifest['sources']:
        record = records.get(source['id'])
        if record and record['source_context'] == _source_context(source) and source['status'] == 'ready':
            intervals.extend(record['intervals'])
            sources.append(record['coverage'])
        elif source['status'] != 'ready':
            sources.append(_empty_summary(source, 'failed', 'source_not_readable'))
        else:
            reason = 'source_fingerprint_changed' if record else 'no_motion_measurement'
            sources.append(_empty_summary(source, 'not_measured', reason))
    statuses = {source['status'] for source in sources}
    status = 'measured' if statuses == {'measured'} else 'partial'
    if not statuses or statuses == {'not_measured'}:
        status = 'not_measured'
    return {
        'technical_intervals': intervals,
        'coverage': {
            'status': status, 'time_basis': 'source_playback_seconds',
            'observed_end_semantics': 'last_observed_point', 'missing_means': 'not_measured',
            'sources': sources,
        },
    }


def require_current(index, manifest):
    current = publication(manifest)
    if index.get('technical_intervals') != current.get('technical_intervals'):
        raise ValueError('Rendered motion intervals are stale; render again before final review')


def _invalidate_approval(manifest):
    for name in ('final', 'final_review_package', 'root_final_review'):
        manifest.pop(name, None)
    manifest['published_verified'] = False


def measure(manifest, args, save):
    sources = manifest['sources']
    selected = set(args.source_id or ())
    known = {value for source in sources for value in (source['id'], source['relative_path'])}
    _require(not selected - known, f'Unknown motion source: {", ".join(sorted(selected - known))}')
    _require(len({source['id'] for source in sources}) == len(sources), 'Motion requires unique registered source IDs')
    sources = [s for s in sources if not selected or s['id'] in selected or s['relative_path'] in selected]
    state = Path(manifest['state_dir']).resolve()
    root = Path(manifest['config']['source_root']).resolve()
    _require(state != root and not state.is_relative_to(root), 'Motion cache must be outside the source tree')
    cache = state / 'motion'
    _require(cache.resolve() == cache, 'Motion cache must reside directly under the registered state')
    cache.mkdir(exist_ok=True)

    command = [_executable(args.motion_tool), *args.motion_tool_arg, 'motion', '--scan']
    version = _version(command)
    ffmpeg = _binary_identity(_executable(args.ffmpeg or manifest['config']['ffmpeg']))
    ffprobe_path = args.ffprobe or manifest['config'].get('ffprobe')
    ffprobe = None

    old = manifest.get('motion')
    records = dict(old or {})
    outcomes, pending = {}, {}
    for source in sources:
        source_id = source['id']
        if source['status'] != 'ready':
            outcomes[source_id] = {'source_id': source_id, 'status': 'failed',
                                   'reason': 'source_not_readable', 'cached': False}
            continue
        try:
            path, source_stamp = _registered_source(root, source)
            source_context = _source_context(source)
            hints = source_context['probe_hints']
            complete_clock = len(hints) == 3
            if not complete_clock and ffprobe_path and ffprobe is None:
                ffprobe = _binary_identity(_executable(ffprobe_path))
            identity = {
                'cache_schema': _CACHE_SCHEMA, 'source': source_context,
                'measurement': version, 'ffmpeg': ffmpeg, 'ffprobe': None if complete_clock else ffprobe,
                'tool': command,
            }
            key = digest(identity)
            local = cache / (key + '.json')
            previous = records.get(source_id, {})
            reused = _reuse(local, key, previous, source, identity)
            if reused:
                records[source_id] = reused
                outcomes[source_id] = {'source_id': source_id, 'status': reused['coverage']['status'],
                                       'reason': reused['coverage']['reason'], 'cached': True}
            else:
                request = {'source_id': source_id, 'path': str(path), **(hints if complete_clock else {})}
                pending[source_id] = (request, source, source_stamp, identity, local, key)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
            records[source_id] = _failed(source, str(error)[:1000])
            outcomes[source_id] = {'source_id': source_id, 'status': 'failed',
                                   'reason': records[source_id]['coverage']['reason'], 'cached': False}

    errors = []
    if pending:
        argv = [*command, '--manifest', '-', '--ffmpeg', ffmpeg['path'], '--ndjson']
        if ffprobe:
            argv += ['--ffprobe', ffprobe['path']]
        requests = [item[0] for item in pending.values()]
        try:
            for raw, stream_error in _streams(argv, requests, version['measure_version'], state):
                if stream_error:
                    errors.append(stream_error)
                    continue
                source_id = raw.get('source_id')
                if not isinstance(source_id, str) or source_id not in pending:
                    errors.append('VP motion scan returned an unexpected or repeated source identity')
                    continue
                _, source, source_stamp, identity, local, key = pending.pop(source_id)
                try:
                    _, current_stamp = _registered_source(root, source)
                    _require(source_stamp == current_stamp, 'Source changed during motion measurement')
                    row = _normalize(source, identity, raw)
                    if row['coverage']['status'] != 'failed':
                        dump(local, {'cache_key': key, 'identity': identity, 'record': raw})
                        row.update(cache_key=key, cache_stamp=_file_stamp(local))
                except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
                    row = _failed(source, str(error)[:1000])
                records[source_id] = row
                outcomes[source_id] = {'source_id': source_id, 'status': row['coverage']['status'],
                                       'reason': row['coverage']['reason'], 'cached': False}
        except (OSError, RuntimeError) as error:
            errors.append(str(error))
        for source_id, (_, source, _, _, _, _) in pending.items():
            reason = errors[-1] if errors else 'VP motion scan returned no record for the source'
            records[source_id] = _failed(source, reason)
            outcomes[source_id] = {'source_id': source_id, 'status': 'failed', 'reason': reason, 'cached': False}

    if records != old:
        prior = publication(manifest)
        manifest['motion'] = records
        if publication(manifest) != prior:
            _invalidate_approval(manifest)
        save(manifest)
    return {'sources': [outcomes[source['id']] for source in sources],
            'cached': sum(entry['cached'] for entry in outcomes.values()),
            'failed': sum(entry['status'] == 'failed' for entry in outcomes.values()),
            'tool_errors': sorted(set(errors))}
