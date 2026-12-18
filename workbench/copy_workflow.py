"""Versioned full-script editing, authoritative Chinese translation, then classification."""
import copy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid
import unicodedata

from . import framework_intake as intake, service, workflow_timing
from .framework_editor import language_label

KINDS={'transcript','brand','localization','meaning','speaker'}
ROLES={'钩子','痛点呈现','痛点放大／错误方法','产品介入','功能演示／效果证明','结果对比','信任强化／异议处理','CTA','过渡'}
BUSY={'queued','running'}
AI_SLOT=threading.Semaphore(1)
LINE_BATCH_SIZE=12
LINE_BATCH_CHARS=6000
AI_CACHE_VERSION=4

ROLE_ALIASES={
    '功能演示':'功能演示／效果证明','效果证明':'功能演示／效果证明',
    '痛点放大':'痛点放大／错误方法','错误方法':'痛点放大／错误方法',
    '信任强化':'信任强化／异议处理','异议处理':'信任强化／异议处理',
    '行动号召':'CTA','行动引导':'CTA',
}


def classification_rows(data,rows):
    normalized={unicodedata.normalize('NFKC',r).replace(' ','').upper():r for r in ROLES}
    normalized.update({unicodedata.normalize('NFKC',k).upper():v for k,v in ROLE_ALIASES.items()})
    result=[]
    for row in ordered(data,rows):
        raw=text(row.get('role'),100)
        key=unicodedata.normalize('NFKC',raw).replace(' ','').upper()
        if key not in normalized:raise service.DomainError('无法识别内容分类“'+raw+'”，文案已保留，请重试分类。')
        result.append({'id':row['id'],'role':normalized[key],'material':text(row.get('material'))})
    return result


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def text(value,limit=4000,empty=False):
    if not isinstance(value,str) or len(value)>limit or (not empty and not value.strip()):
        raise service.DomainError('文案字段为空、过长或格式不正确')
    return value.strip()


def profile(product_id):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',product_id):raise service.DomainError('产品编号无效')
    p=service.settings()['data']/'language-rules'/(product_id+'.json')
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else {'revision':0,'rules':[]}


def basis(draft):
    return digest({'lines':[{k:s[k] for k in ('id','zh','speaker_id')} for s in draft['lines']],
                   'speakers':draft['speakers'],'rules':draft['rules']})


def meaning_basis(draft):
    value=copy.deepcopy(draft)
    for speaker in value['speakers'].values():speaker.pop('uncertain',None)
    return basis(value)


def line_rules(draft,row):
    haystack=(row.get('original','')+'\n'+row['zh']).casefold()
    return [rule for rule in draft.get('rules',[]) if any(isinstance(rule.get(key),str) and rule[key].strip() and rule[key].casefold() in haystack for key in ('source','replacement'))]


def line_basis(draft,row):
    speaker=draft['speakers'].get(row['speaker_id'],{})
    return digest({'version':'line-1','id':row['id'],'original':row.get('original',''),'zh':row['zh'],
                   'speaker_id':row['speaker_id'],'speaker':{key:speaker.get(key,'') for key in ('label','role')},'rules':line_rules(draft,row)})


def legacy_translation_sources(state,draft):
    """Read exact old global bases; never promote an unverified legacy value."""
    wanted={row.get('translated_basis') for row in draft['lines'] if row.get('translated_basis') and row.get('translation_basis_version')!=1}
    found={}
    current=basis(draft)
    if current in wanted:found[current]=draft;wanted.remove(current)
    if wanted:
        directory=intake.folder(state['id'])/'copy-revisions'
        for path in sorted(directory.glob('*.json'),key=lambda p:int(p.stem) if p.stem.isdigit() else -1,reverse=True):
            if not path.stem.isdigit():continue
            try:
                previous=json.loads(path.read_text(encoding='utf-8'));key=basis(previous)
            except (OSError,ValueError,KeyError,TypeError):continue
            if key in wanted:found[key]=previous;wanted.remove(key)
            if not wanted:break
    return found


def meaning_decisions(row):
    decisions=copy.deepcopy(row.get('meaning_decisions',[]));known={item['issue_id'] for item in decisions}
    for issue in row.get('issues',[]):
        if issue.get('origin')=='translation' and issue.get('resolved') and issue['id'] not in known:
            decisions.append({'issue_id':issue['id'],'kind':issue['kind'],'quote':issue.get('quote',''),
                              'reason':issue.get('reason',''),'resolution':issue.get('resolution','用户已核对中文'),
                              'decision':'keep_zh','zh':row['zh']})
            known.add(issue['id'])
    return decisions


def translation_flags(draft,row,legacy):
    expected=line_basis(draft,row)
    if row.get('translation_basis_version')==1:
        fresh=row.get('translated_basis')==expected
    else:
        previous=legacy.get(row.get('translated_basis'))
        old=next((value for value in (previous or {}).get('lines',[]) if value['id']==row['id']),None)
        fresh=bool(old and line_basis(previous,old)==expected)
    th=row.get('th','')
    valid_th=bool(isinstance(th,str) and th.strip() and re.search(r'[\u0e00-\u0e7f]',th) and not re.search(r'[\u3400-\u9fff]',th))
    quality=row.get('translation_check') is True and valid_th
    stale=not fresh or not th
    needs_repair=bool(th) and not quality
    return {'translation_stale':stale,'translation_needs_repair':needs_repair,
            'translation_status':'missing' if not th else 'stale' if stale else 'needs_repair' if needs_repair else 'ready'}


def issues(items,zh,origin):
    if not isinstance(items,list) or len(items)>12:raise service.DomainError('问题标记格式不正确')
    result=[]
    for item in items:
        if not isinstance(item,dict) or item.get('kind') not in KINDS:raise service.DomainError('问题类型不正确')
        quote=text(item.get('quote',''),4000,True)
        if quote and quote not in zh:raise service.DomainError('问题词句与理解稿不对应')
        reason=text(item.get('reason'),500);suggestion=text(item.get('suggestion',''),4000,True)
        result.append({'id':digest([origin,item['kind'],quote,reason])[:16],'kind':item['kind'],'quote':quote,
                       'reason':reason,'suggestion':suggestion,'resolved':False,'origin':origin})
    return result


def preparation_issues(items,zh,original,source_text):
    """Keep a verified source quote visible when the understanding was rewritten."""
    if not isinstance(items,list):return issues(items,zh,'prepare')
    normalized=[];whole_line=[]
    compact=lambda value:re.sub(r'\s+','',value)
    for item in items:
        if not isinstance(item,dict):raise service.DomainError('问题类型不正确')
        adjusted=copy.deepcopy(item);quote=text(item.get('quote',''),4000,True)
        source_quote=bool(quote and quote not in zh and compact(quote) and any(compact(quote) in compact(source) for source in (original,source_text)))
        if source_quote:
            reason=text(item.get('reason'),500)
            adjusted.update(quote=zh,reason='原文引用“'+quote+'”不在改写后的理解稿中，整句待核对。'+reason,suggestion='')
        normalized.append(adjusted)
        whole_line.append(source_quote)
    result=issues(normalized,zh,'prepare')
    for problem,required in zip(result,whole_line):
        if required:problem['requires_review']=True
    return result


def view(state):
    draft=copy.deepcopy(state.get('copy'))
    if not draft:return {'schema_version':2,'revision':0,'lines':[],'speakers':{},'rules':profile(state['product_id'])['rules'],'operation':state.get('copy_operation'),'stage':'unprepared','title':state.get('result',{}).get('title',state['name'])}
    legacy=legacy_translation_sources(state,draft)
    for row in draft['lines']:
        row.update(translation_flags(draft,row,legacy));row['meaning_decisions']=meaning_decisions(row)
    draft['source_pending_issues']=sum(not i['resolved'] and i['kind']!='speaker' and i.get('origin')!='translation' for s in draft['lines'] for i in s['issues'])
    draft['pending_issues']=draft['source_pending_issues']
    draft['stale_lines']=sum(s['translation_stale'] for s in draft['lines'])
    draft['translation_pending_lines']=sum(s['translation_needs_repair'] and not s['translation_stale'] for s in draft['lines'])
    draft['translation_quality_failed_lines']=sum(s['translation_needs_repair'] for s in draft['lines'])
    draft['translate_target_ids']=[s['id'] for s in draft['lines'] if s['translation_stale'] or s['translation_needs_repair']]
    draft['translate_target_count']=len(draft['translate_target_ids'])
    draft['operation']=state.get('copy_operation')
    draft['source_diagnostic']=intake.asr_quality_issue(state.get('raw_rows',[]))
    draft['can_classify']=bool(draft['lines']) and not draft['source_diagnostic'] and not draft['source_pending_issues'] and not draft['translate_target_count'] and not (draft['operation'] or {}).get('status') in BUSY
    return draft


def get(identifier,product_id):
    return view(intake.read(identifier,product_id))


def persist(state,draft):
    previous=state.get('copy')
    if previous:service.atomic_json(intake.folder(state['id'])/'copy-revisions'/(str(previous['revision'])+'.json'),previous)
    draft['revision']=(previous or {}).get('revision',0)+1
    state['copy']=draft
    intake.write(state,revision=state['revision']+1)
    return view(state)


def check(state,revision):
    if (state.get('copy') or {}).get('revision',0)!=revision:raise service.DomainError('文案版本已变化，请重新读取；本页修改仍保留。',409)
    if (state.get('copy_operation') or {}).get('status') in BUSY:raise service.DomainError('文案正在处理，请完成后再保存。',409)


def validate_prepared(data,state,payload):
    if not isinstance(data,dict) or not isinstance(data.get('lines'),list) or not 1<=len(data['lines'])<=100:raise service.DomainError('整理后的文案行数或结构不正确；最多100段，不能漏掉原文或合并不同说话人')
    raw=state['raw_rows'];seen=[];lines=[];speakers={};speaker_roles={}
    for row in data['lines']:
        if not isinstance(row,dict):raise service.DomainError('文案行格式不正确')
        ids=row.get('source_ids')
        if not isinstance(ids,list) or not ids or any(type(x)!=int or not 1<=x<=len(raw) for x in ids):raise service.DomainError('原文行号映射无效')
        seen+=ids
        original=text(row.get('original'));zh=text(row.get('zh'))
        sid=text(row.get('speaker_id'),80)
        if not re.fullmatch(r'[A-Za-z0-9_-]+',sid):raise service.DomainError('说话人编号无效')
        speaker={'label':text(row.get('speaker_label'),80),'role':text(row.get('speaker_role'),80),'uncertain':bool(row.get('speaker_uncertain',True)),'voice_id':''}
        if sid in speakers:
            previous=speakers[sid]
            if previous['label']!=speaker['label']:raise service.DomainError('同一说话人的信息不一致')
            previous['uncertain']=previous['uncertain'] or speaker['uncertain'] or previous['role']!=speaker['role']
        else:
            speakers[sid]=speaker
            speaker_roles[sid]=[]
        if speaker['role'] not in speaker_roles[sid]:speaker_roles[sid].append(speaker['role'])
        lines.append({'id':'line_'+str(ids[0])+'_'+str(ids[-1]),'source_ids':ids,'original':original,'zh':zh,'th':'','speaker_id':sid,
                      'start':raw[ids[0]-1]['start'],'end':raw[ids[-1]-1]['end'],'issues':preparation_issues(row.get('issues',[]),zh,original,''.join(raw[i-1]['text'] for i in ids)),
                      'translated_basis':None,'back_zh':''})
    if seen!=[r['id'] for r in raw]:raise service.DomainError('文案有漏行、重复或乱序，已保留旧稿')
    for old in payload.get('existing',[]):
        if old.get('lock_zh') and not any(s['source_ids']==old['source_ids'] and s['zh']==old['zh'] and s['original']==old['original'] for s in lines):
            raise service.DomainError('整理结果改动了已有人工编辑，未覆盖旧稿')
    for line,row in zip(lines,data['lines']):
        roles=speaker_roles[line['speaker_id']]
        if len(roles)<2:continue
        alternate=text(row['speaker_role'],80)
        if alternate==roles[0]:alternate=roles[1]
        reason='同一说话人编号的角色描述出现“'+roles[0]+'”和“'+alternate+'”；暂保留首次描述，真实身份尚未确认，请对照原片核对归属。'
        line['issues']+=issues([{'kind':'speaker','quote':'','reason':reason,'suggestion':''}],line['zh'],'prepare-speaker')
    return {'schema_version':2,'revision':0,'title':text(data.get('title'),300),'lines':lines,'speakers':speakers,
            'rules':payload.get('rules',[]),'stage':'copy','classification':None,'prepared_by':'AI 文本整理；说话人建议不等于声学识别'}


def preparation_payload(state):
    generated=[]
    file=intake.folder(state['id'])/'translation.json'
    if file.exists():generated=json.loads(file.read_text(encoding='utf-8'))['result']['segments']
    existing=[]
    for row in state.get('result',{}).get('segments',[]):
        old=next((s for s in generated if s['ids']==row['ids']),{})
        existing.append({'source_ids':row['ids'],'original':row['original'],'zh':row['zh'],'notes':row['notes'],
                         'lock_zh':bool(old and (row['zh']!=old.get('zh') or row['original']!=old.get('original')))})
    return {'product':state['product_name'],'language':state['language'],'raw_rows':state['raw_rows'],'existing':existing,'rules':profile(state['product_id'])['rules']}


def save(identifier,product_id,revision,body):
    with intake.LOCK:
        state=intake.read(identifier,product_id);check(state,revision)
        draft=copy.deepcopy(state.get('copy'))
        if not draft:raise service.DomainError('请先整理文案',409)
        rows=body.get('lines');speakers=body.get('speakers')
        if not isinstance(rows,list) or any(not isinstance(s,dict) for s in rows) or [s.get('id') for s in rows]!=[s['id'] for s in draft['lines']]:raise service.DomainError('保存时不能遗漏或更换原文行')
        if not isinstance(speakers,dict) or set(speakers)!=set(draft['speakers']):raise service.DomainError('说话人列表不一致')
        before=basis(draft);before_meaning=meaning_basis(draft)
        for sid,value in speakers.items():
            if not isinstance(value,dict):raise service.DomainError('说话人格式不正确')
            draft['speakers'][sid].update(label=text(value.get('label'),80),role=text(value.get('role'),80),uncertain=bool(value.get('uncertain',True)))
        for old,new in zip(draft['lines'],rows):
            zh=text(new.get('zh'));sid=new.get('speaker_id')
            if sid not in speakers:raise service.DomainError('说话人不存在')
            if new.get('original',old['original'])!=old['original']:raise service.DomainError('原文为溯源记录，请修改中文理解稿')
            for issue in old['issues']:
                if issue.get('origin')!='translation' and not issue['resolved'] and not issue.get('requires_review') and issue['quote'] and issue['quote'] in old['zh'] and issue['quote'] not in zh:
                    issue.update(resolved=True,resolution='用户已修改该词句')
            old.update(zh=zh,speaker_id=sid)
        draft['title']=text(body.get('title'),300)
        if basis(draft)!=before:
            if meaning_basis(draft)==before_meaning:
                current=basis(draft)
                for row in draft['lines']:
                    if row.get('translated_basis')==before:row['translated_basis']=current
                if (draft.get('classification') or {}).get('basis')==before:draft['classification']['basis']=current
            else:draft.update(stage='copy',classification=None)
        return persist(state,draft)


def resolve(identifier,product_id,revision,line_id,issue_id,action):
    with intake.LOCK:
        state=intake.read(identifier,product_id);check(state,revision);draft=copy.deepcopy(state['copy'])
        row=next((s for s in draft['lines'] if s['id']==line_id),None)
        problem=next((s for s in (row or {}).get('issues',[]) if s['id']==issue_id),None)
        if not problem or problem['resolved']:raise service.DomainError('这条问题已变化，请重新读取',409)
        if problem.get('origin')=='translation':raise service.DomainError('这是泰文质量问题，请使用“纠正本句泰文”；确认中文不会使错误泰文通过。',409)
        if action in {'apply','remember'}:
            if not problem['quote'] or problem['quote'] not in row['zh'] or not problem['suggestion']:raise service.DomainError('当前建议不能自动替换，请直接编辑理解稿')
            row['zh']=row['zh'].replace(problem['quote'],problem['suggestion'])
            if action=='remember':
                if max(len(problem['quote']),len(problem['suggestion']))>160:raise service.DomainError('产品用词请使用 160 字以内的词句')
                memory=profile(product_id)
                rule={'source':problem['quote'],'replacement':problem['suggestion']}
                memory['rules']=[r for r in memory['rules'] if r['source']!=rule['source']]+[rule]
                memory['revision']+=1
                service.atomic_json(service.settings()['data']/'language-rules'/(product_id+'.json'),memory)
                draft['rules']=memory['rules']
            draft.update(stage='copy',classification=None)
        elif action!='acknowledge':raise service.DomainError('处理方式无效')
        problem.update(resolved=True,resolution='用户接受建议' if action!='acknowledge' else '用户已核对并保留原表述')
        return persist(state,draft)


def ai(identifier,mode,payload):
    directory=intake.folder(identifier)/'copy-ai';directory.mkdir(exist_ok=True)
    key=digest({'version':AI_CACHE_VERSION,'mode':mode,'payload':payload})
    request=directory/(key+'.input.json');output=directory/(key+'.output.json')
    recovered=False;cache_hit=output.exists()
    if mode in {'prepare','classify'} and not output.exists():
        # Recover only this exact input digest, after its full validator passes.
        # Manual text locks and conflicting speaker labels still fail closed.
        for cached in _invalid_cache_paths(directory,key):
            try:
                candidate=json.loads(cached.read_text(encoding='utf-8'))
                if mode=='prepare':validate_prepared(candidate['data'],{'raw_rows':payload['raw_rows']},payload)
                else:classification_rows(candidate['data'],payload['lines'])
            except (ValueError,KeyError,TypeError,service.DomainError):continue
            service.atomic_json(output,candidate);recovered=True;break
    if not output.exists():
        service.atomic_json(request,{'mode':mode,'payload':payload})
        result=subprocess.run([str(intake.NODE),str(Path(__file__).with_name('copy_ai.mjs')),str(intake.LEGACY),str(request),str(output)],capture_output=True,timeout=760,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:raise service.DomainError(result.stderr.decode('utf-8',errors='replace').strip()[:300] or '翻译服务未完成，可重试')
    result=json.loads(output.read_text(encoding='utf-8'))
    return result['data'],{'mode':mode,'model':result['model'],'usage':result.get('usage',{}),'cache_key':key,'recovered_cache':recovered,'cache_hit':cache_hit or recovered,'attempts':result.get('attempts',0)}


def ordered(data,rows):
    if not isinstance(data,dict) or not isinstance(data.get('lines'),list) or any(not isinstance(s,dict) for s in data['lines']) or [s.get('id') for s in data['lines']]!=[s['id'] for s in rows]:
        raise service.DomainError('返回文案漏行、重复或顺序不匹配，未覆盖旧稿')
    return data['lines']


def translations(data,draft):
    result=[]
    for source,row in zip(draft['lines'],ordered(data,draft['lines'])):
        th=text(row.get('th'))
        if not re.search(r'[\u0e00-\u0e7f]',th) or re.search(r'[\u3400-\u9fff]',th):raise service.DomainError('泰文含中文或不是有效泰文，未覆盖旧稿')
        result.append({'id':source['id'],'zh':source['zh'],'th':th,'speaker_id':source['speaker_id']})
    return result


def audit_line(audit,line):
    back=text(audit.get('back_zh'))
    if re.search(r'[\u0e00-\u0e7f]',back) or type(audit.get('pass'))!=bool:raise service.DomainError('回译检查格式无效')
    problems=issues(audit.get('issues',[]),line['zh'],'translation')
    if audit['pass'] and problems or not audit['pass'] and not problems:raise service.DomainError('回译检查结果互相矛盾')
    return back,problems


def audited(data,translated,draft):
    rows=ordered(data,draft['lines']);current=basis(draft)
    for line,translation,audit in zip(draft['lines'],translated,rows):
        back,problems=audit_line(audit,line)
        line['issues']=[p for p in line['issues'] if p['origin']!='translation']+problems
        line.update(th=translation['th'],back_zh=back,translated_basis=current,translation_check=audit['pass'])
    draft.update(stage='copy',classification=None)
    return draft


def _line_errors(mode,data,rows):
    """Only salvage an exactly ordered response, never guess a missing ID's mapping."""
    result=ordered(data,rows);valid={};invalid=[]
    for source,row in zip(rows,result):
        try:
            if mode=='translate':translations({'lines':[row]},{'lines':[source]})
            elif mode=='audit':audit_line(row,source)
            else:classification_rows({'lines':[row]},[source])
        except service.DomainError:
            invalid.append(source['id'])
        else:valid[source['id']]=row
    return valid,invalid


def _quarantine(identifier,key):
    if not re.fullmatch(r'[A-Za-z0-9_-]+',key):return
    path=intake.folder(identifier)/'copy-ai'/(key+'.output.json')
    if path.exists():
        # Keep the quarantine filename shorter than the valid cache. The old
        # UUID suffix crossed MAX_PATH in ordinary Windows pytest and user
        # project directories before a single-row repair could run.
        target=path.with_name(key+'.invalid-x.json')
        try:path.replace(target)
        except FileNotFoundError:pass


def _invalid_cache_paths(directory,key):
    """Read the short Windows-safe quarantine name and legacy archives."""
    paths=list(directory.glob(key+'.invalid-*.json'))+list(directory.glob(key+'.output.invalid-*.json'))
    return sorted(set(paths),key=lambda p:p.stat().st_mtime,reverse=True)


def _line_seed(identifier,mode,payload,traces,rejected=None):
    """Read only exact-context caches, including older rejected full responses."""
    key=digest({'version':AI_CACHE_VERSION,'mode':mode,'payload':payload})
    directory=intake.folder(identifier)/'copy-ai';output=directory/(key+'.output.json')
    candidates=([output] if output.exists() else [])+_invalid_cache_paths(directory,key)
    best=None
    for path in candidates:
        try:
            cached=json.loads(path.read_text(encoding='utf-8'))
            data=cached['data']
            try:valid,invalid=_line_errors(mode,data,payload['lines'])
            except service.DomainError:
                # This exact request already ran, but its output has bad IDs,
                # ordering or shape. Reuse only its rejection evidence so the
                # exact repair cache can be checked before paying for it again.
                # No row from this structurally invalid response is accepted.
                valid={};invalid=[row['id'] for row in payload['lines']]
                if rejected is not None:rejected.setdefault('structural_rejections',[]).append(data)
        except (ValueError,KeyError,TypeError,service.DomainError):
            if path==output:_quarantine(identifier,key)
            continue
        if invalid and path==output:_quarantine(identifier,key)
        if best is None or len(valid)>len(best):
            best=valid
            if rejected is not None:rejected['data']=cached['data']
        if not invalid:break
    if best is not None:
        traces.append({'mode':mode,'cache_key':key,'cache_hit':True,'recovered_rows':len(best),'recovered_cache':True,'usage':{}})
    return best


def _repair_payload(payload,remaining,context):
    # Keep this legacy shape stable: old valid repairs remain reusable.
    repair=copy.deepcopy(payload);repair['lines']=remaining;repair['context']={'lines':context}
    repair['repair']={'attempt':1,'requirement':'只返回 lines 中的行，严格保持 id、数量和顺序；泰文不得夹中文；回译与分类须满足指定 JSON 格式。'}
    return repair


def _repair_feedback(mode,data,rows):
    """Describe actual rejected output; never fix text by character replacement."""
    returned=data.get('lines',[]) if isinstance(data,dict) else []
    if not isinstance(returned,list):returned=[]
    result=[]
    for source in rows:
        matches=[row for row in returned if isinstance(row,dict) and row.get('id')==source['id']]
        previous=matches[0] if len(matches)==1 else None
        errors=[]
        if previous is None:
            errors.append({'code':'row_structure','message':'返回的行缺失、重复或id不匹配；必须完整按顶层lines顺序返回。'})
        elif mode=='translate':
            th=previous.get('th')
            if not isinstance(th,str) or not th.strip() or len(th)>4000:
                errors.append({'code':'invalid_th_field','message':'th必须是非空且不超过4000字符的泰文字符串。'})
            else:
                chinese=sorted(set(re.findall(r'[\u3400-\u9fff]',th)))
                if chinese:errors.append({'code':'chinese_in_th','characters':chinese,'message':'th含汉字，必须按整句意思重新译为自然泰文，不能只删字或重复原错误输出。'})
                if not re.search(r'[\u0e00-\u0e7f]',th):
                    errors.append({'code':'missing_thai','message':'th完全没有泰文。普通英文句子、歌词或引语也必须翻为泰文；仅已明确确认的品牌可保留拉丁字母。'})
        else:
            try:
                if mode=='audit':audit_line(previous,source)
                else:classification_rows({'lines':[previous]},[source])
            except service.DomainError as error:errors.append({'code':'invalid_fields','message':str(error)})
        if not errors:errors.append({'code':'row_structure','message':'上一批行数量或顺序不符合要求；按顶层lines的id和顺序完整返回本次各行。'})
        result.append({'id':source['id'],'rejected_output':previous,'errors':errors})
    return result


def _line_batches(rows):
    group=[];size=0
    for row in rows:
        length=len(json.dumps(row,ensure_ascii=False))
        if group and (len(group)>=LINE_BATCH_SIZE or size+length>LINE_BATCH_CHARS):
            yield group;group=[];size=0
        group.append(row);size+=length
    if group:yield group


def _can_split_failed_classification(error):
    """Retry a smaller classification batch only after this run has proof the connection worked."""
    message=str(error)
    return any(marker in message for marker in (
        '内容分类模型连接返回 HTTP 403',
        '文案模型网关暂时不可用',
        '翻译服务连接暂未完成所选模型的请求',
        '翻译服务未完成：网络连接失败或超时',
        '翻译服务未完成：HTTP 502',
        '翻译服务未完成：HTTP 503',
        '翻译服务未完成：HTTP 504',
    ))


def line_stage(identifier,mode,payload,traces,progress=lambda message:None):
    """Cache completed batches; one repair of invalid rows per batch, not full reruns."""
    rows=payload['lines'];rejected={};seed=_line_seed(identifier,mode,payload,traces,rejected)
    accepted=dict(seed or {})
    pending=[row for row in rows if row['id'] not in accepted]
    batches=list(_line_batches(pending))
    index=0
    while index<len(batches):
        batch=batches[index]
        progress({'translate':'正在翻译','audit':'正在回译检查','classify':'正在内容分类'}[mode]+f'：第 {index+1}/{len(batches)} 批；已保留 {len(accepted)}/{len(rows)} 行')
        part=copy.deepcopy(payload);part['lines']=batch
        if len(batch)!=len(rows):part['context']={'lines':rows}
        batch_rejected=dict(rejected) if seed is not None else {}
        cached=seed if seed is not None else _line_seed(identifier,mode,part,traces,batch_rejected)
        valid={row['id']:cached[row['id']] for row in batch if cached and row['id'] in cached}
        if cached is None:
            try:data,trace=ai(identifier,mode,part)
            except service.DomainError as error:
                # A successful earlier batch proves this exact task's connection,
                # model and credentials were usable. If a later large classify
                # batch hits a transient gateway/routing refusal, split only that
                # failed batch once. Completed caches stay reusable and unrelated
                # translation/audit traffic is unchanged.
                if mode=='classify' and accepted and len(batch)>6 and _can_split_failed_classification(error):
                    middle=(len(batch)+1)//2
                    batches[index:index+1]=[batch[:middle],batch[middle:]]
                    progress(f'内容分类网关拒绝较大批次；已保留 {len(accepted)}/{len(rows)} 行，仅将当前 {len(batch)} 行拆为更小批次继续')
                    continue
                raise
            traces.append(trace)
            batch_rejected['data']=data
            try:valid,invalid=_line_errors(mode,data,batch)
            except service.DomainError:valid={};invalid=[row['id'] for row in batch]
            if invalid:_quarantine(identifier,trace['cache_key'])
        missing=[row for row in batch if row['id'] not in valid]
        if missing:
            progress(f'仅修复当前批中 {len(missing)} 行的格式或语言错误；其他有效行保留')
            # An earlier repair may itself be partially valid. Follow its exact
            # shrinking-cache chain before spending the one new repair request.
            remaining=missing;fixed_all={}
            while remaining:
                repair=_repair_payload(payload,remaining,rows)
                recovered=dict(_line_seed(identifier,mode,repair,traces) or {})
                repair['repair'].update(feedback_version=1,rejected=_repair_feedback(mode,batch_rejected.get('data'),remaining))
                newer=_line_seed(identifier,mode,repair,traces) or {}
                recovered.update({key:value for key,value in newer.items() if key not in recovered})
                # Feedback is part of the exact cache key. An older malformed
                # response can have a completed repair even if a newer rejected
                # response did not. Inspect these caches only; never request
                # multiple repairs or accept any malformed source response.
                checked={digest(repair)}
                for previous in batch_rejected.get('structural_rejections',[]):
                    alternate=copy.deepcopy(repair)
                    alternate['repair']['rejected']=_repair_feedback(mode,previous,remaining)
                    key=digest(alternate)
                    if key in checked:continue
                    checked.add(key)
                    older=_line_seed(identifier,mode,alternate,traces) or {}
                    recovered.update({key:value for key,value in older.items() if key not in recovered})
                if not recovered:break
                fixed_all.update(recovered)
                remaining=[row for row in remaining if row['id'] not in recovered]
            if remaining:
                data,trace=ai(identifier,mode,repair);traces.append(trace)
                try:
                    fixed,invalid=_line_errors(mode,data,remaining)
                    if invalid:raise service.DomainError('部分文案格式或语言仍不正确')
                except service.DomainError:
                    _quarantine(identifier,trace['cache_key'])
                    raise service.DomainError('当前批文案修复后仍未通过校验；已有有效结果已缓存，请重试此步骤。') from None
                fixed_all.update(fixed)
            valid.update(fixed_all)
        accepted.update(valid)
        index+=1
    result={'lines':[accepted[row['id']] for row in rows]}
    _,invalid=_line_errors(mode,result,rows)
    if invalid:raise service.DomainError('文案仍有未通过校验的行，未覆盖旧稿')
    # Retain the legacy full-payload key so later retries also reuse old successes.
    key=digest({'version':AI_CACHE_VERSION,'mode':mode,'payload':payload})
    directory=intake.folder(identifier)/'copy-ai';directory.mkdir(exist_ok=True)
    output=directory/(key+'.output.json')
    if not output.exists():service.atomic_json(output,{'data':result,'model':'validated-batches','mode':mode,'usage':{}})
    return result


def begin(identifier,product_id,revision,mode,line_ids=None):
    if mode not in {'prepare','translate','repair_translation','classify'}:raise service.DomainError('处理步骤无效')
    with intake.LOCK:
        state=intake.read(identifier,product_id)
        if (state.get('copy_operation') or {}).get('status') in BUSY:
            if state['copy_operation']['mode']==mode and state['copy_operation'].get('requested_line_ids')==line_ids:return view(state)
            raise service.DomainError('上一项文案处理尚未结束',409)
        check(state,revision)
        if state['status']!='ready':raise service.DomainError('请先完成原文提取',409)
        if mode=='prepare' and state.get('copy'):
            previous=state.get('copy_operation') or {}
            if previous.get('status')=='failed' and previous.get('mode') in {'prepare','translate','repair_translation'} and view(state)['translate_target_count']:
                mode='translate'
            else:return view(state)
        if mode!='prepare' and not state.get('copy'):raise service.DomainError('请先整理文案',409)
        if line_ids is not None:
            if mode not in {'translate','repair_translation'} or not isinstance(line_ids,list) or not line_ids or any(not isinstance(value,str) for value in line_ids) or len(set(line_ids))!=len(line_ids):raise service.DomainError('请选择有效且不重复的文案行')
            if not set(line_ids)<={row['id'] for row in state['copy']['lines']}:raise service.DomainError('所选文案行已变化，请重新读取',409)
        targets=None
        if mode in {'translate','repair_translation'}:
            needed=view(state)['translate_target_ids']
            targets=[value for value in needed if line_ids is None or value in line_ids]
            if not targets:
                previous=state.get('copy_operation') or {}
                if not needed and previous.get('status')=='failed' and previous.get('mode') in {'prepare','translate','repair_translation'}:
                    previous.update(status='completed',message='已有句子的泰文均已通过，无需重复处理。',finished=time.time());previous.pop('failed_stage',None)
                    intake.write(state)
                return view(state)
        if mode=='classify' and not view(state)['can_classify']:raise service.DomainError('请先更新泰文并处理标红词句，再进入内容分类',409)
        token=uuid.uuid4().hex
        timing_operation=None
        try:
            timing_operation=workflow_timing.begin(identifier,product_id,'copy',actor='copy_workflow')
        except (service.DomainError,OSError):
            pass
        intake.write(state,copy_operation={'token':token,'mode':mode,'status':'queued','message':'已加入处理队列','base_revision':revision,'started':time.time(),'line_ids':targets,'requested_line_ids':line_ids,'timing_operation_id':timing_operation})
        threading.Thread(target=execute,args=(identifier,token),daemon=True).start()
        return view(state)


def execute(identifier,token):
    with AI_SLOT:
        with intake.LOCK:
            state=intake.read(identifier);operation=state['copy_operation']
            if operation['token']!=token:return
            mode=operation['mode'];draft=copy.deepcopy(state.get('copy'));base_revision=(draft or {}).get('revision',0)
            timing_operation=operation.get('timing_operation_id')
        if timing_operation:
            try:workflow_timing.running(identifier,state['product_id'],timing_operation)
            except (service.DomainError,OSError):timing_operation=None
        def progress(message):
            with intake.LOCK:
                fresh=intake.read(identifier)
                if fresh.get('copy_operation',{}).get('token')!=token:raise service.DomainError('任务版本已变化')
                fresh['copy_operation'].update(status='running',message=message);intake.write(fresh)
        traces=[];active_stage=mode
        pending_cache=None
        def cached_single(mode,payload,validator):
            key=digest({'version':AI_CACHE_VERSION,'mode':mode,'payload':payload})
            directory=intake.folder(identifier)/'copy-ai';output=directory/(key+'.output.json')
            paths=([output] if output.exists() else [])+_invalid_cache_paths(directory,key)
            rejected=[]
            for path in paths:
                try:
                    cached=json.loads(path.read_text(encoding='utf-8'));data=cached['data']
                except (ValueError,KeyError,TypeError):continue
                try:result=validator(data)
                except service.DomainError:
                    rejected.append(data)
                    if path==output:_quarantine(identifier,key)
                else:
                    traces.append({'mode':mode,'cache_key':key,'cache_hit':True,'recovered_cache':True,'usage':{}})
                    return True,result,rejected
            return False,None,rejected
        def format_payload(mode,payload,data):
            retry=copy.deepcopy(payload)
            retry['format_repair']={'attempt':1,'requirement':'只返回这一行；保持id、行数和顺序，严格满足当前步骤的字段结构。','rejected':_repair_feedback('translate' if mode in {'translate','repair_translation'} else mode,data,payload['lines'])}
            retry_mode=mode
            if mode=='translate':
                retry_mode='repair_translation'
                for row,feedback in zip(retry['lines'],retry['format_repair']['rejected']):
                    previous=feedback.get('rejected_output') or {}
                    row['th']=previous.get('th','') if isinstance(previous.get('th',''),str) else ''
                    row['issues']=feedback['errors']
            return retry_mode,retry
        def validated(mode,payload,validator,format_retry=False):
            nonlocal pending_cache
            rejected=[]
            if format_retry:
                found,result,rejected=cached_single(mode,payload,validator)
                if found:return result
            if not rejected:
                data,usage=ai(identifier,mode,payload);traces.append(usage)
                pending_cache=intake.folder(identifier)/'copy-ai'/(usage['cache_key']+'.output.json')
                try:result=validator(data)
                except service.DomainError:
                    if not format_retry:raise
                    _quarantine(identifier,usage['cache_key']);pending_cache=None;rejected=[data]
                else:
                    pending_cache=None;return result
            # Check every exact rejected response's successful repair before
            # issuing the single format retry. Never accept malformed rows.
            for previous in rejected:
                retry_mode,retry=format_payload(mode,payload,previous)
                found,result,_=cached_single(retry_mode,retry,validator)
                if found:return result
            retry_mode,retry=format_payload(mode,payload,rejected[0])
            data,usage=ai(identifier,retry_mode,retry);traces.append(usage)
            pending_cache=intake.folder(identifier)/'copy-ai'/(usage['cache_key']+'.output.json')
            result=validator(data)
            pending_cache=None
            return result
        def checkpoint(row):
            nonlocal draft,base_revision
            with intake.LOCK:
                fresh=intake.read(identifier)
                if fresh.get('copy_operation',{}).get('token')!=token or fresh['copy']['revision']!=base_revision:raise service.DomainError('处理期间文案版本已变化，未覆盖新稿',409)
                updated=copy.deepcopy(fresh['copy'])
                old=next(value for value in updated['lines'] if value['id']==row['id'])
                if any(old.get(key)!=row.get(key) for key in ('id','original','zh','speaker_id','start','end','source_ids')):raise service.DomainError('泰文纠错不得修改中文、说话人或原片时间',409)
                index=updated['lines'].index(old);updated['lines'][index]=copy.deepcopy(row)
                updated.update(stage='copy',classification=None)
                fresh['copy_operation'].update(base_revision=base_revision+1,checkpoint_line=row['id'],traces=copy.deepcopy(traces))
                persist(fresh,updated);draft=copy.deepcopy(updated);base_revision=updated['revision']
        def one_line(line_id):
            nonlocal active_stage
            row=copy.deepcopy(next(value for value in draft['lines'] if value['id']==line_id))
            flags=translation_flags(draft,row,legacy_translation_sources(state,draft))
            expected=line_basis(draft,row);row['meaning_decisions']=meaning_decisions(row)
            saved=row.get('translation_repair_state') or {}
            resumable=saved.get('basis')==expected and saved.get('th_digest')==digest(row.get('th','')) and saved.get('phase') in {'audit','repair'}
            cycle=saved.get('cycle') if resumable else uuid.uuid4().hex
            rounds=saved.get('round',0) if resumable else 0
            valid_th=isinstance(row.get('th'),str) and bool(re.search(r'[\u0e00-\u0e7f]',row['th'])) and not re.search(r'[\u3400-\u9fff]',row['th'])
            phase=saved.get('phase') if resumable else 'translate' if flags['translation_stale'] or not valid_th else 'audit'
            def payload(mode):
                target={key:row[key] for key in ('id','zh','speaker_id')}
                target['meaning_decisions']=copy.deepcopy(row['meaning_decisions'])
                if mode!='translate':target.update(th=row.get('th',''),issues=[copy.deepcopy(issue) for issue in row.get('issues',[]) if issue.get('origin')=='translation'])
                else:target['original']=row['original']
                value={'contract_version':3,'line_basis':expected,'lines':[target],
                       'context':{'lines':[{key:item[key] for key in ('id','zh','speaker_id')} for item in draft['lines']]},
                       'speakers':{row['speaker_id']:draft['speakers'][row['speaker_id']]},'rules':line_rules(draft,row)}
                if mode=='repair_translation':value.update(repair_cycle=cycle,repair_round=rounds+1)
                return value
            def mark_phase(value):
                row['translation_repair_state']={'basis':expected,'th_digest':digest(row.get('th','')),'cycle':cycle,'round':rounds,'phase':value}
            while True:
                if phase in {'translate','repair'}:
                    if phase=='repair':
                        if rounds>=2:return False
                        mark_phase('repair');checkpoint(row)
                    active_stage='translate' if phase=='translate' else 'repair_translation'
                    progress(('正在更新' if phase=='translate' else '正在纠正')+'本句泰文：'+line_id)
                    translated=validated(active_stage,payload(active_stage),lambda data:translations(data,{'lines':[row]}),format_retry=True)[0]
                    if phase=='repair':rounds+=1
                    row.update(th=translated['th'],back_zh='',translation_check=False,translated_basis=expected,translation_basis_version=1)
                    row['issues']=[issue for issue in row.get('issues',[]) if issue.get('origin')!='translation']
                    mark_phase('audit');checkpoint(row)
                active_stage='audit';progress('正在核对最新泰文：'+line_id)
                def validate_audit(data):
                    audit=copy.deepcopy(ordered(data,[row])[0])
                    if isinstance(audit.get('issues'),list):
                        for issue in audit['issues']:
                            if isinstance(issue,dict):issue['suggestion']=''
                    back,problems=audit_line(audit,row)
                    return audit,back,problems
                audit,back,problems=validated('audit',payload('audit'),validate_audit,format_retry=True)
                row['issues']=[issue for issue in row.get('issues',[]) if issue.get('origin')!='translation']+problems
                row.update(back_zh=back,translation_check=audit['pass'],translated_basis=expected,translation_basis_version=1)
                mark_phase('complete' if audit['pass'] else 'exhausted' if rounds>=2 else 'repair');checkpoint(row)
                if audit['pass']:return True
                if rounds>=2:return False
                phase='repair'
        try:
            if mode=='prepare':
                progress('正在按说话轮次整理全文，并检查品牌、歧义和本土化表达')
                payload=preparation_payload(state)
                draft=validated('prepare',payload,lambda data:validate_prepared(data,state,payload))
                with intake.LOCK:
                    fresh=intake.read(identifier)
                    if fresh['copy_operation']['token']!=token:raise service.DomainError('任务版本已变化')
                    persist(fresh,draft)
                    base_revision=draft['revision']
            if mode in {'prepare','translate','repair_translation'}:
                needed=view({**state,'copy':draft})['translate_target_ids'];selected=operation.get('line_ids')
                targets=[value for value in needed if selected is None or value in selected]
                pending=[]
                for line_id in targets:
                    if not one_line(line_id):pending.append(line_id)
                if pending:
                    active_stage='repair_translation'
                    raise service.DomainError(f'逐句结果已保存；仍有 {len(pending)} 句泰文未通过核对，每句已完成最多两轮纠错，请查看这些句子的具体问题。')
            else:
                progress('文案已整理完成，正在标注内容作用和建议画面')
                labels=classification_rows(line_stage(identifier,'classify',{'lines':[{k:s[k] for k in ('id','zh','speaker_id')} for s in draft['lines']]},traces,progress),draft['lines'])
                draft.update(stage='classified',classification={'basis':basis(draft),'lines':labels,'confirmed_at':time.time()})
            with intake.LOCK:
                fresh=intake.read(identifier)
                if fresh.get('copy_operation',{}).get('token')!=token or (fresh.get('copy') or {}).get('revision',0)!=base_revision:raise service.DomainError('处理期间文案版本已变化，未覆盖新稿')
                fresh['copy_operation'].update(status='completed',message='内容分类已生成' if mode=='classify' else '所选句子的泰文已保存并通过核对，中文确认记录已保留。',traces=traces,finished=time.time())
                if mode=='classify':persist(fresh,draft)
                else:intake.write(fresh)
            if timing_operation:
                try:workflow_timing.finish(identifier,state['product_id'],timing_operation)
                except (service.DomainError,OSError):pass
        except Exception as error:
            if pending_cache and pending_cache.exists():
                _quarantine(identifier,pending_cache.name.removesuffix('.output.json'))
            with intake.LOCK:
                fresh=intake.read(identifier)
                if fresh.get('copy_operation',{}).get('token')!=token:return
                fresh['copy_operation'].update(status='failed',failed_stage=active_stage,traces=traces,message=str(error) if isinstance(error,service.DomainError) else '文案处理未完成，原稿与已有结果已保留，可重试。',finished=time.time())
                intake.write(fresh)
            if timing_operation:
                try:workflow_timing.finish(identifier,state['product_id'],timing_operation,status='failed',detail=str(error))
                except (service.DomainError,OSError):pass


def recover():
    for path in intake.root().glob('*/state.json'):
        state=json.loads(path.read_text(encoding='utf-8'))
        if (state.get('copy_operation') or {}).get('status') in BUSY:
            operation=state['copy_operation'];previous_status=operation.get('status');timing_operation=operation.get('timing_operation_id')
            operation.update(status='failed',message='服务重启中断了处理，原稿与缓存已保留，可重试。');intake.write(state)
            if timing_operation:
                if previous_status=='queued':
                    try:workflow_timing.running(state['id'],state['product_id'],timing_operation)
                    except (service.DomainError,OSError):pass
                try:workflow_timing.finish(state['id'],state['product_id'],timing_operation,status='failed',detail='服务重启中断文案处理')
                except (service.DomainError,OSError):pass


def production_document(state):
    """Build one stable production identity per classified copy revision."""
    result=document(state)
    result['request_id']=str(uuid.uuid5(uuid.NAMESPACE_URL,f"jingcang-copy:{state['id']}:{state['copy']['revision']}"))
    return result
def document(state):
    draft=state['copy'];classification=draft.get('classification')
    if not classification or classification['basis']!=basis(draft) or not view(state)['can_classify']:raise service.DomainError('请先整理文案、更新泰文，再进入内容分类。',409)
    labels={s['id']:s for s in classification['lines']}
    return {'request_id':str(uuid.uuid4()),'product_id':state['product_id'],'framework_id':None,'expected_revision':None,
            'name':draft['title'],'declared_version':'v1','source_url':state['source_url'],
            'source_note':f"视频 {state['name']}；提取任务 {state['id']}；文案版本 {draft['revision']}。按中文理解稿生成泰文；参考时间不是新口播的分镜时间。",
            'segments':[{'key':'new_'+uuid.uuid4().hex,'role':labels[s['id']]['role'],'material_description':labels[s['id']]['material'],
                         'script_original':s['original'],'original_language':language_label(state['language']),'script_zh':s['zh'],'script_th':s['th'],
                         'visual_description':'','replacement_description':labels[s['id']]['material'],
                         'edit_notes':'说话人：'+draft['speakers'][s['speaker_id']]['label']+'；剧情身份：'+draft['speakers'][s['speaker_id']]['role']+'。画面需求由文案推断；配音及制作分镜尚未生成。',
                         'start':s['start'],'end':s['end']} for s in draft['lines']]}
