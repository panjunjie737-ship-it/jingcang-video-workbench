"""Production-local text/audio revisions with guarded multi-file publication."""
import copy
import re
import shutil
import time
import uuid
import zipfile
from . import (candidate_batch as batch, candidate_audio, alignment_review as review,
    audio_timeline, copy_export, master_alignment as alignment, master_audio,
    material_plan, minimax_audio, production, service)

NAMES=('state.json','master-policy.json','master-structure.json','master-picture-plan.json',
       alignment.PLAN_NAME,alignment.HISTORY_NAME,review.STORE_NAME)

AUDITION_FIELDS=('preview_id','preview_sha256','voice_speed','picture_speed','audio_offset_seconds','candidate_ids')


def legacy_review_evidence(identifier,product_id,row,reference,zh,th):
    """Read-only proof for early adopted candidates missing audition_binding.

    Require the committed adoption snapshot, explicit batch approval, identical
    source mapping/text/PCM identity and intact preview files. Never invent a
    receipt, change historical files, or accept a mismatched existing binding.
    """
    sid=row.get('id')
    def require(condition):
        if not condition:
            raise service.DomainError(f'{sid}：历史候选确认记录无法与当前音画对应，请保留现有结果并核对采用记录。',409)
    require(not row.get('audition_binding') and row.get('auditioned') is True and row.get('review_status')=='confirmed')
    current_op=_read(identifier,product_id,row.get('candidate_adoption_preview'))
    require(current_op.get('status')=='committed')
    preview_source(identifier,product_id,row)
    fields=AUDITION_FIELDS+('id','source_start','source_end','speech_source_start','speech_source_end',
        'preview_samples','preview_duration','leading_padding_seconds','trailing_padding_seconds')
    require(all(k in row for k in fields))
    def matches(other):
        return all(k in other and other[k]==row[k] for k in fields)
    for path in (production.folder(identifier)/'candidate-adoptions').glob('*/operation.json'):
        op=_read(identifier,product_id,path.parent.name)
        if op.get('status')!='committed' or sid not in op.get('slot_ids',[]):continue
        directory=path.parent
        snapshots={}
        for name in (alignment.PLAN_NAME,'state.json'):
            file=directory/'after'/name
            require(file.is_file() and service.file_hash(file)==op.get('after_hashes',{}).get(name))
            snapshots[name]=review._read(file)
        saved_plan=snapshots[alignment.PLAN_NAME]
        saved_row=next((r for r in saved_plan.get('slots',[]) if r['id']==sid),{})
        if not matches(saved_row):continue
        require(saved_plan.get('reference')==reference and saved_row.get('auditioned') is True
                and saved_row.get('review_status')=='confirmed' and saved_row.get('confirmed_actor'))
        doc=snapshots['state.json']['document']['segments'][int(sid[1:])-1]
        require(doc.get('script_zh')==zh and doc.get('script_th')==th)
        job=batch._read(identifier,product_id,op['job_id'])
        require(job.get('status')=='adopted' and job.get('operation_id')==op['id'])
        item=next((r for r in job['items'] if r['slot_id']==sid),{})
        require(item.get('status')=='ready' and item.get('approved') is True and item.get('auditioned') is True
                and item.get('review_actor') and item.get('audition_actor') and matches(item.get('row',{})))
        require(item['candidate']['zh']==zh and item['candidate']['th']==th)
        batch._validate_files(job,item)
        return {'kind':'verified-candidate-adoption','slot_id':sid,'operation_id':op['id'],
                'job_id':job['id'],'actor':item['review_actor'],
                'audition_binding':alignment._hash({k:row[k] for k in AUDITION_FIELDS})}
    require(False)

def _folder(identifier,operation_id):
    if not candidate_audio._hex(operation_id,32):raise service.DomainError('采用版本编号无效',422)
    root=production.folder(identifier)
    return service.safe_path(root/'candidate-adoptions'/operation_id,[root])

def _read(identifier,product_id,operation_id):
    production.read(identifier,product_id)
    op=review._read(_folder(identifier,operation_id)/'operation.json')
    if (op.get('id'),op.get('production_id'),op.get('product_id'))!=(operation_id,identifier,product_id):
        raise service.DomainError('采用记录不属于当前工程',409)
    return op

def _hashes(identifier):
    root=production.folder(identifier)
    return {name:service.file_hash(root/name) if (root/name).is_file() else None for name in NAMES}

def validate_document(state,actual):
    variant=state.get('candidate_variant')
    if not variant:return False
    op=_read(state['id'],state['product_id'],variant.get('operation_id'))
    if (op.get('status') not in ('prepared','committed','restoring') or
            material_plan.fingerprint(actual)!=op.get('base_document_digest') or
            material_plan.fingerprint(state['document'])!=op.get('variant_document_digest') or
            variant.get('base_document_digest')!=op.get('base_document_digest')):
        raise service.DomainError('工程候选版本或原框架已变化，请核对版本；现有音频保留。',409)
    return True

def preview_source(identifier,product_id,row):
    operation_id=row.get('candidate_adoption_preview')
    op=_read(identifier,product_id,operation_id)
    sid=row.get('id')
    if not isinstance(sid,str) or not re.fullmatch(r'S\d{3}',sid):raise service.DomainError('预览分段无效',409)
    source=service.safe_path(_folder(identifier,operation_id)/'previews'/(sid+'.wav'),[production.folder(identifier)])
    if (op.get('preview_hashes',{}).get(sid)!=row.get('preview_sha256') or
            not source.is_file() or service.file_hash(source)!=row['preview_sha256'] or
            audio_timeline.samples(source)!=row.get('preview_samples')):
        raise service.DomainError('采用预览音频已变化，不能使用旧映射',409)
    return source

def _copy_version(identifier,directory,side,hashes):
    # Verify all backups before changing any live file.
    for name,sha in hashes.items():
        if sha and (not (directory/side/name).is_file() or service.file_hash(directory/side/name)!=sha):
            raise service.DomainError('采用备份校验失败，未恢复',409)
    for name,sha in hashes.items():
        target=service.safe_path(production.folder(identifier)/name,[production.folder(identifier)])
        if sha:
            temporary=target.with_name(target.name+'.'+uuid.uuid4().hex+'.restore')
            shutil.copyfile(directory/side/name,temporary);temporary.replace(target)
        else:target.unlink(missing_ok=True)

def _rollback(identifier,directory,op):
    actual=_hashes(identifier)
    if any(actual[n] not in (op['before_hashes'][n],op['after_hashes'][n]) for n in NAMES):
        raise service.DomainError('事务之外出现新修改，停止恢复以保护用户工作',409)
    _copy_version(identifier,directory,'before',op['before_hashes'])
    op['status']='rolled_back';service.atomic_json(directory/'operation.json',op)

def _bundle(state,current_root,project,replacements,destination):
    destination.mkdir(parents=True,exist_ok=False)
    paths=[];slots=[]
    for original in project['slots']:
        sid=original['id'];path=destination/(sid+'.wav')
        source=replacements.get(sid,service.safe_path(current_root/original['voice'],[current_root]))
        sha=service.file_hash(source);shutil.copyfile(source,path)
        if service.file_hash(path)!=sha or service.file_hash(source)!=sha:raise service.DomainError('复制期间音频变化',409)
        paths.append(path)
    times=minimax_audio.combine(paths,destination/'voiceover.wav')
    for old,path,(start,end),doc in zip(project['slots'],paths,times,state['document']['segments']):
        slot=copy.deepcopy(old)
        for key in ('speech_start','speech_end','speech_start_sample','speech_end_sample'):slot.pop(key,None)
        slot.update(voice=path.name,start=start,end=end,zh=doc['script_zh'],th=doc['script_th']);slots.append(slot)
    for lang in ('zh','th'):
        cues=[f'{i}\r\n{copy_export.timestamp(s["start"])} --> {copy_export.timestamp(s["end"])}\r\n'+copy_export.lines(s[lang]) for i,s in enumerate(slots,1)]
        (destination/(lang+'.srt')).write_bytes(('\r\n\r\n'.join(cues)+'\r\n\r\n').encode('utf-8'))
    result={'kind':'batch-render-input','framework':state['saved'],'audio':'voiceover.wav',
        'subtitles':{'zh':'zh.srt','th':'th.srt'},'slots':slots,'render_ready':False,
        'capcut_project_generated':False,'blockers':['请完成整条母版音画验收']}
    audio_timeline.seal(state,destination,result,'adopted_candidates')
    service.atomic_json(destination/'production-project.json',result)
    with zipfile.ZipFile(destination/'production-package.zip','w',zipfile.ZIP_DEFLATED) as z:
        for path in [*paths,*(destination/n for n in ('voiceover.wav','zh.srt','th.srt','production-project.json'))]:z.write(path,path.name)
    return result,alignment._hash(result)

def apply(identifier,product_id,job_id,slot_ids,actor):
    if not isinstance(slot_ids,list) or not slot_ids or any(not isinstance(s,str) for s in slot_ids) or len(set(slot_ids))!=len(slot_ids):
        raise service.DomainError('请选择已试听通过的片段',422)
    if not batch.RUN_LOCK.acquire(blocking=False):raise service.DomainError('请等待候选处理完成',409)
    try:
        with batch.LOCK,master_audio.LOCK,production.LOCK:
            reconcile(identifier,product_id,job_id)
            job=batch._read(identifier,product_id,job_id)
            if job['status']=='adopted':
                op=_read(identifier,product_id,job['operation_id'])
                if sorted(slot_ids)==op['slot_ids'] and _hashes(identifier)==op['after_hashes']:
                    return {'operation_id':op['id'],'already_applied':True}
                raise service.DomainError('批次已经采用或工程有后续变化，请刷新',409)
            if job['status']=='running':raise service.DomainError('批次仍在处理中',409)
            selected={r['slot_id']:r for r in job['items'] if r['slot_id'] in slot_ids}
            if set(selected)!=set(slot_ids):raise service.DomainError('片段不属于本次试听批次',409)
            for item in selected.values():
                if item['status']!='ready' or not item.get('approved') or not item.get('auditioned'):
                    raise service.DomainError('只能采用已经完整试听并确认通过的片段',409)
                batch._current(job,item);batch._validate_files(job,item)
            alignment._base(identifier,product_id)
            if alignment.read(identifier,product_id):raise service.DomainError('请先撤销已应用的整条对齐，避免再次加速',409)
            state,old_root,project,signature=audio_timeline.load(identifier,product_id)
            old_plan=alignment._read_plan(identifier,product_id,job['items'][0]['body']['plan_id'],allow_blocked=True)
            before=_hashes(identifier);operation_id=uuid.uuid4().hex;directory=_folder(identifier,operation_id)
            (directory/'before').mkdir(parents=True);(directory/'after').mkdir();(directory/'previews').mkdir()
            for n,h in before.items():
                if h:shutil.copyfile(production.folder(identifier)/n,directory/'before'/n)
            new_state=copy.deepcopy(state)
            base_digest=(state.get('candidate_variant') or {}).get('base_document_digest',material_plan.fingerprint(state['document']))
            replacements={}
            for sid,item in selected.items():
                row=new_state['document']['segments'][int(sid[1:])-1]
                row.update(script_zh=item['candidate']['zh'],script_th=item['candidate']['th'])
                replacements[sid]=candidate_audio.artifact(identifier,product_id,sid,item['audio_id'])
            digest=material_plan.fingerprint(new_state['document']);bundle_id=uuid.uuid4().hex
            new_state.update(candidate_variant={'operation_id':operation_id,'base_document_digest':base_digest},
                audio_bundle=bundle_id,voice_revision=state.get('voice_revision',0)+1,
                stage='audio_ready',message='已采用试听通过的精简口播，当前工程已更新；请完成剩余片段与整片验收。')
            new_project,new_signature=_bundle(new_state,old_root,project,replacements,production.folder(identifier)/'audio-bundles'/bundle_id)
            plan=copy.deepcopy(old_plan);preview_hashes={}
            for index,old in enumerate(old_plan['slots']):
                sid=old['id'];item=selected.get(sid)
                source=batch._folder(identifier,job_id)/sid/'audio.wav' if item else alignment._row_source(identifier,product_id,old)
                row=copy.deepcopy(item['row'] if item else old)
                if service.file_hash(source)!=row['preview_sha256']:raise service.DomainError('原预览已变化',409)
                target=directory/'previews'/(sid+'.wav');shutil.copyfile(source,target)
                preview_hashes[sid]=service.file_hash(target)
                row['candidate_adoption_preview']=operation_id
                if item:
                    row.update(auditioned=True,review_status='confirmed',confirmed_actor=actor,confirmed_at=time.time())
                    row.update(audition_binding=alignment._hash({k:row[k] for k in AUDITION_FIELDS}),
                               audition_actor=item.get('audition_actor',actor))
                plan['slots'][index]=row
            plan.update(source_signature=new_signature,document_digest=digest,before_audio_duration=new_project['total_samples']/32000,created=time.time())
            for k in ('plan_id','preview_url','preview_sha256','waveform'):plan.pop(k,None)
            alignment._reflow(plan);plan['plan_id']=alignment._hash(plan)
            plan['preview_url']=f'/api/browser/production/{identifier}/master/alignment/plans/{plan["plan_id"]}/preview.wav?product_id={product_id}'
            # Prepare self-contained previews without publishing any live pointer.
            preview_dir=alignment._plan_directory(identifier,plan['plan_id']);preview_dir.mkdir(parents=True,exist_ok=True)
            paths=[]
            for row in plan['slots']:
                path=preview_dir/(row['id']+'.wav')
                alignment._copy_with_padding(directory/'previews'/(row['id']+'.wav'),path,
                    round(row['trailing_padding_seconds']*32000),round(row['leading_padding_seconds']*32000));paths.append(path)
            minimax_audio.combine(paths,preview_dir/'preview.wav')
            plan['preview_sha256']=service.file_hash(preview_dir/'preview.wav');plan['waveform']=alignment._waveform(preview_dir/'preview.wav')
            records={'state.json':new_state,alignment.PLAN_NAME:plan,alignment.HISTORY_NAME:{'events':[],'cursor':0}}
            for name in ('master-policy.json','master-structure.json','master-picture-plan.json'):
                if not before[name]:continue
                value=review._read(directory/'before'/name)
                if name=='master-picture-plan.json':
                    value['bindings'].update(document_digest=digest,audio_signature=new_signature,master_signature=new_signature)
                    value.pop('signature',None)
                else:value.update(document_digest=digest,audio_signature=new_signature)
                value.update(revision=value['revision']+1,updated=time.time(),actor=actor)
                if name=='master-picture-plan.json':value['signature']=alignment._hash(value)
                records[name]=value
            store=review._store(identifier,product_id)
            for candidate in store['candidates']:
                sid=candidate['slot_id']
                if sid in selected and candidate['candidate_id']==selected[sid]['candidate']['candidate_id']:
                    candidate.update(applied=True,applied_operation_id=operation_id,applied_at=time.time())
                elif sid not in selected:
                    old_source=state['document']['segments'][int(sid[1:])-1]
                    if not review._candidate_view(candidate,old_plan,old_plan['document_digest'],old_source)['stale']:
                        candidate.update(document_digest=digest,source_signature=new_signature)
            records[review.STORE_NAME]=store
            after={n:alignment._hash(records[n]) if n in records else before[n] for n in NAMES}
            for n in NAMES:
                if n in records:service.atomic_json(directory/'after'/n,records[n])
                elif before[n]:shutil.copyfile(directory/'before'/n,directory/'after'/n)
            op={'id':operation_id,'production_id':identifier,'product_id':product_id,'job_id':job_id,
                'status':'prepared','created':time.time(),'actor':actor,'slot_ids':sorted(slot_ids),
                'before_hashes':before,'after_hashes':after,'preview_hashes':preview_hashes,
                'base_document_digest':base_digest,'variant_document_digest':digest}
            if _hashes(identifier)!=before or audio_timeline.load(identifier,product_id)[3]!=signature:
                raise service.DomainError('采用期间工程已变化，未提交',409)
            for item in selected.values():batch._current(job,item)
            service.atomic_json(directory/'operation.json',op)
            try:
                for n in NAMES:
                    if n in records:service.atomic_json(production.folder(identifier)/n,records[n])
                if audio_timeline.load(identifier,product_id)[3]!=new_signature:raise service.DomainError('新音轨校验失败',409)
                alignment._base(identifier,product_id)
                if _hashes(identifier)!=after:raise service.DomainError('发布校验失败',409)
                op['status']='committed';service.atomic_json(directory/'operation.json',op)
            except Exception:_rollback(identifier,directory,op);raise
            job.update(status='adopted',operation_id=operation_id);batch._save(job)
            return {'operation_id':operation_id,'slot_ids':sorted(slot_ids),'plan_id':plan['plan_id'],'audio_signature':new_signature}
    finally:batch.RUN_LOCK.release()

def restore(identifier,product_id,operation_id,direction,actor):
    if direction not in ('undo','redo'):raise service.DomainError('恢复方向无效',422)
    with batch.LOCK,master_audio.LOCK,production.LOCK:
        op=_read(identifier,product_id,operation_id);directory=_folder(identifier,operation_id)
        reconcile(identifier,product_id,op['job_id'])
        side='before' if direction=='undo' else 'after';expected='after' if direction=='undo' else 'before'
        if op['status']!=('committed' if direction=='undo' else 'undone') or _hashes(identifier)!=op[expected+'_hashes']:
            raise service.DomainError('工程已有后续修改，不能覆盖；请先撤销后续操作',409)
        op.update(status='restoring',restore_target=side,restore_origin=expected,restore_actor=actor)
        service.atomic_json(directory/'operation.json',op)
        try:
            _copy_version(identifier,directory,side,op[side+'_hashes'])
            audio_timeline.load(identifier,product_id)
        except Exception:
            _copy_version(identifier,directory,expected,op[expected+'_hashes'])
            op['status']='committed' if direction=='undo' else 'undone';service.atomic_json(directory/'operation.json',op);raise
        op['status']='undone' if direction=='undo' else 'committed';service.atomic_json(directory/'operation.json',op)
        job=batch._read(identifier,product_id,op['job_id']);job['status']='complete' if direction=='undo' else 'adopted';batch._save(job)
        return {'operation_id':operation_id,'status':op['status']}

def history(identifier,product_id):
    actual=_hashes(identifier)
    paths=sorted((production.folder(identifier)/'candidate-adoptions').glob('*/operation.json'),key=lambda p:p.stat().st_mtime,reverse=True)
    for path in paths:
        op=_read(identifier,product_id,path.parent.name)
        if op['status']=='committed' and actual==op['after_hashes']:return {'operation_id':op['id'],'action':'undo','slot_ids':op['slot_ids']}
        if op['status']=='undone' and actual==op['before_hashes']:return {'operation_id':op['id'],'action':'redo','slot_ids':op['slot_ids']}
    return None

def recover():
    for path in production.root().glob('*/candidate-adoptions/*/operation.json'):
        op=review._read(path);identifier=op['production_id']
        if op['status']=='prepared':_rollback(identifier,path.parent,op)
        elif op['status']=='restoring':
            actual=_hashes(identifier)
            if any(actual[n] not in (op['before_hashes'][n],op['after_hashes'][n]) for n in NAMES):raise service.DomainError('恢复事务存在外部修改',409)
            side=op['restore_origin'];_copy_version(identifier,path.parent,side,op[side+'_hashes'])
            op['status']='committed' if side=='after' else 'undone';service.atomic_json(path,op)
        if op['status'] in ('committed','undone'):reconcile(identifier,op['product_id'],op['job_id'])


def reconcile(identifier,product_id,job_id):
    """Repair a lost final job save only from a matching committed journal."""
    actual=_hashes(identifier)
    paths=sorted((production.folder(identifier)/'candidate-adoptions').glob('*/operation.json'),key=lambda p:p.stat().st_mtime,reverse=True)
    for path in paths:
        op=_read(identifier,product_id,path.parent.name)
        if op.get('job_id')!=job_id or op['status'] not in ('committed','undone'):continue
        side='after' if op['status']=='committed' else 'before'
        if actual!=op[side+'_hashes']:continue
        job=batch._read(identifier,product_id,job_id)
        target='adopted' if side=='after' else ('partial' if any(r['status']=='failed' for r in job['items']) else 'complete')
        if job['status']!=target or job.get('operation_id')!=op['id']:
            job.update(status=target,operation_id=op['id']);batch._save(job)
        return
