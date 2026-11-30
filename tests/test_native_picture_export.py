"""Native editable drafts must match saved picture choices and keep review pending."""
import copy
import json
from pathlib import Path
import pytest
from test_native_framework_export import case, module, start
from workbench import master_alignment, master_picture, service

@pytest.fixture
def chosen(case, monkeypatch):
    base=case.base
    base.update(stale=False,audio={'ready':True},master_structure={'stale':False})
    monkeypatch.setattr(master_alignment.master_workspace,'get',lambda *a:base)
    monkeypatch.setattr(master_alignment.master_structure,'enrich',lambda i,p,b:b)
    asset=case.root/'replacement.mp4'
    # Byte-valid local video fixture. Identity is distinct even if colors match.
    asset.write_bytes(case.source.read_bytes())
    key='1'*32
    snapshot={'id':key,'product_id':'materials','path':str(asset),'sha256':service.file_hash(asset),
              'status':'approved','quality':'ok','revision':1,'actual_duration':2}
    record={'schema':1,'production_id':'p','product_id':'product','revision':1,
       'bindings':{'document_digest':'a'*64,'audio_signature':'b'*64,'master_signature':'d'*64},
       'slots':[{'id':'S001','clips':[{'kind':'asset','asset_id':key,'asset_sha256':snapshot['sha256'],'start':.25,'end':1.5}]}],
       'assets':{key:snapshot},'group_media':[],'actor':'fixture-only','updated':1}
    record['signature']=master_picture.digest(record)
    service.atomic_json(master_picture.path('p'),record)
    clip={'kind':'asset','asset_id':key,'asset_sha256':snapshot['sha256'],'asset_status':'approved',
          'pending_review':False,'source_start':.25,'source_end':1.5,'start_sample':0,'end_sample':40000,'playback_rate':1}
    view={'saved':True,'stale':False,'available':True,'signature':record['signature'],'revision':1,'group_media':[],
          'assigned_slots':['S001'],'usage_check':{'checks':[],'all_compatible':False,'content_approved':False},
          'slots':[{'id':'S001','status':'assigned','applied':True,'stale':False,'segments':[clip]},
                   {'id':'S002','status':'unassigned','applied':False,'stale':False,'segments':[]}]}
    monkeypatch.setattr(master_picture,'get',lambda *a:copy.deepcopy(view))
    monkeypatch.setattr(service,'data_path',lambda p:Path(p))
    case.picture=view;case.asset=asset;case.asset_id=key;case.picture_record=record
    return case

def test_saved_picture_is_in_draft_without_changing_voice_or_claiming_approval(chosen):
    result=start(chosen)
    assert result['status']=='ready'
    assert result['picture_review_required'] is True and result['content_approved'] is False
    draft=Path(result['draft_path'])
    plan=json.loads((draft/'plan.json').read_text(encoding='utf8'))
    assert plan['schema_version']==2
    assert plan['video_segments'][0]['source_id']==chosen.asset_id
    assert plan['video_segments'][0]['source_start_us']==250000
    assert plan['video_segments'][0]['source_end_us']==1500000
    assert plan['video_segments'][0]['target_end_us']==1250000
    assert plan['video_segments'][1]['source_id']=='original'
    assert [r['target_start_us'] for r in plan['audio_rows']]==[250000,1500000]
    content=json.loads((draft/'draft_content.json').read_text(encoding='utf8'))
    video=next(t for t in content['tracks'] if t['type']=='video')['segments']
    assert [s['speed'] for s in video]==[1,.8]
    assert len({s['material_id'] for s in video})==2
    assert '待' in (draft.parent/'README.txt').read_text(encoding='utf8')

@pytest.mark.parametrize('change,reason',[
    (lambda c:c.picture.update(stale=True),'过期'),
    (lambda c:c.picture['slots'][0]['segments'][0].update(kind='gap'),'缺口'),
    (lambda c:c.picture['slots'][0]['segments'][0].update(end_sample=39999),'覆盖'),
    (lambda c:c.picture['slots'][0]['segments'][0].update(playback_rate=.8),'原速'),
    (lambda c:c.picture['slots'][0]['segments'][0].update(pending_review=True),'审核'),
    (lambda c:c.picture.update(group_media=[{'group_id':'G001'}]),'结构'),
    (lambda c:c.picture['usage_check'].update(checks=[{'allowed':False,'code':'action_mismatch','reason':'动作不符'}]),'用途'),
    (lambda c:c.asset.write_bytes(b'changed'),'变化'),
    (lambda c:c.applied['slots'][0].update(auditioned=False),'试听'),
])
def test_unsafe_picture_or_unconfirmed_voice_blocks_before_output(chosen,change,reason):
    change(chosen)
    info=chosen.module.get('p','product')
    assert info['status']=='blocked'
    assert reason in ' '.join(info['readiness']['blocking_reasons'])
    assert not (chosen.root/'native-framework-exports').exists()

def test_picture_change_invalidates_export_signature(chosen):
    info=chosen.module.get('p','product')
    assert info['readiness']['can_export']
    chosen.picture['slots'][0]['segments'][0].update(source_start=.5,source_end=1.75)
    assert chosen.module.get('p','product')['render_signature']!=info['render_signature']
