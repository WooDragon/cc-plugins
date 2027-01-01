"""Retrieve a native-pixel inspection crop of one registered frame for ROOT."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from fractions import Fraction
import math
import os
from pathlib import Path
import re
import tempfile

from PIL import Image

from . import analysis, media, store
from .review_frames import fingerprint


MAX_EDGE = 1024
SEEK_MARGIN = 0.5

_CLOCK = re.compile(r'\[Parsed_showinfo_\d+ [^\]]+\] config in time_base: (\d+/\d+)')
_FRAME = re.compile(
    r'\[Parsed_showinfo_\d+ [^\]]+\][^\r\n]*?\bn:\s*\d+\s+pts:\s*(-?\d+)\s+'
    r'pts_time:\S+[^\r\n]*?\bsar:(\d+/\d+)\s+s:(\d+)x(\d+)'
)


def _display(source):
    display = analysis.source_display(source)
    if display is None:
        raise ValueError('ROI requires a registered video with known orthogonal display geometry')
    video = next(s for s in source['probe']['streams'] if s.get('codec_type') == 'video')
    if video.get('sample_aspect_ratio') not in (None, 'N/A', '0:1', '1:1'):
        raise ValueError('ROI requires a square-pixel display raster')

    matrices = [row for row in video.get('side_data_list', []) if
                row.get('side_data_type') == 'Display Matrix' or 'rotation' in row]
    tags = video.get('tags') or {}
    rotation = display['rotation'] % 360
    if 'rotate' in tags and float(tags['rotate']) % 360 != rotation:
        raise ValueError('ROI has conflicting display rotations')
    if matrices:
        # FFmpeg displays the 3x3 matrix in three hex-indexed rows.
        # Verify the rotation itself, without accepting mirrored or scaled coordinates.
        matrix = matrices[0].get('displaymatrix', '')
        entries = [int(value) for line in matrix.splitlines() if ':' in line
                   for value in line.split(':', 1)[1].split()]
        rotations = {
            (65536, 0, 0, 65536): 0,
            (0, -65536, 65536, 0): 90,
            (-65536, 0, 0, -65536): 180,
            (0, 65536, -65536, 0): 270,
        }
        if (len(matrices) != 1 or len(entries) != 9 or
                (entries[2], entries[5], entries[8]) != (0, 0, 1073741824) or
                rotations.get((entries[0], entries[1], entries[3], entries[4])) != rotation):
            raise ValueError('ROI requires a pure orthogonal display rotation')
    elif rotation:
        raise ValueError('ROI cannot verify a legacy rotation tag without its display matrix')
    return video, {key: display[key] for key in ('width', 'height', 'rotation')}


def _rectangle(coordinates, display):
    try:
        if len(coordinates) != 4 or any(len(str(v)) > 32 for v in coordinates):
            raise ValueError('ROI requires four normalized display coordinates')
        values = [Decimal(str(v)) for v in coordinates]
    except InvalidOperation as error:
        raise ValueError('ROI requires four finite normalized display coordinates') from error
    if not all(v.is_finite() and 0 <= v <= 1 for v in values):
        raise ValueError('ROI is outside the normalized display raster')
    x, y, width, height = values
    # Coordinates carry no more than the precision needed to locate source pixels.
    # Bound the decimal exponent before converting to exact rationals.
    if width <= 0 or height <= 0 or any(v and v.as_tuple().exponent < -24 for v in values):
        raise ValueError('ROI must have positive extent and at most 24 decimal places')
    x, y, width, height = (Fraction(v) if v else Fraction(0) for v in values)
    if x + width > 1 or y + height > 1:
        raise ValueError('ROI is outside the normalized display raster')
    dw, dh = display['width'], display['height']
    left, top = math.floor(x * dw), math.floor(y * dh)
    right, bottom = math.ceil((x + width) * dw), math.ceil((y + height) * dh)
    if right - left > MAX_EDGE or bottom - top > MAX_EDGE:
        raise ValueError(f'ROI must fit within {MAX_EDGE}×{MAX_EDGE} native pixels')
    return [str(v.normalize()) if v else '0' for v in values], [left, top, right-left, bottom-top]


def _source_clock(source, video, frame):
    actual, point = frame.get('pts'), frame.get('time')
    if (frame.get('precision') != 'decoded_frame_pts' or
            any(type(v) not in (int, float) or not math.isfinite(v) for v in (actual, point)) or
            not 0 <= point < source['duration'] or
            not math.isclose(actual - source['start_pts'], point, rel_tol=0, abs_tol=1e-8)):
        raise ValueError('ROI requires a registered decoded PTS and matching playback point')
    try:
        time_base = Fraction(video['time_base'])
    except (KeyError, ValueError, ZeroDivisionError, TypeError) as error:
        raise ValueError('ROI requires a registered source PTS time base') from error
    if time_base <= 0:
        raise ValueError('ROI requires a positive source PTS time base')

    # The sampler historically stored FFmpeg's decimal showinfo pts_time.
    # Old builds printed six significant digits. A candidate tick still needs
    # corroboration from the surrounding decoded points on that source clock.
    legacy_rounding = 0.5 * 10 ** (math.floor(math.log10(abs(actual))) - 5) if actual else 0
    possible_error = max(0.0000005, legacy_rounding)
    if possible_error >= SEEK_MARGIN / 2:
        raise ValueError('Registered PTS precision is insufficient for bounded ROI recovery')
    tick_offset = Fraction(str(actual)) / time_base
    ticks = round(tick_offset)
    if abs(ticks) >= 2**53 or abs(tick_offset - ticks) >= Fraction(1, 2):
        raise ValueError('Registered PTS cannot identify a unique integer tick')

    format_start = source['probe'].get('format', {}).get('start_time', source['start_pts'])
    relative_seek = actual - float(format_start)
    if not math.isfinite(relative_seek) or relative_seek < -1e-5:
        raise ValueError('ROI cannot seek from the registered format clock')
    return time_base, ticks, possible_error + math.ulp(float(actual)), max(0, relative_seek - SEEK_MARGIN)


def _preview(source, frame):
    frozen = frame.get('preview')
    if not frozen:
        return {**media.preview_spec(source), 'status': 'legacy_preview_unrecorded',
                'normalized': False, 'warning': 'Original frame has no frozen preview transform'}
    if not frozen.get('applied'):
        return frozen
    key = f"{frozen['device']}:{frozen['log_token']}"
    preview = media.preview_spec(source, {key: frozen['lut_path']})
    if not preview['applied'] or any(preview[k] != frozen.get(k) for k in ('lut_sha256', 'parameters')):
        raise ValueError('Original frame LUT is unavailable or changed; ROI color cannot be reproduced')
    return preview


def _directory(manifest):
    temp = store.local_nonsync(manifest['temp_dir'])
    source = Path(manifest['config']['source_root']).resolve()
    if temp.name != manifest['run_id'] or temp.is_relative_to(source):
        raise ValueError('ROI requires the registered run temp outside original media')
    directory = temp / 'roi-review'
    if directory.is_relative_to(source):
        raise ValueError('ROI review directory cannot be inside original media')
    if directory.resolve() != directory or _is_link(directory):
        raise ValueError('ROI review directory cannot be a link or junction')
    return directory


def _is_link(path):
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def _thumbnail(manifest, frame, temp):
    registered = frame.get('sha256')
    provenance = {'registered_sha256': registered, 'readback_sha256': None,
                  'status': 'registered_thumbnail_unavailable'}
    if not frame.get('path'):
        return provenance
    path = Path(frame['path']).resolve()
    source = Path(manifest['config']['source_root']).resolve()
    roots = [temp]
    if manifest.get('state_dir'):
        roots.append(store.local_nonsync(manifest['state_dir']))
    if (path.is_relative_to(source) or not any(path.is_relative_to(root) for root in roots) or
            path.suffix.lower() not in ('.jpg', '.jpeg', '.png') or not path.is_file()):
        return provenance
    actual = store.file_hash(path)
    if registered and registered != actual:
        raise ValueError('Original registered thumbnail bytes changed')
    return {**provenance, 'readback_sha256': actual,
            'status': 'verified_registered_hash' if registered else 'readback_of_unfrozen_thumbnail'}


def _decode(ffmpeg, source, stage, display, rectangle, preview, clock, actual):
    time_base, ticks, possible_error, seek = clock
    x, y, width, height = rectangle
    filters = ['showinfo=checksum=0', rf'select=eq(pts\,{ticks})']
    if preview.get('applied'):
        filters.append(preview['filter'])
    # RGB before crop keeps odd coordinates exact with subsampled source chroma.
    filters += ['format=rgb24', f'crop={width}:{height}:{x}:{y}:exact=1']
    command = [ffmpeg, '-hide_banner', '-nostdin', '-loglevel', 'info', '-xerror',
               '-copyts', '-ss', f'{seek:.9f}', '-t', str(SEEK_MARGIN * 2),
               '-protocol_whitelist', 'file', '-autorotate', '-i', source,
               '-map', '0:v:0', '-an', '-sn', '-dn', '-vf', ','.join(filters),
               '-frames:v', '2', '-fps_mode', 'passthrough', '-noautoscale',
               '-c:v', 'png', '-n', stage/'frame-%02d.png']
    log = media.command(command, timeout=30).stderr
    clocks = _CLOCK.findall(log)
    if len(clocks) != 1 or Fraction(clocks[0]) != time_base:
        raise ValueError('ROI decoded video time base differs from the registered clock')
    matches = [(int(pts), sar, int(w), int(h)) for pts, sar, w, h in _FRAME.findall(log)
               if abs(float(int(pts) * time_base) - actual) <= possible_error]
    if len(matches) != 1 or matches[0][0] != ticks:
        raise ValueError('ROI did not reproduce a unique registered PTS; no adjacent frame is accepted')
    _, sar, decoded_w, decoded_h = matches[0]
    if sar not in ('0/1', '1/1') or (decoded_w, decoded_h) != (display['width'], display['height']):
        raise ValueError('ROI decoded display raster differs from the registered geometry')
    images = list(stage.glob('frame-*.png'))
    if len(images) != 1:
        raise ValueError('ROI decode did not yield exactly one image')
    image = images[0]
    with Image.open(image) as decoded:
        if decoded.format != 'PNG' or decoded.size != (width, height) or decoded.mode != 'RGB':
            raise ValueError('ROI image is not the requested native-pixel RGB crop')
        decoded.verify()
    return image


def retrieve(manifest, frame_id, coordinates, reviewer, reason):
    if reviewer != 'ROOT' or not reason.strip():
        raise ValueError('ROI requires a ROOT decision and a concrete review reason')
    matches = [f for f in manifest['frames'] + manifest.get('supplemental_frames', []) if f['id'] == frame_id]
    if len(matches) != 1:
        raise ValueError('ROI requires one uniquely registered frame ID')
    frame = matches[0]
    source = media.review_source(manifest, frame['source_id'])
    source_path = Path(source['path']).resolve()
    source_stat = source_path.stat()
    video, display = _display(source)
    box, rectangle = _rectangle(coordinates, display)
    clock = _source_clock(source, video, frame)
    preview = _preview(source, frame)
    directory = _directory(manifest)
    thumbnail = _thumbnail(manifest, frame, directory.parent)
    binding = {
        'frame_id': frame_id, 'source_id': source['id'], 'source_identity_sha256': fingerprint(source),
        'registered_frame_sha256': frame.get('sha256'), 'time': frame['time'],
        'registered_pts': frame['pts'], 'pts_ticks': clock[1], 'time_base': str(clock[0]),
        'display': display, 'roi': box, 'roi_pixels': rectangle, 'preview': preview,
    }
    key = store.digest(binding)
    path = directory / (key + '.png')
    if _is_link(path):
        raise ValueError('ROI image path cannot be a link or junction')
    prior = next((row for row in manifest.get('roi_reviews', []) if row['id'] == key), None)
    result = {'frames_or_analysis_invalidated': False, 'asr_requests': 0}
    if prior and (prior['binding'] != binding or prior['path'] != str(path)):
        raise ValueError('Registered ROI binding changed')
    if prior and path.exists():
        if not path.is_file() or store.file_hash(path) != prior['sha256']:
            raise ValueError('Registered ROI image changed')
        return {**result, 'roi_review': prior, 'reused': True}

    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        image = _decode(manifest['config']['ffmpeg'], source_path, Path(scratch),
                        display, rectangle, preview, clock, frame['pts'])
        checked = media.review_source(manifest, frame['source_id'])
        after = source_path.stat()
        if (Path(checked['path']).resolve() != source_path or not os.path.samestat(source_stat, after) or
                _preview(checked, frame) != preview):
            raise ValueError('ROI source identity or preview changed during extraction')
        sha256 = store.file_hash(image)
        if prior and prior['sha256'] != sha256:
            raise ValueError('Recreated ROI differs from the original inspection image')
        try:
            os.link(image, path)
        except FileExistsError:
            # Safely resume if a process reached the image but failed before saving the manifest.
            if _is_link(path) or not path.is_file() or store.file_hash(path) != sha256:
                raise ValueError('Refusing to overwrite a different ROI image')
    record = prior or {
        'id': key, 'binding': binding, 'path': str(path), 'sha256': sha256,
        'thumbnail': thumbnail, 'reviewer': reviewer, 'reason': reason,
        'purpose': 'local_frame_roi_inspection',
    }
    if prior is None:
        manifest.setdefault('roi_reviews', []).append(record)
    registered = manifest.setdefault('temporary_artifacts', [])
    if str(path) not in registered:
        registered.append(str(path))
    return {**result, 'roi_review': record, 'reused': False}
