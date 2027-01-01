"""Optional, rebuildable DuckDB cache for explicit DIT and published day indexes."""
from __future__ import annotations
import argparse
import csv
import datetime as dt
import fnmatch
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sys

from vlog_index.store import NAMING_INDEX_COLUMNS, digest, publication_bytes, publication_snapshot, read, current_visual_changes

TABLES = ('dit', 'sources', 'findings', 'clips', 'transcripts', 'transcript_utterances',
          'motion_interval_rows', 'motion_coverage_rows', 'screening_rows')
PUBLICATION_PARSER = 'query-parser-selection-v3'


def canonical_relative(value):
    if not isinstance(value, str) or not value:
        raise ValueError('Expected a nonempty relative POSIX path')
    parts = value.split('/')
    if (PurePosixPath(value).is_absolute() or any(p in ('', '.', '..') or p.endswith((' ', '.')) for p in parts)
            or any(c in value for c in '\\:*?"<>|\r\n\0')):
        raise ValueError('Unsafe or noncanonical relative path: ' + value)
    return value


def within(root, value):
    path = (root / canonical_relative(value)).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Path escapes library root: ' + value)
    return path


def path_key(value):
    return os.path.normcase(value)


def connect(path, readonly=False):
    try:
        import duckdb
    except ImportError as exc:
        raise RuntimeError('Query mode needs only the optional requirements-query.txt dependency') from exc
    path = Path(path)
    if readonly and not path.is_file():
        raise ValueError('Cache does not exist; run refresh first')
    if not readonly:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = duckdb.connect(str(path), read_only=readonly)
    if readonly:
        if db.execute('SELECT version FROM cache_schema').fetchall() != [(1,)]:
            db.close(); raise ValueError('Unsupported cache schema; rebuild using a new cache file')
        return db
    try:
        db.execute('CREATE TABLE IF NOT EXISTS cache_schema(version INTEGER)')
        versions = db.execute('SELECT version FROM cache_schema').fetchall()
        if not versions:
            db.execute('INSERT INTO cache_schema VALUES (1)')
        elif versions != [(1,)]:
            raise ValueError('Unsupported cache schema; rebuild using a new cache file')
        db.execute('''CREATE TABLE IF NOT EXISTS snapshots(
            scope VARCHAR PRIMARY KEY, library VARCHAR, kind VARCHAR, location VARCHAR,
            digest VARCHAR, last_success VARCHAR, checked_at VARCHAR, stale BOOLEAN, error VARCHAR);
        CREATE TABLE IF NOT EXISTS dit(scope VARCHAR, row_no INTEGER, library VARCHAR,
            relative_path VARCHAR, path_key VARCHAR, original_name VARCHAR, status VARCHAR,
            notes VARCHAR, sha256 VARCHAR, data VARCHAR);
        CREATE TABLE IF NOT EXISTS sources(scope VARCHAR, source_id VARCHAR, library VARCHAR,
            relative_path VARCHAR, path_key VARCHAR, status VARCHAR, archival_date VARCHAR,
            run_id VARCHAR, revision INTEGER, data VARCHAR);
        CREATE TABLE IF NOT EXISTS findings(scope VARCHAR, finding_id VARCHAR, kind VARCHAR,
            title VARCHAR, reason VARCHAR, geography VARCHAR, data VARCHAR);
        CREATE TABLE IF NOT EXISTS clips(scope VARCHAR, finding_id VARCHAR, clip_no INTEGER,
            source_id VARCHAR, start_s DOUBLE, end_s DOUBLE, precision VARCHAR, evidence VARCHAR);
        CREATE TABLE IF NOT EXISTS transcripts(scope VARCHAR, source_id VARCHAR, segment_no INTEGER,
            start_s DOUBLE, end_s DOUBLE, precision VARCHAR, text VARCHAR, evidence VARCHAR, data VARCHAR);
        CREATE TABLE IF NOT EXISTS transcript_utterances(scope VARCHAR, source_id VARCHAR, utterance_no INTEGER,
            utterance_id VARCHAR, parent_id VARCHAR, parent_ids VARCHAR[], start_s DOUBLE, end_s DOUBLE,
            precision VARCHAR, text VARCHAR, data VARCHAR);
        CREATE TABLE IF NOT EXISTS motion_interval_rows(scope VARCHAR, source_id VARCHAR, interval_id VARCHAR,
            start_s DOUBLE, end_s DOUBLE, last_observed_s DOUBLE, kind VARCHAR, acceleration VARCHAR, data VARCHAR);
        CREATE TABLE IF NOT EXISTS motion_coverage_rows(scope VARCHAR, source_id VARCHAR, status VARCHAR,
            speech_status VARCHAR, data VARCHAR);
        CREATE TABLE IF NOT EXISTS screening_rows(scope VARCHAR, source_id VARCHAR, frame_id VARCHAR,
            time_s DOUBLE, kind VARCHAR, status VARCHAR, data VARCHAR);
        CREATE OR REPLACE VIEW media AS SELECT
            s.scope AS analysis_scope, d.scope AS dit_scope, s.source_id,
            coalesce(s.library,d.library) AS library, coalesce(s.relative_path,d.relative_path) AS relative_path,
            CASE WHEN coalesce(s.relative_path,d.relative_path)<>'' THEN
                coalesce(s.library,d.library)||'/'||coalesce(s.relative_path,d.relative_path) ELSE NULL END AS original_path,
            d.original_name, d.status AS dit_status, d.notes, d.sha256, d.data AS dit_data,
            s.status AS analysis_status, s.archival_date, s.run_id, s.revision, s.data AS source_data,
            coalesce(ds.stale,false) OR coalesce(ss.stale,false) AS stale,
            ds.last_success AS dit_last_success, ss.last_success AS analysis_last_success,
            ds.location AS dit_index, ss.location AS publication
        FROM sources s FULL OUTER JOIN dit d ON s.library=d.library AND s.path_key=d.path_key AND d.path_key<>''
        LEFT JOIN snapshots ss ON ss.scope=s.scope LEFT JOIN snapshots ds ON ds.scope=d.scope;
        CREATE OR REPLACE VIEW events AS SELECT f.*, p.library, p.location AS publication,
            p.stale, p.last_success FROM findings f JOIN snapshots p USING(scope);
        CREATE OR REPLACE VIEW segments AS SELECT f.kind,f.title,f.reason,f.geography,c.*,
            m.library,m.relative_path,m.original_path,m.archival_date,m.run_id,m.revision,
            m.dit_status,m.analysis_status,m.stale,m.analysis_last_success AS last_success,
            m.publication,m.dit_index,m.analysis_last_success,m.dit_last_success
        FROM clips c JOIN findings f USING(scope,finding_id)
        JOIN media m ON m.analysis_scope=c.scope AND m.source_id=c.source_id;
        CREATE OR REPLACE VIEW transcriptions AS SELECT t.*,m.library,m.relative_path,m.original_path,
            m.archival_date,m.run_id,m.revision,m.dit_status,m.analysis_status,m.stale,
            m.analysis_last_success AS last_success,
            m.publication,m.dit_index,m.analysis_last_success,m.dit_last_success
        FROM transcripts t JOIN media m ON m.analysis_scope=t.scope AND m.source_id=t.source_id;
        CREATE OR REPLACE VIEW utterances AS SELECT u.*,m.library,m.relative_path,m.original_path,
            m.archival_date,m.run_id,m.revision,m.dit_status,m.analysis_status,m.stale,
            m.analysis_last_success AS last_success,
            m.publication,m.dit_index,m.analysis_last_success,m.dit_last_success
        FROM transcript_utterances u JOIN media m ON m.analysis_scope=u.scope AND m.source_id=u.source_id;
        CREATE OR REPLACE VIEW technical_intervals AS SELECT t.*,m.library,m.relative_path,m.original_path,
            m.archival_date,m.run_id,m.revision,m.stale,m.publication,m.analysis_last_success AS last_success
        FROM motion_interval_rows t JOIN media m ON m.analysis_scope=t.scope AND m.source_id=t.source_id;
        CREATE OR REPLACE VIEW motion_coverage AS SELECT c.*,m.library,m.relative_path,m.original_path,
            m.archival_date,m.run_id,m.revision,m.stale,m.publication,m.analysis_last_success AS last_success
        FROM motion_coverage_rows c JOIN media m ON m.analysis_scope=c.scope AND m.source_id=c.source_id WHERE c.data IS NOT NULL;
        CREATE OR REPLACE VIEW screening AS SELECT p.*,m.library,m.relative_path,m.original_path,
            m.archival_date,m.run_id,m.revision,m.stale,m.publication,m.analysis_last_success AS last_success
        FROM screening_rows p JOIN media m ON m.analysis_scope=p.scope AND m.source_id=p.source_id;''')
    except Exception:
        db.close(); raise
    return db


def configured_units(config, known=()):
    if config.get('schema') != 1 or not isinstance(config.get('libraries'), list) or not config['libraries']:
        raise ValueError('Config requires schema=1 and a nonempty libraries list')
    units = []; roots = set(); locations = set()
    for library in config['libraries']:
        root = Path(library['root'])
        if not root.is_absolute(): raise ValueError('Library root must be absolute')
        root = root.resolve(); key = os.path.normcase(str(root))
        if key in roots: raise ValueError('Duplicate library root')
        roots.add(key)
        entries = [('dit', library['index'])] if library.get('index') else []
        pubs = list(library.get('publications', []))
        patterns = library.get('publication_globs', [])
        if not isinstance(patterns,list): raise ValueError('publication_globs must be a list')
        for pattern in patterns:
            if not isinstance(pattern,str) or '**' in pattern or len(pattern.split('/'))>5:
                raise ValueError('Use fixed-depth publication globs (at most five levels; no **)')
            canonical_relative(pattern.replace('*','x'))
            units.append((digest([key,'discovery',pattern]),root,'discovery',root/pattern))
            for old_library,old_kind,old_location in known:
                if old_library!=str(root) or old_kind!='publication': continue
                relative = Path(old_location).relative_to(root).as_posix()
                if len(relative.split('/'))==len(pattern.split('/')) and all(fnmatch.fnmatchcase(a,b) for a,b in zip(relative.split('/'),pattern.split('/'))):
                    pubs.append(relative)
            try:
                pubs.extend(p.relative_to(root).as_posix() for p in discover(root,pattern))
            except OSError:
                pass  # A discovery unit records the error; known days remain readable/stale.
        pubs = list(dict.fromkeys(pubs))
        if not isinstance(library.get('publications',[]),list): raise ValueError('publications must be a list of exact day directories')
        entries += [('publication', value) for value in pubs]
        if not entries and not patterns: raise ValueError('Library needs an index or publication directory')
        for kind, relative in entries:
            location = within(root, relative)
            if excluded(Path(relative)):
                raise ValueError('Use formal publication/index locations, excluding backup/revision/temp paths')
            identity = (key, os.path.normcase(str(location)))
            if identity in locations: raise ValueError('Duplicate input location')
            locations.add(identity)
            units.append((digest([key, kind, identity[1]]), root, kind, location))
    return units


def excluded(path):
    # Match directory labels/version suffixes, not words inside a travel theme
    # such as 历史博物馆. Explicit paths and discovery share this boundary.
    labels=r'(revisions?|backups?|history|archive|temp|tmp|修订|备份|临时|历史|历史备份|历史版本|修订版本)'
    return any(part.startswith('.') or re.search(r'(^|[_ -])'+labels+r'(?:[_ -]?\d+)?($|[_ -])',part,re.I)
               for part in path.parts)


def discover(root, pattern):
    current = [root]
    for component in pattern.split('/'):
        following = []
        for parent in current:
            with os.scandir(parent) as entries:
                for entry in entries:
                    if fnmatch.fnmatchcase(entry.name,component) and entry.is_dir(follow_symlinks=False):
                        candidate = Path(entry.path)
                        if candidate.is_symlink() or (hasattr(candidate,'is_junction') and candidate.is_junction()):
                            continue
                        if not candidate.resolve().is_relative_to(root): raise ValueError('Discovery path escapes library')
                        if not excluded(candidate.relative_to(root)):
                            following.append(candidate)
        current = following
    return sorted(current)


def dit_rows(root, location):
    raw = location.read_bytes()
    if not raw.startswith(b'\xef\xbb\xbf'): raise ValueError('DIT index must use UTF-8 BOM')
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    if tuple(reader.fieldnames or ()) != NAMING_INDEX_COLUMNS: raise ValueError('Unsupported DIT index schema')
    rows = list(reader); seen = set()
    for row in rows:
        if None in row or any(value is None for value in row.values()): raise ValueError('Malformed DIT CSV row')
        relative = row['路径']
        if relative:
            within(root, relative); key = path_key(relative)
            if key in seen: raise ValueError('Duplicate current DIT path')
            seen.add(key)
        if row['SHA256'] and not re.fullmatch('[a-fA-F0-9]{64}', row['SHA256']): raise ValueError('Invalid DIT SHA256')
        if row['大小'] and not row['大小'].isdigit(): raise ValueError('Invalid DIT size')
    if location.read_bytes() != raw: raise ValueError('DIT index changed during read')
    return hashlib.sha256(raw).hexdigest(), rows


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def interval(value):
    start, end = value['start'], value['end']
    if any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) for n in (start, end)) or start < 0 or end < start:
        raise ValueError('Invalid clip/transcript interval')
    if value.get('precision') not in ('sampled_frames', 'decoded_frame_pts', 'chunk', 'service_segment', 'video_interval'):
        raise ValueError('Unsupported clip/transcript precision')
    return start, end, value['precision']


def publication_rows(root, location, previous=None, *, include_selection=False):
    candidate = publication_bytes(location)
    byte_digest = candidate[2]
    checksum = digest([PUBLICATION_PARSER, byte_digest])
    if previous == checksum:
        return checksum, None
    snap = publication_snapshot(location, candidate=candidate)
    index, transcript = snap['index'], snap['transcript']
    if index.get('archival_date') is not None:
        if not isinstance(index['archival_date'],str): raise ValueError('Invalid publication date')
        dt.date.fromisoformat(index['archival_date'])
    if index.get('status') not in ('complete', 'terminal_with_gaps') or transcript.get('status') != index['status']:
        raise ValueError('Publication is incomplete or statuses conflict')
    if not isinstance(index.get('sources'), list) or not isinstance(transcript.get('sources'), dict):
        raise ValueError('Unsupported publication source structure')
    sources = {}; paths = set()
    for source in index['sources']:
        if not isinstance(source,dict) or not isinstance(source.get('status'),str): raise ValueError('Invalid publication source')
        sid = source['id']
        if not isinstance(sid,str) or not sid or sid in sources: raise ValueError('Duplicate/invalid local source ID')
        relative_source=source['relative_path']
        if not isinstance(relative_source,str): raise ValueError('Invalid analysis source path')
        # Schema 1 publishers on Windows used str(Path.relative_to(...)).
        # DIT remains strictly POSIX; normalize only this documented producer field.
        current = within(location, relative_source.replace('\\','/'))
        if not current.is_relative_to(root): raise ValueError('Analysis source escapes library')
        relative = current.relative_to(root).as_posix()
        if path_key(relative) in paths: raise ValueError('Duplicate analysis source path')
        paths.add(path_key(relative)); sources[sid] = (source, relative)
    for category in ('events', 'interest_points'):
        if not isinstance(index.get(category), list): raise ValueError('Unsupported finding structure')
        for finding in index[category]:
            if not isinstance(finding,dict) or any(not isinstance(finding.get(k),str) for k in ('title','reason')):
                raise ValueError('Invalid finding text')
            if not isinstance(finding.get('clips'), list) or not finding['clips']: raise ValueError('Finding requires clips')
            for clip in finding['clips']:
                if clip['source_id'] not in sources: raise ValueError('Unknown finding source')
                interval(clip)
                if not isinstance(clip.get('evidence_ids'), list): raise ValueError('Missing finding evidence')
    frame_rows=index.get('evidence_frames',[])
    if not isinstance(frame_rows,list) or any(not isinstance(f,dict) or not isinstance(f.get('id'),str) or not f['id'].strip() for f in frame_rows):raise ValueError('Invalid published frame evidence')
    evidence={f['id']:f for f in frame_rows}
    if len(evidence)!=len(frame_rows):raise ValueError('Duplicate published frame ID')
    for entry in index.get('visual_changes',[]):
        if not isinstance(entry,dict) or set(entry)!={'review_id','change'}:raise ValueError('Invalid published visual change')
        if not isinstance(entry['review_id'],str) or not entry['review_id'].strip():raise ValueError('Visual change requires a nonblank review ID')
        c=entry['change']
        if not isinstance(c,dict) or set(c)!={'topic','claim_type','description','clip','confidence','limits','needs_playback'}:raise ValueError('Invalid published visual change schema')
        if c['topic'] not in ('composition','subject_action','lighting','occlusion','edit_cue') or c['confidence'] not in ('high','medium','low'):raise ValueError('Invalid visual change topic/confidence')
        if not isinstance(c['description'],str) or not c['description'].strip() or not isinstance(c['limits'],list) or not c['limits'] or any(not isinstance(s,str) or not s.strip() for s in c['limits']):raise ValueError('Visual change needs nonblank facts and uncertainty limits')
        clip=c['clip']
        if not isinstance(clip,dict) or set(clip)!={'source_id','start','end','precision','evidence_ids'}:raise ValueError('Invalid visual change clip schema')
        a,b,precision=interval(clip);ids=clip.get('evidence_ids',[])
        if not isinstance(ids,list) or any(not isinstance(fid,str) or not fid.strip() for fid in ids):raise ValueError('Invalid visual frame IDs')
        if clip['source_id'] not in sources or precision!='sampled_frames' or len(ids)<2 or len(ids)!=len(set(ids)) or any(fid not in evidence or evidence[fid]['source_id']!=clip['source_id'] for fid in ids):raise ValueError('Invalid visual change source/frame evidence')
        times=[evidence[fid]['time'] for fid in ids]
        if any(type(t) not in (int,float) or not math.isfinite(t) for t in times):raise ValueError('Invalid actual visual evidence time')
        if times!=sorted(set(times)) or abs(a-min(times))>1e-6 or abs(b-max(times))>1e-6:raise ValueError('Visual change must envelope distinct actual sampled frame times')
        if c.get('claim_type') not in ('visible_change','camera_motion_inference') or c.get('needs_playback') is not True or not c.get('limits') or not isinstance(c.get('description'),str):raise ValueError('Missing visual change uncertainty/claim type')
    for sid, result in transcript['sources'].items():
        if sid not in sources: raise ValueError('Unknown transcript source')
        if not isinstance(result,dict) or not isinstance(result.get('segments',[]),list): raise ValueError('Invalid transcript result')
        for segment in result.get('segments', []):
            if not isinstance(segment,dict) or not isinstance(segment.get('text',''),str): raise ValueError('Invalid transcript text')
            if segment.get('source_id', sid) != sid: raise ValueError('Transcript source mismatch')
            if segment.get('precision')=='video_interval': raise ValueError('Transcript cannot claim video precision')
            interval(segment)
    geography=index.get('geography',{})
    if not isinstance(geography,dict) or not isinstance(geography.get('associations',[]),list): raise ValueError('Invalid geography structure')
    for association in geography.get('associations',[]):
        if not isinstance(association,dict) or not isinstance(association.get('finding_key'),str): raise ValueError('Invalid geography association')
    motion, coverage = [], {}
    published_coverage = index.get('coverage')
    if 'technical_intervals' in index or (isinstance(published_coverage, dict) and 'motion' in published_coverage):
        from vlog_index.selection_query import motion_publication
        motion, coverage = motion_publication(index, sources)
    screening = []
    if 'screening' in index or any('display' in source for source, _ in sources.values()):
        from vlog_index.selection_query import screening_publication
        screening = screening_publication(index, sources, evidence)
    prior_parser = 'query-parser-utterances-v1' if 'utterances' in transcript else 'query-parser-visual-v2'
    if 'screening' not in index and previous in (digest(['query-parser-selection-v1', byte_digest]),
                                                 digest(['query-parser-selection-v2', byte_digest])):
        return checksum, None
    if 'screening' not in index and 'technical_intervals' not in index and previous in (
            digest([prior_parser, byte_digest]), digest(['query-parser-utterances-v2', byte_digest])):
        return checksum, None
    rows = (index, transcript, sources)
    if include_selection:
        rows += (motion, coverage, screening)
    return checksum, rows


def replace_unit(db, scope, root, kind, data):
    for table in TABLES:
        db.execute(f'DELETE FROM {table} WHERE scope=?', [scope])
    library = str(root)
    if kind == 'dit':
        for number, row in enumerate(data):
            db.execute('INSERT INTO dit VALUES (?,?,?,?,?,?,?,?,?,?)', [scope,number,library,row['路径'],path_key(row['路径']),
                row['原名'],row['状态'],row['备注'],row['SHA256'],json_text(row)])
        return
    index, transcript, sources, motion, coverage, screening = data
    for sid, (source, relative) in sources.items():
        db.execute('INSERT INTO sources VALUES (?,?,?,?,?,?,?,?,?,?)', [scope,sid,library,relative,path_key(relative),
            source.get('status'),index.get('archival_date'),index['run_id'],index.get('revision',1),json_text(source)])
    geography = {a['finding_key']: a for a in index.get('geography',{}).get('associations',[])}
    for category, kind in (('events','event'),('interest_points','interest_point')):
        for number, finding in enumerate(index[category], 1):
            fid = f'{kind}:{number}'
            matches = [a for key,a in geography.items() if key.startswith(f'{kind}:{number:02}:')]
            geo = matches[0] if len(matches)==1 else None
            db.execute('INSERT INTO findings VALUES (?,?,?,?,?,?,?)', [scope,fid,kind,finding['title'],finding['reason'],json_text(geo),json_text(finding)])
            for clip_no, clip in enumerate(finding['clips']):
                start,end,precision = interval(clip)
                db.execute('INSERT INTO clips VALUES (?,?,?,?,?,?,?,?)', [scope,fid,clip_no,clip['source_id'],start,end,precision,json_text(clip['evidence_ids'])])
    for number,entry in enumerate(current_visual_changes(index),1):
        c=entry['change'];fid=f'visual_change:{number}';clip=c['clip'];start,end,precision=interval(clip)
        db.execute('INSERT INTO findings VALUES (?,?,?,?,?,?,?)',[scope,fid,'visual_change',c['topic']+': '+c['claim_type'],c['description'],json_text(None),json_text(entry)])
        db.execute('INSERT INTO clips VALUES (?,?,?,?,?,?,?,?)',[scope,fid,0,clip['source_id'],start,end,precision,json_text(clip['evidence_ids'])])
    transcripts = [
        (scope, sid, number, *interval(segment), segment.get('text', ''),
         json_text([segment['id']] if segment.get('id') else []), json_text(segment))
        for sid, result in transcript['sources'].items()
        for number, segment in enumerate(result.get('segments', []))
    ]
    if transcripts:
        db.execute('''INSERT INTO transcripts SELECT unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),
            unnest(?::INTEGER[]),unnest(?::DOUBLE[]),unnest(?::DOUBLE[]),unnest(?::VARCHAR[]),
            unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),unnest(?::VARCHAR[])''',
            [list(column) for column in zip(*transcripts)])
    utterance_rows = [
        (scope, sid, number, row['id'], row['parent_id'], row.get('parent_ids', [row['parent_id']]),
         row['start'], row['end'], row['precision'], row['text'], json_text(row))
        for sid, rows in transcript.get('utterances', {}).items()
        for number, row in enumerate(rows)
    ]
    if utterance_rows:
        db.execute('''INSERT INTO transcript_utterances SELECT unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),
            unnest(?::INTEGER[]),unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),unnest(?::VARCHAR[][]),
            unnest(?::DOUBLE[]),unnest(?::DOUBLE[]),unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),unnest(?::VARCHAR[])''',
            [list(column) for column in zip(*utterance_rows)])
    if motion:
        intervals = [(scope, row['source_id'], row['id'], row['start'], row['end'], row['last_observed_time'],
                      row['kind'], row['acceleration'], json_text(row)) for row in motion]
        db.execute('''INSERT INTO motion_interval_rows SELECT unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),
            unnest(?::VARCHAR[]),unnest(?::DOUBLE[]),unnest(?::DOUBLE[]),unnest(?::DOUBLE[]),unnest(?::VARCHAR[]),
            unnest(?::VARCHAR[]),unnest(?::VARCHAR[])''', [list(column) for column in zip(*intervals)])
    if sources and (coverage or 'screening' in index):
        coverage_rows = [(scope, sid, coverage.get(sid, {}).get('status', 'not_measured'),
                          transcript['sources'].get(sid, {}).get('status'),
                          json_text(coverage[sid]) if sid in coverage else None) for sid in sources]
        db.execute('''INSERT INTO motion_coverage_rows SELECT unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),
            unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),unnest(?::VARCHAR[])''',
            [list(column) for column in zip(*coverage_rows)])
    if screening:
        points = [(scope, row['source_id'], row['frame_id'], row['time'], row['kind'], row['status'], json_text(row))
                  for row in screening]
        db.execute('''INSERT INTO screening_rows SELECT unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),
            unnest(?::VARCHAR[]),unnest(?::DOUBLE[]),unnest(?::VARCHAR[]),unnest(?::VARCHAR[]),unnest(?::VARCHAR[])''',
            [list(column) for column in zip(*points)])


def refresh(db, config):
    known = db.execute('SELECT library,kind,location FROM snapshots').fetchall()
    units = configured_units(config,known); results = []
    for scope, root, kind, location in units:
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            old = db.execute('SELECT digest FROM snapshots WHERE scope=?', [scope]).fetchone()
            previous = old[0] if old else None
            if kind=='discovery':
                discovered = discover(root,location.relative_to(root).as_posix())
                checksum,data = digest([str(p) for p in discovered]),None
                changed = previous != checksum
            elif kind=='publication':
                checksum, data = publication_rows(root, location, previous, include_selection=True)
                changed = data is not None
            else:
                checksum, data = dit_rows(root, location)
                changed = previous != checksum
            db.execute('BEGIN TRANSACTION')
            try:
                if changed and kind!='discovery': replace_unit(db, scope, root, kind, data)
                db.execute('INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?,?,?,?,?)',
                    [scope,str(root),kind,str(location),checksum,now,now,False,None])
                db.execute('COMMIT')
            except Exception:
                db.execute('ROLLBACK'); raise
            results.append({'location':str(location),'changed':changed,'stale':False})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Keep the last successful snapshot, including on disconnected NAS roots.
            old = db.execute('SELECT digest,last_success FROM snapshots WHERE scope=?', [scope]).fetchone()
            db.execute('INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?,?,?,?,?)',
                [scope,str(root),kind,str(location),old[0] if old else None,old[1] if old else None,now,True,str(exc)])
            results.append({'location':str(location),'stale':True,'error':str(exc)})
    # Removing a configured input explicitly removes only its cache rows.
    active = {unit[0] for unit in units}
    for (scope,) in db.execute('SELECT scope FROM snapshots').fetchall():
        if scope not in active:
            db.execute('BEGIN TRANSACTION')
            try:
                for table in (*TABLES, 'snapshots'): db.execute(f'DELETE FROM {table} WHERE scope=?', [scope])
                db.execute('COMMIT')
            except Exception:
                db.execute('ROLLBACK'); raise
    return results


def _search_filters(keyword, library, path, status, date):
    sql = ''
    params = []
    if keyword:
        searchable = "coalesce(title,'')||' '||coalesce(text,'')||' '||coalesce(relative_path,'')||' '||coalesce(geography,'')||' '||coalesce(dit_status,'')||' '||coalesce(analysis_status,'')"
        sql += f' AND contains(lower({searchable}),lower(?))'
        params.append(keyword)
    for column, value in (('library', library), ('archival_date', date)):
        if value is not None:
            sql += f' AND {column}=?'
            params.append(value)
    if path is not None:
        sql += " AND contains(coalesce(relative_path,''),?)"
        params.append(path)
    if status is not None:
        sql += ' AND (dit_status=? OR analysis_status=?)'
        params += [status, status]
    return sql, params


def _has_utterances(db, keyword):
    import duckdb
    try:
        if keyword:
            return db.execute('''SELECT EXISTS (SELECT 1 FROM transcript_utterances
                WHERE contains(lower(text),lower(?)))''', [keyword]).fetchone()[0]
        return db.execute('SELECT EXISTS (SELECT 1 FROM transcript_utterances)').fetchone()[0]
    except duckdb.CatalogException:
        # An old cache stays usable read-only before the next refresh adds the table.
        return False


def search(db, keyword='', kind=None, library=None, path=None, status=None, date=None, limit=50):
    if not 1 <= limit <= 10000:
        raise ValueError('limit must be 1..10000')
    include_utterances = kind in (None, 'transcript', 'utterance') and _has_utterances(db, keyword)
    if kind == 'utterance' and not include_utterances:
        return []
    share_media = include_utterances and kind is None
    media_table = 'scoped_media' if share_media else 'media'
    extra = ', NULL::VARCHAR AS utterance_data, NULL::INTEGER AS utterance_no' if include_utterances else ''
    selections = []
    if kind not in ('transcript', 'utterance'):
        selections.append(f'''SELECT 'media' AS kind,source_id,coalesce(original_name,relative_path) AS title,notes AS text,
            library,relative_path,original_path,NULL::DOUBLE AS start_s,NULL::DOUBLE AS end_s,
            NULL::VARCHAR AS precision,NULL::VARCHAR AS evidence,NULL::VARCHAR AS geography,
            archival_date,dit_status,analysis_status,stale,run_id,revision,
            coalesce(dit_last_success,analysis_last_success) AS last_success,
            publication,dit_index,analysis_last_success,dit_last_success{extra} FROM {media_table}''')
        if share_media:
            selections.append(f'''SELECT f.kind,c.source_id,f.title,f.reason AS text,m.library,m.relative_path,m.original_path,
                c.start_s,c.end_s,c.precision,c.evidence,f.geography,m.archival_date,m.dit_status,m.analysis_status,m.stale,
                m.run_id,m.revision,m.analysis_last_success AS last_success,m.publication,m.dit_index,
                m.analysis_last_success,m.dit_last_success{extra}
                FROM clips c JOIN findings f USING(scope,finding_id)
                JOIN scoped_media m ON m.analysis_scope=c.scope AND m.source_id=c.source_id''')
        else:
            selections.append('''SELECT kind,source_id,title,reason AS text,library,relative_path,original_path,start_s,end_s,precision,evidence,
                geography,archival_date,dit_status,analysis_status,stale,run_id,revision,last_success,
                publication,dit_index,analysis_last_success,dit_last_success FROM segments''')
    if not include_utterances and kind in (None, 'transcript'):
        selections.append('''SELECT 'transcript' AS kind,source_id,text AS title,text,library,relative_path,original_path,
            start_s,end_s,precision,evidence,NULL AS geography,archival_date,dit_status,analysis_status,stale,run_id,revision,
            last_success,publication,dit_index,analysis_last_success,dit_last_success FROM transcriptions''')
    cte = ''
    params = []
    if include_utterances:
        scope_cte = ''
        if share_media:
            scope_filters, params = _search_filters('', library, path, status, date)
            scope_cte = f'scoped_media AS MATERIALIZED (SELECT * FROM media WHERE TRUE{scope_filters}), '
        if keyword:
            params.append(keyword)
            scope_cte += 'spoken_keyword AS (SELECT lower(?) AS term), '
        if keyword and kind != 'utterance':
            sentence_select = '''SELECT u.*,length(lower(text))-length(replace(lower(text),term,'')) AS matched_characters
                FROM transcript_utterances u CROSS JOIN spoken_keyword WHERE contains(lower(text),term)'''
        elif keyword:
            sentence_select = '''SELECT u.* FROM transcript_utterances u CROSS JOIN spoken_keyword WHERE contains(lower(text),term)'''
        else:
            sentence_select = 'SELECT * FROM transcript_utterances'
        cte = f'WITH {scope_cte}matched_utterances AS ({sentence_select}) '
        speech_rows = '''SELECT 'utterance' AS kind,scope,source_id,text,start_s,end_s,precision,
            to_json(parent_ids)::VARCHAR AS evidence,data AS utterance_data,utterance_no FROM matched_utterances'''
        if kind != 'utterance':
            if keyword:
                cte += ''' , covered_parents AS (SELECT scope,source_id,parent_id,sum(matched_characters) AS matched_chars
                    FROM (SELECT scope,source_id,unnest(parent_ids) AS parent_id,matched_characters FROM matched_utterances)
                    GROUP BY scope,source_id,parent_id) '''
                raw_keyword = 'CROSS JOIN spoken_keyword'
                entire_match = "AND p.matched_chars>=length(lower(t.text))-length(replace(lower(t.text),term,''))"
            else:
                cte += ''' , covered_parents AS (SELECT scope,source_id,unnest(parent_ids) AS parent_id
                    FROM matched_utterances) '''
                raw_keyword = entire_match = ''
            speech_rows += f''' UNION ALL SELECT 'transcript',t.scope,t.source_id,t.text,t.start_s,t.end_s,t.precision,
                t.evidence,NULL::VARCHAR,NULL::INTEGER FROM transcripts t {raw_keyword} WHERE NOT EXISTS (
                    SELECT 1 FROM covered_parents p WHERE p.scope=t.scope AND p.source_id=t.source_id
                    AND p.parent_id=json_extract_string(t.evidence,'$[0]') {entire_match})'''
        selections.append(f'''SELECT a.kind,a.source_id,a.text AS title,a.text,m.library,m.relative_path,m.original_path,
            a.start_s,a.end_s,a.precision,a.evidence,NULL AS geography,m.archival_date,m.dit_status,m.analysis_status,m.stale,
            m.run_id,m.revision,m.analysis_last_success AS last_success,m.publication,m.dit_index,
            m.analysis_last_success,m.dit_last_success,a.utterance_data,a.utterance_no
            FROM ({speech_rows}) a JOIN {media_table} m ON m.analysis_scope=a.scope AND m.source_id=a.source_id''')
    sql = cte + 'SELECT * FROM (' + ' UNION ALL '.join(selections) + ') results WHERE TRUE'
    filters, filter_params = _search_filters(keyword, None, None, None, None) if share_media else (
        _search_filters(keyword, library, path, status, date))
    sql += filters
    params += filter_params
    if kind == 'transcript':
        sql += " AND kind IN ('transcript', 'utterance')"
    elif kind is not None:
        sql += ' AND kind=?'
        params.append(kind)
    if include_utterances:
        precision_first = "CASE WHEN kind='utterance' AND precision='service_segment' THEN 0 WHEN kind='utterance' THEN 1 ELSE 2 END"
        if kind in ('transcript', 'utterance'):
            sql += f' ORDER BY {precision_first},library,relative_path,start_s,utterance_no'
        else:
            sql += f''' ORDER BY library,relative_path,CASE WHEN kind='utterance' THEN 'transcript' ELSE kind END,
                {precision_first},start_s,utterance_no'''
    else:
        sql += ' ORDER BY library,relative_path,kind,start_s'
    result = db.execute(sql + ' LIMIT ?', params + [limit])
    columns = [c[0] for c in result.description]
    rows = [dict(zip(columns,row)) for row in result.fetchall()]
    for row in rows:
        for key in ('evidence','geography'):
            if row[key] is not None: row[key] = json.loads(row[key])
        row.pop('utterance_no', None)
        evidence = row.pop('utterance_data', None)
        if evidence is not None:
            utterance = json.loads(evidence)
            row.update(utterance_id=utterance['id'], parent_id=utterance['parent_id'], parent_ids=row['evidence'],
                       text_status=utterance.get('text_status', 'unverified'), review_reasons=utterance['review_reasons'],
                       alternate_texts=utterance.get('alternate_texts', []),
                       alternate_text_evidence=utterance.get('alternate_text_evidence', []))
            if 'anchors' in utterance:
                row['anchors'] = utterance['anchors']
    return rows


def _selection_evidence(db, table, members, text=None, *, optional=True, speech_states=None):
    from collections import defaultdict
    import duckdb
    scopes, sources = zip(*members)
    state_column = ',e.speech_status' if speech_states is not None else ''
    sql = f'''WITH selected AS (SELECT unnest(?::VARCHAR[]) AS scope,unnest(?::VARCHAR[]) AS source_id)
        SELECT e.scope,e.source_id,e.data{state_column} FROM {table} e JOIN selected s USING(scope,source_id)'''
    params = [list(scopes), list(sources)]
    if text is not None:
        sql += ' WHERE contains(lower(e.text),lower(?))'
        params.append(text)
    grouped = defaultdict(list)
    try:
        records = db.execute(sql, params).fetchall()
    except duckdb.CatalogException:
        if not optional:
            raise
        return grouped  # A pre-selection cache can still be opened read-only.
    for scope, source_id, data, *state in records:
        key = (scope, source_id)
        if data is not None:
            grouped[key].append(json.loads(data))
        if speech_states is not None:
            speech_states[key] = state[0]
    return grouped


def _selection_speech(db, members, text):
    if text is None:
        return {}
    sentences = _selection_evidence(db, 'transcript_utterances', members, text)
    parents = _selection_evidence(db, 'transcripts', members, text, optional=False)
    from collections import Counter
    term = text.lower()
    result = {}
    for key in parents.keys() | sentences.keys():
        children = sentences[key]
        covered = Counter()
        for row in children:
            occurrences = row['text'].lower().count(term)
            for parent in row.get('parent_ids', [row['parent_id']]):
                covered[parent] += occurrences
        combined = ([{**row, 'kind': 'utterance'} for row in children]
                    + [{**row, 'kind': 'transcript'} for row in parents[key]
                       if row['text'].lower().count(term) > covered[row.get('id')]])
        result[key] = sorted(combined, key=lambda row: (row['start'], row['end'], row.get('id', '')))
    return result


def _parse_selection_window(value, *, point=False):
    expected = 1 if point else 2
    numbers = value.split(':')
    if len(numbers) != expected:
        raise ValueError('Enter a selection point in seconds' if point else 'Enter a selection range as START:END')
    values = [float(number) for number in numbers]
    if not all(math.isfinite(number) and number >= 0 for number in values) or (
            not point and values[1] <= values[0]):
        raise ValueError('Selection start/end must be finite, nonnegative and ordered')
    return {'start': values[0], 'end': None if point else values[1]}


def _parse_screening_filters(value):
    from vlog_index.selection_query import SCREENING_KINDS, SCREENING_STATUSES
    filters = {}
    fields = value.split(',') if isinstance(value, str) else [f'{key}:{status}' for key, status in value.items()]
    for field in fields:
        kind, _, status = field.partition(':')
        if kind not in SCREENING_KINDS or status not in SCREENING_STATUSES or kind in filters:
            raise ValueError('Screening requires unique KIND:STATUS selectors')
        filters[kind] = status
    return filters


def select(db, *, motions=None, acceleration=None, min_seconds=0, time_window=None, text=None,
           aspect=None, max_jitter=None, min_direction=None, min_fps=None, source_id=None,
           library=None, path=None, status=None, date=None, limit=50, screening=None):
    from vlog_index.selection_query import ACCELERATIONS, ASPECTS, MOTION_KINDS, select_source
    if not 1 <= limit <= 10000:
        raise ValueError('limit must be 1..10000')
    if motions is not None:
        motions = set(motions.split(',') if isinstance(motions, str) else motions)
        if not motions or not motions <= set(MOTION_KINDS):
            raise ValueError('Unknown motion classification')
    if (acceleration is not None and acceleration not in ACCELERATIONS) or (aspect is not None and aspect not in ASPECTS):
        raise ValueError('Unknown acceleration or aspect filter')
    if not all(value is None or (type(value) in (int, float) and math.isfinite(value) and value >= 0)
               for value in (min_seconds, max_jitter, min_direction, min_fps)) or min_seconds is None or (
            min_direction is not None and min_direction > 1):
        raise ValueError('Invalid nonnegative selection metric or direction fraction')
    if text is not None and not text.strip():
        raise ValueError('Selection text cannot be blank')
    screening_filters = _parse_screening_filters(screening) if screening is not None else {}
    if time_window is not None:
        if not isinstance(time_window, dict) or set(time_window) != {'start', 'end'}:
            raise ValueError('Selection window requires source start/end seconds')
        start, end = time_window['start'], time_window['end']
        if (type(start) not in (int, float) or not math.isfinite(start) or start < 0 or (end is not None and (
                type(end) not in (int, float) or not math.isfinite(end) or end <= start))):
            raise ValueError('Selection start/end must be finite, nonnegative and ordered')
    filters, params = _search_filters('', library, path, status, date)
    if source_id is not None:
        filters += ' AND source_id=?'
        params.append(source_id)
    cursor = db.execute(f'''SELECT analysis_scope,source_id,library,relative_path,original_path,publication,
        archival_date,run_id,revision,analysis_status,dit_status,stale,analysis_last_success,source_data
        FROM media WHERE analysis_scope IS NOT NULL{filters} ORDER BY library,relative_path,publication''', params)
    names = [field[0] for field in cursor.description]
    sources = [dict(zip(names, row)) for row in cursor.fetchall()]
    if not sources:
        return []
    members = [(source['analysis_scope'], source['source_id']) for source in sources]
    intervals = _selection_evidence(db, 'motion_interval_rows', members)
    speech_status = {}
    coverage = _selection_evidence(db, 'motion_coverage_rows', members, speech_states=speech_status)
    speech = _selection_speech(db, members, text)
    point_evidence = _selection_evidence(db, 'screening_rows', members) if screening_filters else {}
    selected = []
    for source in sources:
        key = (source.pop('analysis_scope'), source['source_id'])
        original = json.loads(source.pop('source_data'))
        source.update(duration=original.get('duration'), display=original.get('display'), speech_status=speech_status.get(key))
        motion = sorted(intervals[key], key=lambda row: (row['start'], row['id']))
        points = sorted(point_evidence.get(key, ()), key=lambda row: (row['time'], row['frame_id'], row['kind']))
        evidence = select_source(source, motion, next(iter(coverage[key]), None), speech.get(key, []),
                                 window=time_window, motions=motions, acceleration=acceleration,
                                 min_seconds=min_seconds, aspect=aspect, text=text, max_jitter=max_jitter,
                                 min_direction=min_direction, min_fps=min_fps, screening=points,
                                 screening_filters=screening_filters)
        if evidence is not None and (evidence['matches'] or evidence['review'] or evidence['review_gaps']):
            selected.append({**source, **evidence})
            if len(selected) == limit:
                break
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('refresh','search','select','status'):
        child = sub.add_parser(command); child.add_argument('--db', required=True, type=Path)
        if command == 'refresh': child.add_argument('--config', required=True, type=Path)
        if command == 'search':
            child.add_argument('keyword', nargs='?', default='')
            child.add_argument('--kind', choices=('media','event','interest_point','visual_change','transcript','utterance'))
            for name in ('library','path','status','date'): child.add_argument('--'+name)
            child.add_argument('--limit', type=int, default=50)
        if command == 'select':
            for name in ('motion','acceleration','aspect','text','screening','library','path','status','date','source'):
                child.add_argument('--'+name)
            for name in ('min-seconds','min-fps','max-jitter','min-direction-consistency'):
                child.add_argument('--'+name, type=float)
            bounds = child.add_mutually_exclusive_group()
            bounds.add_argument('--range', metavar='START:END')
            bounds.add_argument('--at', metavar='SEC')
            child.add_argument('--limit', type=int, default=50, help='Maximum number of source results')
    args = parser.parse_args()
    try:
        db = connect(args.db, readonly=args.command!='refresh')
        try:
            if args.command == 'refresh': result = refresh(db, read(args.config))
            elif args.command == 'search': result = search(db,args.keyword,args.kind,args.library,args.path,args.status,args.date,args.limit)
            elif args.command == 'select':
                window = _parse_selection_window(args.range) if args.range is not None else (
                    _parse_selection_window(args.at, point=True) if args.at is not None else None)
                result = select(db, motions=args.motion, acceleration=args.acceleration, min_seconds=args.min_seconds or 0,
                                time_window=window, text=args.text, aspect=args.aspect, max_jitter=args.max_jitter,
                                min_direction=args.min_direction_consistency, min_fps=args.min_fps, source_id=args.source,
                                library=args.library, path=args.path, status=args.status, date=args.date, limit=args.limit,
                                screening=args.screening)
            else:
                cursor = db.execute('SELECT * FROM snapshots ORDER BY library,kind,location')
                result = [dict(zip([c[0] for c in cursor.description],row)) for row in cursor.fetchall()]
            print(json.dumps(result,ensure_ascii=False,indent=2))
            return 2 if args.command=='refresh' and any(r['stale'] for r in result) else 0
        finally: db.close()
    except Exception as exc:
        parser.exit(1, f'ERROR: {exc}\n')


if __name__ == '__main__': sys.exit(main())
