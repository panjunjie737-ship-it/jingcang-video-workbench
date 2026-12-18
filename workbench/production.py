"""Production jobs reference source-owned saved frameworks; never claim unsaved work is saved."""
import copy,hashlib,json,re,threading,time,zipfile
from . import service,framework_editor,minimax_audio,copy_export,framework_intake,workflow_timing
LOCK=threading.RLock()

def root():return service.settings()['data']/'framework-production'
def folder(identifier):
    if not re.fullmatch(r'[a-f0-9-]{36}',identifier):raise service.DomainError('制作任务编号无效')
    return root()/identifier
def write(state):state['updated']=time.time();service.atomic_json(folder(state['id'])/'state.json',state)
def read(identifier,product_id):
    with LOCK:
        try:state=json.loads((folder(identifier)/'state.json').read_text(encoding='utf-8'))
        except FileNotFoundError:raise service.DomainError('制作任务不存在',404)
    if state['product_id']!=product_id:raise service.DomainError('任务不属于该产品',409)
    return state

def speaker_map(document):
    result={}
    for row in document['segments']:
        label=re.search(r'说话人：([^；]+)',row['edit_notes'])
        label=label.group(1).strip() if label else '默认旁白'
        result.setdefault(label,'')
    return result

def reference_intake_id(state):
    """Return the explicit source binding, with the legacy note marker as fallback."""
    explicit=state.get('source_intake_id')
    if isinstance(explicit,str) and re.fullmatch(r'[a-f0-9]{32}',explicit):return explicit
    match=re.search(r'提取任务\s+([a-f0-9]{32})',state['document'].get('source_note',''))
    return match[1] if match else None

def bind_reference(identifier,product_id,intake_id,revision,actor):
    with LOCK:
        state=read(identifier,product_id)
        current=state.get('reference_revision',0)
        if revision!=current:raise service.DomainError('原片关联已在其他页面更新，请刷新后核对。',409)
        intake=framework_intake.read(intake_id,product_id)
        source=framework_intake.folder(intake_id)/'source.video'
        if intake.get('status')!='ready' or not source.is_file():raise service.DomainError('所选提取记录的原片文件尚未就绪',409)
        if not re.fullmatch(r'[a-f0-9]{64}',str(intake.get('sha256',''))):raise service.DomainError('所选原片缺少完整性校验信息',409)
        state.update(source_intake_id=intake_id,reference_revision=current+1,
                     reference_updated=time.time(),reference_actor=actor)
        write(state)
        return view(state)

def submit(document,actor):
    with LOCK:
        path=folder(document['request_id'])/'state.json'
        if path.exists():
            existing=read(document['request_id'],document['product_id'])
            if existing['document']!=document:raise service.DomainError('保存请求内容已变化，请创建新保存请求',409)
        else:
            state={'id':document['request_id'],'product_id':document['product_id'],'name':document['name'],'document':document,'voices':speaker_map(document),'stage':'saving','message':'正在保存框架','saved':None,'completed_segments':0};write(state)
    try:result=framework_editor.exchange('',body=document,actor=actor)
    except service.DomainError as error:
        from . import native_library
        if native_library.enabled():
            with LOCK:
                state=read(document['request_id'],document['product_id']);state.update(stage='save_failed',message=str(error));write(state)
        raise
    observe(document['request_id'],document['product_id'],result)
    return result

def observe(identifier,product_id,job):
    if not (folder(identifier)/'state.json').exists():return
    with LOCK:
        state=read(identifier,product_id)
        if job['status']=='saved':
            state['saved']=job['result']
            if state['stage'] in {'saving','save_failed'}:state.update(stage='voice_setup',message='框架已保存，进入口播制作；请配置 MiniMax 并安排各说话人音色。')
        elif job['status']=='failed':state.update(stage='save_failed',message=job.get('error') or '框架尚未保存成功')
        else:
            state['message']=job.get('message','正在保存框架')
            if state['stage'] in {'saving','save_failed'}:state['stage']='saving'
        write(state)
    if job['status']=='saved':
        from . import feishu_backflow
        saved=job.get('result') or {}
        feishu_backflow.safe_enqueue('framework_saved',identifier,product_id,{
            'revision':saved.get('revision') or state.get('updated'),
            'framework_id':saved.get('framework_id',''),
            'framework_name':state.get('name',''),
            'stage':'voice_setup',
            'segment_count':len(state.get('document',{}).get('segments',[])),
        })

def view(state):
    result=copy.deepcopy(state);result.pop('document',None);result['key_configured']=minimax_audio.configured()
    result.pop('tts_connection_scope',None);result['connection']=minimax_audio.connection()
    result['registered_voices']=minimax_audio.registered_voices();result['voice_samples']=minimax_audio.samples()
    result['segments']=[{'zh':s['script_zh'],'th':s['script_th'],'role':s['role'],'speaker':next(iter(speaker_map({'segments':[s]}))),'start':s.get('start'),'end':s.get('end')} for s in state['document']['segments']]
    result['reference']=None
    intake_id=reference_intake_id(state)
    if intake_id:
        try:
            framework_intake.read(intake_id,state['product_id'])
            if (framework_intake.folder(intake_id)/'source.video').is_file():result['reference']={'intake_id':intake_id}
        except service.DomainError:pass
    result['reference_revision']=state.get('reference_revision',0)
    result['voice_revision']=state.get('voice_revision',0)
    if state['stage']=='failed' and '状态 2056' in state['message']:result['message']=minimax_audio.error_message(2056)
    result['blockers']=([] if result['key_configured'] else ['尚未配置 MiniMax API Key'])+([] if all(state['voices'].values()) else ['请为每位说话人选择音色'])
    return result

def save_voices(identifier,product_id,voices,revision):
    with LOCK:
        state=read(identifier,product_id)
        if state['stage'] in {'saving','generating'}:raise service.DomainError('制作中暂不能修改音色',409)
        if revision!=state.get('voice_revision',0):raise service.DomainError('音色安排已在其他页面更新，请刷新后核对。',409)
        if set(voices)!=set(state['voices']) or any(not isinstance(v,str) or len(v)>200 for v in voices.values()):raise service.DomainError('角色音色配置不正确')
        if state['stage']=='audio_ready' and {k:v.strip() for k,v in voices.items()}!=state['voices']:
            state.update(stage='voice_setup',completed_segments=0,message='音色安排已修改，请重新生成整条口播。旧制作文件保留，但不作为当前安排的结果。')
        state.update(voices={k:v.strip() for k,v in voices.items()},voice_revision=revision+1);write(state)
        return view(state)

def audition(identifier,product_id,speaker,voice):
    state=read(identifier,product_id)
    if state['stage']=='generating':raise service.DomainError('整条口播正在生成，请完成后再试听。',409)
    rows=[s for s in view(state)['segments'] if s['speaker']==speaker]
    if not rows:raise service.DomainError('说话人不属于该框架')
    text=rows[0]['th'].strip()[:180]
    return minimax_audio.preview(text,voice)

def get(identifier,product_id):
    state=read(identifier,product_id)
    if state['stage']=='saving':observe(identifier,product_id,framework_editor.exchange('/jobs/'+identifier,{'product_id':product_id}));state=read(identifier,product_id)
    return view(state)

def listing(product_id):
    values=[view(read(p.parent.name,product_id)) for p in root().glob('*/state.json') if json.loads(p.read_text(encoding='utf-8'))['product_id']==product_id]
    return {'items':sorted(values,key=lambda s:s['updated'],reverse=True)}

def start(identifier,product_id,voices,revision=None):
    with minimax_audio.CONNECTION_LOCK,LOCK:
        state=read(identifier,product_id)
        if not state['saved']:raise service.DomainError('框架未保存成功，不能开始口播',409)
        if state['stage']=='generating':return view(state)
        if revision is not None and revision!=state.get('voice_revision',0):raise service.DomainError('音色安排已更新，请刷新核对后再生成。',409)
        if set(voices)!=set(state['voices']) or any(not isinstance(v,str) or not v.strip() or len(v)>200 for v in voices.values()):raise service.DomainError('请为全部说话人选择音色')
        if not minimax_audio.configured():raise service.DomainError('请先配置 MiniMax API Key',409)
        if any(not s['script_th'].strip() or not s['script_zh'].strip() for s in state['document']['segments']):raise service.DomainError('请先补齐每段中泰文案')
        actual=framework_editor.exchange('',{'product_id':product_id,'framework_id':state['saved']['framework_id']})
        if state.get('candidate_variant'):
            from . import candidate_adoption
            candidate_adoption.validate_document(state,actual)
        elif len(actual['segments'])!=len(state['document']['segments']) or any(actual['segments'][i][k]!=s[k] for i,s in enumerate(state['document']['segments']) for k in ('script_zh','script_th','edit_notes','role','material_description')):raise service.DomainError('框架已修改，请从最新保存版本制作',409)
        timing_operation=None;intake_id=reference_intake_id(state)
        if intake_id:
            try:timing_operation=workflow_timing.begin(intake_id,product_id,'voice',actor='production')
            except (service.DomainError,OSError):pass
        state.update(voices=voices,voice_revision=state.get('voice_revision',0)+1,stage='generating',message='正在逐段生成泰语口播',tts_connection_scope=minimax_audio.cache_scope(),timing_voice_operation=timing_operation);write(state)
        threading.Thread(target=run,args=(identifier,product_id),daemon=True).start();return view(state)

def run(identifier,product_id):
    with minimax_audio.CONNECTION_LOCK:return _run(identifier,product_id)

def _run(identifier,product_id):
    state=read(identifier,product_id);directory=folder(identifier);audio=directory/'audio';audio.mkdir(exist_ok=True);paths=[]
    timing_operation=state.get('timing_voice_operation');intake_id=reference_intake_id(state)
    if timing_operation and intake_id:
        try:workflow_timing.running(intake_id,product_id,timing_operation)
        except (service.DomainError,OSError):timing_operation=None
    try:
        scope=minimax_audio.cache_scope()
        if state.get('tts_connection_scope',scope)!=scope:raise service.DomainError('语音连接已改变，请重新提交口播制作。',409)
        for index,row in enumerate(state['document']['segments']):
            label=next(iter(speaker_map({'segments':[row]})));voice=state['voices'][label]
            key=hashlib.sha256(json.dumps([scope,row['script_th'],voice,'speech-2.8-hd'],ensure_ascii=False).encode()).hexdigest();path=audio/(key+'.wav')
            if not path.exists():minimax_audio.synthesize(row['script_th'],voice,path)
            paths.append(path);state.update(completed_segments=index+1,message=f'已完成 {index+1}/{len(state["document"]["segments"])} 段口播');write(state)
        times=minimax_audio.combine(paths,directory/'voiceover.wav');slots=[]
        for index,(row,(start,end),path) in enumerate(zip(state['document']['segments'],times,paths),1):
            slot=f'S{index:03d}';(directory/'shots'/slot).mkdir(parents=True,exist_ok=True)
            slots.append({'id':slot,'start':start,'end':end,'voice':str(path.relative_to(directory)).replace('\\','/'),'zh':row['script_zh'],'th':row['script_th'],'material_requirement':row['material_description'],'candidates':[]})
        for language in ('zh','th'):
            text='\r\n\r\n'.join(f'{i}\r\n{copy_export.timestamp(s["start"])} --> {copy_export.timestamp(s["end"])}\r\n{copy_export.lines(s[language])}' for i,s in enumerate(slots,1))+'\r\n\r\n'
            (directory/(language+'.srt')).write_bytes(text.encode('utf-8'))
        from . import audio_timeline
        project = {'schema':1,'kind':'batch-render-input','framework':state['saved'],'audio':'voiceover.wav','subtitles':{'zh':'zh.srt','th':'th.srt'},'slots':slots,'render_ready':False,'blockers':['各分镜尚待匹配干净同产品素材'],'capcut_project_generated':False}
        project['speech_provider']=minimax_audio.provider()
        audio_timeline.seal(state,directory,project,'minimax_api')
        service.atomic_json(directory/'production-project.json',project)
        with zipfile.ZipFile(directory/'production-package.zip','w',zipfile.ZIP_DEFLATED) as archive:
            for p in [directory/'voiceover.wav',directory/'zh.srt',directory/'th.srt',directory/'production-project.json',*set(paths)]:archive.write(p,p.relative_to(directory))
            for s in slots:archive.writestr('shots/'+s['id']+'/',b'')
        state.pop('audio_bundle',None)
        state.update(stage='audio_ready',message='泰语口播与新时轴中泰字幕已生成；制作清单已建立，待匹配素材后才能合成成片。');write(state)
        from . import feishu_backflow
        feishu_backflow.safe_enqueue('voice_ready',identifier,product_id,{
            'revision':state.get('voice_revision',0),
            'framework_revision':(state.get('saved') or {}).get('revision',''),
            'framework_name':state.get('name',''),
            'stage':'audio_ready','segment_count':len(slots),
        })
        if timing_operation:
            try:workflow_timing.finish(intake_id,product_id,timing_operation)
            except (service.DomainError,OSError):pass
    except Exception as error:
        state.update(stage='failed',message=str(error) if isinstance(error,service.DomainError) else '口播制作未完成，已生成的分段保留，可重试。');write(state)
        if timing_operation:
            try:workflow_timing.finish(intake_id,product_id,timing_operation,status='failed',detail=str(error))
            except (service.DomainError,OSError):pass

def recover():
    for p in root().glob('*/state.json'):
        state=json.loads(p.read_text(encoding='utf-8'))
        if state['stage']=='generating':
            state.update(stage='failed',message='服务重启中断口播，已有分段保留，可重试。');write(state)
            operation=state.get('timing_voice_operation');intake_id=reference_intake_id(state)
            if operation and intake_id:
                try:workflow_timing.running(intake_id,state['product_id'],operation)
                except (service.DomainError,OSError):pass
                try:workflow_timing.finish(intake_id,state['product_id'],operation,status='failed',detail='服务重启中断口播')
                except (service.DomainError,OSError):pass
