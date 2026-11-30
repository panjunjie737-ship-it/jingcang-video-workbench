"""Reviewed samples -> product assets, with immutable provenance and conservative calibration."""
import hashlib
import json
import math
import os
import shutil
import subprocess
from pathlib import Path
from . import db, service

METHOD='review-calibration-source-holdout-v3-local-comparison'

def asset_id(product_id,run_id,sample_id):
    return hashlib.sha256(service.json_text(['evaluation',product_id,run_id,sample_id]).encode()).hexdigest()[:32]

def admitted(product_id,report):
    lookup={asset_id(product_id,report['run_id'],s['id']):s['id'] for s in report['samples']}
    rows=db.rows('SELECT id,status,category,revision FROM assets WHERE product_id=?',(product_id,))
    return {lookup[a['id']]:a for a in rows if a['id'] in lookup}

def signature(report,labels,visual=None):
    return hashlib.sha256(service.json_text([METHOD,report,labels,visual]).encode()).hexdigest()


def visual_evidence(product_id):
    from . import material_visual,material_evaluation as e
    value=material_visual.status(product_id).get('report')
    if value:
        # Label-only stale reports may still supply immutable image features. Bind
        # stored diagnostics to current media/config as well as the label revision.
        value['case_input_stamp']=hashlib.sha256(service.json_text([
            service.product(product_id)['config']['categories'],material_visual.media_stamp(product_id,e.report(product_id))]).encode()).hexdigest()
    return value

def reason(note):
    if '外观不像' in note:return 'product_mismatch',None
    if '分割错误' in note or '两类镜头' in note:return 'split_error',None
    for key,category in [('料体','精华质地展示'),('使用后效果','使用后效果展示'),('产品使用','贴敷调整与按摩')]:
        if key in note:return 'classification_correction',category
    return ('other',None) if note else ('unspecified',None)

def wilson(success,total):
    if not total:return 0.0
    z=1.96;p=success/total
    return (p+z*z/(2*total)-z*math.sqrt((p*(1-p)+z*z/(4*total))/total))/(1+z*z/total)

def status(product_id):
    from . import material_evaluation as e
    r=e.report(product_id)
    if r.get('status')=='not_started':return {'calibration':None}
    l=e.labels(product_id,r['run_id']);p=e.folder(product_id)/'calibration.json'
    cal=json.loads(p.read_text(encoding='utf-8')) if p.exists() else None
    if cal:cal['stale']=cal.get('signature')!=signature(r,l,visual_evidence(product_id))
    return {'calibration':cal}

def calibrate(product_id,body,actor):
    from . import material_evaluation as e
    with e.LOCK:
        r,l=e.checked(product_id,body)
        from . import material_cases
        visual=visual_evidence(product_id)
        casebook=material_cases.build(r,l,visual)
        from .material_case_calibration import for_product
        casebook['local_comparison']=for_product(product_id,r,casebook,visual)
        rows=[(s,l['items'][s['id']]) for s in r['samples'] if s['id'] in l['items'] and s['id'] not in l.get('deleted',{})]
        classes=[]
        for category in sorted({s['category'] for s in r['samples']}):
            group=[(s,h) for s,h in rows if s['category']==category and h['decision']!='uncertain']
            # Entire original videos stay on one side of the split.
            train=[(s,h) for s,h in group if int(hashlib.sha256(s.get('source_id',s['source_group']).encode()).hexdigest()[:8],16)%3]
            hold=[(s,h) for s,h in group if (s,h) not in train]
            correct=lambda h:h['decision']=='usable' and h['category']==category and reason(h.get('note',''))[0] not in {'product_mismatch','split_error','classification_correction'}
            thresholds=sorted({float(s['confidence']) for s,h in train})
            threshold=next((t for t in thresholds if len([s for s,h in train if s['confidence']>=t])>=20 and all(correct(h) for s,h in train if s['confidence']>=t)),None)
            selected=[(s,h) for s,h in hold if threshold is not None and s['confidence']>=threshold]
            good=sum(correct(h) for s,h in selected);n=len(selected)
            classes.append({'category':category,'reviewed':len(group),'passed':sum(h['decision']=='usable' for s,h in group),
                'train_count':len(train),'validation_count':n,'validation_sources':len({s.get('source_id',s['source_group']) for s,h in selected}),
                'threshold':threshold,'precision_lower_bound':round(wilson(good,n),4),'auto_enabled':False,
                'blocker':'独立验证样本不足，且现有分类分数不能证明包装一致与动作完整。'})
        examples=[]
        for s,h in rows:
            code,proposed=reason(h.get('note',''))
            if code!='unspecified':examples.append({'sample_id':s['id'],'reason':code,'note':h.get('note',''),'proposed_category':proposed,'category':h['category']})
        cal={'method':METHOD,'signature':signature(r,l,visual),'casebook':casebook,'run_id':r['run_id'],'revision':l['revision'],'created':db.now(),
            'reviewed':len(rows),'passed':sum(h['decision']=='usable' for s,h in rows),'rejected':sum(h['decision']=='unusable' for s,h in rows),
            'unreviewed':len(r['samples'])-len(l['items']),'auto_approval':False,'classes':classes,'examples':examples,
            'accepted_short':sum(h['decision']=='usable' and s['end']-s['start']<1.5 for s,h in rows),
            'rules':['包装外观不符进入重点复核，不仅凭包装分类通过。','料体/贴敷/使用后效果不能按包装或使用前画面放行。','一个片段混入两类画面进入重切复核。','不足1.5秒是提醒；已明确通过的短片经技术校验可以入库。'],
            'limitation':'辅助审核反馈用于校准与复核排序，不是独立盲测准确率；不自动改写人工结论。'}
        service.atomic_json(e.folder(product_id)/'calibration.json',cal)
        return cal|{'stale':False}

def validate_video(path,expected):
    folder=service.settings()['engine']/'tools/ffmpeg/bin'
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    result=subprocess.run([str(folder/'ffprobe.exe'),'-v','error','-show_streams','-show_format','-of','json',str(path)],capture_output=True,timeout=30,creationflags=flags)
    if result.returncode:raise service.DomainError('视频无法读取，请重新处理',422)
    v=json.loads(result.stdout);streams=[s for s in v['streams'] if s['codec_type']=='video']
    if not streams or not all(int(streams[0].get(k,0))>0 for k in ['width','height']):raise service.DomainError('视频画面无效',422)
    duration=float(v['format']['duration'])
    if not math.isfinite(duration) or duration<.1 or abs(duration-expected)>.15:raise service.DomainError('视频时长与切分记录不一致，请复核',422)
    decoded=subprocess.run([str(folder/'ffmpeg.exe'),'-v','error','-xerror','-i',str(path),'-map','0:v:0','-f','null','-'],capture_output=True,timeout=60,creationflags=flags)
    if decoded.returncode:raise service.DomainError('视频解码失败，未入库',422)
    return duration

def copy_verified(source,destination,expected):
    destination=service.data_path(destination);destination.parent.mkdir(parents=True,exist_ok=True)
    if destination.exists():
        if service.file_hash(destination)!=expected:raise service.DomainError('库内副本校验不一致，停止覆盖',409)
        return
    temporary=destination.with_name(destination.name+'.admitting')
    shutil.copy2(source,temporary)
    if service.file_hash(temporary)!=expected:raise service.DomainError('副本校验失败，未入库',409)
    temporary.replace(destination)

def admit(product_id,body,actor):
    from . import material_evaluation as e
    with e.LOCK:
        report,labels=e.checked(product_id,body);samples=e.selected(report,body.sample_ids)
        categories={x['name']:x for x in service.product(product_id)['config']['categories']}
        base=e.folder(product_id);p=base/'provenance.json'
        if not p.exists():raise service.DomainError('原片来源证据缺失，未入库',409)
        provenance=json.loads(p.read_text(encoding='utf-8'))
        if provenance.get('run_id')!=report['run_id']:raise service.DomainError('来源证据属于其他批次',409)
        existing=admitted(product_id,report);prepared=[];already=0
        for s in samples:
            h=labels['items'].get(s['id'])
            if not h or h['decision']!='usable' or s['id'] in labels.get('deleted',{}):raise service.DomainError('只允许已明确通过且未删除的镜头入库：'+s['id'],409)
            if h['category'] not in categories:raise service.DomainError('分类已停用，请核对',409)
            if s['id'] in existing:already+=1;continue
            if s['quality'] not in {'ok','duration_exception'}:raise service.DomainError('技术异常未解决，不能入库：'+s['id'],409)
            proof=provenance.get('samples',{}).get(s['id'])
            if not proof or proof['source_id']!=s.get('source_id'):raise service.DomainError('原片来源不匹配：'+s['id'],409)
            video=e.media(product_id,s['id'],'video');thumb=e.media(product_id,s['id'],'thumbnail')
            if service.file_hash(video)!=proof['clip_sha256']:raise service.DomainError('审核后视频内容变化：'+s['id'],409)
            duration=validate_video(video,float(s['end'])-float(s['start']))
            source=Path(proof['source_path']).resolve()
            if not source.is_file() or service.file_hash(source)!=s['source_id']:raise service.DomainError('原片缺失或变化：'+s['id'],409)
            source_rows=db.rows('SELECT * FROM sources WHERE id=?',(s['source_id'],))
            source_dest=Path(source_rows[0]['path']) if source_rows else service.settings()['data']/'objects'/s['source_id'][:2]/(s['source_id']+source.suffix.lower())
            copy_verified(source,source_dest,s['source_id'])
            identifier=asset_id(product_id,report['run_id'],s['id'])
            dest=service.settings()['data']/'evaluation-library'/product_id/hashlib.sha256(report['run_id'].encode()).hexdigest()[:16]/h['category']/(identifier+'.mp4')
            copy_verified(video,dest,proof['clip_sha256']);thumb_dest=dest.with_suffix('.jpg');copy_verified(thumb,thumb_dest,service.file_hash(thumb))
            prepared.append((s,h,proof,identifier,dest,thumb_dest,source_dest,duration))
        # All copies and decodes must pass before publishing any database record.
        with db.transaction() as conn:
            for s,h,proof,identifier,dest,thumb_dest,source_dest,duration in prepared:
                conn.execute('INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?)',(s['source_id'],str(source_dest),proof['source_path'],proof['source_name'],source_dest.stat().st_size,db.now()))
                conn.execute('INSERT OR IGNORE INTO source_locations VALUES(?,?)',(s['source_id'],proof['source_path']))
                conn.execute('INSERT OR IGNORE INTO product_sources VALUES(?,?)',(product_id,s['source_id']))
                tags=['人工抽样审核通过','样本:'+s['id']]+(['短片已人工接受'] if s['quality']!='ok' else [])
                conn.execute('''INSERT INTO assets(id,product_id,source_id,start,end,duration,actual_duration,path,thumbnail,sha256,predicted_category,confidence,category,roles,tags,status,quality,created)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(identifier,product_id,s['source_id'],s['start'],s['end'],s['end']-s['start'],duration,str(dest),str(thumb_dest),proof['clip_sha256'],s['category'],s['confidence'],h['category'],service.json_text(categories[h['category']]['roles']),service.json_text(tags),'approved','ok',db.now()))
                evidence={'sample_id':s['id'],'run_id':report['run_id'],'label_revision':labels['revision'],'human':h,'original_quality':s['quality'],'decode_checked':True,'sha256':proof['clip_sha256'],'category':h['category'],'status':'approved','revision':1}
                conn.execute('INSERT INTO review_events(asset_id,actor,before_json,after_json,created) VALUES(?,?,?,?,?)',(identifier,h.get('actor',actor),'{}',service.json_text(evidence),db.now()))
            db.audit(conn,actor,'evaluation_admit',product_id,{'run_id':report['run_id'],'asset_ids':[v[3] for v in prepared],'labels_revision':labels['revision']})
        return {'admitted':len(prepared),'existing':already,'asset_ids':[asset_id(product_id,report['run_id'],s['id']) for s in samples],'category_root':str(service.settings()['data']/'evaluation-library'/product_id/hashlib.sha256(report['run_id'].encode()).hexdigest()[:16])}


def archive(product_id,items,restore,actor):
    """Soft delete only: retain files, prior state and all framework references."""
    from . import production
    service.product(product_id)
    ids={v['id'] for v in items}
    if not 1<=len(items)<=200 or len(ids)!=len(items):raise service.DomainError('请选择1–200个不同镜头',422)
    with production.LOCK,db.transaction() as conn:
        if not restore:
            def referenced(value):
                if isinstance(value,str):return value in ids
                if isinstance(value,dict):return any(referenced(v) for v in value.values())
                if isinstance(value,list):return any(referenced(v) for v in value)
                return False
            root=service.settings()['data']/'framework-production'
            for path in root.rglob('*.json'):
                try:value=json.loads(path.read_text(encoding='utf-8'))
                except (OSError,ValueError):raise service.DomainError('框架引用检查未完成，暂不删除',409)
                if referenced(value):raise service.DomainError('所选素材已有框架引用，请先在框架中解除引用',409)
            marks=','.join('?' for _ in ids)
            if conn.execute('SELECT 1 FROM build_assets WHERE asset_id IN ('+marks+') LIMIT 1',tuple(ids)).fetchone():
                raise service.DomainError('所选素材已有交付记录引用，不能删除',409)
        for item in items:
            row=conn.execute('SELECT * FROM assets WHERE id=? AND product_id=?',(item['id'],product_id)).fetchone()
            if not row or row['revision']!=item['revision']:raise service.DomainError('素材已变化，请刷新后重试',409)
            before=dict(row)
            if restore:
                if row['quality']!='archived':raise service.DomainError('只允许恢复回收站素材',409)
                events=conn.execute('SELECT after_json FROM review_events WHERE asset_id=? ORDER BY id DESC',(row['id'],)).fetchall()
                previous=next((v['previous'] for event in events if (v:=json.loads(event['after_json'])).get('action')=='archive'),None)
                if not previous:raise service.DomainError('缺少恢复依据，未修改',409)
                state,quality=previous['status'],previous['quality']
            else:
                if row['quality']=='archived':raise service.DomainError('素材已在回收站',409)
                state,quality='rejected','archived'
            conn.execute('UPDATE assets SET status=?,quality=?,revision=revision+1 WHERE id=?',(state,quality,row['id']))
            after={'action':'restore' if restore else 'archive','previous':{'status':row['status'],'quality':row['quality']},'status':state,'quality':quality,'revision':row['revision']+1}
            conn.execute('INSERT INTO review_events(asset_id,actor,before_json,after_json,created) VALUES(?,?,?,?,?)',(row['id'],actor,service.json_text(before),service.json_text(after),db.now()))
        db.audit(conn,actor,'assets_restore' if restore else 'assets_archive',product_id,{'ids':list(ids)})
    return {'changed':len(items)}
