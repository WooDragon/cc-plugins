"""Bound ROOT frame fallback; ordinary packages/imports remain the evidence gate."""
from pathlib import Path
from . import analysis, media
from .store import digest, dump, read, file_hash


def baseline(m):
    return {'revision':m.get('revision',1),'daily_sha256':digest(read(Path(m['state_dir'])/'daily.validated.json'))}


def fingerprint(source):
    return digest({k:source.get(k) for k in ('id','size','mtime_ns','sidecars')})


def check_package(m,p,payload=None,current=True):
    payload=payload or read(p['path']); binding=payload.get('review_request')
    if not binding:return
    source=media.review_source(m,binding['source_id'])
    if fingerprint(source)!=binding['source_sha256']:raise ValueError('Review frame source fingerprint changed')
    request=next((r for r in m.get('video_requests',[]) if r['id']==binding['request_id']),None)
    raw={k:request.get(k) for k in ('id','source_id','start','end','conclusion','alternatives')} if request else None
    if digest(raw)!=binding['request_sha256']:raise ValueError('Review frame request changed')
    if current and baseline(m)!=binding['baseline']:raise ValueError('Review frame baseline is stale')
    if file_hash(p['path'])!=p.get('review_package_sha256'):raise ValueError('Review frame package changed')
    if payload['package_id']!=p['id'] or payload['core_frame_ids']!=p['core_frame_ids']:raise ValueError('Review frame registry differs from package')
    known={f['id']:f for f in m.get('supplemental_frames',[])}
    for f in payload['frames']:
        if (f!=known.get(f['id']) or f['source_id']!=source['id'] or
            f.get('precision')!='decoded_frame_pts' or not request['start']<=f['time']<request['end'] or
            file_hash(f['path'])!=f.get('sha256')):raise ValueError('Review frame bytes, identity or interval changed')
    if p['status']=='success':
        if file_hash(p['result_path'])!=p.get('review_result_sha256'):raise ValueError('Imported review result changed')
        if analysis.validate_result(payload,read(p['result_path']))!=read(Path(m['state_dir'])/'analysis'/(p['id']+'.json')):
            raise ValueError('Imported review facts changed')


def prepare(m,request,reviewer,reason,options=None):
    if reviewer!='ROOT' or not reason.strip():raise ValueError('Review frames require ROOT and a concrete reason')
    # Registration shares the native video's request contract, without decoding a
    # redundant MP4. No supplemental round or independent observation queue.
    analysis.register_video_context(m,{'video_requests':[request]},prepare_clips=False)
    row=next(r for r in m['video_requests'] if r['id']==request['id'])
    source=media.review_source(m,row['source_id']); a,b=media.review_interval(row['start'],row['end'],source['duration'])
    bound={'request_id':row['id'],'request_sha256':digest(request),'source_id':source['id'],
           'source_sha256':fingerprint(source),'baseline':baseline(m),'reviewer':reviewer,'reason':reason}
    old=row.get('prepared_frames')
    if old:
        if any(old['binding'][k]!=bound[k] for k in ('request_sha256','source_sha256','baseline')):
            raise ValueError('Prepared review request is stale; retain it and submit a new bounded request')
        packages=[next(p for p in m['packages'] if p['id']==pid) for pid in old['package_ids']]
        for p in packages:check_package(m,p,current=p['status']!='success')
        return {'packages':packages,'reused':True,'frames':old['frame_ids'],'new_frames':0,'asr_requests':0}
    times=analysis.dynamic_sample_times(source,a,b)
    # Reuse exact sampled instants, never infer that a whole interval was read.
    existing=[f for f in m.get('supplemental_frames',[]) if f.get('source_id')==source['id'] and
              f.get('precision')=='decoded_frame_pts' and a<=f['time']<b and
              f.get('sha256') and Path(f['path']).is_file() and file_hash(f['path'])==f['sha256']]
    reused=[];missing=[]
    for t in times:
        match=next((f for f in existing if any(abs(p-t)<=1e-6 for p in f.get('planned_times',[f.get('planned_time',f['time'])]))),None)
        if match:reused.append(match)
        else:missing.append(t)
    directory=Path(m['state_dir'])/'review-evidence'/digest(bound)[:24]
    directory.resolve().relative_to(Path(m['state_dir']).resolve())
    if directory.resolve().is_relative_to(Path(m['config']['source_root']).resolve()):raise ValueError('Review outputs cannot be inside original media')
    frames=[]
    preview=media.preview_spec(source,m['config'].get('preview_luts'))
    for n,block in enumerate(media.blocks_for(missing,source['duration']) if missing else []):
        block['start']=max(a,block['start']);block['end']=min(source['duration'],b+1/source['fps'],block['end'])
        block['index']+=30000
        extracted=media.extract_block(m['config']['ffmpeg'],source,block,directory/f'b{n}',m['hardware']['selected'],preview=preview,coalesce_requests=True,**(options or {}))
        for f in extracted:
            if not a<=f['time']<b or f['source_id']!=source['id'] or f.get('precision')!='decoded_frame_pts':raise ValueError('Actual review frame outside request/source')
            f['id']='review-'+digest({'source':fingerprint(source),'time':f['time'],'preview':preview})[:24]
            f['sha256']=file_hash(f['path'])
            frames.append(f)
    if not media.unchanged(source):raise ValueError('Source changed during review preparation')
    all_frames=sorted({f['id']:f for f in reused+frames}.values(),key=lambda f:f['time'])
    if len(all_frames)<2 or len({f['time'] for f in all_frames})!=len(all_frames):raise ValueError('Review needs distinct actual source PTS')
    # Same source PTS reused by another question retains its frozen image record.
    known={f['id']:f for f in m.get('supplemental_frames',[])}
    all_frames=[known.get(f['id'],f) for f in all_frames]
    wanted={f['id'] for f in all_frames}
    reused_packets=[p for p in m['packages'] if p.get('review_package_sha256') and p['status'] in ('waiting_ai','success') and wanted.intersection(p['core_frame_ids'])]
    for p in reused_packets:check_package(m,p,current=p['status']!='success')
    covered={fid for p in reused_packets for fid in p['core_frame_ids']}
    new_packets=analysis.make_packages(source,[f for f in all_frames if f['id'] not in covered],[],directory/'packages',size=16,review_request=bound)
    for p in new_packets:
        p.update(source_id=source['id'],supplemental=True,review_package_sha256=file_hash(p['path']))
    packets=reused_packets+new_packets
    m.setdefault('supplemental_frames',[]).extend(f for f in all_frames if f['id'] not in known)
    m['packages'].extend(new_packets)
    m.setdefault('temporary_artifacts',[]).extend([f['path'] for f in frames]+[p['path'] for p in new_packets]+[p['result_path'] for p in new_packets])
    row['prepared_frames']={'binding':bound,'frame_ids':[f['id'] for f in all_frames],'package_ids':[p['id'] for p in packets]}
    if new_packets:
        analysis.invalidate_downstream(m,'ROOT requested PTS frame review '+row['id'])
        m.pop('final_review_package',None)
    return {'packages':packets,'reused':False,'frames':[f['id'] for f in all_frames],'new_frames':len(frames),'asr_requests':0}
