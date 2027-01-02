"""Read supported camera mark formats as source-relative alignment candidates."""
from __future__ import annotations

import hashlib
import math
import os
import re
import stat
import struct
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path


_DJI_MODELS = {'osmo action 4', 'osmo action 5 pro'}
_SONY_MODELS = {'ilce-7cr', 'ilce-7sm3', 'zv-e1'}
_DJI_MAX_BOXES = 32
_DJI_MAX_MARKS = 190
_SONY_MAX_XML_BYTES = 256 * 1024
_SONY_ESSENCE_KEY = '060E2B34010101050301020A02000000'
_SONY_LABELS = {b'_ShotMark1': 'sony_shot_mark_1', b'_ShotMark2': 'sony_shot_mark_2'}
_SONY_NTSC_RATES = {'23.98': 24000, '23.976': 24000, '29.97': 30000, '47.95': 48000,
                    '59.94': 60000, '119.88': 120000}


def _matches(info, registered):
    return (stat.S_ISREG(info.st_mode) and info.st_size == registered['size']
            and info.st_mtime_ns == registered['mtime_ns'])


def _identity(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def _dji_payload(reader, size):
    prefix = reader.read(min(17, size))
    if prefix[:4] != b'data' or prefix[8:12] != b'hglg':
        return None
    if len(prefix) != 17:
        raise ValueError('Truncated DJI highlight header')
    length = struct.unpack_from('>I', prefix, 4)[0]
    entries = length - 13
    if length + 4 > size or entries < 0 or entries % 5 or entries > 5 * _DJI_MAX_MARKS:
        raise ValueError('Invalid DJI highlight size')
    payload = reader.read(entries)
    if len(payload) != entries:
        raise ValueError('Truncated DJI highlight entries')
    return [point for (point,) in struct.iter_unpack('<xI', payload)]


def _dji_marks(path, source):
    # Seek past media payloads. The box count and metadata reads are bounded on NAS.
    with path.open('rb', buffering=0) as reader:
        before = os.fstat(reader.fileno())
        if not _matches(before, source):
            return []
        offset, markers = 0, None
        for _ in range(_DJI_MAX_BOXES):
            if offset == before.st_size:
                break
            reader.seek(offset)
            size, kind = struct.unpack('>I4s', reader.read(8))
            if offset == 0 and kind != b'ftyp':
                return []
            header = 8
            if size == 1:
                size = struct.unpack('>Q', reader.read(8))[0]
                header = 16
            elif size == 0:
                size = before.st_size - offset
            if size < header or offset + size > before.st_size:
                return []
            if kind == b'free':
                points = _dji_payload(reader, size - header)
                if points is not None:
                    if markers is not None:
                        return []
                    markers = points
            offset += size
        if offset != before.st_size or not markers or _identity(os.fstat(reader.fileno())) != _identity(before):
            return []
        return markers


def _sony_rate(value):
    text = value.rstrip('pPiI')
    if not re.fullmatch(r'\d{1,6}(?:[./]\d{1,6})?', text):
        raise ValueError('Unrecognized Sony frame rate')
    if text in _SONY_NTSC_RATES:
        return Fraction(_SONY_NTSC_RATES[text], 1001)
    return Fraction(text)


def _sony_inventory(path, source):
    xml = [item for item in source.get('sidecars', ()) if Path(item['path']).suffix.lower() == '.xml']
    if len(xml) != 1:
        return None
    item = xml[0]
    sidecar = Path(item['path'])
    if (not sidecar.is_absolute() or sidecar.parent != path.parent
            or sidecar.stem.casefold() not in (path.stem.casefold(), path.stem.casefold() + 'm01')):
        return None
    if not _matches(path.stat(), source):
        return None
    with sidecar.open('rb') as reader:
        before = os.fstat(reader.fileno())
        if not _matches(before, item) or before.st_size > _SONY_MAX_XML_BYTES:
            return None
        data = reader.read(_SONY_MAX_XML_BYTES + 1)
        if len(data) != before.st_size or _identity(os.fstat(reader.fileno())) != _identity(before):
            return None
    if hashlib.sha256(data).hexdigest() != item.get('sha256'):
        return None
    text = data.decode('utf-8-sig')
    if '<!DOCTYPE' in text or '<!ENTITY' in text:
        return None
    root = ET.fromstring(text)
    namespace = re.fullmatch(r'(\{urn:schemas-professionalDisc:nonRealTimeMeta:ver\.\d+\.\d+\})NonRealTimeMeta', root.tag)
    return (root, namespace[1], item['sha256']) if namespace else None


def _sony_marks(path, source, video, time_base, model):
    inventory = _sony_inventory(path, source)
    if inventory is None:
        return []
    root, namespace, sidecar_hash = inventory
    devices = root.findall(namespace + 'Device')
    video_frames = root.findall(f'{namespace}VideoFormat/{namespace}VideoFrame')
    modes = root.findall(namespace + 'RecordingMode')
    if (len(devices) != 1 or devices[0].get('modelName', '').casefold() != model
            or len(video_frames) != 1 or any(mode.get('type', '').casefold() != 'normal' for mode in modes)):
        return []
    frame = video_frames[0]
    rate = _sony_rate(frame.attrib['captureFps'])
    count = int(video['nb_frames'])
    if (rate <= 0 or count <= 0 or rate != _sony_rate(frame.attrib['formatFps'])
            or rate != Fraction(video['avg_frame_rate']) or rate != Fraction(video['r_frame_rate'])
            or int(video['duration_ts']) * time_base != count / rate):
        return []
    marks = []
    for packet in root.findall(f'{namespace}KlvPacketTable/{namespace}KlvPacket'):
        if packet.get('key', '').upper() != _SONY_ESSENCE_KEY:
            continue
        encoded = bytes.fromhex(packet.attrib['lengthValue'])
        if not encoded or encoded[0] != len(encoded) - 1:
            return []
        kind = _SONY_LABELS.get(encoded[1:])
        if kind is None:
            continue
        number = int(packet.attrib['frameCount'])
        if not 0 <= number < count:
            return []
        marks.append((kind, number, number / rate, {'frame_rate': str(rate), 'sidecar_sha256': sidecar_hash}))
    return marks


def detect(source):
    """Return verified metadata candidates; optional probe failures preserve ordinary ASR."""
    if source.get('status') != 'ready' or source.get('audio') is not True:
        return []
    probe = source.get('probe') or {}
    streams = probe.get('streams', ())
    tags = {key.casefold(): value for key, value in probe.get('format', {}).get('tags', {}).items()}
    model = ((source.get('metadata') or {}).get('device_model') or '').casefold()
    dji = (any(stream.get('codec_type') == 'data' and stream.get('codec_tag_string') == 'djmd' for stream in streams)
           or (str(tags.get('make', '')).casefold() == 'dji' and str(tags.get('model', '')).casefold() in _DJI_MODELS))
    sony = model in _SONY_MODELS
    if dji == sony:
        return []
    try:
        path = Path(source['path'])
        video = next((stream for stream in streams if stream.get('codec_type') == 'video'), None)
        if not path.is_absolute() or path.suffix.lower() != '.mp4' or video is None:
            return []
        time_base = Fraction(video['time_base'])
        origin_pts = int(video['start_pts'])
        duration = float(source['duration'])
        if time_base <= 0 or not math.isfinite(duration) or duration <= 0:
            return []
        if dji:
            # hglg uses clip elapsed milliseconds. Confirm that clip zero agrees with video zero.
            clip_start = Fraction(probe['format']['start_time'])
            if abs(clip_start - origin_pts * time_base) > Fraction(1, 1_000_000):
                return []
            origin, unit = 'dji_hglg', 'milliseconds'
            points = [('dji_highlight', value, Fraction(value, 1000), {}) for value in _dji_marks(path, source)]
        else:
            origin, unit = 'sony_nrt_klv', 'frames'
            points = _sony_marks(path, source, video, time_base, model)
        if any(not 0 <= seconds < duration for _, _, seconds, _ in points):
            return []
        markers = {(kind, raw): {'source_id': source['id'], 'time': float(seconds), 'kind': kind,
                                'origin': origin, 'raw_value': raw, 'raw_unit': unit,
                                'video_start_pts': str(origin_pts), 'video_time_base': str(time_base), **evidence}
                   for kind, raw, seconds, evidence in points}
        return sorted(markers.values(), key=lambda item: (item['time'], item['kind']))
    except (KeyError, OSError, ValueError, TypeError, ZeroDivisionError, OverflowError, ET.ParseError, struct.error):
        return []
