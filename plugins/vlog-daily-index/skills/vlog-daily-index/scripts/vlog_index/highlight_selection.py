"""Choose existing ASR windows for validated, high-priority source clips."""

from collections import defaultdict
from heapq import heappop, heappush
from sys import float_info


CONTEXT_SECONDS = 5


def _seconds(value):
    return type(value) in (int, float) and 0 <= value <= float_info.max


def _merge(ranges):
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _subtract(ranges, coverage):
    """Subtract sorted, disjoint half-open coverage from sorted target ranges."""
    missing = []
    index = 0
    for start, end in ranges:
        cursor = start
        while index < len(coverage) and coverage[index][0] < end and cursor < end:
            lower, upper = coverage[index]
            if cursor < lower:
                missing.append((cursor, lower))
            cursor = max(cursor, upper)
            if upper > end:
                break
            index += 1
        if cursor < end:
            missing.append((cursor, end))
    return missing


def _minimal_cover(ranges, windows):
    """At the leftmost uncovered time, take the window reaching farthest right."""
    ordered = sorted(windows)
    frontier = []
    chosen = set()
    covered_until = 0
    index = 0
    for start, end in ranges:
        cursor = max(start, covered_until)
        while cursor < end:
            while index < len(ordered) and ordered[index][0] <= cursor:
                lower, upper, parent_id = ordered[index]
                heappush(frontier, (-upper, lower, parent_id))
                index += 1
            while frontier and -frontier[0][0] <= cursor:
                heappop(frontier)
            if frontier:
                right, _, parent_id = heappop(frontier)
                chosen.add(parent_id)
                covered_until = cursor = -right
            elif index < len(ordered):
                cursor = ordered[index][0]
            else:
                break
    return chosen


def _overlapping_ids(ranges, windows):
    index = 0
    for start, end, parent_id in sorted(windows):
        while index < len(ranges) and ranges[index][1] <= start:
            index += 1
        if index < len(ranges) and ranges[index][0] < end:
            yield parent_id


def _source_parents(sources, transcription):
    all_parents = {}
    duplicate_ids = set()
    for source_id, source in sources.items():
        for row in transcription.get(source_id, {}).get('segments', []):
            parent_id, text = row.get('id'), row.get('text')
            start, end = row.get('start'), row.get('end')
            if (row.get('source_id') != source_id or not isinstance(parent_id, str) or not parent_id
                    or not isinstance(text, str) or not any(char.isalnum() for char in text)
                    or not (_seconds(start) and _seconds(end) and start < end <= source['duration'])):
                continue
            if parent_id in all_parents:
                duplicate_ids.add(parent_id)
            all_parents[parent_id] = (source_id, start, end)
    for parent_id in duplicate_ids:
        del all_parents[parent_id]
    return all_parents


def _highlights(daily):
    for field in ('events', 'interest_points'):
        for finding in (daily or {}).get(field, []):
            if finding.get('priority') == 'high':
                yield from finding.get('clips', [])


def _collect(daily, markers, sources, parents):
    timed = defaultdict(list)
    required = {}
    unlocalized = 0
    for clip in _highlights(daily):
        source_id = clip.get('source_id')
        if source_id not in sources:
            continue
        duration = sources[source_id]['duration']
        start, end = clip.get('start'), clip.get('end')
        if not (_seconds(start) and _seconds(end) and start <= end and start < duration):
            unlocalized += 1
            continue
        end = min(duration, end)
        references = set()
        for parent_id in clip.get('evidence_ids', ()):
            parent = parents.get(parent_id)
            if parent is not None and parent[0] == source_id:
                _, lower, upper = parent
                if (lower <= start < upper if start == end else max(lower, start) < min(upper, end)):
                    references.add(parent_id)
                    required[parent_id] = parent
        if not references:
            unlocalized += 1
    for marker in markers:
        source_id, time = marker.get('source_id'), marker.get('time')
        if source_id not in sources:
            continue
        duration = sources[source_id]['duration']
        if not (_seconds(time) and time < duration):
            unlocalized += 1
            continue
        timed[source_id].append((max(0, time - CONTEXT_SECONDS), min(duration, time + CONTEXT_SECONDS)))
    return timed, required, unlocalized


def _range_rows(by_source):
    return {source_id: [{'start': start, 'end': end} for start, end in ranges]
            for source_id, ranges in sorted(by_source.items()) if ranges}


def plan(manifest, daily, *, eligible_parent_ids, completed_parent_ids=(), markers=()):
    """Return a pure plan. Only registered parents can enter the pending ID list.

    Callers supply receipt-verified eligible windows and current cache hits. Optional
    markers must already have a verified source playback time. A daily clip requires
    same-source ASR references and can only select those windows. Only independent
    marker points request adjacent context.
    """
    sources = {row['id']: row for row in manifest.get('sources', [])
               if row.get('status') == 'ready' and row.get('role') == 'camera' and row.get('audio') is True
               and _seconds(row.get('duration')) and row['duration'] > 0}
    parents = _source_parents(sources, manifest.get('transcription', {}))
    timed, required, unlocalized = _collect(daily, markers, sources, parents)
    eligible = set(eligible_parent_ids)
    completed = set(completed_parent_ids)
    pending = (required.keys() & eligible) - completed
    reused = required.keys() & completed
    unavailable = required.keys() - eligible - completed
    targets = defaultdict(list)
    uncovered = defaultdict(list)
    windows = defaultdict(list)
    for parent_id, (source_id, start, end) in parents.items():
        if parent_id in eligible or parent_id in completed:
            windows[source_id].append((start, end, parent_id))
    for parent_id, (source_id, start, end) in required.items():
        targets[source_id].append((start, end))
        if parent_id in unavailable:
            uncovered[source_id].append((start, end))

    for source_id, requested in timed.items():
        target = _merge(requested)
        targets[source_id].extend(target)
        cached_windows = [(start, end, parent_id) for start, end, parent_id in windows[source_id]
                          if parent_id in completed]
        reused.update(_overlapping_ids(target, cached_windows))
        coverage = _merge((start, end) for start, end, parent_id in windows[source_id]
                          if parent_id in pending or parent_id in reused)
        needed = _subtract(target, coverage)
        candidates = [(start, end, parent_id) for start, end, parent_id in windows[source_id]
                      if parent_id in eligible and parent_id not in completed and parent_id not in pending]
        new = _minimal_cover(needed, candidates)
        pending.update(new)
        additions = ((start, end) for start, end, parent_id in candidates if parent_id in new)
        uncovered[source_id].extend(_subtract(needed, _merge(additions)))

    def order(ids):
        return sorted(ids, key=lambda parent_id: (*parents[parent_id], parent_id))

    return {'parent_ids': order(pending), 'reused_parent_ids': order(reused),
            'targets': _range_rows({key: _merge(value) for key, value in targets.items()}),
            'uncovered': _range_rows({key: _merge(value) for key, value in uncovered.items()}),
            'unavailable_parent_ids': order(unavailable), 'unlocalized_clips': unlocalized}
