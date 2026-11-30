import copy
import json

import pytest
from workbench import copy_workflow as cw, framework_intake as intake, service
from test_workbench import context
from test_framework_intake import setup
from test_copy_workflow import draft_state


@pytest.fixture
def tmp_path(tmp_path_factory):
    return tmp_path_factory.mktemp('d')


def run(state,mode='translate',ids=None):
    state=intake.read(state['id']);state['copy_operation']={'token':'incremental-test','mode':mode,'status':'queued','line_ids':ids}
    intake.write(state);cw.execute(state['id'],'incremental-test')
    return intake.read(state['id'])


def provider(monkeypatch,callback=None):
    calls=[]
    def ai(identifier,mode,payload):
        calls.append((mode,copy.deepcopy(payload)))
        if callback:
            result=callback(mode,payload,len(calls))
            if result is not None:return result,{'mode':mode,'cache_key':'unit-fixture','usage':{}}
        row=payload['lines'][0]
        data={'lines':[{'id':row['id'],'back_zh':row['zh'],'pass':True,'issues':[]}]} if mode=='audit' else {'lines':[{'id':row['id'],'th':'ข้อความที่ถูกต้อง'}]}
        return data,{'mode':mode,'cache_key':'unit-fixture','usage':{}}
    monkeypatch.setattr(cw,'ai',ai)
    return calls


def issue(row,resolved=False):
    return {'id':'translation-test','kind':'meaning','quote':row['zh'],'reason':'泰文漏了当前中文的意思','suggestion':'不要采用这个中文改写','origin':'translation','resolved':resolved,'resolution':'用户已核对并保留原表述' if resolved else ''}


def make_failed(state,resolved=False):
    row=state['copy']['lines'][0];row['translation_check']=False;row['issues'].append(issue(row,resolved));intake.write(state)
    return row


def test_one_changed_passed_line_is_only_target_with_legacy_basis(setup):
    state=draft_state(setup);old=copy.deepcopy(state['copy']);new=copy.deepcopy(old);new['lines'][0]['zh']='人工新句'
    result=cw.save(state['id'],state['product_id'],1,new)
    assert result['stale_lines']==1 and result['translate_target_ids']==[old['lines'][0]['id']]
    assert result['translation_pending_lines']==0
    assert intake.read(state['id'])['copy']['lines'][1]==old['lines'][1]


def test_unknown_legacy_basis_never_promotes_old_translation(setup):
    state=draft_state(setup);state['copy']['lines'][0]['translated_basis']='0'*64;intake.write(state)
    result=cw.view(state);assert result['stale_lines']==1 and result['translate_target_count']==1


def test_legacy_history_must_match_actual_row_not_only_global_token(setup):
    state=draft_state(setup);old=copy.deepcopy(state['copy']);new=copy.deepcopy(old);new['lines'][0]['zh']='修改句';cw.save(state['id'],state['product_id'],1,new)
    state=intake.read(state['id']);result=cw.view(state)
    assert result['lines'][0]['translation_stale'] and not result['lines'][1]['translation_stale']
    assert state['copy']['lines'][1].get('translation_basis_version') is None


def test_speaker_and_rules_only_change_referencing_lines(setup):
    state=draft_state(setup);draft=copy.deepcopy(state['copy']);draft['speakers'][draft['lines'][0]['speaker_id']]['role']='新角色'
    result=cw.save(state['id'],state['product_id'],1,draft)
    assert result['translate_target_ids']==[draft['lines'][0]['id']]
    state=draft_state(setup);previous=copy.deepcopy(state['copy']);draft=copy.deepcopy(previous)
    draft['rules']=[{'source':draft['lines'][0]['zh'],'replacement':'只适用这一句'}];cw.persist(state,draft)
    assert cw.view(state)['translate_target_ids']==[draft['lines'][0]['id']]


def test_acknowledged_chinese_does_not_pass_wrong_thai(setup):
    state=draft_state(setup);row=make_failed(state,resolved=True);result=cw.view(state)
    assert result['source_pending_issues']==0 and result['translation_pending_lines']==1
    assert result['translate_target_count']==1 and not result['can_classify']
    assert result['lines'][0]['meaning_decisions'][0]['resolution']=='用户已核对并保留原表述'


@pytest.mark.parametrize('action',['apply','remember','acknowledge'])
def test_translation_issue_buttons_cannot_rewrite_or_bypass_chinese(setup,action):
    state=draft_state(setup);row=make_failed(state);before=copy.deepcopy(state['copy'])
    with pytest.raises(service.DomainError,match='泰文质量问题'):
        cw.resolve(state['id'],state['product_id'],1,row['id'],row['issues'][-1]['id'],action)
    assert intake.read(state['id'])['copy']==before


def test_only_selected_changed_line_retranslated_and_other_row_unchanged(setup,monkeypatch):
    state=draft_state(setup);draft=copy.deepcopy(state['copy']);draft['lines'][0]['zh']='人工中文新句';cw.save(state['id'],state['product_id'],1,draft)
    before=copy.deepcopy(intake.read(state['id'])['copy']);calls=provider(monkeypatch)
    after=run(state,ids=[before['lines'][0]['id']]);result=cw.view(after)
    assert [mode for mode,p in calls]==['translate','audit']
    assert all(p['contract_version']==3 and [r['id'] for r in p['lines']]==[before['lines'][0]['id']] for mode,p in calls)
    assert after['copy']['lines'][1]==before['lines'][1]
    assert after['copy']['lines'][0]['zh']==before['lines'][0]['zh']
    assert result['translate_target_count']==0 and result['can_classify']


def test_semantic_repair_preserves_chinese_decisions_and_audits_new_thai(setup,monkeypatch):
    state=draft_state(setup);row=make_failed(state,resolved=True);before=copy.deepcopy(state['copy'])
    def first_audit_fails(mode,p,count):
        if count==1:return {'lines':[{'id':row['id'],'back_zh':'漏译','pass':False,'issues':[{'kind':'meaning','quote':row['zh'],'reason':'泰文漏译当前中文含义','suggestion':''}]}]}
    calls=provider(monkeypatch,first_audit_fails)
    after=run(state,'repair_translation',[row['id']]);new=after['copy']['lines'][0]
    assert [mode for mode,p in calls]==['audit','repair_translation','audit']
    assert calls[2][1]['lines'][0]['th']==new['th'] and new['translation_check']
    assert new['meaning_decisions'][0]['issue_id']=='translation-test'
    for key in ('original','zh','speaker_id','start','end','source_ids'):assert new[key]==before['lines'][0][key]
    assert after['copy']['lines'][1]==before['lines'][1]
    assert after['copy']['rules']==before['rules'] and after['copy']['speakers']==before['speakers']


def test_fresh_old_quality_warning_is_rechecked_before_rewriting(setup,monkeypatch):
    state=draft_state(setup);row=make_failed(state,resolved=True);old_th=row['th'];calls=provider(monkeypatch)
    after=run(state,'repair_translation',[row['id']])
    assert [mode for mode,p in calls]==['audit']
    assert after['copy']['lines'][0]['th']==old_th
    assert after['copy']['lines'][0]['translation_check'] is True
    assert cw.view(after)['translate_target_count']==0


def test_initial_audit_failure_gets_at_most_two_repairs_and_never_passes(setup,monkeypatch):
    state=draft_state(setup,False);target=state['copy']['lines'][0];before=copy.deepcopy(state['copy'])
    def reject(mode,p,count):
        if mode=='audit':return {'lines':[{'id':target['id'],'back_zh':'含义仍有偏差','pass':False,'issues':[{'kind':'meaning','quote':target['zh'],'reason':'泰文漏译','suggestion':'改中文不会修好泰文'}]}]}
    calls=provider(monkeypatch,reject);after=run(state,ids=[target['id']]);new=after['copy']['lines'][0]
    assert [mode for mode,p in calls]==['translate','audit','repair_translation','audit','repair_translation','audit']
    assert after['copy_operation']['status']=='failed' and new['translation_check'] is False
    assert new['issues'][-1]['suggestion']=='' and new['zh']==target['zh']
    assert after['copy']['lines'][1]==before['lines'][1] and not cw.view(after)['can_classify']


def test_successful_sentence_checkpoint_is_not_repeated_after_next_service_failure(setup,monkeypatch):
    state=draft_state(setup,False);ids=[row['id'] for row in state['copy']['lines']]
    def fail(mode,p,count):
        if p['lines'][0]['id']==ids[1]:raise service.DomainError('翻译服务 HTTP 503')
    calls=provider(monkeypatch,fail);after=run(state);first=copy.deepcopy(after['copy']['lines'][0])
    assert first['translation_check'] is True and after['copy_operation']['status']=='failed'
    retry=provider(monkeypatch);final=run(after)
    assert [mode for mode,p in retry]==['translate','audit'] and all(p['lines'][0]['id']==ids[1] for mode,p in retry)
    assert final['copy']['lines'][0]==first and final['copy_operation']['status']=='completed'


def test_translation_survives_audit_service_failure_without_regeneration(setup,monkeypatch):
    state=draft_state(setup,False);target=state['copy']['lines'][0]['id']
    def fail(mode,p,count):
        if mode=='audit':raise service.DomainError('翻译服务 HTTP 503')
    provider(monkeypatch,fail);after=run(state,ids=[target]);pending=after['copy']['lines'][0]
    assert pending['th'] and pending['translation_check'] is False
    retry=provider(monkeypatch);final=run(after,ids=[target])
    assert [mode for mode,p in retry]==['audit'] and final['copy']['lines'][0]['translation_check']


def test_revision_race_never_overwrites_user_chinese(setup,monkeypatch):
    state=draft_state(setup,False);target=state['copy']['lines'][0]['id']
    def race(mode,p,count):
        fresh=intake.read(state['id']);fresh['copy']['revision']+=1;fresh['copy']['lines'][0]['zh']='并发人工版本';intake.write(fresh)
    provider(monkeypatch,race);after=run(state,ids=[target])
    assert after['copy']['lines'][0]['zh']=='并发人工版本' and not after['copy']['lines'][0]['th']
    assert after['copy_operation']['status']=='failed'


def test_interrupted_completion_clears_failed_marker_without_ai(setup,monkeypatch):
    state=draft_state(setup);state['copy_operation']={'status':'failed','mode':'translate','failed_stage':'audit'};intake.write(state)
    monkeypatch.setattr(cw.threading,'Thread',lambda *a,**k:pytest.fail('No work means no thread'))
    result=cw.begin(state['id'],state['product_id'],1,'translate')
    assert result['operation']['status']=='completed' and result['translate_target_count']==0


@pytest.mark.parametrize('broken_stage',['translate','audit'])
def test_single_format_repair_is_bounded_and_preserves_source(setup,monkeypatch,broken_stage):
    state=draft_state(setup,False);row=state['copy']['lines'][0];before=copy.deepcopy(state['copy']);failed=[]
    def malformed(mode,p,count):
        if mode==broken_stage and not failed:
            failed.append(True);return {'lines':[{'id':'wrong-row','th':'ข้อความ'}]}
    calls=provider(monkeypatch,malformed);after=run(state,ids=[row['id']])
    expected=['translate','repair_translation','audit'] if broken_stage=='translate' else ['translate','audit','audit']
    assert [mode for mode,p in calls]==expected
    assert calls[1 if broken_stage=='translate' else 2][1]['format_repair']['attempt']==1
    assert after['copy_operation']['status']=='completed'
    assert after['copy']['lines'][0]['zh']==row['zh'] and after['copy']['lines'][1]==before['lines'][1]


def test_repeated_invalid_format_stops_without_committing_wrong_rows(setup,monkeypatch):
    state=draft_state(setup,False);before=copy.deepcopy(state['copy'])
    calls=provider(monkeypatch,lambda *args:{'lines':[{'id':'wrong-row','th':'ข้อความ'}]})
    after=run(state,ids=[before['lines'][0]['id']])
    assert [mode for mode,p in calls]==['translate','repair_translation']
    assert after['copy']==before and after['copy_operation']['status']=='failed'


def test_service_error_does_not_trigger_format_or_semantic_retry(setup,monkeypatch):
    state=draft_state(setup,False);before=copy.deepcopy(state['copy'])
    def fail(*args):raise service.DomainError('HTTP 503')
    calls=provider(monkeypatch,fail);after=run(state,ids=[before['lines'][0]['id']])
    assert len(calls)==1 and after['copy']==before


def test_bad_base_then_repair_service_failure_resumes_only_exact_repair(setup,monkeypatch):
    state=draft_state(setup,False);row=state['copy']['lines'][0];requests=[]
    def cached_provider(identifier,mode,payload):
        requests.append((mode,copy.deepcopy(payload)))
        key=cw.digest({'version':cw.AI_CACHE_VERSION,'mode':mode,'payload':payload})
        directory=intake.folder(identifier)/'copy-ai';directory.mkdir(exist_ok=True)
        if mode=='repair_translation' and len(requests)==2:raise service.DomainError('HTTP 503')
        data={'lines':[{'id':'wrong-row','th':'ข้อความ'}]} if mode=='translate' else {'lines':[{'id':row['id'],'th':'ข้อความที่ถูกต้อง'}]} if mode=='repair_translation' else {'lines':[{'id':row['id'],'back_zh':row['zh'],'pass':True,'issues':[]}]}
        service.atomic_json(directory/(key+'.output.json'),{'data':data,'model':'offline'})
        return data,{'mode':mode,'cache_key':key,'usage':{}}
    monkeypatch.setattr(cw,'ai',cached_provider);after=run(state,ids=[row['id']])
    assert after['copy_operation']['status']=='failed' and len(requests)==2
    after=run(after,ids=[row['id']])
    assert [m for m,p in requests]==['translate','repair_translation','repair_translation','audit']
    assert requests[1][1]==requests[2][1] and after['copy_operation']['status']=='completed'


def test_cached_format_repair_reused_and_other_context_rejected(setup,monkeypatch):
    state=draft_state(setup,False);row=state['copy']['lines'][0];requests=[]
    def cached_provider(identifier,mode,payload):
        requests.append((mode,copy.deepcopy(payload)))
        key=cw.digest({'version':cw.AI_CACHE_VERSION,'mode':mode,'payload':payload})
        directory=intake.folder(identifier)/'copy-ai';directory.mkdir(exist_ok=True)
        if mode=='audit':raise service.DomainError('HTTP 503')
        data={'lines':[{'id':'wrong-row','th':'ข้อความ'}]} if mode=='translate' else {'lines':[{'id':row['id'],'th':'ข้อความที่ถูกต้อง'}]}
        service.atomic_json(directory/(key+'.output.json'),{'data':data,'model':'offline'})
        return data,{'mode':mode,'cache_key':key,'usage':{}}
    monkeypatch.setattr(cw,'ai',cached_provider);run(state,ids=[row['id']])
    # Recreate pre-checkpoint crash: exact base invalid + successful repair remain.
    intake.write(state);calls=provider(monkeypatch);after=run(state,ids=[row['id']])
    assert [m for m,p in calls]==['audit'] and after['copy_operation']['status']=='completed'
    # Chinese/context differs: neither previous translation nor repair is reused.
    state['copy']['lines'][0]['zh']='全新的人工中文';intake.write(state)
    calls=provider(monkeypatch);after=run(state,ids=[row['id']])
    assert [m for m,p in calls]==['translate','audit']
