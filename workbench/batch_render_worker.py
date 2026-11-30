"""FFmpeg normalization cache then lossless concatenation of validated clips."""
import hashlib,json,os,re,subprocess,sys,time,unicodedata,zipfile
from contextlib import contextmanager
from pathlib import Path
from . import service,batch_render as render,finishing,packaging_render,caption_layout

class Cancelled(Exception):pass
def checksum(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

@contextmanager
def cache_lock(cache, check):
    # Both silent and voiced workers use the same OS lock. A killed worker cannot
    # leave a stale lock, unlike a sentinel file or process-local threading lock.
    handle = (cache/'render.lock').open('a+b')
    if handle.tell() == 0: handle.write(b'1'); handle.flush()
    acquired = False
    try:
        while not acquired:
            check(); handle.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
                acquired = True
            except (OSError,BlockingIOError): time.sleep(.2)
        yield
    finally:
        if acquired:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(),fcntl.LOCK_UN)
        handle.close()

def ass_time(seconds):
    value = round(seconds*100)
    return f'{value//360000}:{value//6000%60:02}:{value//100%60:02}.{value%100:02}'

def caption_text(text):
    # Keep combining marks with their Thai base glyph and escape ASS control text.
    clusters = []
    for char in text.replace('\\','／').replace('{','（').replace('}','）').replace('\n',' '):
        if clusters and unicodedata.category(char).startswith('M'): clusters[-1] += char
        else: clusters.append(char)
    lines = []
    for i in range(0,len(clusters),30): lines.append(''.join(clusters[i:i+30]).strip())
    return r'\N'.join(lines)

def make_ass(root,request):
    if request.get('finishing'):
        config=request['finishing'];style=config['style']
        font=request['font']|{'path':root/'ThaiFont.ttf'}
        displayed=config.get('display_captions',[])
        display_matches=(len(displayed)==len(config['captions']) and all(
            all(shown.get(key)==original.get(key) for key in ('slot_id','start','end')) and
            shown.get('text','').replace('\n','')==original['text'].replace('\r','').replace('\n','')
            for original,shown in zip(config['captions'],displayed)))
        if (config.get('caption_layout_version')!=caption_layout.VERSION or
                config.get('caption_font_sha256')!=font['sha256'] or not display_matches):
            # Recompute from original cue content when consuming an older local
            # request; never trust libass to find Thai dictionary boundaries.
            displayed=caption_layout.prepare(config['captions'],style,font,config.get('packaging',{}).get('enabled',False))['captions']
        else:displayed=config['display_captions']
        header=caption_layout.ass_header(style,font)
        events=''.join(f'Dialogue: 0,{ass_time(c["start"])},{ass_time(c["end"])},Default,,0,0,0,,{caption_layout.safe_text(c["text"])}\n' for c in displayed)
        (root/'captions.ass').write_text(header+events,encoding='utf-8')
        return
    header = '[Script Info]\nScriptType: v4.00+\nPlayResX: 720\nPlayResY: 1280\nWrapStyle: 2\nScaledBorderAndShadow: yes\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n'
    style = f'Style: Default,{request["font"]["name"]},42,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,1,2,45,45,85,1\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
    events = ''.join(f'Dialogue: 0,{ass_time(slot["start_sample"]/32000)},{ass_time(slot["end_sample"]/32000)},Default,,0,0,0,,{caption_text(slot["th"])}\n' for slot in request['slots'])
    (root/'captions.ass').write_text(header+style+events,encoding='utf-8')

def main(request_path):
    request_path=Path(request_path);root=request_path.parent;request=render.load(request_path);cache=Path(request['cache']);cache.mkdir(parents=True,exist_ok=True)
    run_id=request['run_id'];ff=request['ffmpeg'];probe=str(Path(ff).with_name('ffprobe.exe'));flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    def check():
        state=render.load(root/'status.json',{})
        if state.get('run_id')!=run_id or state.get('status') not in {'running','cancelling'} or render.load(root/'cancel.json',{}).get('run_id')==run_id:raise Cancelled()
        return state
    def update(**values):service.atomic_json(root/'status.json',check()|values)
    def execute(args,timeout=300):
        check()
        with (root/'ffmpeg.log').open('ab') as log:
            child=subprocess.Popen(args,cwd=root,stdout=log,stderr=log,creationflags=flags);started=time.monotonic()
            try:
                while child.poll() is None:
                    check()
                    if time.monotonic()-started>timeout:raise RuntimeError('FFmpeg timeout')
                    time.sleep(.2)
                if child.returncode:raise RuntimeError('FFmpeg failed')
            finally:
                if child.poll() is None:child.kill();child.wait()
    def verify(path,frames):
        info=json.loads(subprocess.check_output([probe,'-v','error','-show_streams','-of','json',str(path)],creationflags=flags,timeout=30))
        streams=info['streams'];assert len(streams)==1 and streams[0]['codec_type']=='video','Unexpected audio or missing video'
        s=streams[0];assert s['width']==720 and s['height']==1280 and s['r_frame_rate']=='30/1'
        assert int(s['nb_frames'])==frames,'Frame count mismatch'
        assert abs(float(s['duration'])-frames/30)<.05,'Duration mismatch'
        return {'frames':frames,'duration':float(s['duration']),'bytes':path.stat().st_size,'sha256':checksum(path)}
    def verify_voiced(path,frames):
        info=json.loads(subprocess.check_output([probe,'-v','error','-show_streams','-of','json',str(path)],creationflags=flags,timeout=30))
        video=[s for s in info['streams'] if s['codec_type']=='video'];audio=[s for s in info['streams'] if s['codec_type']=='audio']
        assert len(video)==len(audio)==1 and len(info['streams'])==2,'Missing/unexpected tracks'
        v=video[0];a=audio[0]
        assert v['codec_name']=='h264' and v['width']==720 and v['height']==1280 and v['r_frame_rate']=='30/1'
        assert int(v['nb_frames'])==frames and abs(float(v['duration'])-frames/30)<.05
        assert a['codec_name']=='aac' and int(a['sample_rate'])==32000 and int(a['channels'])==1
        assert abs(float(a['duration'])-request['total_samples']/32000)<.04,'Narration truncated or padded'
        if request.get('kind') in {'master_review','master_batch_review'}:
            from fractions import Fraction
            audio_samples=Fraction(a['duration_ts'])*Fraction(a['time_base'])*32000
            assert abs(audio_samples-request['total_samples'])<=1,'Master narration sample count changed'
        return {'frames':frames,'duration':float(v['duration']),'audio_duration':float(a['duration']),'audio_codec':'aac','bytes':path.stat().st_size,'sha256':checksum(path)}
    def check_audio():
        for name,expected in request['audio_hashes'].items():
            if checksum(root/name)!=expected:raise RuntimeError('Frozen narration/subtitles changed')
        if checksum(root/'ThaiFont.ttf')!=request['font']['sha256']:raise RuntimeError('Thai font changed')
    master=request.get('kind') in {'master_review','master_batch_review'}
    voiced=request.get('kind') in {'voiced_review','master_review','master_batch_review'}
    archive='master-video.zip' if request.get('kind')=='master_review' else 'voiced-videos.zip'
    verified={};cache_hits=0;gate=None
    try:
        gate=cache_lock(cache,check);gate.__enter__()
        mix_path=root/'voiceover.wav'
        packaging_layer=None
        if voiced:
            check_audio();make_ass(root,request)
            if request.get('finishing'):
                update(message='正在按已保存配置合成配乐与口播避让')
                mix_path=finishing.mix_audio(root,request['finishing'],request['total_samples'],ff,execute)
                packaging=request['finishing'].get('packaging',{})
                if packaging.get('enabled'):
                    update(message='正在合成商品图片与优惠文字')
                    packaging_layer=packaging_render.make_layer(root,packaging,request['font'],ff,execute)
        for count,(key,clip) in enumerate(request['clips'].items(),1):
            check();src=Path(clip['path'])
            if clip['asset_id'] not in verified:
                if checksum(src)!=clip['sha256']:raise RuntimeError('Source changed')
                verified[clip['asset_id']]=True
            dest=cache/(key+'.mp4');metadata=render.load(cache/(key+'.json'),{})
            valid=dest.is_file() and metadata.get('sha256')==checksum(dest) and metadata.get('frames')==clip['frames']
            if valid:cache_hits+=1
            else:
                temp=cache/(key+'.partial.mp4')
                vf='scale=720:1280:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=720:1280:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30'
                seek=['-ss',str(clip['start'])]
                output_mode=[]
                if master:
                    start,end=clip['start'],clip['end']
                    rate=clip.get('playback_rate',1)
                    if type(rate) not in (int,float) or not .8 <= rate <= 1:
                        raise RuntimeError('Master picture speed must be within 0.8 and 1')
                    if not 0 <= start < end or not 0 < clip['frames']/30 <= (end-start)/rate+1/30+1e-7:
                        raise RuntimeError('Master source interval cannot cover requested frames')
                    # Select source PTS strictly inside the half-open range before
                    # rate conversion. Never borrow the excluded next shot.
                    strict=(f"trim=start={start:.9f}:end={end:.9f},select='gte(t,{start:.9f})*lt(t,{end:.9f})',"
                            f'setpts=(PTS-STARTPTS)/{rate:.15g},fps=fps=30:round=up:eof_action=pass,'
                            f"tpad=stop_mode=clone:stop=1,trim=end_frame={clip['frames']},setpts=N/(30*TB),")
                    vf=strict+vf.removesuffix(',fps=30')
                    seek=[];output_mode=['-fps_mode','passthrough']
                execute([ff,'-hide_banner','-loglevel','error','-nostdin','-y',*seek,'-i',str(src),'-map','0:v:0','-an','-sn','-dn','-vf',vf,*output_mode,
                    '-frames:v',str(clip['frames']),'-c:v','libx264','-preset','veryfast','-crf','23','-pix_fmt','yuv420p','-threads','2','-video_track_timescale','15360','-movflags','+faststart',str(temp)])
                meta=verify(temp,clip['frames']);check();temp.replace(dest);service.atomic_json(cache/(key+'.json'),meta)
            update(message='正在规范化选用片段',clips_done=count,cache_hits=cache_hits)
        outputs=[];public_variants=[]
        for variant in request['variants']:
            check();name=variant['id']+('-master-check.mp4' if master else '-voiced-check.mp4' if voiced else '-picture-check.mp4');dest=root/name;temp=root/(variant['id']+'.partial.mp4')
            previous=next((item for item in request.get('resume_outputs',[]) if item.get('name')==name),None)
            if voiced and previous and dest.is_file() and checksum(dest)==previous['sha256']:
                meta=verify_voiced(dest,variant['frames']);item={'name':name,'id':variant['id'],**meta};outputs.append(item);public_variants.append(variant|item)
                update(message='正在恢复已完成有声检查片',done=len(outputs),outputs=outputs);continue
            # All concat names are internally generated hex filenames, no user shell text.
            listing=root/(variant['id']+'.concat.txt')
            listing.write_text(''.join("file '"+(cache/(s['clip_key']+'.mp4')).as_posix()+"'\n" for s in variant['timeline']),encoding='utf-8')
            if voiced:
                update(message=f'正在合成第{len(outputs)+1}/{len(request["variants"])}条口播与字幕视频')
                visual_inputs=[]
                visual_filter=['-map','0:v:0','-vf',"ass=filename=captions.ass:fontsdir=."]
                if packaging_layer:
                    timing=request['finishing']['packaging']['resolved']
                    visual_inputs=['-loop','1','-i',str(packaging_layer)]
                    graph=(f"[0:v][2:v]overlay=0:0:enable='gte(t,{timing['start']:.9f})*lt(t,{timing['end']:.9f})':format=auto,"
                           "ass=filename=captions.ass:fontsdir=.[picture]")
                    visual_filter=['-filter_complex',graph,'-map','[picture]']
                execute([ff,'-hide_banner','-loglevel','error','-nostdin','-y','-f','concat','-safe','0','-i',str(listing),'-i',str(mix_path),
                    *visual_inputs,*visual_filter,'-map','1:a:0','-frames:v',str(variant['frames']),'-r','30',
                    '-c:v','libx264','-preset','veryfast','-crf','23','-pix_fmt','yuv420p','-threads','2','-c:a','aac','-b:a','128k','-ar','32000','-ac','1','-movflags','+faststart',str(temp)],timeout=900)
                meta=verify_voiced(temp,variant['frames'])
            else:
                execute([ff,'-hide_banner','-loglevel','error','-nostdin','-y','-f','concat','-safe','0','-i',str(listing),'-map','0:v:0','-an','-c','copy','-movflags','+faststart',str(temp)])
                meta=verify(temp,variant['frames'])
            check();temp.replace(dest)
            item={'name':name,'id':variant['id'],**meta};outputs.append(item);public_variants.append(variant|item)
            update(message='正在拼接并核验检查片',done=len(outputs),outputs=outputs)
        if voiced:
            check_audio()
            if master:
                for clip in request['clips'].values():
                    if checksum(Path(clip['path']))!=clip['sha256']:raise RuntimeError('Master source changed during render')
            manifest={'kind':request['kind'],'final_video':False,'method':request['method'],'batch_id':request['batch_id'],'created':request['created'],
                'resolution':[720,1280],'fps':30,'audio_signature':request['audio_signature'],'audio':{'file':'voiceover.wav','sample_rate':32000,'total_samples':request['total_samples'],'sha256':request['audio_hashes']['voiceover.wav']},
                'subtitles':{'burned':'th','font':request['font']['name'],'files':{'zh':'zh.srt','th':'th.srt'},'hashes':{lang:request['audio_hashes'][lang+'.srt'] for lang in ('zh','th')}},
                'media':{key:{'file':'clips/'+key+'.mp4','sha256':checksum(cache/(key+'.mp4'))} for key in request['clips']},
                'variants':public_variants,'slots':request['slots'],'pending_assets':request['pending_assets'],'warnings':request['warnings'],
                'timing_note':'口播保持原始完整采样，不变速、不截断、不循环；视频向上取整到30fps，总尾差不足一帧；素材原声去除。',
                'review_note':'内部有声检查片，未包含BGM；画面语义、残留字幕与品牌尚需核对，不能作为已审核成片。'}
            if master:
                manifest.update(binding=request['binding'],render_signature=request['render_signature'],
                    timing_note='使用完整母版采样时轴及WAV/SRT，含保留剧情和无台词动作；每个源片段严格限制所选范围，边界累计取整到30fps，最多复制一帧处理量化尾差，不补秒数缺口。')
            if request.get('finishing'):
                manifest['finishing']=request['finishing']
                manifest['mixed_audio']={'file':mix_path.name,'sha256':checksum(mix_path),
                    'sample_rate':32000,'total_samples':request['total_samples']}
                manifest['review_note']='内部检查片，使用已保存的字幕、配乐、音效与商品包装配置；仍需核对内容、听感和实际广告遮挡。'
                if packaging_layer:
                    manifest['packaging_layer']={'file':packaging_layer.name,'sha256':checksum(packaging_layer)}
            service.atomic_json(root/'manifest.json',manifest)
            temp=root/(archive+'.partial')
            bundle={'manifest.json'}|set(request['audio_hashes'])
            if request.get('finishing'):bundle|={'mixed-audio.wav','captions.ass'}
            if packaging_layer:bundle|={'packaging-overlay.png','packaging.ass'}
            with zipfile.ZipFile(temp,'w',zipfile.ZIP_STORED) as z:
                for name in sorted(bundle):check();z.write(root/name,name)
                z.writestr('README.txt','有声检查片：保留完整泰语口播；泰文烧录，中泰SRT、原始WAV、工程与镜头时轴同包。\n素材审核状态未修改；需核对剧情、字幕残留和品牌。'+('已采用保存的字幕、配乐、音效与商品包装配置；原始口播与混音分开保存，包装层不含平台控件。' if request.get('finishing') else '没有BGM。')+'不是自动审核通过的发布成片。\n')
                for key in request['clips']:check();z.write(cache/(key+'.mp4'),'clips/'+key+'.mp4')
                for item in outputs:check();z.write(root/item['name'],item['name'])
            check_audio();check();temp.replace(root/archive)
            artifact_hashes={name:checksum(root/name) for name in bundle|{archive}|{item['name'] for item in outputs}}
            update(status='ready',message=f'已导出{len(outputs)}条有声检查片，真实口播与泰文字幕已同步',cache_hits=cache_hits,artifact_hashes=artifact_hashes)
            return
        manifest={'kind':'silent_picture_check','final_video':False,'method':request['method'],'batch_id':request['batch_id'],'created':request['created'],
            'resolution':[720,1280],'fps':30,'audio':None,'subtitles':None,'variants':public_variants,
            'timing_note':'每个镜头向下取整至30fps视频帧，未变速、未循环；此时轴仅属于静音画面检查片，不是口播时轴。'}
        service.atomic_json(root/'manifest.json',manifest)
        temp=root/'picture-checks.partial.zip'
        with zipfile.ZipFile(temp,'w',zipfile.ZIP_STORED) as z:
            z.write(root/'manifest.json','manifest.json')
            z.writestr('README.txt','画面检查片：没有新口播、最终字幕或BGM，不是发布成片。\n镜头保留原画面，品牌、字幕残留和剧情匹配仍需核对。\n')
            for item in outputs:check();z.write(root/item['name'],item['name'])
        check();temp.replace(root/'picture-checks.zip');update(status='ready',message=f'已导出{len(outputs)}条静音画面检查片，可逐条播放或整批下载',cache_hits=cache_hits)
    except Cancelled:
        state=render.load(root/'status.json',{})
        if state.get('run_id')==run_id and state.get('status') in {'running','cancelling'}:service.atomic_json(root/'status.json',state|{'status':'cancelled','message':'导出已停止，可重试；已完成片段缓存保留。'})

    finally:
        if gate:gate.__exit__(None,None,None)

if __name__=='__main__':main(sys.argv[1])
