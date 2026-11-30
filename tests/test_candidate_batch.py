import copy
import importlib
import importlib.util
import json
import pytest
from test_candidate_audio import env, review_context, formal_bytes
from test_alignment_review import _body
from workbench import alignment_review, candidate_audio, master_audio, production, service

def module():
    assert importlib.util.find_spec('workbench.candidate_batch'), '批量候选模块尚未实现'
    return importlib.import_module('workbench.candidate_batch')

def request(e):
    return {'plan_id':e['body']['plan_id'], 'document_digest':e['body']['document_digest'],
            'items':[{'slot_id':'S003','candidate_id':e['candidate']['candidate_id'],'revision':1}]}

def prepare(e, monkeypatch):
    m=module()
    monkeypatch.setattr(master_audio,'_detect',lambda *a:([],False))
    # Real PCM rendering, external video encoding isolated in orchestration tests.
    monkeypatch.setattr(m,'_video',lambda source, audio, target, row:target.write_bytes(b'test-video'))
    monkeypatch.setattr(m,'_source_video',lambda *a:e['provider_file'])
    return m

def test_batch_is_explicit_cached_and_never_adopts(env,monkeypatch):
    m=prepare(env,monkeypatch); before=formal_bytes(env)
    assert m.get(env['id'],env['product'])['job'] is None
    job=m.start(env['id'],env['product'],request(env),'human',background=False)
    assert job['status']=='complete' and job['items'][0]['status']=='gap'
    assert job['items'][0]['row']['voice_speed']==1.5
    assert job['items'][0]['row']['picture_speed']==.8
    assert job['items'][0]['row']['speech_overrun_seconds']>0
    assert formal_bytes(env)==before and len(env['calls'])==1
    again=m.start(env['id'],env['product'],request(env),'human',background=False)
    assert again['id']==job['id'] and len(env['calls'])==1

def test_failed_rows_resume_without_repeating_success(env,monkeypatch):
    m=prepare(env,monkeypatch)
    second=alignment_review.save_candidate(env['id'],env['product'],'S002',_body(env),'human')['candidate']
    body=request(env);body['items'].insert(0,{'slot_id':'S002','candidate_id':second['candidate_id'],'revision':1})
    generate=candidate_audio.generate
    def fail(i,p,s,b,a):
        if s=='S003':raise service.DomainError('服务暂时不可用',503)
        return generate(i,p,s,b,a)
    monkeypatch.setattr(candidate_audio,'generate',fail)
    first=m.start(env['id'],env['product'],body,'human',background=False)
    assert [x['status'] for x in first['items']]==['gap','failed']
    monkeypatch.setattr(candidate_audio,'generate',generate)
    second=m.start(env['id'],env['product'],body,'human',background=False)
    assert all(x['status']=='gap' for x in second['items']) and len(env['calls'])==2

def test_stale_duplicate_and_overlong_selection_is_rejected_before_tts(env,monkeypatch):
    m=prepare(env,monkeypatch)
    for body in [request(env)|{'plan_id':'0'*64},request(env)|{'items':request(env)['items']*2}, request(env)|{'items':[]}]:
        with pytest.raises(service.DomainError):m.start(env['id'],env['product'],body,'human',background=False)
    assert not env['calls']

def test_anchored_preview_keeps_action_before_dialogue(env,monkeypatch):
    m=prepare(env,monkeypatch);env['wav'](1)
    env['plan']['slots'][2]['source_start']=1
    service.atomic_json(env['root']/'master-alignment-plan.json',env['plan'])
    c=alignment_review.save_candidate(env['id'],env['product'],'S003',_body(env,revision=1),'human')['candidate']
    body=request(env);body['items'][0].update(candidate_id=c['candidate_id'],revision=2)
    result=m.start(env['id'],env['product'],body,'human',background=False)['items'][0]
    assert result['status']=='ready' and result['row']['leading_padding_seconds']==5
    assert result['row']['speech_source_start']==6 and result['row']['voice_speed']==1

def test_audition_never_implies_human_approval_and_gap_cannot_pass(env,monkeypatch):
    m=prepare(env,monkeypatch)
    job=m.start(env['id'],env['product'],request(env),'human',background=False)
    with pytest.raises(service.DomainError):m.decide(env['id'],env['product'],job['id'],'S003','approve','human')
    env['wav'](1)
    # A revised candidate has a new binding; original cached version is preserved.
    c=alignment_review.save_candidate(env['id'],env['product'],'S003',_body(env,revision=1,notes='new'),'human')['candidate']
    body=request(env);body['items'][0].update(candidate_id=c['candidate_id'],revision=2)
    job=m.start(env['id'],env['product'],body,'human',background=False)
    with pytest.raises(service.DomainError):m.decide(env['id'],env['product'],job['id'],'S003','approve','human')
    m.decide(env['id'],env['product'],job['id'],'S003','audition','human')
    result=m.decide(env['id'],env['product'],job['id'],'S003','approve','human')
    assert result['items'][0]['approved'] and formal_bytes(env)['state.json']==(env['root']/'state.json').read_bytes()

def test_stale_artifacts_and_changed_candidates_are_rejected(env,monkeypatch):
    m=prepare(env,monkeypatch)
    job=m.start(env['id'],env['product'],request(env),'human',background=False)
    assert m.artifact(env['id'],env['product'],job['id'],'S003','preview.mp4').is_file()
    alignment_review.save_candidate(env['id'],env['product'],'S003',_body(env,revision=1,notes='changed'),'human')
    with pytest.raises(service.DomainError):m.artifact(env['id'],env['product'],job['id'],'S003','preview.mp4')
    with pytest.raises(service.DomainError):m.artifact(env['id'],'wrong',job['id'],'S003','preview.mp4')

def test_restart_preserves_completed_rows_and_marks_running_interrupted(env,monkeypatch):
    m=prepare(env,monkeypatch);job=m.start(env['id'],env['product'],request(env),'human',background=False)
    path=m._folder(env['id'],job['id'])/'job.json';value=json.loads(path.read_text(encoding='utf-8'))
    value['status']='running';service.atomic_json(path,value)
    m.recover()
    restored=m.get(env['id'],env['product'])['job']
    assert restored['status']=='interrupted' and restored['items'][0]['status']=='gap'

def test_rejected_audition_is_explicitly_excluded_from_bulk_approval(env,monkeypatch):
    m=prepare(env,monkeypatch);env['wav'](1)
    job=m.start(env['id'],env['product'],request(env),'human',background=False)
    m.decide(env['id'],env['product'],job['id'],'S003','audition','human')
    result=m.decide(env['id'],env['product'],job['id'],'S003','reject','human')
    assert result['items'][0]['rejected'] is True and not result['items'][0]['approved']


def test_video_ignores_subsample_float_residue_and_formats_real_gaps(monkeypatch,tmp_path):
    m=module();calls=[]
    monkeypatch.setattr(master_audio,'_run',lambda args,**kw:calls.append(args))
    row={'duration':7.000000000000003,'covered_duration':7.,'picture_speed':.8,'source_start':1.,'source_end':6.6}
    m._video(tmp_path/'source',tmp_path/'audio',tmp_path/'out',row)
    assert 'tpad' not in calls[0][calls[0].index('-vf')+1]
    row['duration']=7.01
    m._video(tmp_path/'source',tmp_path/'audio',tmp_path/'out',row)
    assert 'stop_duration=0.010000' in calls[1][calls[1].index('-vf')+1]


@pytest.mark.parametrize('tail,expected',[(b'\x00\x00'*29,29),(b'\x01\x00'+b'\x00\x00'*28,0),(b'\x00\x00'*33,0)])
def test_only_submillisecond_exact_silence_can_be_trimmed(tmp_path,tail,expected):
    m=module();path=tmp_path/'audio.wav';body=b'\x01\x10'*1000+tail
    master_audio._write_wav(path,body)
    assert m._trim_silent_tail(path,1000)==expected
    assert master_audio._pcm(path)==(body[:-expected*2] if expected else body)


def test_batch_measures_trimmed_tail_before_alignment(env,monkeypatch):
    m=prepare(env,monkeypatch);before=formal_bytes(env)
    def render(source,target,spans,speed,work):
        master_audio._write_wav(target,b'\x01\x10'*80000+b'\x00\x00'*29)
        return [],80029
    monkeypatch.setattr(master_audio,'_render',render)
    row=m.start(env['id'],env['product'],request(env),'human',background=False)['items'][0]
    assert row['status']=='ready' and row['row']['gap_seconds']==0
    assert row['row']['preview_samples']==80000 and row['row']['silent_tail_trim_samples']==29
    assert row['row']['voice_speed']==1.5 and row['row']['picture_speed']==.8
    assert formal_bytes(env)==before
