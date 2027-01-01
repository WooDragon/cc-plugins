"""Read-only probing; actual-PTS uniform sampling; explicitly identified Intel devices."""
from __future__ import annotations
import ctypes, datetime as dt, json, math, os, re, subprocess, time, wave, xml.etree.ElementTree as ET
from pathlib import Path
from . import motion_media
from .store import digest, file_hash, host_data_root

class SamplingPlanError(RuntimeError): pass

MOTION_SAMPLE_VERSION = motion_media.SAMPLE_VERSION

def command(args, timeout=900):
    p=subprocess.run([str(a) for a in args],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=timeout)
    if p.returncode: raise RuntimeError(p.stderr[-12000:] or p.stdout[-12000:])
    return p

def sample_times(duration, fps=25, interval=10):
    if duration<=0: return []
    tail=max(0,duration-1/max(fps,1))
    if duration<interval: return sorted(set(round(t,6) for t in (0,tail/2,tail)))
    regular=[round(n*interval,6) for n in range(math.floor(tail/interval)+1)]
    if len(regular)>1 and 0<tail-regular[-1]<1/max(fps,1)-0.00001: regular.pop()
    return sorted(set(regular+[round(tail,6)]))

def blocks_for(times, duration, seconds=300):
    blocks=[]
    for n in range(max(1,math.ceil(duration/seconds))):
        start=n*seconds; end=min(duration,(n+1)*seconds)
        points=[t for t in times if start<=t<end]
        if points: blocks.append({'index':n,'start':start,'end':end,'samples':points})
    return blocks

def parse_rate(raw):
    try:
        a,b=raw.split('/'); return float(a)/float(b) if float(b) else 0
    except (AttributeError,ValueError): return 0

def preview_spec(source,mapping=None):
    """Only trusted DIT device/token pairs select an explicit local technical LUT."""
    tokens=re.split(r'[_\s.\-]+',Path(source.get('relative_path',source.get('path',''))).stem.upper())
    device=next((name for name in ('ZVE1','A7CR','OA5P','A3S') if name in tokens),'UNKNOWN')
    token='NO' if 'NO' in tokens else next((name for name in ('SLOG3CINE','DLOGM') if name in tokens),None)
    spec={'device':device,'log_token':token,'applied':False,'normalized':token=='NO','status':'ordinary_no_lut' if token=='NO' else 'unspecified' if token is None else 'missing_lut','filter':None,'lut_sha256':None,'warning':None}
    if token in (None,'NO'): return spec
    chosen=(mapping or {}).get(device+':'+token)
    if not chosen:
        spec['warning']='No explicit matching device/Log LUT; preview remains unnormalized'; return spec
    path=Path(chosen)
    if path.suffix.lower()!='.cube' or not path.is_file():
        spec['warning']='Configured matching .cube is unavailable; preview remains unnormalized'; return spec
    escaped=str(path.resolve()).replace('\\','/').replace(':','\\:').replace("'","'\\''")
    spec.update(applied=True,normalized=True,status='technical_rec709_preview',lut_path=str(path.resolve()),lut_sha256=file_hash(path),filter="format=gbrpf32le,lut3d=file='"+escaped+"':interp=tetrahedral",parameters={'interpolation':'tetrahedral','target':'Rec709','intent':'technical_preview_no_creative_grade'})
    return spec

def extraction_key(source,block,preview=None,pipeline=None):
    settings={'interval':10,'max_edge':960,'version':2}
    if pipeline is not None:
        if pipeline!='select_first_v3': raise ValueError('Unknown extraction pipeline')
        settings.update(version=3,pipeline=pipeline)
    if preview and preview.get('applied'):
        settings['preview']={k:preview[k] for k in ('device','log_token','lut_sha256','parameters')}
    return digest({'source':source['id'],'block':block,'extract':settings})

def sidecars(path):
    return sorted(p for p in path.parent.iterdir() if p.is_file() and p.stem.lower()==path.stem.lower() and p.suffix.lower() in ('.xml','.srt'))

def metadata(path):
    result={'captured_at_utc':None,'time_verified':False,'playback_rate_verified':False,'location_points':[],'warnings':[]}
    for side in sidecars(path):
        if side.suffix.lower()=='.xml':
            try:
                tree=ET.parse(side)
                for el in tree.iter():
                    name=el.tag.split('}')[-1]
                    if name=='CreationDate':
                        raw=el.attrib.get('value') or el.text
                        value=dt.datetime.fromisoformat(raw.replace('Z','+00:00'))
                        result['raw_creation_date']=raw
                        if value.tzinfo:
                            result.update(captured_at_utc=value.astimezone(dt.timezone.utc).isoformat(),time_verified=True,time_source='Sony XML CreationDate')
                    if name=='Device': result['device_model']=el.attrib.get('modelName')
                    if name=='VideoFrame': result['capture_fps']=el.attrib.get('captureFps'); result['format_fps']=el.attrib.get('formatFps')
                # Only explicitly equal capture/playback rates establish normal-time mapping.
                if result.get('capture_fps') and result.get('format_fps'):
                    result['playback_rate_verified']=result['capture_fps']==result['format_fps']
            except Exception as e: result['warnings'].append('XML: '+str(e))
        else:
            import pysubs2
            try:
                for sub in pysubs2.load(str(side),encoding='utf-8'):
                    txt=sub.plaintext
                    lat=re.search(r'latitude\s*:\s*([\d.+-]+)',txt,re.I); lon=re.search(r'longitude\s*:\s*([\d.+-]+)',txt,re.I)
                    if lat and lon and (float(lat[1])!=0 or float(lon[1])!=0): result['location_points'].append({'time':sub.start/1000,'start_seconds':sub.start/1000,'end_seconds':sub.end/1000,'latitude':float(lat[1]),'longitude':float(lon[1]),'source':'DJI SRT','trusted':True,'crs':'EPSG:4326','source_file':str(side)})
                    date=re.search(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?)',txt)
                    if date and 'srt_local_time' not in result: result['srt_local_time']=date[1]
            except Exception as e: result['warnings'].append('SRT: '+str(e))
    return result

def probe(path, ffprobe, source_root):
    path=Path(path); st=path.stat(); side=sidecars(path)
    identity={'relative_path':str(path.relative_to(source_root)),'size':st.st_size,'mtime_ns':st.st_mtime_ns,'sidecars':[{ 'path':str(p),'sha256':file_hash(p),'size':p.stat().st_size,'mtime_ns':p.stat().st_mtime_ns} for p in side]}
    base={**identity,'id':digest(identity)[:20],'path':str(path),'status':'failed'}
    try:
        raw=json.loads(command([ffprobe,'-v','error','-show_streams','-show_format','-of','json',path],120).stdout)
        video=next(s for s in raw['streams'] if s['codec_type']=='video'); audio=[s for s in raw['streams'] if s['codec_type']=='audio']
        duration=float(video.get('duration') or raw['format']['duration'])
        if duration<=0: raise ValueError(f'non-positive duration: {path} duration={duration}')
        average=parse_rate(video.get('avg_frame_rate')); nominal=parse_rate(video.get('r_frame_rate'))
        fps=average if average>0 else nominal
        if fps<=0: raise ValueError(f'ffprobe did not provide a usable frame rate: {path}')
        md=metadata(path)
        upper=path.name.upper(); model=(md.get('device_model') or '').upper()
        role='drone' if 'A3S' in upper or 'AIR 3' in model else 'camera' if any(s in upper for s in ('OA5P','ZVE1','ZV-E1')) or any(s in model for s in ('ZV-E1','OSMO ACTION')) else 'unknown'
        times=sample_times(duration,fps)
        base.update(status='ready',duration=duration,fps=fps,start_pts=float(video.get('start_time') or 0),codec=video.get('codec_name'),pixel_format=video.get('pix_fmt'),width=video.get('width'),height=video.get('height'),color={k:video.get(k) for k in ('color_space','color_transfer','color_primaries')},audio=bool(audio),role=role,metadata=md,probe=raw,sample_times=times,blocks=blocks_for(times,duration))
    except Exception as e: base['error']=str(e)
    return base

def enumerate_adapters():
    """DXGI order is the exact numeric device order consumed by D3D11VA."""
    if os.name!='nt': return []
    from ctypes import wintypes as w
    class GUID(ctypes.Structure): _fields_=[('a',w.DWORD),('b',w.WORD),('c',w.WORD),('d',ctypes.c_ubyte*8)]
    class DESC(ctypes.Structure): _fields_=[('Description',w.WCHAR*128),('VendorId',w.UINT),('DeviceId',w.UINT),('SubSysId',w.UINT),('Revision',w.UINT),('DedicatedVideoMemory',ctypes.c_size_t),('DedicatedSystemMemory',ctypes.c_size_t),('SharedSystemMemory',ctypes.c_size_t),('LuidLow',w.DWORD),('LuidHigh',w.LONG),('Flags',w.UINT)]
    guid=GUID(0x770aae78,0xf26f,0x4dba,(ctypes.c_ubyte*8)(0xa8,0x29,0x25,0x3c,0x83,0xd1,0xb3,0x87))
    factory=ctypes.c_void_p(); hr=ctypes.windll.dxgi.CreateDXGIFactory1(ctypes.byref(guid),ctypes.byref(factory))
    if hr: raise OSError(hr)
    def method(obj,n,restype,*args): return ctypes.WINFUNCTYPE(restype,ctypes.c_void_p,*args)(ctypes.cast(obj,ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents[n])
    adapters=[]
    try:
        for i in range(16):
            adapter=ctypes.c_void_p()
            if method(factory,12,ctypes.c_long,w.UINT,ctypes.POINTER(ctypes.c_void_p))(factory,i,ctypes.byref(adapter)): break
            try:
                desc=DESC(); hr=method(adapter,10,ctypes.c_long,ctypes.POINTER(DESC))(adapter,ctypes.byref(desc))
                if not hr: adapters.append({'index':i,'name':desc.Description,'vendor_id':desc.VendorId,'device_id':desc.DeviceId,'dedicated_bytes':desc.DedicatedVideoMemory,'luid':f'0x{desc.LuidHigh & 0xffffffff:08x}_0x{desc.LuidLow:08x}'})
            finally: method(adapter,2,w.ULONG)(adapter)
    finally: method(factory,2,w.ULONG)(factory)
    return adapters

def hardware_candidates(adapters):
    intel=[a for a in adapters if a['vendor_id']==0x8086]
    intel.sort(key=lambda a:(0 if 'A380' in a['name'] else 1,a['index']))
    return [{'backend':backend,'adapter':a} for a in intel for backend in ('qsv','d3d11va')]+[{'backend':'cpu','adapter':None}]

def hardware_args(candidate):
    backend=candidate['backend']; adapter=candidate.get('adapter')
    if backend=='cpu': return [],''
    prefix=['-init_hw_device',f'd3d11va=dx:{adapter["index"]}']
    if backend=='qsv': prefix+=['-init_hw_device','qsv=qs@dx','-hwaccel','qsv','-hwaccel_device','qs','-hwaccel_output_format','qsv']
    else: prefix+=['-hwaccel','d3d11va','-hwaccel_device','dx','-hwaccel_output_format','d3d11']
    return prefix,'hwdownload,format=p010le,'

def check_slot_devices(slots):
    if not any(slot['backend']!='cpu' for slot in slots): return
    current=enumerate_adapters()
    for slot in slots:
        if slot['backend']=='cpu': continue
        expected=slot['adapter']
        if not any(all(adapter.get(k)==expected.get(k) for k in ('index','vendor_id','device_id')) for adapter in current):
            raise ValueError('Physical GPU identity changed; run the hardware benchmark before resuming multiple media slots')

def machine_profile_path():
    return host_data_root()/'hardware-profile.json'

def verify_image(path):
    from PIL import Image
    with Image.open(path) as im: im.verify()

def select_hardware(ffmpeg, source, directory):
    directory=Path(directory); directory.mkdir(parents=True,exist_ok=True)
    attempts=[]
    try: adapters=enumerate_adapters()
    except Exception as e: adapters=[]; attempts.append({'backend':'enumeration','ok':False,'error':str(e)})
    for candidate in hardware_candidates(adapters):
        args,download=hardware_args(candidate); output=directory/(candidate['backend']+'-'+str(candidate.get('adapter'))[-12:].replace(':','')+'.jpg')
        output=directory/('test-'+str(len(attempts))+'.jpg')
        start=time.monotonic()
        try:
            log=command([ffmpeg,'-hide_banner','-loglevel','verbose',*args,'-i',source,'-frames:v','1','-vf',download+"scale=w='min(960,iw)':h='min(960,ih)':force_original_aspect_ratio=decrease",'-y',output],120).stderr
            verify_image(output)
            attempts.append({**candidate,'ok':True,'seconds':time.monotonic()-start,'log':log[-10000:]})
            return {'selected':candidate,'adapters':adapters,'attempts':attempts,'ffmpeg_version':command([ffmpeg,'-version']).stdout.splitlines()[0]}
        except Exception as e: attempts.append({**candidate,'ok':False,'seconds':time.monotonic()-start,'error':str(e)})
    raise RuntimeError(json.dumps(attempts,ensure_ascii=False))

def _balanced_select_sum(expressions):
    # Avoid FFmpeg parser recursion on long left-associated sums.
    terms=list(expressions)
    if not terms: return '0'
    while len(terms)>1:
        terms=[f'({terms[i]}+{terms[i+1]})' if i+1<len(terms) else terms[i] for i in range(0,len(terms),2)]
    return terms[0]

def extract_block(ffmpeg, source, block, output_dir, candidate, audio_output=None,preview=None,diagnostics=None,select_before_download=False,coalesce_requests=False,audio_clock=None,*,motion_output=None,motion_status=None):
    args = (ffmpeg, source, block, output_dir, candidate, audio_output, preview,
            diagnostics, select_before_download, coalesce_requests, audio_clock)
    if motion_status is not None:
        motion_status['complete'] = False
    if motion_output is not None:
        motion_output = Path(motion_output)
        existing_images = set(Path(output_dir).glob('*.jpg'))
        try:
            motion_media.remove_artifacts(motion_output)
            motion_plan = motion_media.plan(source, block)
            motion_output.parent.mkdir(parents=True, exist_ok=True)
            return _extract_block(*args, motion_output, motion_plan, motion_status)
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
            # Motion is optional. Recover the ordinary evidence if the combined graph fails.
            if motion_status is not None:
                motion_status['complete'] = False
            motion_media.remove_artifacts(motion_output, best_effort=True)
            for path in set(Path(output_dir).glob('*.jpg')) - existing_images:
                if path.stem.isdecimal():
                    path.unlink(missing_ok=True)
    return _extract_block(*args)


def _extract_block(ffmpeg, source, block, output_dir, candidate, audio_output,preview,diagnostics,select_before_download,coalesce_requests,audio_clock,motion_output=None,motion_plan=None,motion_status=None):
    output_dir=Path(output_dir); output_dir.mkdir(parents=True,exist_ok=True)
    offset=source['start_pts']; points=block['samples']; args,download=hardware_args(candidate)
    # Planned decimal rounding must not move an exact final-frame threshold past EOF.
    is_block_start=lambda t: abs(t-block['start'])<1e-9
    expressions=['eq(n,0)' if is_block_start(t) else f'gte(t,{t+offset-0.00001:.9f})*lt(prev_pts*TB,{t+offset-0.00001:.9f})' for t in points]
    transform=(preview['filter']+',' if preview and preview.get('applied') else '')
    selection="select='"+_balanced_select_sum(expressions)+"',"
    before="showinfo=checksum=0," if coalesce_requests else ''
    jpeg_transform=("showinfo,setpts=PTS-STARTPTS,"+transform
                    +"scale=w='min(960,iw)':h='min(960,ih)':force_original_aspect_ratio=decrease")
    vf=before+(selection+download if select_before_download else download+selection)+jpeg_transform
    cmd=[ffmpeg,'-hide_banner','-loglevel','verbose' if diagnostics else 'info',*args,'-ss',block['start'],'-t',block['end']-block['start'],'-copyts','-i',source['path']]
    if motion_plan is None:
        cmd+=['-map','0:v:0','-an','-vf',vf]
    else:
        motion_select, motion_transform, *_ = motion_plan
        shared_download = '' if select_before_download else download
        branch_download = download if select_before_download else ''
        tagged_before = 'showinfo@jpeg_decode=checksum=0,' if coalesce_requests else ''
        jpeg_filter = tagged_before + selection + branch_download + jpeg_transform
        graph = (f'[0:v:0]{shared_download}split=2[jpeg_in][motion_in];'
                 f'[jpeg_in]{jpeg_filter}[jpeg];'
                 f'[motion_in]{motion_select}{branch_download}{motion_transform}[motion]')
        cmd+=['-filter_complex',graph,'-map','[jpeg]','-an']
    cmd+=['-fps_mode','vfr','-q:v','3','-y',output_dir/'%04d.jpg']
    if audio_output:
        Path(audio_output).parent.mkdir(parents=True,exist_ok=True)
        cmd+=['-map','0:a:0','-vn','-af',AUDIO_CLOCK_FILTER if audio_clock is not None else 'asetpts=PTS-STARTPTS','-ac','1','-ar','16000','-c:a','pcm_s16le',audio_output]
    if motion_plan is not None:
        cmd+=['-map','[motion]','-an','-fps_mode','passthrough','-threads:v','1',
              '-c:v','rawvideo','-pix_fmt','gray','-f','rawvideo',motion_output]
    if diagnostics: cmd.insert(1,'-benchmark')
    process_start=time.monotonic(); pid=None
    if diagnostics:
        with subprocess.Popen([str(a) for a in cmd],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',errors='replace') as process:
            pid=process.pid
            try: stdout,stderr=process.communicate(timeout=900)
            except subprocess.TimeoutExpired:
                process.kill(); process.communicate(); raise
            result=subprocess.CompletedProcess(cmd,process.returncode,stdout,stderr)
        if result.returncode:
            Path(diagnostics).write_text(result.stderr,encoding='utf-8'); raise RuntimeError(result.stderr[-12000:])
    else: result=command(cmd)
    process_end=time.monotonic()
    if diagnostics: Path(diagnostics).write_text(result.stderr,encoding='utf-8')
    if audio_output and not valid_audio(audio_output,block['end']-block['start']): raise RuntimeError('Incomplete combined WAV output')
    if audio_output and audio_clock is not None:
        audio_clock.clear()
        audio_clock.update(decoded_audio_clock(source,audio_output,result.stdout))
    logged=re.findall(r'Parsed_showinfo_(\d+)[^\n]*\bn:\s*\d+[^\n]*pts_time:([\d.eE+-]+)',result.stderr)
    if motion_plan is not None:
        decoded=[float(t) for t in re.findall(r'showinfo@jpeg_decode[^\n]*\bn:\s*\d+[^\n]*pts_time:([\d.eE+-]+)',result.stderr)]
        pts=[float(t) for _,t in logged]
    else:
        decoded=[float(t) for index,t in logged if index=='0'] if coalesce_requests else []
        pts=[float(t) for index,t in logged if not coalesce_requests or index!='0']
    images=sorted(output_dir.glob('*.jpg'))
    if len(images)!=len(pts) or (len(pts)!=len(points) and not coalesce_requests): raise SamplingPlanError(f'Incomplete extraction: planned={len(points)}, images={len(images)}, pts={len(pts)}\n'+result.stderr[-5000:])
    matched=[[p] for p in points]
    if coalesce_requests:
        # Select expressions are ORed: several thresholds can cross at the
        # same decoded frame. The pre-select log proves the first real PTS
        # crossing each threshold, so a genuinely missing selected frame fails.
        # Retain that real PTS once, with all requests;
        # never infer a CFR lattice or fill an absent terminal frame.
        matched=[[] for _ in pts]
        for planned in points:
            actual=next((t for t in decoded if t>=planned+offset-0.00001),None)
            if is_block_start(planned) and decoded:actual=decoded[0]
            index=next((i for i,t in enumerate(pts) if actual is not None and abs(t-actual)<1e-9),None)
            if index is None:raise SamplingPlanError('No decoded PTS for planned review time '+str(planned))
            matched[index].append(planned)
        if any(not values for values in matched):raise SamplingPlanError('Unexpected decoded review frame without a planned threshold')
    frames=[]
    for n,(requests,actual,img) in enumerate(zip(matched,pts,images)):
        planned=requests[0]
        verify_image(img); actual-=offset
        if any(abs(actual-t)>max(0.25,2/source['fps']) for t in requests): raise RuntimeError(f'PTS mismatch {requests} -> {actual}')
        frames.append({'id':f'{source["id"]}-b{block["index"]:03}-f{n:03}','source_id':source['id'],'planned_time':planned,'time':actual,'pts':actual+offset,'path':str(img),'precision':'decoded_frame_pts'})
        if len(requests)>1:frames[-1]['planned_times']=requests
        if preview: frames[-1]['preview']=preview
        if select_before_download: frames[-1]['extraction_pipeline']='select_first_v3'
    if motion_plan is not None:
        try:
            motion_media.write_inventory(motion_output, result.stderr, motion_plan)
        except (ValueError, OSError):
            motion_media.remove_artifacts(motion_output, best_effort=True)
        else:
            if motion_status is not None:
                motion_status['complete'] = True
    if diagnostics:
        from .store import dump
        dump(str(diagnostics)+'.timing.json',{'pid':pid,'ffmpeg_seconds':process_end-process_start,'validation_seconds':time.monotonic()-process_end,'filter':vf,
             'ffmpeg_cpu_benchmark':re.findall(r'bench:.*',result.stderr)})
    return frames

def _benchmark_counters(stop,samples,status):
    """Optional Windows PDH samples; names retain LUID/engine/PID provenance."""
    if os.name!='nt': status['unavailable']='Windows PDH counters are unavailable on this platform'; return
    from ctypes import wintypes as w
    class ValueUnion(ctypes.Union): _fields_=[('doubleValue',ctypes.c_double),('longValue',w.LONG),('largeValue',ctypes.c_longlong)]
    class Value(ctypes.Structure): _fields_=[('CStatus',w.DWORD),('value',ValueUnion)]
    class Item(ctypes.Structure): _fields_=[('name',w.LPWSTR),('value',Value)]
    pdh=ctypes.WinDLL('pdh'); query=w.HANDLE(); counters={}
    pdh.PdhOpenQueryW.argtypes=[w.LPCWSTR,ctypes.c_size_t,ctypes.POINTER(w.HANDLE)]
    pdh.PdhAddEnglishCounterW.argtypes=[w.HANDLE,w.LPCWSTR,ctypes.c_size_t,ctypes.POINTER(w.HANDLE)]
    pdh.PdhCollectQueryData.argtypes=[w.HANDLE]
    pdh.PdhGetFormattedCounterArrayW.argtypes=[w.HANDLE,w.DWORD,ctypes.POINTER(w.DWORD),ctypes.POINTER(w.DWORD),ctypes.c_void_p]
    pdh.PdhCloseQuery.argtypes=[w.HANDLE]
    if pdh.PdhOpenQueryW(None,0,ctypes.byref(query)): status['unavailable']='PdhOpenQuery failed'; return
    try:
        for name,path in {'gpu':r'\GPU Engine(*)\Utilization Percentage','cpu':r'\Processor(_Total)\% Processor Time','disk_read':r'\PhysicalDisk(_Total)\Disk Read Bytes/sec','disk_write':r'\PhysicalDisk(_Total)\Disk Write Bytes/sec','network_receive':r'\Network Interface(*)\Bytes Received/sec'}.items():
            counter=w.HANDLE(); code=pdh.PdhAddEnglishCounterW(query,path,0,ctypes.byref(counter))
            if code: status.setdefault('unavailable_counters',{})[name]=hex(code & 0xffffffff)
            else: counters[name]=counter
        pdh.PdhCollectQueryData(query)
        while not stop.wait(1):
            pdh.PdhCollectQueryData(query); row={'monotonic':time.monotonic()}
            for name,counter in counters.items():
                size=w.DWORD(); count=w.DWORD(); pdh.PdhGetFormattedCounterArrayW(counter,0x200,ctypes.byref(size),ctypes.byref(count),None)
                if not size.value: continue
                buffer=ctypes.create_string_buffer(size.value)
                if pdh.PdhGetFormattedCounterArrayW(counter,0x200,ctypes.byref(size),ctypes.byref(count),buffer): continue
                values=ctypes.cast(buffer,ctypes.POINTER(Item)); data={}
                for index in range(count.value):
                    item=values[index]
                    if item.value.CStatus not in (0,1): continue
                    if name=='gpu' and not any(t in item.name.lower() for t in ('videodecode','copy','compute','videoprocessing')): continue
                    data[item.name]=item.value.value.doubleValue
                row[name]=data
            samples.append(row)
        status['sample_count']=len(samples)
    except Exception as error: status['unavailable']=str(error)
    finally: pdh.PdhCloseQuery(query)

def hardware_benchmark(ffmpeg,ffprobe,output_dir,sources=None,starts=None,seconds=12,tasks=3,compare_filter_order=False,profile_counts=None,select_first_only=False):
    """Bounded independent evidence; no business state, model calls or NAS writes."""
    from concurrent.futures import ThreadPoolExecutor
    from .store import dump
    output=Path(output_dir).resolve(); output.mkdir(parents=True,exist_ok=True)
    if not 1<=seconds<=120 or not 3<=tasks<=9: raise ValueError('Benchmark interval 1..120 seconds; fixed queue 3..9 tasks')
    profile_counts=profile_counts or [1,2,3]
    if len(set(profile_counts))!=len(profile_counts) or any(n not in (1,2,3,4) for n in profile_counts): raise ValueError('Benchmark profiles must be unique slot counts 1..4')
    if select_first_only and compare_filter_order: raise ValueError('Select-first-only cannot also compare the old filter order')
    adapters=enumerate_adapters()
    if not adapters: raise RuntimeError('Hardware benchmark only supports Windows + Intel QSV devices; no DXGI adapters were enumerated on this host')
    arc=next((a for a in adapters if a['vendor_id']==0x8086 and 'A380' in a['name']),None)
    igpu=next((a for a in adapters if a['vendor_id']==0x8086 and any(n in a['name'].upper() for n in ('UHD','IRIS'))),None)
    if not arc or not igpu or arc['index']==igpu['index']: raise ValueError('Cannot distinctly identify A380 and integrated Intel device')
    if not sources:
        synthetic=output/'synthetic-10bit.mp4'
        command([ffmpeg,'-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc2=size=3840x2160:rate=12','-t',seconds,'-c:v','libx265','-preset','ultrafast','-pix_fmt','yuv420p10le','-x265-params','log-level=error','-an','-y',synthetic])
        sources=[synthetic]
    starts=starts or [0]*len(sources)
    if len(starts)!=len(sources): raise ValueError('Provide one start per benchmark source')
    samples=[]
    for path,start in zip(sources,starts):
        source=probe(Path(path),ffprobe,Path(path).parent)
        if source['status']!='ready' or start<0 or start>=source['duration']: raise ValueError('Invalid benchmark source/start')
        duration=min(seconds,source['duration']-start)
        block={'index':0,'start':start,'end':start+duration,'samples':[start+t for t in sample_times(duration,source['fps'])]}
        samples.append((source,block))
    slots=[{'backend':'qsv','adapter':arc},{'backend':'qsv','adapter':arc},{'backend':'qsv','adapter':igpu},{'backend':'qsv','adapter':igpu}]
    def run(profile,index,slot_index,select_first=False):
        source,block=samples[index%len(samples)]; directory=output/profile/str(index); directory.mkdir(parents=True,exist_ok=True)
        log=directory/'ffmpeg.log'; started=time.monotonic()
        frames=extract_block(ffmpeg,source,block,directory,slots[slot_index],diagnostics=log,select_before_download=select_first)
        timings=__import__('json').loads(Path(str(log)+'.timing.json').read_text(encoding='utf-8'))
        device=f'{slots[slot_index]["adapter"]["vendor_id"]:04x}:{slots[slot_index]["adapter"]["device_id"]:04x}'
        text=log.read_text(encoding='utf-8')
        if f'Using device {device}' not in text: raise RuntimeError('FFmpeg did not confirm the requested physical device: '+device)
        return {'task':index,'slot':slot_index,'candidate':slots[slot_index],'source':source['path'],'start':block['start'],'end':block['end'],
                'started_monotonic':started,'finished_monotonic':time.monotonic(),'seconds':time.monotonic()-started,'frames':frames,'device_confirmed':device,'log':str(log),'timings':timings}
    profiles=[]
    import threading
    stop=threading.Event(); counters=[]; counter_status={}; sampler=threading.Thread(target=_benchmark_counters,args=(stop,counters,counter_status),daemon=True); sampler.start()
    try:
        for select_first in ([True] if select_first_only else [False,True] if compare_filter_order else [False]):
            names={1:'sequential',2:'a380-dual',3:'a380-dual-igpu',4:'a380-dual-igpu-dual'}
            for count in profile_counts:
                base=names[count]
                name=base+('-select-first' if select_first else ''); begin=time.monotonic(); records=[]
                # A physical slot keeps its identity and immediately claims the next task.
                pending=list(range(tasks)); pending_lock=threading.Lock()
                def slot_worker(slot_index):
                    local=[]
                    while True:
                        with pending_lock:
                            if not pending: return local
                            index=pending.pop(0)
                        record=run(name,index,slot_index,select_first); local.append(record)
                        with pending_lock: dump(output/'active-task.json',{'profile':name,'last_completed_task':index,'remaining':len(pending),'seconds':record['seconds'],'ffmpeg_seconds':record['timings']['ffmpeg_seconds']})
                with ThreadPoolExecutor(max_workers=count) as pool:
                    for result in pool.map(slot_worker,range(count)): records.extend(result)
                records.sort(key=lambda r:r['task']); elapsed=time.monotonic()-begin; image_count=sum(len(r['frames']) for r in records)
                profiles.append({'name':name,'started_monotonic':begin,'finished_monotonic':time.monotonic(),'wall_seconds':elapsed,'processed_video_seconds':sum(r['end']-r['start'] for r in records),'image_count':image_count,'images_per_minute':image_count/elapsed*60,'jobs':records})
                dump(output/'benchmark.progress.json',profiles)
    finally:
        stop.set(); sampler.join(timeout=3)
        pids={r['timings']['pid'] for p in profiles for r in p['jobs']}
        for row in counters:
            row['gpu']={k:v for k,v in row.get('gpu',{}).items() if any(f'pid_{pid}_' in k for pid in pids)}
        dump(output/'performance-counters.json',{'status':counter_status,'samples':counters,'scope':'GPU counter names contain benchmark FFmpeg PID and LUID; CPU, disk and network are whole-host counters, not attributable solely to NAS.'})
    comparisons=[]
    if compare_filter_order or len(profiles)>1:
        from PIL import Image,ImageChops,ImageStat
        originals={p['name']:p for p in profiles if not p['name'].endswith('-select-first')}
        for profile in profiles:
            if compare_filter_order and not profile['name'].endswith('-select-first'): continue
            if not compare_filter_order and profile is profiles[0]: continue
            reference=originals[profile['name'].removesuffix('-select-first')] if compare_filter_order else profiles[0]
            for before,after in zip(reference['jobs'],profile['jobs']):
                if [f['time'] for f in before['frames']]!=[f['time'] for f in after['frames']]: raise RuntimeError('Filter-order experiment changed decoded frame PTS')
                for first,second in zip(before['frames'],after['frames']):
                    with Image.open(first['path']) as a,Image.open(second['path']) as b:
                        diff=ImageChops.difference(a.convert('RGB'),b.convert('RGB')); mean=max(ImageStat.Stat(diff).mean)
                        if mean>1: raise RuntimeError('Filter-order experiment changed image pixels')
                    comparisons.append({'profile':profile['name'],'task':before['task'],'time':first['time'],'maximum_channel_mean_absolute_difference':mean})
    report={'adapters':adapters,'validated_slots':slots[:max(profile_counts)],'profiles':profiles,'source_kind':'synthetic_local' if not sources or str(sources[0])==str(output/'synthetic-10bit.mp4') else 'supplied_read_only',
            'limitations':'Short-sample wall time includes decode/download/scale/JPEG/local writes. OS/NAS caches affect results; this is not measured network bandwidth or proof of linear speedup.',
            'ffmpeg_version':command([ffmpeg,'-version']).stdout.splitlines()[0],'filter_order_comparisons':comparisons,'counter_status':counter_status}
    dump(output/'hardware-benchmark.json',report); return {'report':str(output/'hardware-benchmark.json'),'validated_slots':report['validated_slots'],'profiles':[{'name':p['name'],'wall_seconds':p['wall_seconds'],'processed_video_seconds':p['processed_video_seconds']} for p in profiles]}

def benchmark_summary(output_dir):
    """Summarize captured evidence only; never rerun media or infer GPU identities."""
    from .store import read,dump
    output=Path(output_dir); report=read(output/'hardware-benchmark.json')
    captured=read(output/'performance-counters.json') if (output/'performance-counters.json').exists() else {'samples':[],'status':{'unavailable':'not captured'}}
    profiles=[]
    def stats(values): return {'mean':sum(values)/len(values) if values else None,'peak':max(values) if values else None,'samples':len(values)}
    for profile in report['profiles']:
        samples=[row for row in captured['samples'] if profile.get('started_monotonic',0)<=row['monotonic']<=profile.get('finished_monotonic',0)]
        pids={job.get('timings',{}).get('pid') for job in profile['jobs']}; engines={}
        for row in samples:
            for name,value in row.get('gpu',{}).items():
                if not any(f'pid_{pid}_' in name for pid in pids): continue
                match=re.search(r'luid_(0x[\da-f]+_0x[\da-f]+)_phys_\d+_eng_(\d+)_engtype_(\w+)',name,re.I)
                if not match: continue
                adapter=next((a for a in report['adapters'] if a.get('luid','').lower()==match[1].lower()),None)
                if not adapter: continue
                key=f'{adapter["name"]} / engine {match[2]} / {match[3]}'
                engines.setdefault(key,{})[row['monotonic']]=engines.get(key,{}).get(row['monotonic'],0)+value
        totals={key:stats([data.get(row['monotonic'],0) for row in samples]) for key,data in engines.items()}
        cpu_seconds=0
        for job in profile['jobs']:
            for line in job.get('timings',{}).get('ffmpeg_cpu_benchmark',[]):
                cpu_seconds+=sum(float(v) for v in re.findall(r'(?:utime|stime)=([\d.]+)s',line))
        profiles.append({'name':profile['name'],'wall_seconds':profile['wall_seconds'],'images':sum(len(j['frames']) for j in profile['jobs']),
                         'images_per_minute':sum(len(j['frames']) for j in profile['jobs'])/profile['wall_seconds']*60,
                         'sum_ffmpeg_process_seconds':sum(j.get('timings',{}).get('ffmpeg_seconds',j['seconds']) for j in profile['jobs']),
                         'sum_validation_seconds':sum(j.get('timings',{}).get('validation_seconds',0) for j in profile['jobs']),
                         'sum_ffmpeg_cpu_seconds':cpu_seconds,'gpu_engine_percent':totals,
                         'host_cpu_percent':stats([sum(row.get('cpu',{}).values()) for row in samples]),
                         'host_network_receive_bytes_per_second':stats([sum(row.get('network_receive',{}).values()) for row in samples]),
                         'host_disk_read_bytes_per_second':stats([sum(row.get('disk_read',{}).values()) for row in samples])})
    comparisons=report.get('filter_order_comparisons',[])
    result={'profiles':profiles,'filter_order_verified_frame_pairs':len(comparisons),'maximum_channel_mean_absolute_difference':max((c['maximum_channel_mean_absolute_difference'] for c in comparisons),default=None),
            'counter_status':captured['status'],'limitations':report['limitations'],'gpu_scope':'Per physical engine, summing only benchmark FFmpeg PIDs mapped through current DXGI LUID. Other counters are whole-host context, not attribution to this NAS operation.'}
    dump(output/'benchmark-summary.json',result)
    lines=['# 抽帧持续队列核验','',report['limitations'],'','同一任务集、相同采样计划；依次运行各组，后组可能受OS/SMB暖缓存影响。未修改原片或业务分析状态。','','|配置|总耗时（秒）|图片数|图片/分钟|图片校验合计（秒）|FFmpeg CPU合计（秒）|','|---|---:|---:|---:|---:|---:|']
    for p in profiles: lines.append(f'|{p["name"]}|{p["wall_seconds"]:.3f}|{p["images"]}|{p["images_per_minute"]:.2f}|{p["sum_validation_seconds"]:.3f}|{p["sum_ffmpeg_cpu_seconds"]:.3f}|')
    lines+=['',f'对应采样帧比较：{len(comparisons)}对帧，PTS逐帧一致；最大通道平均绝对像素差：{result["maximum_channel_mean_absolute_difference"]}。','','旧顺序：QSV解码→每帧hwdownload→select→仅选中帧CPU缩放/JPEG。优化顺序：QSV解码→select→仅选中帧hwdownload→CPU缩放/JPEG。CPU滤镜不声称硬件执行。','','FFmpeg进程计时包含打开/seek/驱动初始化；图片验证单独计时，ffprobe在各组计时之外。GPU引擎原始计数与逐任务进程、开始/结束、设备、PTS见JSON/日志，不以总体GPU百分比推断解码饱和。主机磁盘/网络计数含其他活动，不當作NAS独占带宽。']
    (output/'benchmark-summary.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return {'summary_json':str(output/'benchmark-summary.json'),'summary_markdown':str(output/'benchmark-summary.md'),'profiles':profiles,'verified_frame_pairs':len(comparisons)}

AUDIO_RATE=16000
AUDIO_SAMPLE_COUNT='lavfi.astats.Overall.Number_of_samples'
# Only this process's audio metadata goes to stdout. Video PTS evidence remains on stderr
# even when audio and video filters log from separate threads.
AUDIO_CLOCK_FILTER=('aresample=16000,asettb=1/16000,'
                    'astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=Number_of_samples,'
                    f"ametadata=mode=print:key={AUDIO_SAMPLE_COUNT}:file='pipe\\:1':direct=1,asetpts=PTS-STARTPTS")
AUDIO_FRAME=re.compile(r'^frame:(\d+)\s+pts:\s*(-?\d+)\s+pts_time:\S+\s*\n'
                       +re.escape(AUDIO_SAMPLE_COUNT)+r'=(\d+)\.0+\s*$',re.MULTILINE)


def decoded_audio_clock(source,wav_path,clock_output):
    """Prove a continuous placement of the samples before resetting the WAV clock."""
    streams=source.get('probe',{}).get('streams',[])
    audio=next((s for s in streams if s.get('codec_type')=='audio'),{})
    video=next((s for s in streams if s.get('codec_type')=='video'),{})
    first=None; sample_count=0
    for index,match in enumerate(AUDIO_FRAME.finditer(clock_output)):
        frame,pts,count=map(int,match.groups())
        if first is None: first=pts
        # Resampling can round by one sample; a real PTS gap is not a linear WAV clock.
        if frame!=index or abs(pts-(first+sample_count))>1 or count<=0: return {}
        sample_count+=count
    try: video_origin=float(video['start_time'])
    except (KeyError,TypeError,ValueError): return {}
    if first is None or not math.isfinite(video_origin) or type(audio.get('index')) is not int: return {}
    with wave.open(str(wav_path),'rb') as wav:
        if wav.getframerate()!=AUDIO_RATE or wav.getnframes()!=sample_count: return {}
    return {'start_sample':first,'sample_count':sample_count,'sample_rate':AUDIO_RATE,
            'source_audio_offset':-video_origin,'track_index':audio['index']}


def extract_audio(ffmpeg, source, start, end, output, *, audio_clock=None):
    # Consume interleaved video packets sequentially into the null muxer. No video
    # decode/output copy is created; this avoids sparse SMB reads for audio-only maps.
    clock_args=['-copyts'] if audio_clock is not None else []
    filters=['-af',AUDIO_CLOCK_FILTER] if audio_clock is not None else []
    result=command([ffmpeg,'-hide_banner','-loglevel','error',*clock_args,
                    '-ss',start,'-t',end-start,'-i',source['path'],'-map','0:a:0',*filters,
                    '-ac','1','-ar','16000','-c:a','pcm_s16le','-y',output,
                    '-map','0:v:0','-c:v','copy','-an','-f','null',os.devnull])
    if not valid_audio(output,end-start): raise RuntimeError('Incomplete or invalid WAV output')
    if audio_clock is not None: audio_clock.update(decoded_audio_clock(source,output,result.stdout))

def valid_audio(path,duration):
    try:
        with wave.open(str(path),'rb') as wav:
            return wav.getnchannels()==1 and wav.getframerate()==16000 and wav.getsampwidth()==2 and abs(wav.getnframes()/16000-duration)<0.05 and Path(path).stat().st_size>=wav.getnframes()*2+44
    except (OSError,wave.Error,EOFError): return False

def cut_audio_blocks(blocks,start,end,output, *, audio_clock=None):
    """Cut only local PCM derivatives; never reread the original for ASR chunks."""
    cursor=start; pieces=[]; source_pieces=[]
    for block in sorted(blocks,key=lambda b:b['start']):
        if block['end']<=cursor: continue
        if block['start']>cursor+0.001: return False
        stop=min(end,block['end'])
        with wave.open(str(block['path']),'rb') as wav:
            position=min(wav.getnframes(),round((cursor-block['start'])*AUDIO_RATE))
            wav.setpos(position)
            data=wav.readframes(round((stop-cursor)*AUDIO_RATE)); pieces.append(data)
            if audio_clock is not None:
                origin=block.get('audio_clock')
                if origin and wav.getnframes()==origin['sample_count'] and origin.get('sample_rate')==AUDIO_RATE:
                    source_pieces.append({**origin,'start_sample':origin['start_sample']+position,'sample_count':len(data)//2})
        cursor=stop
        if cursor>=end-0.00001: break
    if cursor<end-0.00001: return False
    Path(output).parent.mkdir(parents=True,exist_ok=True)
    with wave.open(str(output),'wb') as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000); wav.writeframes(b''.join(pieces))
    if not valid_audio(output,end-start): raise RuntimeError('Incomplete local audio chunk')
    if audio_clock is not None and len(source_pieces)==len(pieces) and source_pieces:
        first=source_pieces[0]; count=0
        for piece in source_pieces:
            if (piece['source_audio_offset']!=first['source_audio_offset'] or piece['track_index']!=first['track_index']
                    or abs(piece['start_sample']-first['start_sample']-count)>2):
                return True  # usable transcription WAV, no continuous original clock
            count+=piece['sample_count']
        audio_clock.update({**first,'sample_count':count})
    return True

def unchanged(source):
    path=Path(source['path']); st=path.stat()
    return st.st_size==source['size'] and st.st_mtime_ns==source['mtime_ns'] and all(Path(x['path']).stat().st_size==x['size'] and Path(x['path']).stat().st_mtime_ns==x['mtime_ns'] and file_hash(x['path'])==x['sha256'] for x in source['sidecars'])


def review_source(manifest, source_id):
    """Resolve only registered source identities; never accept host-supplied paths."""
    matches=[s for s in manifest.get('sources',[]) if s['id']==source_id]
    if len(matches)!=1: raise ValueError('Unknown review source identity')
    source=matches[0]; root=Path(manifest['config']['source_root']).resolve()
    path=Path(source['path']).resolve()
    if not path.is_relative_to(root) or path==root: raise ValueError('Review source escapes registered root')
    if not path.is_file(): raise FileNotFoundError('Review source is offline')
    if not unchanged(source): raise ValueError('Review source changed since registration')
    if source.get('status')!='ready': raise ValueError('Review source is not decodable')
    return source

def review_interval(start,end,duration):
    if any(type(v) not in (int,float) or not math.isfinite(v) for v in (start,end,duration)) or not 0<=start<end<=duration:
        raise ValueError('Review interval must be nonempty and within source duration')
    return float(start),float(end)

def prepare_review_clip(manifest,request):
    """A decoded short clip is execution material, never proof of host observation."""
    source=review_source(manifest,request['source_id'])
    start,end=review_interval(request['start'],request['end'],source['duration'])
    directory=Path(manifest['temp_dir'])/'review-video'; directory.mkdir(parents=True,exist_ok=True)
    key=digest({'pipeline':'video_origin_v4','source':{k:source.get(k) for k in ('id','size','mtime_ns')},'start':start,'end':end})
    path=directory/(key+'.mp4'); meta=path.with_suffix('.json')
    if path.is_file() and meta.is_file():
        record=json.loads(meta.read_text())
        if record.get('sha256')==file_hash(path): return record
    temporary=path.with_suffix('.partial.mp4')
    try:
        raw=source.get('probe',{}); video=next((r for r in raw.get('streams',[]) if r.get('codec_type')=='video'),{})
        video_origin=float(video.get('start_time',source.get('start_pts',0)) or 0)
        container_origin=float(raw.get('format',{}).get('start_time',0) or 0)
        seek=start+video_origin-container_origin
        if not math.isfinite(seek) or seek<0: raise ValueError('Cannot map source video origin to container seek clock')
        # Preserve demuxer PTS: the default encoder time base can quantize VFR
        # frames, while the legacy numeric alias -1 is rejected by FFmpeg 9.
        command([manifest['config']['ffmpeg'],'-hide_banner','-loglevel','error','-ss',seek,'-i',source['path'],'-t',end-start,'-map','0:v:0','-map','0:a?','-fps_mode','vfr','-enc_time_base:v','demux','-c:v','libx264','-preset','fast','-crf','20','-c:a','aac','-y',temporary])
        if not temporary.is_file() or not temporary.stat().st_size: raise ValueError('Empty review clip')
        check=json.loads(command([manifest['config']['ffprobe'],'-v','error','-show_streams','-show_format','-of','json',temporary],120).stdout)
        stream=next((r for r in check.get('streams',[]) if r.get('codec_type')=='video'),None)
        actual_duration=float((stream or {}).get('duration') or 0)
        video_start=float((stream or {}).get('start_time') or 0)
        if not stream or not stream.get('width') or not stream.get('height') or not math.isfinite(actual_duration) or actual_duration<=0 or not math.isfinite(video_start) or video_start<0: raise ValueError('Review clip has no valid decoded video stream interval')
        if video_start>=end-start: raise ValueError('Review clip video lies outside the requested interval')
        os.replace(temporary,path)
        record={'source_id':source['id'],'start':start,'end':end,'clip_offset':start,'container_seek':seek,'source_video_origin':video_origin,'container_origin':container_origin,'video_start':video_start,'video_duration':actual_duration,'path':str(path),'sha256':file_hash(path),'status':'prepared'}
        from .store import dump
        dump(meta,record)
        manifest.setdefault('temporary_artifacts',[]).extend(x for x in (str(path),str(meta)) if x not in manifest.get('temporary_artifacts',[]))
        return record
    finally:
        temporary.unlink(missing_ok=True)

def observed_source_range(observed,request,source):
    """Map actual host coverage via seconds or exact rational PTS, never nominal FPS."""
    from fractions import Fraction
    start,end=observed.get('start'),observed.get('end'); domain=observed.get('domain')
    if any(type(v) not in (int,float) or not math.isfinite(v) for v in (start,end)) or start>=end:
        raise ValueError('Successful observation requires a verifiable actual range')
    selected_parts=None
    if domain=='clip_seconds':
        prepared=request.get('prepared_clip',{})
        parts=prepared.get('parts',[])
        if parts:
            offset=observed.get('clip_offset')
            selected_parts=[p for p in parts if p['clip_offset']==offset]
            if not selected_parts: raise ValueError('Multiple extracted parts require their registered clip_offset')
        else: offset=prepared.get('clip_offset',request['start'])
        start+=offset; end+=offset
    elif domain=='pts':
        tb=Fraction(str(observed.get('time_base','0')))
        first=observed.get('first_pts')
        if tb<=0 or type(first) not in (int,float) or not math.isfinite(first): raise ValueError('PTS mapping requires time_base and first_pts')
        # first_pts is the source video stream origin, not an extracted-clip origin.
        video=next((s for s in source.get('probe',{}).get('streams',[]) if s.get('codec_type')=='video'),{})
        if str(video.get('time_base'))!=str(observed['time_base']) or 'start_pts' not in video or abs(float(video['start_pts'])-first)>1e-6:
            raise ValueError('PTS clock does not match registered source stream')
        start=float((Fraction(str(start))-Fraction(str(first)))*tb); end=float((Fraction(str(end))-Fraction(str(first)))*tb)
    elif domain!='source_seconds': raise ValueError('Unknown observed time domain')
    # Clamp floating-point boundary noise only; out-of-range host claims are errors.
    tolerance=1e-6
    if start<request['start']-tolerance or end>request['end']+tolerance: raise ValueError('Actual observation exceeds requested source interval')
    start=max(request['start'],start); end=min(request['end'],end)
    prepared=request.get('prepared_clip',{})
    parts=prepared.get('parts',[]) or ([prepared] if prepared.get('status')=='prepared' else [])
    if parts:
        ranges=[]
        for part in selected_parts if selected_parts is not None else parts:
            origin=part.get('clip_offset',part['start'])
            local_start=part.get('video_start',0)
            length=part.get('video_duration',part['end']-origin)
            if any(type(v) not in (int,float) or not math.isfinite(v) for v in (origin,local_start,length)) or local_start<0 or length<=0: raise ValueError('Invalid extracted video interval')
            a=max(part['start'],origin+local_start); b=min(part['end'],origin+local_start+length)
            if a-tolerance<=start<end<=b+tolerance: ranges.append((a,b))
        if not ranges: raise ValueError('Observation exceeds actual extracted video coverage')
        a,b=ranges[0]; start=max(a,start); end=min(b,end)
    return review_interval(start,end,source['duration'])
