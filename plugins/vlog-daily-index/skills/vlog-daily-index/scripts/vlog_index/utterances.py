"""Derive source-relative sentence evidence from the forced-alignment response."""

import math
import unicodedata
from collections import defaultdict


VERSION = 'utterance-v1'
DERIVATION_VERSION = 2
TERMINATORS = frozenset('。！？!?．.')
CLOSERS = frozenset('"\'”’」』】）》）)]}')
ABBREVIATIONS = frozenset({'dr.', 'mr.', 'mrs.', 'ms.', 'prof.', 'e.g.', 'i.e.', 'vs.'})
OUTER_MARKS = ''.join(TERMINATORS | CLOSERS) + '“‘「『【《（('
BOUNDARY_SECONDS = 0.08
DUPLICATE_ENDPOINT_SECONDS = 0.16
MIN_DUPLICATE_IOU = 0.75
EPSILON = 1e-9


def _number(value):
    try:
        return type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        return False


def parse_alignment_items(payload, duration):
    """Validate the complete one-record response after transport has reached EOF."""
    if not _number(duration) or duration <= 0:
        raise ValueError('Alignment requires a positive upload duration')
    if not isinstance(payload, dict) or payload.keys() != {'items'} or not isinstance(payload['items'], list):
        raise ValueError('Alignment response must contain only an items array')

    items = payload['items']
    normalized = None
    previous_end = 0
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get('text'), str) or not item['text'].strip():
            raise ValueError('Alignment item needs nonempty text')
        if not {'start_time', 'end_time'} <= item.keys():
            raise ValueError('Alignment item is missing an endpoint')
        start, end = item['start_time'], item['end_time']
        if start is None and end is None:
            continue
        if not (_number(start) and _number(end) and previous_end <= start <= end <= duration):
            raise ValueError('Alignment timestamps must be finite and ordered within the upload, or both null')
        previous_end = end
        if start == end:
            # The service can return a point for an unaligned token. Validate its
            # position in the sequence before marking the token as lacking a span.
            if normalized is None:
                normalized = list(items)
            normalized[index] = {**item, 'start_time': None, 'end_time': None}

    return items if normalized is None else normalized


def _lexical(text):
    normalized = unicodedata.normalize('NFKC', text).casefold()
    return ''.join(char for char in normalized if char.isalnum() or unicodedata.category(char)[0] == 'M')


def _character_offsets(text, key):
    """Map lexical positions to source characters without splitting a combining group."""
    boundaries = [0] + [index for index, char in enumerate(text) if index and unicodedata.category(char)[0] != 'M']
    boundaries.append(len(text))
    pieces = []
    offsets = []
    for start, end in zip(boundaries, boundaries[1:]):
        piece = _lexical(text[start:end])
        pieces.append(piece)
        offsets.extend([(start, end)] * len(piece))
    return offsets if ''.join(pieces) == key else None


def _same_text_key(text):
    # Keep internal punctuation, including decimal and identifier separators.
    normalized = unicodedata.normalize('NFKC', text).casefold().strip()
    normalized = normalized.strip(OUTER_MARKS)
    return ' '.join(normalized.split())


def _terminal(text, index):
    char = text[index]
    if char not in '.．':
        return char in TERMINATORS
    previous = unicodedata.normalize('NFKC', text[index - 1:index]) if index else ''
    following = unicodedata.normalize('NFKC', text[index + 1:index + 2])
    if all(char.isascii() and char.isalnum() for char in (previous, following)):
        return False
    ending = unicodedata.normalize('NFKC', text[max(0, index - 4):index + 1]).casefold()
    return not any(ending.endswith(abbreviation) for abbreviation in ABBREVIATIONS)


def _sentences(text):
    """Return original substrings, lexical matching keys, and completion facts."""
    segments = []
    start = cursor = 0
    while cursor < len(text):
        if not _terminal(text, cursor):
            cursor += 1
            continue
        cursor += 1
        while cursor < len(text) and (text[cursor] in TERMINATORS or text[cursor] in CLOSERS):
            cursor += 1
        segment = text[start:cursor].strip()
        key = _lexical(segment)
        if key:
            segments.append((segment, key, True))
        start = cursor
    segment = text[start:].strip()
    key = _lexical(segment)
    if key:
        segments.append((segment, key, False))
    return segments


def _row(parent, ordinal, text, reasons):
    return {
        'id': f"{parent['id']}:{VERSION}:{ordinal}",
        'source_id': parent['source_id'],
        'parent_id': parent['id'],
        'parent_ids': [parent['id']],
        'start': parent['start'],
        'end': parent['end'],
        'parent_start': parent['start'],
        'parent_end': parent['end'],
        'core_start': parent.get('core_start', parent['start']),
        'core_end': parent.get('core_end', parent['end']),
        'text': text,
        'precision': 'chunk',
        'text_status': 'unverified',
        'review_reasons': reasons,
    }


def _ordered_alignment(sentences, items):
    """Consume each service item from the current position only, preserving duplicates."""
    expected = ''.join(key for _, key, _ in sentences)
    aligned = [[] for _ in sentences]
    reasons = [set() for _ in sentences]
    cursor = sentence_index = sentence_start = 0
    sentence_end = len(sentences[0][1])
    for item in items:
        key = _lexical(item['text'])
        if not key:
            continue
        if not expected.startswith(key, cursor):
            return None
        last = cursor + len(key)
        if last <= sentence_end:
            aligned[sentence_index].append((cursor - sentence_start, last - sentence_start, item))
        else:
            reasons[sentence_index].add('alignment_item_crosses_sentence')
        while last >= sentence_end and sentence_index + 1 < len(sentences):
            crosses_boundary = last > sentence_end
            sentence_index += 1
            sentence_start = sentence_end
            sentence_end += len(sentences[sentence_index][1])
            if crosses_boundary:
                reasons[sentence_index].add('alignment_item_crosses_sentence')
        cursor = last
    return (aligned, reasons) if cursor == len(expected) else None


def _source_span(parent, origin, first, last):
    start, end = round(origin + first, 9), round(origin + last, 9)
    if parent['start'] - EPSILON <= start < end <= parent['end'] + EPSILON:
        start, end = max(start, parent['start']), min(end, parent['end'])
        if start < end:
            return start, end
    return None


def _partial_runs(parent, origin, tokens):
    current = None
    for char_start, char_end, token in tokens:
        first, last = token['start_time'], token['end_time']
        span = None if first is None else _source_span(parent, origin, first, last)
        if current and (span is None or char_start != current[1] or span[0] - current[3] > BOUNDARY_SECONDS + EPSILON):
            yield current
            current = None
        if span is not None:
            current = (current[0], char_end, current[2], span[1]) if current else (char_start, char_end, *span)
    if current:
        yield current


def _partial_anchors(parent, origin, text, key, tokens):
    offsets = _character_offsets(text, key)
    if offsets is None:
        return []
    anchors = []
    for lower, upper, start, end in _partial_runs(parent, origin, tokens):
        if (lower > 0 and offsets[lower - 1] == offsets[lower]
                or upper < len(offsets) and offsets[upper - 1] == offsets[upper]):
            continue
        char_start, char_end = offsets[lower][0], offsets[upper - 1][1]
        anchors.append({'text': text[char_start:char_end], 'char_start': char_start, 'char_end': char_end,
                        'start': start, 'end': end})
    return anchors


def derive_utterances(parent, items, *, sample_rate=None, start_sample=None, sample_count=None,
                      source_audio_offset=0.0, fallback_reason=None):
    """Return precise complete sentences or coarse evidence bound to the original ASR text.

    ``start_sample`` is the upload's first sample in the known audio clock, and
    ``source_audio_offset`` maps that clock's zero to source playback seconds.
    A separate clip-relative clock can use ``start_sample=0`` and its source
    playback start as the offset.
    """
    text = parent.get('text')
    if not isinstance(text, str) or not text.strip():
        return []
    if not (_number(parent.get('start')) and _number(parent.get('end')) and 0 <= parent['start'] < parent['end']):
        return []
    if (type(sample_rate) is not int or sample_rate <= 0 or type(start_sample) is not int
            or type(sample_count) is not int or sample_count <= 0 or not _number(source_audio_offset)):
        return [_row(parent, 0, text, [fallback_reason or 'source_time_unverified'])]
    if items is None:
        return [_row(parent, 0, text, [fallback_reason or 'alignment_unavailable'])]

    duration = sample_count / sample_rate
    try:
        items = parse_alignment_items({'items': items}, duration)
    except ValueError:
        return [_row(parent, 0, text, ['invalid_alignment'])]
    sentences = _sentences(text)
    if not sentences:
        return [_row(parent, 0, text, ['no_lexical_sentence'])]
    result = _ordered_alignment(sentences, items)
    if result is None:
        return [_row(parent, 0, text, ['alignment_text_mismatch'])]

    aligned, review_reasons = result
    origin = start_sample / sample_rate + source_audio_offset
    rows = []
    for index, ((segment, key, complete), tokens, reasons) in enumerate(zip(sentences, aligned, review_reasons)):
        if not complete:
            reasons.add('incomplete_sentence')
        if not tokens or any(item['start_time'] is None for _, _, item in tokens):
            reasons.add('alignment_missing_time')
        row = _row(parent, index + 1, segment, [])
        if not reasons:
            first, last = tokens[0][2]['start_time'], tokens[-1][2]['end_time']
            span = _source_span(parent, origin, first, last)
            if span is None:
                reasons.add('source_time_outside_parent')
            elif ((index == 0 and parent['start'] > 0 and first < BOUNDARY_SECONDS - EPSILON)
                  or (index == len(sentences) - 1 and duration - last < BOUNDARY_SECONDS - EPSILON)):
                reasons.add('alignment_at_window_boundary')
            else:
                row.update(start=span[0], end=span[1], precision='service_segment')
        if 'alignment_missing_time' in reasons and 'alignment_item_crosses_sentence' not in reasons and tokens:
            anchors = _partial_anchors(parent, origin, segment, key, tokens)
            if anchors:
                row['anchors'] = anchors
        row['review_reasons'] = sorted(reasons)
        rows.append(row)
    return rows


def _overlapping_pairs(left, right):
    """Merge two time-ordered, non-overlapping streams in linear time."""
    i = j = 0
    while i < len(left) and j < len(right):
        first, second = left[i], right[j]
        overlap = min(first['end'], second['end']) - max(first['start'], second['start'])
        if overlap > 0:
            union = max(first['end'], second['end']) - min(first['start'], second['start'])
            yield first, second, overlap / union
        if first['end'] <= second['end']:
            i += 1
        else:
            j += 1


def _prefer(row):
    midpoint = (row['start'] + row['end']) / 2
    return (row['core_start'] <= midpoint < row['core_end'],
            min(row['start'] - row['parent_start'], row['parent_end'] - row['end']))


def _mark(row, reason):
    if reason not in row['review_reasons']:
        row['review_reasons'].append(reason)


def _variant(row, other):
    _mark(row, 'transcript_variant')
    row['text_status'] = 'needs_review'
    evidence = {'text': other['text'], 'parent_id': other['parent_id']}
    if evidence not in row['alternate_text_evidence']:
        row['alternate_text_evidence'].append(evidence)


def reconcile_utterances(rows):
    """Deduplicate only strongly agreeing occurrences from adjacent windows of one source.

    Normal windows have a 30-second core and 1-second margins. Once ordered,
    each window is compared with at most two neighbors. Keep the original
    winning row and attach the other parent as corroborating evidence.
    """
    ordered = sorted(rows, key=lambda row: (row['source_id'], row['parent_start'], row['parent_id'], row['start'], row['id']))
    records = {row['id']: {**row, 'parent_ids': list(row['parent_ids']),
                           'review_reasons': list(row['review_reasons']),
                           'alternate_text_evidence': list(row.get('alternate_text_evidence', []))}
               for row in ordered}
    sources = defaultdict(dict)
    for row in records.values():
        if row['precision'] == 'service_segment':
            sources[row['source_id']].setdefault(row['parent_id'], []).append(row)

    peers = defaultdict(list)
    keys = {row['id']: _same_text_key(row['text']) for row in records.values()
            if row['precision'] == 'service_segment'}
    for windows in sources.values():
        groups = list(windows.values())
        for left, right in zip(groups, groups[1:]):
            if left[0]['parent_end'] <= right[0]['parent_start']:
                continue
            for first, second, overlap in _overlapping_pairs(left, right):
                same_text = keys[first['id']] == keys[second['id']]
                near = max(abs(first['start'] - second['start']), abs(first['end'] - second['end']))
                agree = overlap >= MIN_DUPLICATE_IOU and near <= DUPLICATE_ENDPOINT_SECONDS + EPSILON
                if same_text and agree:
                    peers[first['id']].append(second['id'])
                    peers[second['id']].append(first['id'])
                elif same_text:
                    _mark(first, 'alignment_timing_conflict')
                    _mark(second, 'alignment_timing_conflict')
                elif overlap >= MIN_DUPLICATE_IOU:
                    _variant(first, second)
                    _variant(second, first)

    removed = set()
    for first_id, candidates in peers.items():
        if first_id in removed:
            continue
        first = records[first_id]
        if len(candidates) != 1 or len(peers[candidates[0]]) != 1:
            _mark(first, 'ambiguous_overlap')
            continue
        second = records[candidates[0]]
        if second['id'] < first_id:
            continue
        kept, extra = sorted((first, second), key=_prefer, reverse=True)
        kept['parent_ids'].extend(parent for parent in extra['parent_ids'] if parent not in kept['parent_ids'])
        for reason in extra['review_reasons']:
            _mark(kept, reason)
        kept['alternate_text_evidence'].extend(item for item in extra['alternate_text_evidence']
                                               if item not in kept['alternate_text_evidence'])
        removed.add(extra['id'])

    result = []
    for row in records.values():
        if row['id'] in removed:
            continue
        evidence = row['alternate_text_evidence']
        if evidence:
            row['alternate_texts'] = list(dict.fromkeys(item['text'] for item in evidence))
            row['text_status'] = 'needs_review'
        else:
            row.pop('alternate_text_evidence')
        row['review_reasons'].sort()
        result.append(row)
    return sorted(result, key=lambda row: (row['source_id'], row['start'], row['end'], row['id']))
