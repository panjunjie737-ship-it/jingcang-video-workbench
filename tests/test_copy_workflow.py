import copy
import json
import pytest
from workbench import copy_workflow as cw, framework_intake as intake, framework_editor, service
from test_workbench import context
from test_framework_intake import setup, ready


def prepared(state):
    return {'title':'全文','lines':[{'source_ids':[r['id']],'original':r['text'],'zh':r['text'],
        'speaker_id':'s'+str(r['id']),'speaker_label':'角色'+str(r['id']),'speaker_role':'对话','speaker_uncertain':True,'issues':[]} for r in state['raw_rows']]}


def draft_state(setup,synced=True):
    state=ready(setup);draft=cw.validate_prepared(prepared(state),state,{})
    if synced:
        translated=[{'id':s['id'],'th':'ฉีดแล้วล้าง'} for s in draft['lines']]
        audit={'lines':[{'id':s['id'],'back_zh':s['zh'],'pass':True,'issues':[]} for s in draft['lines']]}
        cw.audited(audit,translated,draft)
    cw.persist(state,draft)
    return state


def test_edit_invalidates_only_changed_thai_and_classification_preserving_source(setup):
    state=draft_state(setup);draft=copy.deepcopy(state['copy']);original=copy.deepcopy(draft['lines'])
    draft['lines'][0]['zh']='先喷一点';draft['classification']={'fake':'ignored'}
    result=cw.save(state['id'],state['product_id'],1,draft)
    assert result['stale_lines']==1 and not result['can_classify'] and result['classification'] is None
    assert intake.read(state['id'])['copy']['lines'][1]==original[1]
    assert result['lines'][0]['original']==original[0]['original']
    assert result['lines'][0]['th']==original[0]['th']
    assert cw.get(state['id'],state['product_id'])['lines'][0]['zh']=='先喷一点'
    with pytest.raises(service.DomainError):cw.save(state['id'],state['product_id'],1,draft)
    with pytest.raises(service.DomainError):intake.document(state['id'],state['product_id'])
    assert (intake.folder(state['id'])/'copy-revisions/1.json').exists()


def test_title_only_keeps_translation_current(setup):
    state=draft_state(setup);draft=copy.deepcopy(state['copy']);draft['title']='改标题'
    assert cw.save(state['id'],state['product_id'],1,draft)['stale_lines']==0


def test_bad_source_transcript_blocks_classification_without_deleting_saved_copy(setup):
    state=draft_state(setup)
    saved=copy.deepcopy(state['copy'])
    state['raw_rows']=[{'id':1,'text':'ව'*160,'start':0.0,'end':5.085}]
    intake.write(state)
    result=cw.get(state['id'],state['product_id'])
    assert '重复字符' in result['source_diagnostic']
    assert result['can_classify'] is False
    assert intake.read(state['id'])['copy']==saved


@pytest.mark.parametrize('ids',[[1],[2,1],[1,1,2],[1,99]])
def test_source_coverage_cannot_be_lost(setup,ids):
    state=ready(setup);data=prepared(state);data['lines']=data['lines'][:1];data['lines'][0]['source_ids']=ids
    with pytest.raises(service.DomainError):cw.validate_prepared(data,state,{})


def test_manual_chinese_lock_and_specific_issue_quotes(setup):
    state=ready(setup);data=prepared(state)
    with pytest.raises(service.DomainError):cw.validate_prepared(data,state,{'existing':[{'lock_zh':True,'source_ids':[1],'original':'先喷','zh':'人工改稿'}]})
    data['lines'][0]['issues']=[{'kind':'meaning','quote':'不在文案里','reason':'不确定'}]
    with pytest.raises(service.DomainError):cw.validate_prepared(data,state,{})


def role_conflict(state):
    data=prepared(state)
    for row,role in zip(data['lines'],('清洁产品讲解者','带货旁白')):
        row.update(speaker_id='spk_2',speaker_label='讲解者',speaker_role=role,speaker_uncertain=False)
    return data


def test_role_description_conflict_preserves_script_and_marks_all_related_lines(setup):
    state=ready(setup);data=role_conflict(state)
    data['lines'][0]['issues']=[{'kind':'meaning','quote':'先喷','reason':'原有待核对问题'}]
    original=copy.deepcopy(data)
    draft=cw.validate_prepared(data,state,{})
    assert data==original
    assert draft['speakers']=={'spk_2':{'label':'讲解者','role':'清洁产品讲解者','uncertain':True,'voice_id':''}}
    for line,source,raw in zip(draft['lines'],data['lines'],state['raw_rows']):
        assert (line['original'],line['zh'],line['source_ids'])==(source['original'],source['zh'],source['source_ids'])
        assert (line['start'],line['end'])==(raw['start'],raw['end'])
        problem=next(p for p in line['issues'] if p['kind']=='speaker')
        assert not problem['resolved'] and problem['quote']=='' and problem['suggestion']==''
        assert '清洁产品讲解者' in problem['reason'] and '带货旁白' in problem['reason']
        assert '真实身份尚未确认' in problem['reason']
    assert any(p['reason']=='原有待核对问题' for p in draft['lines'][0]['issues'])


def test_speaker_label_conflict_still_fails_and_separate_ids_never_merge(setup):
    state=ready(setup);data=role_conflict(state)
    data['lines'][1]['speaker_label']='另一个人'
    with pytest.raises(service.DomainError,match='同一说话人的信息不一致'):cw.validate_prepared(data,state,{})
    data['lines'][1].update(speaker_id='spk_3',speaker_label='讲解者')
    draft=cw.validate_prepared(data,state,{})
    assert set(draft['speakers'])=={'spk_2','spk_3'}
    assert [s['speaker_id'] for s in draft['lines']]==['spk_2','spk_3']


def test_speaker_uncertainty_is_conservative_across_same_role(setup):
    state=ready(setup);data=role_conflict(state)
    data['lines'][1].update(speaker_role='清洁产品讲解者',speaker_uncertain=True)
    draft=cw.validate_prepared(data,state,{})
    assert draft['speakers']['spk_2']['uncertain']
    assert not any(p['kind']=='speaker' for s in draft['lines'] for p in s['issues'])


def test_role_reconciliation_does_not_relax_manual_text_lock(setup):
    state=ready(setup);data=role_conflict(state)
    locked={'existing':[{'lock_zh':True,'source_ids':[1],'original':'先喷','zh':'人工改稿'}]}
    with pytest.raises(service.DomainError,match='已有人工编辑'):cw.validate_prepared(data,state,locked)


def test_exact_prepare_invalid_cache_is_revalidated_without_ai_call(setup,monkeypatch):
    state=ready(setup);payload=cw.preparation_payload(state)
    key=cw.digest({'version':cw.AI_CACHE_VERSION,'mode':'prepare','payload':payload})
    directory=intake.folder(state['id'])/'copy-ai';directory.mkdir()
    response={'data':role_conflict(state),'model':'test','usage':{'total_tokens':123},'mode':'prepare'}
    invalid=directory/(key+'.output.invalid-test.json');invalid.write_text(json.dumps(response),encoding='utf-8')
    before=invalid.read_bytes()
    monkeypatch.setattr(cw.subprocess,'run',lambda *a,**k:pytest.fail('Must reuse fully validated exact prepare cache'))
    data,trace=cw.ai(state['id'],'prepare',payload)
    assert trace['recovered_cache'] and trace['usage']['total_tokens']==123
    assert invalid.read_bytes()==before
    assert json.loads((directory/(key+'.output.json')).read_text(encoding='utf-8'))==response
    assert len(cw.validate_prepared(data,state,payload)['lines'])==2


@pytest.mark.parametrize('invalid_reason',['label','coverage','manual_lock','different_digest'])
def test_prepare_recovery_does_not_reuse_incompatible_or_invalid_output(setup,monkeypatch,invalid_reason):
    state=ready(setup);payload=cw.preparation_payload(state);data=role_conflict(state)
    if invalid_reason=='label':data['lines'][1]['speaker_label']='另一个人'
    if invalid_reason=='coverage':data['lines'][1]['source_ids']=[1]
    if invalid_reason=='manual_lock':payload['existing']=[{'lock_zh':True,'source_ids':[1],'original':'先喷','zh':'人工改稿'}]
    key=cw.digest({'version':cw.AI_CACHE_VERSION,'mode':'prepare','payload':payload})
    directory=intake.folder(state['id'])/'copy-ai';directory.mkdir()
    cached_key=('0'*64) if invalid_reason=='different_digest' else key
    (directory/(cached_key+'.output.invalid-test.json')).write_text(json.dumps({'data':data,'model':'test'}),encoding='utf-8')
    class NoExternalCall(Exception):pass
    def refuse(*args,**kwargs):raise NoExternalCall()
    monkeypatch.setattr(cw.subprocess,'run',refuse)
    with pytest.raises(NoExternalCall):cw.ai(state['id'],'prepare',payload)
    assert not (directory/(key+'.output.json')).exists()


def test_api_revision_product_original_and_csrf_guards(setup):
    client,_,product=setup;state=draft_state(setup);url=f"/api/browser/intake/{state['id']}/copy?product_id={product}"
    body={'revision':1,'draft':state['copy']}
    assert client.post(url,json=body,headers={'X-Workbench':'bad'}).status_code==403
    assert client.get(url.replace(product,'wrong')).status_code==409
    bad=copy.deepcopy(body);bad['draft']['lines'][0]['original']='改原文'
    assert client.post(url,json=bad).status_code==400
    bad['draft']['lines']=[None]
    assert client.post(url,json=bad).status_code==400
    assert client.post(url,json=body).status_code==200
    assert client.post(url,json=body).status_code==409
    assert client.post(url.replace('/copy?','/edit?'),json={'revision':state['revision'],'result':state['result']}).status_code==409


def test_remember_rule_requires_action_and_is_product_scoped(setup):
    state=draft_state(setup);draft=state['copy'];row=draft['lines'][0]
    row['issues']=cw.issues([{'kind':'brand','quote':'先喷','reason':'原品牌','suggestion':'先用本产品喷'}],row['zh'],'prepare');intake.write(state)
    assert cw.profile(state['product_id'])['rules']==[]
    result=cw.resolve(state['id'],state['product_id'],1,row['id'],row['issues'][0]['id'],'remember')
    assert result['stale_lines']==1 and result['pending_issues']==0
    assert cw.profile(state['product_id'])['rules'][0]['replacement']=='先用本产品喷'
    assert cw.profile('other')['rules']==[]


def test_busy_double_click_is_idempotent_and_prevents_save(setup,monkeypatch):
    state=draft_state(setup,False)
    class Thread:
        def __init__(self,**kwargs):pass
        def start(self):pass
    monkeypatch.setattr(cw.threading,'Thread',Thread)
    first=cw.begin(state['id'],state['product_id'],1,'translate')
    second=cw.begin(state['id'],state['product_id'],1,'translate')
    assert first['operation']['token']==second['operation']['token']
    with pytest.raises(service.DomainError):cw.save(state['id'],state['product_id'],1,state['copy'])
    cw.recover();assert cw.get(state['id'],state['product_id'])['operation']['status']=='failed'
    assert cw.get(state['id'],state['product_id'])['lines'][0]['zh']=='先喷'


def operation(state,mode):
    state['copy_operation']={'token':'unit-test','mode':mode,'status':'queued'};intake.write(state)


def test_translate_audit_failure_preserves_saved_copy_and_retry(setup,monkeypatch):
    state=draft_state(setup,False);operation(state,'translate');calls=[]
    def ai(identifier,mode,payload):
        calls.append(mode)
        if mode=='audit':raise service.DomainError('服务暂时失败')
        return {'lines':[{'id':s['id'],'th':'ฉีดแล้วล้าง'} for s in payload['lines']]},{'cache_key':'test','model':'test'}
    monkeypatch.setattr(cw,'ai',ai);cw.execute(state['id'],'unit-test')
    result=cw.get(state['id'],state['product_id'])
    assert result['operation']['status']=='failed' and result['revision']==2 and result['stale_lines']==1
    assert result['translation_pending_lines']==1 and result['lines'][0]['th']=='ฉีดแล้วล้าง'
    assert result['lines'][0]['zh']==state['copy']['lines'][0]['zh']
    assert intake.read(state['id'])['copy']['lines'][1]==state['copy']['lines'][1]
    def good(identifier,mode,payload):
        if mode=='translate':return ai(identifier,mode,payload)
        return {'lines':[{'id':s['id'],'back_zh':s['zh'],'pass':True,'issues':[]} for s in payload['lines']]},{'cache_key':'test','model':'test'}
    monkeypatch.setattr(cw,'ai',good);state=intake.read(state['id']);operation(state,'translate');cw.execute(state['id'],'unit-test')
    result=cw.get(state['id'],state['product_id'])
    assert result['operation']['status']=='completed' and result['revision']==5 and result['stale_lines']==0
    assert result['translation_pending_lines']==0 and calls.count('translate')==2


def test_classification_bridge_and_edit_invalidation(setup,monkeypatch):
    state=draft_state(setup);operation(state,'classify')
    monkeypatch.setattr(cw,'ai',lambda i,m,p:({'lines':[{'id':s['id'],'role':'过渡','material':'喷洒后冲洗'} for s in p['lines']]},{'cache_key':'test'}))
    cw.execute(state['id'],'unit-test');result=cw.get(state['id'],state['product_id'])
    assert result['stage']=='classified'
    document=framework_editor.Document.model_validate(intake.document(state['id'],state['product_id']))
    assert len(document.segments)==2 and '角色1' in document.segments[0].edit_notes
    result['lines'][0]['speaker_id']='s2'
    assert cw.save(state['id'],state['product_id'],result['revision'],result)['classification'] is None


def test_bad_translation_and_audit_cannot_pass(setup):
    state=draft_state(setup);draft=state['copy']
    for lines in ([],[{'id':s['id'],'th':'错误ฉีด'} for s in draft['lines']]):
        with pytest.raises(service.DomainError):cw.translations({'lines':lines},draft)
    audit={'lines':[{'id':s['id'],'back_zh':'中文','pass':False,'issues':[]} for s in draft['lines']]}
    with pytest.raises(service.DomainError):cw.audited(audit,[{'th':'ฉีด'}]*2,draft)


def test_poll_retries_temporary_windows_file_lock(setup,monkeypatch):
    from pathlib import Path
    state=draft_state(setup);original=Path.read_text;attempts=[]
    def read(path,*args,**kwargs):
        if path.name=='state.json':
            attempts.append(1)
            if len(attempts)<3:raise PermissionError('transient file replacement')
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'read_text',read)
    assert cw.get(state['id'],state['product_id'])['revision']==1
    assert len(attempts)==3


def test_first_preparation_saves_chinese_even_if_translation_fails(setup,monkeypatch):
    state=ready(setup);state.pop('result');operation(state,'prepare')
    def ai(identifier,mode,payload):
        if mode=='prepare':return prepared(state),{'cache_key':'test','model':'test'}
        raise service.DomainError('暂时断网')
    monkeypatch.setattr(cw,'ai',ai);cw.execute(state['id'],'unit-test')
    result=cw.get(state['id'],state['product_id'])
    assert result['revision']==1 and len(result['lines'])==2 and result['stale_lines']==2
    assert result['operation']['status']=='failed'


def test_invalid_ai_cache_is_archived_for_real_retry(setup,monkeypatch):
    state=draft_state(setup,False);operation(state,'translate')
    directory=intake.folder(state['id'])/'copy-ai';directory.mkdir()
    output=directory/'bad.output.json';output.write_text('{}')
    monkeypatch.setattr(cw,'ai',lambda *args:({'lines':[]},{'cache_key':'bad','model':'test'}))
    cw.execute(state['id'],'unit-test')
    assert not output.exists() and len(list(directory.glob('*.invalid-*.json')))==1
    assert cw.get(state['id'],state['product_id'])['revision']==1

def test_classified_copy_creates_one_direct_production_for_revision(setup,monkeypatch):
    from workbench import production
    state=draft_state(setup);operation(state,'classify')
    monkeypatch.setattr(cw,'ai',lambda i,m,p:({'lines':[{'id':s['id'],'role':'过渡','material':'喷洒后冲洗'} for s in p['lines']]},{'cache_key':'test'}))
    cw.execute(state['id'],'unit-test');current=cw.get(state['id'],state['product_id'])
    submitted=[]
    def submit(document,actor):
        submitted.append((copy.deepcopy(document),actor))
        return {'status':'saved','request_id':document['request_id'],'result':{'framework_id':'fw-direct','product_id':document['product_id'],'revision':'a'*64}}
    monkeypatch.setattr(production,'submit',submit)
    monkeypatch.setattr(production,'get',lambda identifier,product_id:{'id':identifier,'product_id':product_id,'stage':'voice_setup'})
    url=f"/api/browser/intake/{state['id']}/production?product_id={state['product_id']}"
    first=setup[0].post(url,json={'revision':current['revision']})
    second=setup[0].post(url,json={'revision':current['revision']})
    assert first.status_code==200 and second.status_code==200
    assert first.json()['id']==second.json()['id']
    assert submitted[0][0]['request_id']==submitted[1][0]['request_id']
    assert submitted[0][0]['segments'][0]['script_th']
    stale=setup[0].post(url,json={'revision':current['revision']-1})
    assert stale.status_code==409
