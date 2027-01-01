"""Collect motion inputs from the regular block decode and consume them one source at a time."""
from __future__ import annotations

import json
import re
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from threading import Event, Timer

from . import media, motion
from .store import digest, dump, read

_RAW_FRAME_BYTES = 160 * 90
_JITTER_CYCLE = [1, 1, -1, -1, 0, 0]
_REPLY_TIMEOUT_SECONDS = 900
_PRESSURE_REASON = 'inline_motion_deferred_for_disk_pressure'


@dataclass
class SourceWork:
    source: dict
    identity: dict
    key: str
    raw_paths: dict
    pending_blocks: int = 0
    reusable_blocks_missing_motion: bool = False
    failed_blocks: set = field(default_factory=set)


class InlineMotion:
    """One VP worker, with deterministic and recoverable local block paths."""

    def __init__(self, manifest):
        self.manifest = manifest
        self.state = Path(manifest['state_dir']).resolve()
        self.source_root = Path(manifest['config']['source_root']).resolve()
        self.work_dir = Path(manifest['temp_dir']).resolve() / 'motion'
        self.cache_dir = self.state / 'motion'
        for path in (self.work_dir, self.cache_dir):
            motion._require(path.resolve() == path and not path.is_relative_to(self.source_root),
                            'Inline motion artifacts must reside in the local run directories')
        for source in manifest['sources']:
            deferred = manifest.get('motion_deferred', {}).get(source['id'], {})
            key, indices = deferred.get('key'), deferred.get('blocks')
            if (isinstance(key, str) and re.fullmatch(r'[a-f0-9]{64}', key)
                    and isinstance(indices, list) and all(type(index) is int and index >= 0 for index in indices)):
                paths = self._raw_paths(key, indices)
                self.release(SourceWork(source, {}, key, paths), registered_only=True)
        config = manifest['config']['inline_motion']
        self.command = [motion._executable(config['tool']), *config['args'], 'motion', '--scan']
        self.measurement = motion._version(self.command, '--sampled-version')
        motion._require(self.measurement.get('target_sample_fps') == 10
                        and self.measurement.get('sample_jitter_frames') == 1
                        and self.measurement.get('sample_jitter_cycle') == _JITTER_CYCLE,
                        'VP sampled version does not match the block capture cadence')
        self.ffmpeg = motion._binary_identity(motion._executable(manifest['config']['ffmpeg']))
        self.cache_dir.mkdir(exist_ok=True)
        self._process = None
        self._errors = None

    def prepare_source(self, source):
        previous = self.manifest.get('motion', {}).get(source['id'], {})
        context = motion._source_context(source)
        deferred = self.manifest.get('motion_deferred', {}).get(source['id'], {})
        if deferred.get('source_context') == context:
            return None
        if (previous.get('source_context') == context
                and previous['coverage'].get('measurement', {}).get('measure_version') == 'motion-scan-v1'):
            # An explicit stand-alone backfill can resolve an unavailable older block.
            return None
        try:
            motion._registered_source(self.source_root, source)
            motion._require(len(context['probe_hints']) == 3, 'Registered video lacks an exact motion clock')
        except (OSError, ValueError, RuntimeError) as error:
            commit(self.manifest, source, motion._failed(source, str(error)))
            return None

        identity = {
            'cache_schema': motion._CACHE_SCHEMA, 'source': context, 'measurement': self.measurement,
            'ffmpeg': self.ffmpeg, 'tool': self.command, 'producer': media.MOTION_SAMPLE_VERSION,
            'blocks': [{key: block[key] for key in ('index', 'start', 'end')} for block in source['blocks']],
            'extraction_pipeline': self.manifest['config'].get('extraction_pipeline'),
        }
        key = digest(identity)
        raw_paths = self._raw_paths(key, (block['index'] for block in source['blocks']))
        task = SourceWork(source, identity, key, raw_paths)
        local = self.cache_dir / (key + '.json')
        reused = motion._reuse(local, key, previous, source, identity)
        if reused is not None:
            commit(self.manifest, source, reused)
            self.release(task)
            return None
        return task

    def plan_block(self, task, block, reusable, capture=None):
        path = task.raw_paths[block['index']]
        gray, inventory, inventory_temp = self._paths(path)
        has_gray, has_inventory = gray.is_file(), inventory.is_file()
        if has_gray or has_inventory or inventory_temp.is_file():
            self._register(path)
        failed_capture = capture and capture.get('key') == task.key and not capture.get('complete')
        if failed_capture and reusable:
            task.failed_blocks.add(block['index'])
            return None
        if not failed_capture and has_gray and has_inventory:
            return None
        if reusable:
            task.reusable_blocks_missing_motion = True
            return None
        task.pending_blocks += 1
        return path

    def start_block(self, path):
        if path is not None:
            self._register(path)

    def _register(self, path):
        artifacts = self.manifest['temporary_artifacts']
        for entry in self._paths(path):
            name = str(entry)
            if name not in artifacts:
                artifacts.append(name)

    @staticmethod
    def _paths(path):
        return path, path.with_suffix('.json'), path.with_suffix('.json.tmp')

    def _raw_paths(self, key, indices):
        return {index: self.work_dir / f'{key}-{index}.gray' for index in indices}

    def pressure_deferrals(self, tasks, pressure):
        """Find unfinished captures whose registered bytes can clear the disk high-water mark."""
        if pressure['reason'] not in ('temp_limit_bytes', 'min_free_bytes'):
            return []
        config = self.manifest['config']
        required = max(
            pressure['registered_temp_bytes'] - config.get('temp_limit_bytes', 256 * 1024**3) + 1,
            config.get('min_free_bytes', 5 * 1024**3) - pressure['free_bytes'],
        )
        registered = set(self.manifest['temporary_artifacts'])
        candidates = []
        for task in tasks:
            if not task.pending_blocks:
                continue
            size = 0
            for path in task.raw_paths.values():
                for artifact in self._paths(path):
                    if str(artifact) not in registered:
                        continue
                    try: info = artifact.lstat()
                    except OSError: continue
                    if stat.S_ISREG(info.st_mode):
                        size += info.st_size
            if size:
                candidates.append((size, task))
        selected = []
        for size, task in sorted(candidates, key=lambda item: item[0], reverse=True):
            selected.append(task)
            required -= size
            if required <= 0:
                return selected
        return []

    def defer_for_pressure(self, task):
        self.manifest.setdefault('motion_deferred', {})[task.source['id']] = {
            'key': task.key, 'blocks': list(task.raw_paths), 'source_context': task.identity['source']}
        row = motion._failed(task.source, _PRESSURE_REASON)
        row['coverage'].update(status='not_measured', recovery_command='measure-motion')
        commit(self.manifest, task.source, row)

    def release(self, task, *, registered_only=False):
        if registered_only and self.work_dir.resolve() != self.work_dir:
            return
        registered = set(self.manifest['temporary_artifacts']) if registered_only else None
        names = set()
        for path in task.raw_paths.values():
            for artifact in self._paths(path):
                name = str(artifact)
                if registered_only and name not in registered:
                    continue
                try:
                    if registered_only:
                        try: info = artifact.lstat()
                        except FileNotFoundError:
                            names.add(name)
                            continue
                        if not stat.S_ISREG(info.st_mode):
                            continue
                    artifact.unlink(missing_ok=True)
                    names.add(name)
                except OSError:
                    continue  # Existing cleanup retains responsibility for registered files.
        self.manifest['temporary_artifacts'] = [
            name for name in self.manifest['temporary_artifacts'] if name not in names]

    def _request(self, task):
        if task.failed_blocks:
            raise ValueError(f'Motion sample was not completed for block {min(task.failed_blocks)}')
        if task.reusable_blocks_missing_motion:
            raise ValueError('Motion sample is unavailable for an already extracted block')
        if not task.raw_paths:
            raise ValueError('No video blocks were available for inline motion')
        source = task.source
        clock = task.identity['source']['probe_hints']
        base = motion._rate(clock['time_base'])
        start_pts = motion._integer(clock['start_pts'])
        previous_pts = None
        canvas = None
        chunks = []
        for block in source['blocks']:
            path = task.raw_paths[block['index']]
            if not path.is_file() or not path.with_suffix('.json').is_file():
                raise ValueError(f'Motion sample is unavailable for block {block["index"]}')
            metadata = read(path.with_suffix('.json'))
            shape = (metadata['width'], metadata['height'])
            motion._require(shape in ((160, 90), (90, 160)) and (canvas is None or shape == canvas),
                            'Motion block canvas does not match the other blocks')
            canvas = shape
            samples = metadata['samples']
            motion._require(motion._rate(metadata['time_base']) == base
                            and isinstance(samples, list) and path.stat().st_size == _RAW_FRAME_BYTES * len(samples),
                            'Motion block time base or frame count does not match its inventory')
            lo, hi = Fraction(str(block['start'])), Fraction(str(block['end']))
            for sample in samples:
                pts = motion._integer(sample['pts'])
                source_seconds = (pts - start_pts) * base
                motion._require((previous_pts is None or previous_pts < pts)
                                and lo <= source_seconds < hi,
                                'Motion block contains repeated or out-of-range source PTS')
                previous_pts = pts
            chunks.append({'gray_path': str(path), 'samples': samples})
        return {'source_id': source['id'], **clock, 'canvas_width': canvas[0],
                'canvas_height': canvas[1], 'chunks': chunks}

    def scan(self, task):
        source = task.source
        try:
            _, before = motion._registered_source(self.source_root, source)
            request = self._request(task)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
            return motion._failed(source, str(error)[:1000]), False

        try:
            reply = self._submit(request)
        except (OSError, ValueError, RuntimeError) as error:
            return motion._failed(source, str(error)[:1000]), True
        try:
            _, after = motion._registered_source(self.source_root, source)
            motion._require(before == after, 'Source changed during inline motion measurement')
            motion._require(type(reply.get('schema_version')) is int and reply['schema_version'] == motion._SCHEMA
                            and reply.get('measure_version') == self.measurement['measure_version']
                            and isinstance(reply.get('record'), dict),
                            'Unexpected inline motion response version')
            raw = reply['record']
            if raw.get('status') != 'failed':
                submitted = (sample for chunk in request['chunks'] for sample in chunk['samples'])
                returned = raw.get('samples')
                motion._require(isinstance(returned, list)
                                and len(returned) == sum(len(chunk['samples']) for chunk in request['chunks'])
                                and all(original == decoded for original, decoded in zip(submitted, returned)),
                                'VP inline motion returned PTS that differ from the submitted sample inventory')
            row = motion._normalize(source, task.identity, raw)
            if row['coverage']['status'] == 'failed':
                return row, False
            path = self.cache_dir / (task.key + '.json')
            dump(path, {'cache_key': task.key, 'identity': task.identity, 'record': raw})
            return {**row, 'cache_key': task.key, 'cache_stamp': motion._file_stamp(path)}, False
        except OSError as error:
            return motion._failed(source, str(error)[:1000]), True
        except (ValueError, TypeError, KeyError, OverflowError, RuntimeError) as error:
            return motion._failed(source, str(error)[:1000]), False

    def _start(self):
        self.close()
        self._errors = tempfile.TemporaryFile(mode='w+t', encoding='utf-8', dir=self.state)
        argv = [*self.command, '--sampled-manifest', '-', '--ndjson', '--stream-input']
        try:
            self._process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=self._errors, text=True, encoding='utf-8')
        except (OSError, ValueError):
            self.close()
            raise

    def prestart(self):
        """Overlap cold VP startup with the first actual media capture."""
        if self._process is None:
            try: self._start()
            except (OSError, ValueError): pass  # The real request can retry startup.

    def _submit(self, request):
        if self._process is None or self._process.poll() is not None:
            self._start()
        process = self._process
        expired = Event()

        def expire():
            expired.set()
            if process.poll() is None:
                try: process.kill()
                except ProcessLookupError: pass

        timer = Timer(_REPLY_TIMEOUT_SECONDS, expire)
        timer.daemon = True
        timer.start()
        try:
            line = json.dumps({'schema_version': motion._SCHEMA, 'sources': [request]},
                              ensure_ascii=False, separators=(',', ':'))
            process.stdin.write(line + '\n')
            process.stdin.flush()
            response = process.stdout.readline()
            if not response:
                self._errors.seek(0)
                raise RuntimeError('VP inline motion worker stopped: ' + self._errors.read(600).strip())
            reply = json.loads(response)
            motion._require(isinstance(reply, dict), 'Invalid VP inline motion response')
            return reply
        except (OSError, ValueError, RuntimeError) as error:
            self.close()
            if expired.is_set():
                raise RuntimeError('VP inline motion worker timed out for the source') from error
            raise
        finally:
            timer.cancel()

    def close(self):
        process = self._process
        self._process = None
        if process is not None:
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            process.stdout.close()
        if self._errors is not None:
            self._errors.close()
            self._errors = None


def commit(manifest, source, row):
    records = manifest.setdefault('motion', {})
    previous = records.get(source['id'], {})
    if row == previous:
        return
    records[source['id']] = row
    if any(previous.get(key) != row[key] for key in ('source_context', 'coverage', 'intervals')):
        motion._invalidate_approval(manifest)
