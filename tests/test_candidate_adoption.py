import copy
import json
import pytest
from test_master_alignment_lifecycle import lifecycle, _confirm_all
from workbench import (candidate_batch as batch,candidate_adoption as adopt,alignment_review as review,
    master_alignment as alignment, master_audio, production, audio_timeline, material_plan,
    minimax_audio, service)

@pytest.fixture
def ready(lifecycle,monkeypatch):
    e=lifecycle;i,p=e['id'],e['product'];plan=_confirm_all(e)
    candidate=review.save_candidate(i,p,'S003',{'plan_id':plan['plan_id'],'document_digest':plan['document_digest'],
        'revision':0,'zh':'中文3','th':'ไทย3 ค่ะ','notes':'candidate'},'human')['candidate']
    source=e['root']/'provider.wav';master_audio._write_wav(source,b'\x01\x10'*16000)
    monkeypatch.setattr(minimax_audio,'configured',lambda:True)
    monkeypatch.setattr(minimax_audio,'cache_scope',lambda:'account')
    monkeypatch.setattr(minimax_audio,'preview',lambda *a:{'id':'c'*64,'cached':False,'usage_characters':10})
    monkeypatch.setattr(minimax_audio,'preview_file',lambda *a:source)
    monkeypatch.setattr(master_audio,'_detect',lambda *a:([],False))
    monkeypatch.setattr(batch,'_video',lambda s,a,t,r:t.write_bytes(b'video'))
    monkeypatch.setattr(batch,'_source_video',lambda *a:source)
    body={'plan_id':plan['plan_id'],'document_digest':plan['document_digest'],
        'items':[{'slot_id':'S003','candidate_id':candidate['candidate_id'],'revision':1}]}
    job=batch.start(i,p,body,'human',background=False)
    batch.decide(i,p,job['id'],'S003','audition','human')
    batch.decide(i,p,job['id'],'S003','approve','human')
    e.update(job=job,plan=plan)
    return e

def test_adoption_updates_one_private_document_audio_and_plan_then_undo_redo(ready):
    e=ready;i,p=e['id'],e['product']
    assert hasattr(adopt,'apply'),'候选采用事务尚未实现'
    before={n:(e['root']/n).read_bytes() if (e['root']/n).exists() else None for n in adopt.NAMES}
    old_state,old_root,old_project,old_sig=audio_timeline.load(i,p)
    result=adopt.apply(i,p,e['job']['id'],['S003'],'human')
    state,root,project,sig=audio_timeline.load(i,p)
    assert state['document']['segments'][2]['script_th']=='ไทย3 ค่ะ' and sig!=old_sig
    assert state['saved']==old_state['saved'] and state['candidate_variant']['base_document_digest']==material_plan.fingerprint(old_state['document'])
    for index in (0,1,3):
        assert state['document']['segments'][index]==old_state['document']['segments'][index]
        assert project['slots'][index]['voice_sha256']==old_project['slots'][index]['voice_sha256']
    plan=alignment.status(i,p)['plan'];assert plan['source_signature']==sig and plan['summary']['confirmed']==4
    row=plan['slots'][2]
    assert row.get('audition_binding') == alignment._hash({k:row[k] for k in ('preview_id','preview_sha256','voice_speed','picture_speed','audio_offset_seconds','candidate_ids')})
    assert alignment.artifact(i,p,plan['plan_id']).is_file()
    after={n:(e['root']/n).read_bytes() if (e['root']/n).exists() else None for n in adopt.NAMES}
    adopt.restore(i,p,result['operation_id'],'undo','human')
    assert {n:(e['root']/n).read_bytes() if (e['root']/n).exists() else None for n in adopt.NAMES}==before
    adopt.restore(i,p,result['operation_id'],'redo','human')
    assert {n:(e['root']/n).read_bytes() if (e['root']/n).exists() else None for n in adopt.NAMES}==after
    # Complete formal application still uses the normal full-master gate.
    alignment.apply(i,p,plan['plan_id'],'human')
    assert audio_timeline.load(i,p)[2]['slots'][2]['th']=='ไทย3 ค่ะ'


def test_legacy_review_proof_is_readonly_and_rejects_changed_parameters(ready):
    e=ready;i,p=e['id'],e['product']
    adopt.apply(i,p,e['job']['id'],['S003'],'human')
    plan=alignment.status(i,p)['plan']; row=copy.deepcopy(plan['slots'][2])
    row.pop('audition_binding',None)
    before=adopt._hashes(i)
    doc=production.read(i,p)['document']['segments'][2]
    evidence=adopt.legacy_review_evidence(i,p,row,plan['reference'],doc['script_zh'],doc['script_th'])
    assert evidence['slot_id']=='S003' and evidence['job_id']==e['job']['id']
    assert adopt._hashes(i)==before
    for patch in ({'voice_speed':1.49},{'source_end':99},{'preview_sha256':'f'*64}):
        with pytest.raises(service.DomainError):
            adopt.legacy_review_evidence(i,p,row|patch,plan['reference'],doc['script_zh'],doc['script_th'])
    with pytest.raises(service.DomainError):
        adopt.legacy_review_evidence(i,p,row,plan['reference'],doc['script_zh'],'changed translation')
    job=batch._read(i,p,e['job']['id']);job['items'][0]['approved']=False;batch._save(job)
    with pytest.raises(service.DomainError):
        adopt.legacy_review_evidence(i,p,row,plan['reference'],doc['script_zh'],doc['script_th'])


def test_legacy_review_rejects_corrupt_adoption_snapshot(ready):
    e=ready;i,p=e['id'],e['product']
    result=adopt.apply(i,p,e['job']['id'],['S003'],'human')
    plan=alignment.status(i,p)['plan']; row=copy.deepcopy(plan['slots'][2]);row.pop('audition_binding',None)
    path=adopt._folder(i,result['operation_id'])/'after'/alignment.PLAN_NAME
    path.write_bytes(path.read_bytes()+b' ')
    with pytest.raises(service.DomainError):
        adopt.legacy_review_evidence(i,p,row,plan['reference'],'中文3','ไทย3 ค่ะ')

def test_apply_requires_review_and_rejects_unselected_or_changed_candidates(ready):
    e=ready;i,p=e['id'],e['product'];assert hasattr(adopt,'apply')
    for ids in ([],['S001'],['S003','S003']):
        with pytest.raises(service.DomainError):adopt.apply(i,p,e['job']['id'],ids,'human')
    batch.decide(i,p,e['job']['id'],'S003','reject','human')
    with pytest.raises(service.DomainError):adopt.apply(i,p,e['job']['id'],['S003'],'human')

def test_mid_publish_failure_rolls_back_and_unrelated_edits_prevent_undo(ready,monkeypatch):
    e=ready;i,p=e['id'],e['product'];assert hasattr(adopt,'apply')
    before=adopt._hashes(i);write=service.atomic_json;failed=False
    def fail(path,value):
        nonlocal failed
        if path==e['root']/'master-policy.json' and not failed:failed=True;raise OSError('injected')
        return write(path,value)
    monkeypatch.setattr(service,'atomic_json',fail)
    with pytest.raises(OSError):adopt.apply(i,p,e['job']['id'],['S003'],'human')
    assert adopt._hashes(i)==before
    result=adopt.apply(i,p,e['job']['id'],['S003'],'human')
    state=production.read(i,p);state['name']='user edit';production.write(state)
    with pytest.raises(service.DomainError):adopt.restore(i,p,result['operation_id'],'undo','human')
    assert production.read(i,p)['name']=='user edit'

def test_private_document_validation_does_not_bypass_shared_source_changes(ready):
    e=ready;i,p=e['id'],e['product'];assert hasattr(adopt,'apply')
    actual=copy.deepcopy(production.read(i,p)['document'])
    adopt.apply(i,p,e['job']['id'],['S003'],'human')
    state=production.read(i,p)
    assert adopt.validate_document(state,actual)
    actual['segments'][0]['script_zh']='changed elsewhere'
    with pytest.raises(service.DomainError):adopt.validate_document(state,actual)


def test_adopted_private_copy_can_regenerate_without_bypassing_source_check(ready,monkeypatch):
    from workbench import framework_editor
    e=ready;i,p=e['id'],e['product']
    actual=copy.deepcopy(production.read(i,p)['document'])
    adopt.apply(i,p,e['job']['id'],['S003'],'human')
    monkeypatch.setattr(framework_editor,'exchange',lambda *a,**kw:actual)
    monkeypatch.setattr(production,'view',lambda state:state)
    class NoThread:
        def __init__(self,**kw):pass
        def start(self):pass
    monkeypatch.setattr(production.threading,'Thread',NoThread)
    state=production.read(i,p)
    result=production.start(i,p,state['voices'],state['voice_revision'])
    assert result['stage']=='generating'
    result['stage']='voice_setup';production.write(result)
    actual['segments'][0]['script_zh']='changed elsewhere'
    with pytest.raises(service.DomainError):production.start(i,p,result['voices'])


@pytest.mark.parametrize('direction',[None,'undo','redo'])
def test_committed_job_status_recovers_after_io_failure(ready,monkeypatch,direction):
    e=ready;i,p=e['id'],e['product'];save=batch._save
    if direction:
        result=adopt.apply(i,p,e['job']['id'],['S003'],'human')
        if direction=='redo':adopt.restore(i,p,result['operation_id'],'undo','human')
    def fail(job):raise OSError('injected final job save')
    monkeypatch.setattr(batch,'_save',fail)
    with pytest.raises(OSError):
        if direction:adopt.restore(i,p,result['operation_id'],direction,'human')
        else:adopt.apply(i,p,e['job']['id'],['S003'],'human')
    monkeypatch.setattr(batch,'_save',save)
    adopt.recover();batch.recover()
    job=batch._read(i,p,e['job']['id'])
    assert job['status']==('complete' if direction=='undo' else 'adopted')
    if direction!='undo':
        assert adopt.apply(i,p,e['job']['id'],['S003'],'human')['already_applied']
