"""Batch forced alignment of successful ASR windows, with independent recovery."""
from __future__ import annotations

import hashlib
import math
import re
import shutil
from pathlib import Path

import httpx

from . import asr, media, store, utterances

DERIVATION_VERSION=getattr(utterances,'DERIVATION_VERSION',1)


def enabled(manifest):
    return manifest['config'].get('align_asr',False)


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


def run(manifest,*,source_ids=(),parent_ids=(),limit=None,reacquire=False,automatic=False):
    if manifest['config'].get('asr_disabled'): raise ValueError('align-audio is unavailable for a --no-asr run')
    if limit is not None and limit<1: raise ValueError('--chunks must be positive')
    if reacquire and not (parent_ids or source_ids and limit):
        raise ValueError('--reacquire requires --parent-id or both --source-id and --chunks')
    targets=list(_parents(manifest,source_ids,parent_ids))
    pause=Path(manifest['state_dir'])/'pause-media.request'
    state=store.State(manifest['state_dir'])
    status='complete'; processed=0; reused=0; fallbacks=0; client=None; unavailable=False
    try:
        for source,parent in targets:
            if pause.exists(): status='paused'; break
            slot=_slot(manifest,parent)
            prior=_cached_result(manifest,state,parent)
            if prior.get('derivation_version')==DERIVATION_VERSION and (automatic or not prior.get('retryable')):
                reused+=1
                continue
            if limit is not None and processed>=limit: status='limited'; break
            if source.get('role')!='camera':
                result=_fallback(parent,'source_role_unverified',True)
            elif not re.search(r'[\u3400-\u9fff\U00020000-\U000323af]',parent['text']):
                result=_fallback(parent,'unsupported_language')
            elif prior.get('response') and prior.get('input'):
                receipt=prior['input']; input_key=store.digest({'slot':slot,'receipt':receipt})
                result=_from_response(parent,receipt,prior['response'],input_key)
            else:
                upload=_known_upload(manifest,parent)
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
                    except (ValueError,FileNotFoundError):
                        result=_fallback(parent,'alignment_response_or_upload_invalid',True)
            state.put(slot,'alignment','success',{**result,'derivation_version':DERIVATION_VERSION,
                                                  'upload_binding':_upload_binding(manifest,parent)})
            processed+=1
            fallbacks+=result['outcome']=='fallback'
        affected={source['id'] for source,_ in targets}
        rows={}
        for source,parent in _parents(manifest):
            if source['id'] not in affected: continue
            cached=_cached_result(manifest,state,parent)
            if cached.get('derivation_version')==DERIVATION_VERSION:
                rows.setdefault(source['id'],[]).extend(cached['rows'])
        changed=_apply(manifest,{sid:utterances.reconcile_utterances(draft) for sid,draft in rows.items()})
        sentences=[row for source_rows in manifest.get('utterances',{}).values() for row in source_rows]
        result={'status':status,'processed':processed,'requests':client.alignment_requests if client else 0,'reused':reused,
                'fallbacks':fallbacks,'precise_utterances':sum(row['precision']=='service_segment' for row in sentences),
                'coarse_utterances':sum(row['precision']=='chunk' for row in sentences),
                'utterances_changed':changed,'all_existing_windows_handled':_finished(manifest,state)}
        manifest['alignment_progress']=result
        return result
    finally:
        if client is not None: client.client.close()
        state.close()
