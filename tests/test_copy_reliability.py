import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from workbench import copy_workflow as cw, framework_intake as intake, service
from test_workbench import context
from test_framework_intake import setup, ready
from test_copy_workflow import draft_state, operation, prepared


def payload(count):
    return {'lines':[{'id':f'line_{i}', 'original':f'原句{i}', 'zh':f'理解{i}', 'speaker_id':'speaker'} for i in range(count)],
            'speakers':{'speaker':{'label':'讲解者','role':'旁白'}}, 'rules':[]}


def response(mode,p):
    if mode=='translate':return {'lines':[{'id':r['id'],'th':'ฉีดแล้วล้าง'} for r in p['lines']]}
    if mode=='audit':return {'lines':[{'id':r['id'],'back_zh':r['zh'],'pass':True,'issues':[]} for r in p['lines']]}
    return {'lines':[{'id':r['id'],'role':'过渡','material':'对应画面'} for r in p['lines']]}


def provider(monkeypatch,callback=None):
    calls=[]
    def run(args,**kwargs):
        request=json.loads(Path(args[-2]).read_text(encoding='utf-8'))
        mode,p=request['mode'],request['payload'];calls.append(copy.deepcopy(request))
        data=callback(mode,p,len(calls)) if callback else response(mode,p)
        service.atomic_json(Path(args[-1]),{'data':data,'model':'unit-fixture','usage':{'total_tokens':1},'attempts':1})
        return SimpleNamespace(returncode=0,stderr=b'')
    monkeypatch.setattr(cw.subprocess,'run',run)
    return calls


def cache(state,mode,p,data,archived=False):
    directory=intake.folder(state['id'])/'copy-ai';directory.mkdir(exist_ok=True)
    key=cw.digest({'version':cw.AI_CACHE_VERSION,'mode':mode,'payload':p})
    target=directory/(key+('.output.invalid-fixture.json' if archived else '.output.json'))
    service.atomic_json(target,{'data':data,'model':'fixture','usage':{'total_tokens':10}})
    return target


@pytest.mark.parametrize('archived',[False,True])
def test_old_full_translation_repairs_only_bad_row_and_preserves_valid_rows(setup,monkeypatch,archived):
    state=ready(setup);p=payload(35);old=response('translate',p)
    for i,row in enumerate(old['lines']):row['th']=f'ข้อความที่ {i}'
    old['lines'][17]['th']='坐一下ข้อความ';old_path=cache(state,'translate',p,old,archived);before=old_path.read_bytes()
    calls=provider(monkeypatch)
    data=cw.line_stage(state['id'],'translate',p,[])
    assert len(calls)==1 and [r['id'] for r in calls[0]['payload']['lines']]==['line_17']
    assert calls[0]['payload']['repair']['attempt']==1
    assert calls[0]['payload']['context']['lines']==p['lines']
    assert all(row==old['lines'][i] for i,row in enumerate(data['lines']) if i!=17)
    assert data['lines'][17]['th']=='ฉีดแล้วล้าง'
    if archived:assert old_path.read_bytes()==before
    provider(monkeypatch,lambda *a:pytest.fail('Complete stage must be cached'))
    assert cw.line_stage(state['id'],'translate',p,[])==data


def test_valid_full_legacy_cache_does_not_split_or_call_again(setup,monkeypatch):
    state=ready(setup);p=payload(35);data=response('translate',p);cache(state,'translate',p,data)
    calls=provider(monkeypatch)
    assert cw.line_stage(state['id'],'translate',p,[])==data and calls==[]


def test_short_request_keeps_original_cache_key_and_one_call(setup,monkeypatch):
    state=ready(setup);p=payload(3);calls=provider(monkeypatch)
    cw.line_stage(state['id'],'translate',p,[])
    assert len(calls)==1 and calls[0]['payload']==p
    key=cw.digest({'version':cw.AI_CACHE_VERSION,'mode':'translate','payload':p})
    assert (intake.folder(state['id'])/'copy-ai'/(key+'.output.json')).exists()


@pytest.mark.parametrize('mode',['translate','audit','classify'])
def test_long_stages_split_with_whole_context_and_full_coverage(setup,monkeypatch,mode):
    state=ready(setup);p=payload(35);calls=provider(monkeypatch)
    if mode=='audit':
        for row in p['lines']:row['th']='ข้อความ'
    data=cw.line_stage(state['id'],mode,p,[])
    assert [len(c['payload']['lines']) for c in calls]==[12,12,11]
    assert all(c['payload']['context']['lines']==p['lines'] for c in calls)
    assert [r['id'] for r in data['lines']]==[r['id'] for r in p['lines']]


def test_character_budget_splits_a_few_very_long_rows(setup,monkeypatch):
    state=ready(setup);p=payload(3)
    for row in p['lines']:row['zh']='字'*3500
    calls=provider(monkeypatch);cw.line_stage(state['id'],'translate',p,[])
    assert [len(c['payload']['lines']) for c in calls]==[1,1,1]


def test_interrupted_audit_resumes_at_failed_batch_without_repeating_success(setup,monkeypatch):
    state=ready(setup);p=payload(25)
    for row in p['lines']:row['th']='ข้อความ'
    def fail_second(mode,part,count):
        if count==2:raise service.DomainError('翻译服务未完成：HTTP 503')
        return response(mode,part)
    first=provider(monkeypatch,fail_second)
    with pytest.raises(service.DomainError,match='503'):cw.line_stage(state['id'],'audit',p,[])
    assert len(first)==2
    second=provider(monkeypatch);data=cw.line_stage(state['id'],'audit',p,[])
    assert [c['payload']['lines'][0]['id'] for c in second]==['line_12','line_24']
    assert len(data['lines'])==25


def test_classification_splits_only_failed_large_batch_after_prior_success(tmp_path,monkeypatch):
    p=payload(40);calls=[]
    monkeypatch.setattr(cw.intake,'folder',lambda identifier:tmp_path)
    def refuse_third_large_batch(identifier,mode,part):
        calls.append(copy.deepcopy(part))
        if len(calls)==3:raise service.DomainError('内容分类模型连接返回 HTTP 403，上游拒绝访问')
        return response(mode,part),{'mode':mode,'cache_key':f'fixture-{len(calls)}','usage':{}}
    monkeypatch.setattr(cw,'ai',refuse_third_large_batch)
    data=cw.line_stage('fixture','classify',p,[])
    assert [len(call['lines']) for call in calls]==[12,12,12,6,6,4]
    assert [row['id'] for row in data['lines']]==[row['id'] for row in p['lines']]


def test_classification_does_not_split_auth_failure_without_prior_success(tmp_path,monkeypatch):
    p=payload(12);calls=[]
    monkeypatch.setattr(cw.intake,'folder',lambda identifier:tmp_path)
    def fail_auth(identifier,mode,part):
        calls.append(copy.deepcopy(part));raise service.DomainError('翻译服务鉴权失败（HTTP 401）')
    monkeypatch.setattr(cw,'ai',fail_auth)
    with pytest.raises(service.DomainError,match='鉴权失败'):cw.line_stage('fixture','classify',p,[])
    assert len(calls)==1


def test_repair_limit_does_not_relax_chinese_detection_or_write_success(setup,monkeypatch):
    state=draft_state(setup,False);before=copy.deepcopy(state['copy']);operation(state,'translate')
    def bad(mode,p,count):return {'lines':[{'id':r['id'],'th':'一下ข้อความ'} for r in p['lines']]}
    calls=provider(monkeypatch,bad);cw.execute(state['id'],'unit-test');fresh=intake.read(state['id'])
    assert len(calls)==2 and fresh['copy']==before
    assert fresh['copy_operation']['status']=='failed' and fresh['copy_operation']['failed_stage']=='translate'
    assert len(list((intake.folder(state['id'])/'copy-ai').glob('*.invalid-*.json')))==2


@pytest.mark.parametrize('change',['zh','speaker','rules'])
def test_changed_context_cannot_reuse_previous_batches(setup,monkeypatch,change):
    state=ready(setup);p=payload(13);provider(monkeypatch);cw.line_stage(state['id'],'translate',p,[])
    changed=copy.deepcopy(p)
    if change=='zh':changed['lines'][-1]['zh']='人工新稿'
    if change=='speaker':changed['speakers']['speaker']['role']='新角色'
    if change=='rules':changed['rules']=[{'source':'旧品牌','replacement':'GLIT'}]
    calls=provider(monkeypatch);cw.line_stage(state['id'],'translate',changed,[])
    assert len(calls)==2


@pytest.mark.parametrize('defect',['missing','duplicate','reorder'])
def test_id_mapping_corruption_cannot_be_salvaged_as_valid(setup,monkeypatch,defect):
    state=ready(setup);p=payload(3)
    def broken(mode,p,count):
        data=response(mode,p)
        if defect=='missing':data['lines'].pop()
        if defect=='duplicate':data['lines'][-1]=data['lines'][0]
        if defect=='reorder':data['lines'].reverse()
        return data
    calls=provider(monkeypatch,broken)
    with pytest.raises(service.DomainError,match='修复后仍'):cw.line_stage(state['id'],'translate',p,[])
    assert len(calls)==2 and calls[-1]['payload']['lines']==p['lines']


def test_audit_semantic_issue_is_kept_for_review_not_automatically_passed(setup,monkeypatch):
    state=draft_state(setup,False);draft=copy.deepcopy(state['copy']);p={'lines':cw.translations(response('translate',{'lines':draft['lines']}),draft),'speakers':draft['speakers']}
    def semantic(mode,p,count):
        data=response(mode,p);row=data['lines'][0]
        row.update({'pass':False,'issues':[{'kind':'meaning','quote':p['lines'][0]['zh'],'reason':'否定意思不同','suggestion':''}]})
        return data
    calls=provider(monkeypatch,semantic);data=cw.line_stage(state['id'],'audit',p,[]);cw.audited(data,p['lines'],draft)
    assert len(calls)==1 and draft['lines'][0]['translation_check'] is False
    assert draft['lines'][0]['issues'][0]['resolved'] is False


@pytest.mark.parametrize('count',[99,100,101])
def test_prepare_keeps_editor_bound_and_full_source_coverage(setup,count):
    state=ready(setup);state['raw_rows']=[{'id':i+1,'text':'原文','start':i,'end':i+1} for i in range(count)]
    data=prepared(state)
    if count<=100:
        assert len(cw.validate_prepared(data,state,{})['lines'])==count
        data['lines'][-1]['source_ids']=[1]
        with pytest.raises(service.DomainError,match='漏行、重复或乱序'):cw.validate_prepared(data,state,{})
    else:
        with pytest.raises(service.DomainError,match='行数'):cw.validate_prepared(data,state,{})


def test_prepare_can_cover_300_asr_fragments_without_raising_editor_cap(setup):
    state=ready(setup);state['raw_rows']=[{'id':i+1,'text':'连续原文','start':i,'end':i+1} for i in range(300)]
    data=prepared(state);data['lines']=data['lines'][::3]
    for i,row in enumerate(data['lines']):row['source_ids']=[i*3+1,i*3+2,i*3+3]
    draft=cw.validate_prepared(data,state,{})
    assert len(draft['lines'])==100 and draft['lines'][-1]['end']==300


def test_failed_prepare_with_saved_copy_resumes_translation_without_reprepare(setup,monkeypatch):
    state=draft_state(setup,False);before=copy.deepcopy(state['copy']);state['copy_operation']={'status':'failed','mode':'prepare'};intake.write(state)
    threads=[]
    class Thread:
        def __init__(self,**kw):threads.append(kw)
        def start(self):pass
    monkeypatch.setattr(cw.threading,'Thread',Thread)
    result=cw.begin(state['id'],state['product_id'],1,'prepare')
    assert result['operation']['mode']=='translate' and len(threads)==1
    assert intake.read(state['id'])['copy']==before


def test_successful_prepare_repeated_click_stays_idempotent(setup,monkeypatch):
    state=draft_state(setup);state['copy_operation']={'status':'completed','mode':'prepare'};intake.write(state)
    monkeypatch.setattr(cw.threading,'Thread',lambda **kw:pytest.fail('No redundant task'))
    assert cw.begin(state['id'],state['product_id'],1,'prepare')['operation']['status']=='completed'


def test_audit_transport_failure_keeps_copy_and_marks_exact_stage(setup,monkeypatch):
    state=draft_state(setup,False);before=copy.deepcopy(state['copy']);operation(state,'translate')
    def fail(mode,p,count):
        if mode=='audit':raise service.DomainError('翻译服务未完成：HTTP 503')
        return response(mode,p)
    provider(monkeypatch,fail);cw.execute(state['id'],'unit-test');fresh=intake.read(state['id'])
    assert fresh['copy_operation']['failed_stage']=='audit'
    assert fresh['copy']['lines'][1]==before['lines'][1]
    assert fresh['copy']['lines'][0]['th'] and not fresh['copy']['lines'][0]['translation_check']
    for key in ('original','zh','speaker_id','source_ids','start','end'):
        assert fresh['copy']['lines'][0][key]==before['lines'][0][key]
    operation(fresh,'translate');calls=provider(monkeypatch);cw.execute(state['id'],'unit-test')
    assert [c['mode'] for c in calls]==['audit','translate','audit']
    assert intake.read(state['id'])['copy_operation']['status']=='completed'


def test_revision_change_during_processing_never_overwrites_new_copy(setup,monkeypatch):
    state=draft_state(setup,False);operation(state,'translate')
    def mutate(mode,p,count):
        if mode=='audit':
            fresh=intake.read(state['id']);fresh['copy']['revision']+=1;fresh['copy']['lines'][0]['zh']='人工新稿';intake.write(fresh)
        return response(mode,p)
    provider(monkeypatch,mutate);cw.execute(state['id'],'unit-test');fresh=intake.read(state['id'])
    assert fresh['copy']['lines'][0]['zh']=='人工新稿' and fresh['copy']['revision']==3
    assert not fresh['copy']['lines'][0]['translation_check']
    assert fresh['copy_operation']['status']=='failed'


@pytest.mark.parametrize('source',['original','raw','whitespace'])
def test_preparation_source_quote_keeps_whole_line_pending_without_auto_replacement(setup,source):
    state=ready(setup);data=prepared(state);row=data['lines'][0]
    row['zh']='先用清洁剂喷一下'
    row['original']='原文另一个表达' if source=='raw' else '先喷原句'
    quote='先 喷' if source=='whitespace' else '先喷'
    row['issues']=[{'kind':'transcript','quote':quote,'reason':'原词听不清','suggestion':'不应直接套用这个建议'}]
    untouched=copy.deepcopy(data)
    draft=cw.validate_prepared(data,state,{})
    problem=draft['lines'][0]['issues'][0]
    assert data==untouched
    assert problem['quote']==row['zh'] and quote in problem['reason']
    assert problem['suggestion']=='' and problem['resolved'] is False and problem['origin']=='prepare'
    assert problem['requires_review'] is True
    assert '原词听不清' in problem['reason']
    cw.persist(state,draft)
    assert cw.get(state['id'],state['product_id'])['pending_issues']==1
    with pytest.raises(service.DomainError,match='不能自动替换'):
        cw.resolve(state['id'],state['product_id'],1,draft['lines'][0]['id'],problem['id'],'apply')


def test_source_quote_may_span_only_the_same_rows_raw_fragments(setup):
    state=ready(setup);data=prepared(state);data['lines']=data['lines'][:1]
    row=data['lines'][0];row.update(source_ids=[1,2],original='合并后的原句',zh='先喷洒清洁剂，然后冲洗')
    row['issues']=[{'kind':'meaning','quote':'先喷再冲','reason':'原词需核对','suggestion':'别直接用'}]
    assert cw.validate_prepared(data,state,{})['lines'][0]['issues'][0]['quote']==row['zh']


def test_unrelated_or_other_rows_quote_still_rejected(setup):
    state=ready(setup);data=prepared(state);data['lines'][0]['zh']='先使用清洁剂'
    for quote in ('毫无依据的句子','再冲'):
        data['lines'][0]['issues']=[{'kind':'meaning','quote':quote,'reason':'错误引用'}]
        with pytest.raises(service.DomainError,match='不对应'):cw.validate_prepared(data,state,{})


def test_source_quote_compatibility_never_relaxes_manual_lock(setup):
    state=ready(setup);data=prepared(state);row=data['lines'][0]
    row.update(zh='新的改写',issues=[{'kind':'meaning','quote':'先喷','reason':'核对'}])
    existing={'existing':[{'lock_zh':True,'source_ids':[1],'original':'先喷','zh':'人工确认句'}]}
    with pytest.raises(service.DomainError,match='人工编辑'):cw.validate_prepared(data,state,existing)


def test_source_quote_recovery_revalidates_exact_invalid_cache_without_ai(setup,monkeypatch):
    state=ready(setup);p=cw.preparation_payload(state);data=prepared(state)
    data['lines'][0].update(zh='先使用清洁剂喷洒',issues=[{'kind':'transcript','quote':'先喷','reason':'需对照原文','suggestion':'旧建议'}])
    original=cache(state,'prepare',p,data,archived=True);before=original.read_bytes()
    provider(monkeypatch,lambda *a:pytest.fail('Exact valid source quote cache needs no new AI request'))
    recovered,trace=cw.ai(state['id'],'prepare',p)
    draft=cw.validate_prepared(recovered,state,p)
    assert trace['recovered_cache'] and original.read_bytes()==before
    assert draft['lines'][0]['issues'][0]['resolved'] is False
    assert draft['lines'][0]['issues'][0]['suggestion']==''


@pytest.mark.parametrize('count',[2,4])
def test_partial_repairs_resume_through_shrinking_cache_chain(setup,monkeypatch,count):
    state=ready(setup);p=payload(count);requests=[]
    def repair_one(mode,part,call_number):
        requests.append([row['id'] for row in part['lines']])
        data=response(mode,part)
        for row in data['lines']:row['th']='一下ข้อความ'
        if part.get('repair'):data['lines'][0]['th']='ข้อความที่แก้แล้ว'
        return data
    provider(monkeypatch,repair_one)
    for attempt in range(count):
        if attempt<count-1:
            with pytest.raises(service.DomainError,match='修复后仍'):cw.line_stage(state['id'],'translate',p,[])
        else:data=cw.line_stage(state['id'],'translate',p,[])
    assert [len(rows) for rows in requests]==[count,count,*range(count-1,0,-1)]
    assert requests[2:]==[[f'line_{i}' for i in range(start,count)] for start in range(1,count)]
    assert all(row['th']=='ข้อความที่แก้แล้ว' for row in data['lines'])
    assert [row['id'] for row in data['lines']]==[row['id'] for row in p['lines']]
    provider(monkeypatch,lambda *a:pytest.fail('Completed repair chain must be fully cached'))
    assert cw.line_stage(state['id'],'translate',p,[])==data


def test_whole_line_source_issue_requires_explicit_review_after_text_edit(setup):
    state=ready(setup);data=prepared(state)
    data['lines'][0].update(zh='先使用清洁剂喷洒',issues=[{'kind':'transcript','quote':'先喷','reason':'需听原文','suggestion':'旧建议'}])
    draft=cw.validate_prepared(data,state,{});cw.persist(state,draft)
    edited=copy.deepcopy(draft);edited['lines'][0]['zh']='请先使用清洁剂，喷洒。'
    result=cw.save(state['id'],state['product_id'],1,edited)
    problem=result['lines'][0]['issues'][0]
    assert result['pending_issues']==1 and not problem['resolved'] and problem['requires_review']
    confirmed=cw.resolve(state['id'],state['product_id'],result['revision'],result['lines'][0]['id'],problem['id'],'acknowledge')
    assert confirmed['pending_issues']==0 and confirmed['lines'][0]['issues'][0]['resolved']


def test_regular_word_issue_still_resolves_when_its_word_is_replaced(setup):
    state=draft_state(setup);draft=copy.deepcopy(state['copy'])
    draft['lines'][0]['issues']=cw.issues([{'kind':'brand','quote':'先喷','reason':'需替换品牌'}],draft['lines'][0]['zh'],'prepare')
    state['copy']=draft;intake.write(state)
    draft['lines'][0]['zh']='先使用本产品'
    result=cw.save(state['id'],state['product_id'],1,draft)
    assert result['pending_issues']==0 and result['lines'][0]['issues'][0]['resolved']


@pytest.mark.parametrize('invalid_th,code',[('Twinkle twinkle little star','missing_thai'),('ฉีดแล้ว坐一下ล้าง','chinese_in_th')])
def test_repair_receives_actual_rejected_output_and_specific_failure(setup,monkeypatch,invalid_th,code):
    state=ready(setup);p=payload(1);p['lines'][0]['zh']='Twinkle twinkle little star' if code=='missing_thai' else '坐一下再清理'
    def fix(mode,part,count):
        if part.get('repair'):
            assert part['repair']['feedback_version']==1
            feedback=part['repair']['rejected'][0]
            assert feedback['id']=='line_0' and feedback['rejected_output']['th']==invalid_th
            error=next(error for error in feedback['errors'] if error['code']==code)
            if code=='chinese_in_th':assert set(error['characters'])==set('坐一下')
            else:assert '英文' in error['message'] and '泰文' in error['message']
            return response(mode,part)
        return {'lines':[{'id':'line_0','th':invalid_th}]}
    calls=provider(monkeypatch,fix);result=cw.line_stage(state['id'],'translate',p,[])
    assert len(calls)==2 and result['lines'][0]['th']=='ฉีดแล้วล้าง'


def test_repeated_english_output_is_still_rejected_after_one_repair(setup,monkeypatch):
    state=ready(setup);p=payload(1)
    calls=provider(monkeypatch,lambda mode,part,count:{'lines':[{'id':'line_0','th':'ordinary English remains wrong'}]})
    with pytest.raises(service.DomainError,match='修复后仍'):cw.line_stage(state['id'],'translate',p,[])
    assert len(calls)==2


@pytest.mark.parametrize('complete',[True,False])
def test_legacy_repair_successes_survive_feedback_metadata_upgrade(setup,monkeypatch,complete):
    state=ready(setup);p=payload(2)
    bad={'lines':[{'id':row['id'],'th':'一下ข้อความ'} for row in p['lines']]}
    cache(state,'translate',p,bad,archived=True)
    old_repair=cw._repair_payload(p,p['lines'],p['lines'])
    old_result=response('translate',p)
    old_result['lines'][0]['th']='ข้อความเดิมที่ถูกต้อง'
    if not complete:old_result['lines'][1]['th']='坐ข้อความ'
    old_cache=cache(state,'translate',old_repair,old_result,archived=not complete);before=old_cache.read_bytes()
    calls=provider(monkeypatch);result=cw.line_stage(state['id'],'translate',p,[])
    assert len(calls)==(0 if complete else 1)
    if not complete:assert [row['id'] for row in calls[0]['payload']['lines']]==['line_1']
    assert result['lines'][0]['th']=='ข้อความเดิมที่ถูกต้อง'
    assert old_cache.read_bytes()==before


def test_missing_row_feedback_identifies_structure_not_a_translation_guess():
    p=payload(1);feedback=cw._repair_feedback('translate',{'lines':[]},p['lines'])
    assert feedback[0]['rejected_output'] is None
    assert feedback[0]['errors'][0]['code']=='row_structure'


def test_audit_feedback_reports_invalid_fields_without_relaxing_validation():
    p=payload(1);data={'lines':[{'id':'line_0','back_zh':'中文','pass':'yes','issues':[]}]}
    assert cw._repair_feedback('audit',data,p['lines'])[0]['errors'][0]['code']=='invalid_fields'
