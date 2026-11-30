"""Synthetic, isolated contracts. Fixture observations are not production review."""
import copy
import json
from types import SimpleNamespace

import pytest
from workbench import master_batches as m, picture_usage, voiced_batches, service


@pytest.fixture
def case(tmp_path,monkeypatch):
    binding={'production_id':'p','product_id':'product','material_product_id':'a'*32,
             'framework_id':'framework','document_digest':'b'*64,
             'reference':{'intake_id':'c'*32,'sha256':'d'*64,'duration':10.0},
             'audio_signature':'e'*64,'master_signature':'f'*64}
    observed={'status':'observed','method':'manual_video_review','evidence':'Synthetic isolated test only; not actual review'}
    owned={};candidates=[];choices=[[],[],[]];spans=[]
    for i in range(1,7):
        key=f'{i:032x}';sha=f'{i:064x}';source=f'{i+10:064x}'
        owned[key]=dict(id=key,sha256=sha,source_id=source,source_name=str(i),product_id='a'*32,
            actual_duration=2.0,status='approved',quality='ok',start=0.,end=2.,revision=1,category='clean',path='fixture.mp4')
        choices[1 if i<=3 else 2].append(key)
        candidates.append(dict(kind='asset',asset_id=key,asset_sha256=sha,product_id='a'*32,source_id=source,
            start=0.,end=2.,purpose='cleaning_action',object='toilet',action='rinse',observation=observed))
    slots=[];master_slots=[];pool_slots=[]
    for i in range(1,4):
        key=f'S{i:03d}';a=(i-1)*32000;b=i*32000
        slots.append(dict(id=key,start=a/32000,end=b/32000,start_sample=a,end_sample=b,speaker='A',zh='示例',th='สวัสดีค่ะ'))
        master_slots.append(dict(id=key,mode='locked' if i==1 else 'replaceable',confirmed=True))
        pool_slots.append(dict(id=key,speaker='A',zh='示例',th='สวัสดีค่ะ',category='clean',asset_ids=choices[i-1],ranges={},observation=None))
        span=dict(reference_start=float(i-1),reference_end=float(i),target_start_sample=a,target_end_sample=b,
            purpose='locked_drama' if i==1 else 'cleaning_action',object=None if i==1 else 'toilet',action=None if i==1 else 'rinse',observation=observed)
        spans.append(dict(id=key,reference_start=float(i-1),reference_end=float(i),target_start_sample=a,target_end_sample=b,subspans=[span]))
    usage_record={'schema':1,'binding':binding,'slots':spans,'candidates':candidates}
    usage_record['signature']=picture_usage.digest(usage_record)
    usage=picture_usage.validate(usage_record,'p','product',binding)|{'context':binding}
    assert usage['status']=='ready',usage
    fixed=dict(slot_id='S001',kind='reference',group_id='G001',source_start=0.,source_end=1.,
               start_sample=0,end_sample=32000,start_frame=0,end_frame=30)
    compiled=dict(total_samples=96000,frames=90,sample_rate=32000,slots=slots,
                  segments=[fixed],can_render_review=True,blocking_reasons=[],pending_assets=[],warnings=[])
    master=dict(name='fixture',audio_signature='e'*64,master_audio={'ready':True,'signature':'f'*64},
        policy={'saved':True,'stale':False},slots=master_slots,reference=binding['reference'],
        picture_plan={'signature':'1'*64},master_structure={'picture_groups':[{'id':'G001','slot_ids':['S001']}]})
    plan=dict(revision=1,framework_digest='b'*64,material={'id':'a'*32},slots=pool_slots)
    def ctx(*args):
        ready,eligible=m._readiness(master,compiled,plan,owned,choices,usage)
        return master,compiled,{},'2'*64,plan,owned,eligible,[],usage,ready
    monkeypatch.setattr(m,'context',ctx)
    monkeypatch.setattr(m.frame_similarity,'snapshot',lambda *args:({},'3'*64))
    monkeypatch.setattr(m.material_plan,'usable_range',lambda slot,a:{'start':0.,'end':2.,'duration':2.})
    monkeypatch.setattr(voiced_batches,'asset_unchanged',lambda a,b:bool(a) and a['sha256']==b['sha256'] and a['status']==b['status'])
    monkeypatch.setattr(voiced_batches,'folder',lambda _:tmp_path)
    monkeypatch.setattr(m.production,'read',lambda *args:{'saved':True})
    body=dict(revision=1,count=2,seed=2,minimum_clip_seconds=1,minimum_difference=.4,max_source_share=.4,
        avoid_adjacent_source=True,audio_signature='e'*64,master_signature='f'*64,picture_signature='1'*64,finishing_signature=None)
    return SimpleNamespace(master=master,plan=compiled,pool=plan,owned=owned,choices=choices,usage=usage,body=body,root=tmp_path,fixed=fixed,ctx=ctx)


def test_complete_axis_fixed_story_and_both_whole_film_denominators(case):
    result=voiced_batches.generate('p','product',case.body,'fixture')
    assert result['kind']=='master_bound' and result['actual_count']==2 and result['render_ready']
    assert result['audio_duration']==3 and result['total_samples']==96000
    assert result['minimum_difference_actual']==pytest.approx(2/3)
    assert result['minimum_frame_difference_actual']==pytest.approx(2/3)
    assert result['fixed_frames']==30
    for variant in result['variants']:
        assert variant['segments'][0]==case.fixed
        assert variant['segments'][-1]['end_sample']==96000
        assert variant['frames']==90
    raw=json.loads((case.root/(result['id']+'.json')).read_text(encoding='utf-8'))
    assert not m.get('p','product',raw)['stale']
    assert voiced_batches.listing('p','product')['items'][0]['method']=='master-bound-v1'


@pytest.mark.parametrize('key',['audio_signature','master_signature','picture_signature','finishing_signature'])
def test_every_binding_rejects_race_before_writes(case,key):
    with pytest.raises(service.DomainError,match='版本已变化'):
        m.generate('p','product',case.body|{key:'9'*64},'fixture')
    assert not list(case.root.glob('*.json'))


def test_explicit_null_cannot_fall_back_to_old_axis(case):
    with pytest.raises(service.DomainError,match='完整母版绑定'):
        voiced_batches.generate('p','product',case.body|{'master_signature':None},'fixture')


def test_missing_evidence_pending_assets_and_review_modes_block(case):
    case.usage.update(status='missing',reason='尚未建立本框架镜头用途证据')
    for a in case.owned.values():a['status']='pending'
    case.master['slots'][1]['confirmed']=False
    ready=case.ctx()[-1]
    assert ready['blocked'] and ready['usage_status']=='missing'
    assert '尚未确认' in ready['reason'] and '审核通过' in ready['reason'] and '用途证据' in ready['reason']
    with pytest.raises(service.DomainError,match='用途证据'):
        m.generate('p','product',case.body,'fixture')
    assert not list(case.root.glob('*.json'))


def test_fixed_story_cannot_be_excluded_from_frame_difference(case):
    fixed=dict(case.fixed,end_frame=240)
    a=[fixed,dict(kind='asset',asset_id='a',start_frame=240,end_frame=270),dict(kind='asset',asset_id='b',start_frame=270,end_frame=300)]
    b=[fixed,dict(kind='asset',asset_id='c',start_frame=240,end_frame=270),dict(kind='asset',asset_id='d',start_frame=270,end_frame=300)]
    equivalent={k:{k} for k in ('a','b','c','d',m._identity(fixed))}
    shot,weighted=m.diversity(a,b,equivalent)
    assert shot==pytest.approx(2/3) and weighted==pytest.approx(.2)
    assert min(shot,weighted)<.4


def test_single_locked_original_drama_is_preserved_without_group(case):
    case.master['master_structure']['picture_groups']=[]
    case.fixed.pop('group_id')
    assert not case.ctx()[-1]['blocked']
    assert m.generate('p','product',case.body,'fixture')['actual_count']==2
    # Locking a slot never permits a different original trim or injected asset.
    case.fixed.update(source_start=.1,source_end=1.1)
    assert case.ctx()[-1]['blocked']
    assert '保留画面用途未通过' in case.ctx()[-1]['reason']


def test_not_enough_diversity_is_partial_not_duplicate_or_threshold_reduction(case):
    case.choices[1][:]=case.choices[1][:1];case.choices[2][:]=case.choices[2][:1]
    value=m.generate('p','product',case.body,'fixture')
    assert value['actual_count']==1 and value['requested_count']==2
    assert value['options']['minimum_difference']==.4 and value['search_limited']
    assert value['minimum_difference_actual'] is None


def test_axis_assignment_and_scope_do_not_mutate_master(case):
    before=copy.deepcopy(case.master)
    m.generate('p','product',case.body,'fixture')
    assert case.master==before


def test_history_stales_on_finishing_or_record_tamper(case):
    value=m.generate('p','product',case.body,'fixture')
    raw=json.loads((case.root/(value['id']+'.json')).read_text(encoding='utf-8'))
    raw['variants'][0]['segments'][0]['end_sample']=1
    assert m.get('p','product',raw)['stale']
    raw=json.loads((case.root/(value['id']+'.json')).read_text(encoding='utf-8'))
    case.plan['finishing']={'signature':'8'*64}
    assert m.get('p','product',raw)['stale']


def test_partial_frame_boundaries_preserve_samples_and_reject_subspan_conflict(case):
    slot=dict(id='S002',start_sample=32001,end_sample=64001,start_frame=31,end_frame=61)
    asset=case.owned[case.choices[1][0]]
    allocated=[dict(asset_id=asset['id'],start=0.,frames=30,available_frames=60)]
    checks=picture_usage.checker(case.usage)
    # Target leaves the observed slot by one sample; it must not be silently clamped.
    assert m._segments(slot,allocated,case.owned,checks,case.usage['context']) is None
