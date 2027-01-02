"""Batch forced alignment of successful ASR windows, with independent recovery."""
from __future__ import annotations

import hashlib
import math
import re
import shutil
import stat
from fractions import Fraction
from pathlib import Path

import httpx

from . import asr, media, store, utterances

DERIVATION_VERSION=getattr(utterances,'DERIVATION_VERSION',1)


class SourceUnavailable(ValueError): pass


def enabled(manifest):
    return mode(manifest)=='full'


def mode(manifest):
    config=manifest.get('config',{})
    if config.get('asr_disabled'): return 'off'
    return config.get('alignment_mode','full' if config.get('align_asr') else 'off')


def service_state(manifest):
    config=manifest['config']
    if config.get('asr_disabled'): return {'status':'not_applicable_no_audio'}
    gate=store.ServiceLock(None,config['asr_service']).path.with_suffix('.json')
    return store.read(gate) if gate.exists() else {'status':'not_started'}


def summary(manifest):
    current_mode=mode(manifest)
    progress=manifest.get('alignment_progress',{})
    defaults={'mode':current_mode,'status':'disabled' if current_mode=='off' else 'awaiting_alignment',
              'selected_windows':0,'requests':0,'reused':0,'fallbacks':0}
    return {**defaults,**progress,'mode':current_mode}


def record_upload(manifest,parent,wav,result,clock):
    signature=result.get('upload')
    if signature is None: return
    root=Path(manifest['temp_dir']).resolve()
    receipt={**signature,'wav':str(Path(wav).resolve().relative_to(root)),'input':'original_upload',
             **_parent_hashes(parent)}
    if clock and signature['sample_count']==clock['sample_count'] and signature['sample_rate']==clock['sample_rate']:
        receipt['audio_clock']=clock
    manifest.setdefault('asr_uploads',{})[parent['id']]=receipt


def _parent_hashes(parent):
    return {'parent_sha256':store.digest(parent),
            'text_sha256':hashlib.sha256(parent['text'].encode('utf-8')).hexdigest()}


def _parents(manifest,source_filters=(),parent_filters=()):
    found=set()
    sources=[s for s in manifest['sources'] if s['status']=='ready'
             and (not source_filters or s['id'] in source_filters or s['relative_path'] in source_filters)]
    if source_filters and not set(source_filters)<={v for s in sources for v in (s['id'],s['relative_path'])}:
        raise ValueError('An alignment source selector did not match a registered readable source')
    for source in sources:
        entry=manifest.get('transcription',{}).get(source['id'],{})
        for parent in sorted(entry.get('segments',[]),key=lambda row:(row['start'],row['end'],row['id'])):
            if parent_filters and parent['id'] not in parent_filters: continue
            if parent['source_id']!=source['id'] or parent['id'] in found:
                raise ValueError('Duplicate or cross-source ASR evidence')
            found.add(parent['id'])
            yield source,parent
    if set(parent_filters)-found: raise ValueError('An alignment parent selector did not match an ASR window')


def _chinese(text):
    return re.search(r'[\u3400-\u9fff\U00020000-\U000323af]',text) is not None


def _slot(manifest,parent):
    config=manifest['config']
    return store.digest({'stage':'alignment-parent','parent':parent,'model':asr.ALIGNMENT_MODEL,
                         'contract':asr.ALIGNMENT_VERSION,'service':config['asr_service']})


def _upload_binding(manifest,parent):
    receipt=manifest.get('asr_uploads',{}).get(parent['id'])
    return store.digest(receipt) if receipt is not None else None


def _cached_result(manifest,state,parent):
    cached=state.get(_slot(manifest,parent))
    if not cached or cached['status']!='success': return {}
    payload=cached['payload']
    if payload.get('input',{}).get('input')=='reacquired': return payload
    return payload if payload.get('upload_binding')==_upload_binding(manifest,parent) else {}


def _fallback(parent,reason,retryable=False):
    return {'outcome':'fallback','reason':reason,'retryable':retryable,
            'rows':utterances.derive_utterances(parent,None,sample_rate=media.AUDIO_RATE,start_sample=None,
                                               sample_count=0,source_audio_offset=None,fallback_reason=reason)}


def _known_upload(manifest,parent):
    receipt=manifest.get('asr_uploads',{}).get(parent['id'])
    if not receipt or receipt.get('parent_sha256')!=store.digest(parent) or not receipt.get('audio_clock'): return
    root=Path(manifest['temp_dir']).resolve()
    wav=(root/receipt['wav']).resolve()
    if not wav.is_relative_to(root): raise ValueError('Recorded alignment WAV escapes its run directory')
    if wav.is_file(): return wav,receipt


def _auto_upload(manifest,source,parent):
    upload=_known_upload(manifest,parent)
    if upload is None: return
    receipt=upload[1]; clock=receipt['audio_clock']
    if not isinstance(clock,dict) or not re.fullmatch(r'[0-9a-f]{64}',str(receipt.get('wav_sha256',''))): return
    sample_count=receipt.get('sample_count'); start=clock.get('start_sample'); offset=clock.get('source_audio_offset')
    if (receipt.get('input')!='original_upload' or receipt.get('sample_rate')!=media.AUDIO_RATE
            or receipt.get('channels')!=1 or receipt.get('sample_width')!=2
            or type(sample_count) is not int or sample_count<=0 or type(start) is not int
            or clock.get('sample_rate')!=media.AUDIO_RATE or clock.get('sample_count')!=sample_count
            or type(offset) not in (int,float) or not math.isfinite(offset)):
        return
    streams=source.get('probe',{}).get('streams',[])
    audio=next((stream for stream in streams if stream.get('codec_type')=='audio'),{})
    video=next((stream for stream in streams if stream.get('codec_type')=='video'),{})
    try: video_origin=float(video['start_time'])
    except (KeyError,TypeError,ValueError): return
    if (type(audio.get('index')) is not int or audio['index']!=clock.get('track_index')
            or not math.isfinite(video_origin) or abs(offset+video_origin)>1/media.AUDIO_RATE):
        return
    start_s=start/media.AUDIO_RATE+offset
    end_s=start_s+sample_count/media.AUDIO_RATE
    if max(start_s,parent['start'])<min(end_s,parent['end']):
        return upload


def _current_source_matches(manifest,source):
    """Check registered source identity before a new upload without opening its media."""
    try:
        root=Path(manifest['config']['source_root']).resolve(strict=True)
        path=Path(source['path']).resolve(strict=True)
        relative=path.relative_to(root)
        status=path.stat()
    except (KeyError,OSError,RuntimeError,ValueError):
        return False
    return (relative==Path(source['relative_path']) and stat.S_ISREG(status.st_mode)
            and status.st_size==source.get('size') and status.st_mtime_ns==source.get('mtime_ns'))


def _markers(source):
    video=next((stream for stream in source.get('probe',{}).get('streams',[])
                if stream.get('codec_type')=='video'),{})
    accepted=[]
    for row in source.get('highlight_markers',[]):
        if not isinstance(row,dict) or row.get('source_id')!=source['id']: continue
        if row.get('origin') not in ('dji_hglg','sony_nrt_klv'): continue
        time=row.get('time')
        if type(time) not in (int,float) or not math.isfinite(time): continue
        try:
            if int(row['video_start_pts'])!=int(video['start_pts']): continue
            if Fraction(row['video_time_base'])!=Fraction(video['time_base']): continue
        except (KeyError,TypeError,ValueError,ZeroDivisionError): continue
        accepted.append(row)
    return accepted


def _marker_identity_matches(source,marker):
    if marker['origin']=='dji_hglg': return True
    for sidecar in source.get('sidecars',[]):
        if not marker.get('sidecar_sha256') or marker['sidecar_sha256']!=sidecar['sha256']: continue
        try: status=Path(sidecar['path']).stat()
        except OSError: continue
        if status.st_size==sidecar['size'] and status.st_mtime_ns==sidecar['mtime_ns']:
            return True
    return False


def _current_marker_matches(source,parent):
    from .highlight_selection import CONTEXT_SECONDS
    return any(parent['start']<marker['time']+CONTEXT_SECONDS
               and marker['time']-CONTEXT_SECONDS<parent['end']
               and _marker_identity_matches(source,marker) for marker in _markers(source))


def _reacquire(manifest,state,source,parent):
    probe=source.get('probe',{})
    streams=probe.get('streams',[])
    video=next((s for s in streams if s['codec_type']=='video'),{})
    audio=next((s for s in streams if s['codec_type']=='audio'),{})
    try:
        origins=[float(stream['start_time']) for stream in (probe.get('format',{}),video,audio)]
    except (KeyError,TypeError,ValueError) as e:
        raise ValueError('Legacy WAV origin cannot be verified') from e
    if not all(math.isfinite(value) for value in origins) or max(origins)-min(origins)>1/media.AUDIO_RATE:
        raise ValueError('Legacy audio, video and container origins differ')
    key=store.digest({'stage':'alignment-reacquisition','parent':parent,'version':1})
    wav=Path(manifest['temp_dir'])/'alignment'/(key+'.wav')
    cached=state.get(key)
    if cached and cached['status']=='success' and wav.is_file(): return wav,cached['payload']
    wav.parent.mkdir(parents=True,exist_ok=True)
    _register(manifest,wav)
    source=media.review_source(manifest,source['id'])
    clock={}
    media.extract_audio(manifest['config']['ffmpeg'],source,parent['start'],parent['end'],wav,audio_clock=clock)
    if not media.unchanged(source): raise ValueError('Source changed during alignment reacquisition')
    with wav.open('rb') as audio: signature=asr.upload_signature(audio)
    receipt={**signature,'audio_clock':clock,'input':'reacquired',**_parent_hashes(parent)}
    state.put(key,'alignment-input','success',receipt)
    return wav,receipt


def _register(manifest,path):
    artifacts=manifest['temporary_artifacts']
    if str(path) not in artifacts: artifacts.append(str(path))


def _derive(parent,receipt,payload):
    clock=receipt['audio_clock']; duration=clock['sample_count']/clock['sample_rate']
    items=utterances.parse_alignment_items(payload,duration)
    return utterances.derive_utterances(parent,items,sample_rate=clock['sample_rate'],
                                      start_sample=clock['start_sample'],sample_count=clock['sample_count'],
                                      source_audio_offset=clock['source_audio_offset'])


def _from_response(parent,receipt,response,key):
    evidence={'input':receipt,'response':response,'response_sha256':store.digest(response),'request_key':key}
    try:
        rows=_derive(parent,receipt,asr.alignment_payload(response,key))
    except ValueError:
        return {**_fallback(parent,'alignment_response_invalid'),**evidence}
    return {'outcome':'aligned' if any(row['precision']=='service_segment' for row in rows) else 'fallback',
            'rows':rows,**evidence}


def _apply(manifest,rows):
    current=manifest.get('utterances',{})
    if not rows or {**current,**rows}==current: return False
    if manifest.get('published_verified'):
        state=Path(manifest['state_dir']); revision=manifest.get('revision',1)
        rollback=state/f'published-revision-{revision}'
        rollback.mkdir(exist_ok=True)
        for name in (*store.PUBLICATION_NAMES,'daily.validated.json'):
            source=(state if name=='daily.validated.json' else state/'final')/name
            destination=rollback/name
            if not destination.exists(): shutil.copy2(source,destination)
            if store.file_hash(destination)!=store.file_hash(source):
                raise ValueError('Alignment revision rollback files do not match the prior publication')
        manifest.setdefault('publication_history',[]).append(
            {**manifest.get('publication',{}),'revision':revision,'rollback_directory':str(rollback)})
        manifest['revision']=revision+1
    manifest.update(utterances={**current,**rows},published_verified=False)
    manifest.pop('root_final_review',None); manifest.pop('final_review_package',None)
    return True


def _refresh_utterances(manifest,state,source_ids):
    rows={sid:[] for sid in source_ids if sid in manifest.get('utterances',{})}
    for source,parent in _parents(manifest):
        if source['id'] not in source_ids: continue
        if mode(manifest)=='auto' and (source.get('role')!='camera' or source.get('audio') is not True):
            continue
        cached=_cached_result(manifest,state,parent)
        if cached.get('derivation_version')==DERIVATION_VERSION:
            rows.setdefault(source['id'],[]).extend(cached['rows'])
    return _apply(manifest,{sid:utterances.reconcile_utterances(draft) for sid,draft in rows.items()})


def _finished(manifest,state):
    for _,parent in _parents(manifest):
        if _cached_result(manifest,state,parent).get('derivation_version')!=DERIVATION_VERSION: return False
    return True


def require_finished(manifest):
    if not enabled(manifest): return
    state=store.State(manifest['state_dir'])
    try:
        if not _finished(manifest,state) or (any(_parents(manifest)) and
                not manifest.get('alignment_progress',{}).get('all_existing_windows_handled')):
            raise ValueError('Finish the enabled alignment batch with align-audio before rendering or cleanup')
    finally: state.close()


def run_automatic(manifest,daily):
    from . import highlight_selection

    markers=[marker for source in manifest['sources'] for marker in _markers(source)]
    # Determine whether any usable highlight exists before touching receipt paths or SQLite.
    interests=highlight_selection.plan(manifest,daily,eligible_parent_ids=(),markers=markers)
    progress={'mode':'auto','status':'no_targets','selected_windows':0,'requests':0,'reused':0,'fallbacks':0,
              'unlocalized_clips':interests['unlocalized_clips']}
    if not interests['targets'] and not interests['unavailable_parent_ids']:
        if manifest.get('utterances'):
            state=store.State(manifest['state_dir'])
            try: _refresh_utterances(manifest,state,set(manifest['utterances']))
            finally: state.close()
        manifest['alignment_progress']=progress
        return progress
    state=store.State(manifest['state_dir'])
    eligible=[]; completed=[]
    referenced=set(interests['unavailable_parent_ids'])
    try:
        for source,parent in _parents(manifest):
            if source.get('role')!='camera' or source.get('audio') is not True or not _chinese(parent['text']):
                continue
            targets=interests['targets'].get(source['id'],[])
            if parent['id'] not in referenced and not any(parent['start']<window['end'] and window['start']<parent['end']
                                                           for window in targets):
                continue
            prior=_cached_result(manifest,state,parent)
            if prior.get('derivation_version')==DERIVATION_VERSION:
                completed.append(parent['id'])
            elif (prior.get('response') and prior.get('input')) or _auto_upload(manifest,source,parent):
                eligible.append(parent['id'])
    finally: state.close()
    planned=highlight_selection.plan(manifest,daily,eligible_parent_ids=eligible,completed_parent_ids=completed,markers=markers)
    dialogue=highlight_selection.plan(manifest,daily,eligible_parent_ids=eligible,completed_parent_ids=completed)
    tentative_marker_ids=set(planned['parent_ids'])-set(dialogue['parent_ids'])
    if tentative_marker_ids:
        new_marker_sources={source['id']:source for source,_ in _parents(manifest,parent_filters=tentative_marker_ids)}
        current_marker_sources={sid for sid,source in new_marker_sources.items()
                                if _current_source_matches(manifest,source)}
        verified_markers=[marker for marker in markers
                          if marker['source_id'] not in new_marker_sources
                          or marker['source_id'] in current_marker_sources
                          and _marker_identity_matches(new_marker_sources[marker['source_id']],marker)]
        if len(verified_markers)!=len(markers):
            progress['invalidated_markers']=len(markers)-len(verified_markers)
            planned=highlight_selection.plan(manifest,daily,eligible_parent_ids=eligible,
                                             completed_parent_ids=completed,markers=verified_markers)
    selected=planned['parent_ids']; reused=planned['reused_parent_ids']
    parent_ids=[*selected,*reused]
    progress.update(selected_windows=len(parent_ids),selected_parent_ids=parent_ids,uncovered=planned['uncovered'],
                    unavailable_windows=len(planned['unavailable_parent_ids']))
    if parent_ids:
        marker_only=set(selected)-set(dialogue['parent_ids'])
        progress.update(run(manifest,parent_ids=parent_ids,automatic=True,marker_parent_ids=marker_only))
    else:
        progress['status']='coarse_only'
        if manifest.get('utterances'):
            state=store.State(manifest['state_dir'])
            try: _refresh_utterances(manifest,state,set(manifest['utterances']))
            finally: state.close()
    _automatic_coverage(manifest,planned,parent_ids,progress)
    manifest['alignment_progress']=progress
    return progress


def _automatic_coverage(manifest,plan,parent_ids,progress):
    """Distinguish an attempted window from one with verifiable sentence timing."""
    progress['new_fallbacks']=progress['fallbacks']
    if not parent_ids: return
    state=store.State(manifest['state_dir'])
    coarse=[]; precise=0
    try:
        for source,parent in _parents(manifest,parent_filters=parent_ids):
            cached=_cached_result(manifest,state,parent)
            if not cached: continue
            rows=cached['rows']
            exact=sum(row['precision']=='service_segment' for row in rows)
            precise+=exact
            if not exact or exact<len(rows):
                reason=cached.get('reason') or 'incomplete_sentence_timing'
                coarse.append({'parent_id':parent['id'],'reason':reason,'retryable':bool(cached.get('retryable'))})
                if not exact:
                    for region in plan['targets'].get(source['id'],[]):
                        start=max(parent['start'],region['start'])
                        end=min(parent['end'],region['end'])
                        gap={'start':start,'end':end}
                        if start<end and gap not in progress['uncovered'].get(source['id'],[]):
                            progress['uncovered'].setdefault(source['id'],[]).append(gap)
    finally: state.close()
    progress['fallbacks']=len(coarse)
    progress['coarse_windows']=coarse
    if progress['status']=='complete' and (coarse or progress['uncovered']):
        progress['status']='partial' if precise else 'coarse_only'


def run(manifest,*,source_ids=(),parent_ids=(),limit=None,reacquire=False,automatic=False,marker_parent_ids=()):
    if manifest['config'].get('asr_disabled'): raise ValueError('align-audio is unavailable for a --no-asr run')
    if limit is not None and limit<1: raise ValueError('--chunks must be positive')
    if reacquire and not (parent_ids or source_ids and limit):
        raise ValueError('--reacquire requires --parent-id or both --source-id and --chunks')
    targets=list(_parents(manifest,source_ids,parent_ids))
    pause=Path(manifest['state_dir'])/'pause-media.request'
    state=store.State(manifest['state_dir'])
    status='complete'; processed=0; reused=0; fallbacks=0; client=None; unavailable=False
    auto_highlights=automatic and mode(manifest)=='auto'
    try:
        for source,parent in targets:
            slot=_slot(manifest,parent)
            prior=_cached_result(manifest,state,parent)
            if prior.get('derivation_version')==DERIVATION_VERSION and (automatic or not prior.get('retryable')):
                reused+=1
                continue
            if pause.exists(): status='paused'; break
            if limit is not None and processed>=limit: status='limited'; break
            if source.get('role')!='camera':
                result=_fallback(parent,'source_role_unverified',True)
            elif not _chinese(parent['text']):
                result=_fallback(parent,'unsupported_language')
            elif prior.get('response') and prior.get('input'):
                receipt=prior['input']; input_key=store.digest({'slot':slot,'receipt':receipt})
                result=_from_response(parent,receipt,prior['response'],input_key)
            else:
                upload=_auto_upload(manifest,source,parent) if auto_highlights else _known_upload(manifest,parent)
                missing_reason='original_wav_or_source_clock_unavailable'
                if upload is None and reacquire and not unavailable:
                    try: upload=_reacquire(manifest,state,source,parent)
                    except (OSError,ValueError,RuntimeError):
                        missing_reason='source_reacquisition_unverified'
                if upload is not None and not upload[1].get('audio_clock'):
                    upload=None
                if upload is None:
                    result=_fallback(parent,missing_reason,True)
                else:
                    wav,receipt=upload
                    input_key=store.digest({'slot':slot,'receipt':receipt})
                    raw=Path(manifest['temp_dir'])/'alignment'/(input_key+'.ndjson.json')
                    _register(manifest,raw)
                    try:
                        response=store.read(raw) if raw.is_file() else {}
                        if not isinstance(response,dict): raise ValueError('Invalid saved alignment response')
                        if response.get('complete') is not True:
                            if unavailable: raise asr.AlignmentUnavailable('Aligner unavailable for this batch')
                            if auto_highlights and (not _current_source_matches(manifest,source)
                                    or parent['id'] in marker_parent_ids and not _current_marker_matches(source,parent)):
                                raise SourceUnavailable()
                            if client is None:
                                client=asr.ASRClient(manifest['config']['asr_service'],model=asr.ALIGNMENT_MODEL)
                                try: client.preflight()
                                except (httpx.HTTPError,RuntimeError,ValueError,KeyError) as e:
                                    unavailable=True
                                    raise asr.AlignmentUnavailable('Aligner preflight unavailable') from e
                            response=client.align(wav,parent['text'],raw,input_key,receipt['wav_sha256'])
                        result=_from_response(parent,receipt,response,input_key)
                    except asr.AlignmentUnavailable:
                        unavailable=True
                        result=_fallback(parent,'aligner_unavailable',True)
                    except asr.AlignmentRejected:
                        result=_fallback(parent,'alignment_window_rejected',True)
                    except (asr.UnknownServerState,store.LockBusyError):
                        status='unknown'
                        break
                    except SourceUnavailable:
                        result=_fallback(parent,'source_identity_changed_or_unavailable',True)
                    except (ValueError,FileNotFoundError):
                        result=_fallback(parent,'alignment_response_or_upload_invalid',True)
            state.put(slot,'alignment','success',{**result,'derivation_version':DERIVATION_VERSION,
                                                  'upload_binding':_upload_binding(manifest,parent)})
            processed+=1
            fallbacks+=result['outcome']=='fallback'
        affected={source['id'] for source,_ in targets}
        if auto_highlights: affected.update(manifest.get('utterances',{}))
        changed=_refresh_utterances(manifest,state,affected)
        sentences=[row for source_rows in manifest.get('utterances',{}).values() for row in source_rows]
        result={'mode':mode(manifest),'selected_windows':len(targets),
                'status':status,'processed':processed,'requests':client.alignment_requests if client else 0,'reused':reused,
                'fallbacks':fallbacks,'precise_utterances':sum(row['precision']=='service_segment' for row in sentences),
                'coarse_utterances':sum(row['precision']=='chunk' for row in sentences),
                'utterances_changed':changed,'all_existing_windows_handled':_finished(manifest,state)}
        manifest['alignment_progress']=result
        return result
    finally:
        if client is not None: client.client.close()
        state.close()
