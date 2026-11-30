import json
from types import SimpleNamespace
from test_workbench import context
from test_material_evaluation import sample
from workbench import material_admission as a,material_case_features as f,material_evaluation as e,db


def test_calibration_attaches_diagnostic_without_changing_human_data(context,sample,monkeypatch):
    p=context[3];r=sample[1];r['samples'][0]['source_id']='src1'
    (sample[0]/'report.json').write_text(json.dumps(r),encoding='utf8')
    e.batch(p,SimpleNamespace(run_id='pilot1',revision=0,sample_ids=['s1'],action='approve'),context[2])
    labels=(sample[0]/'labels.json').read_bytes();assets=db.rows('SELECT * FROM assets')
    monkeypatch.setattr(a,'visual_evidence',lambda p:{'run_id':'v','stale':False,'samples':{'s1':{'state':'checked','predicted_category':r['samples'][0]['category']}}})
    monkeypatch.setattr(f,'current_evidence',lambda p,v:{'status':'ready','vectors':{'s1':[1.,0.]},'duplicate_pairs':[],'sample_sources':{'s1':'src1'}})
    result=a.calibrate(p,SimpleNamespace(run_id='pilot1',revision=1),context[2])
    diagnostic=result['casebook']['local_comparison']
    assert diagnostic['status']=='ready' and diagnostic['metrics']['unsupported']==1
    assert not diagnostic['auto_approval']
    assert (sample[0]/'labels.json').read_bytes()==labels and db.rows('SELECT * FROM assets')==assets


def test_missing_features_do_not_fake_success_or_block_casebook(context,sample,monkeypatch):
    monkeypatch.setattr(f,'current_evidence',lambda p,v:{'status':'unavailable','reason':'缓存不可用'})
    result=a.calibrate(context[3],SimpleNamespace(run_id='pilot1',revision=0),context[2])
    assert result['casebook']['local_comparison']['status']=='unavailable'
    assert result['casebook']['cases']==[] and not result['auto_approval']


def test_source_mismatch_is_not_independent_result(context,sample,monkeypatch):
    monkeypatch.setattr(f,'current_evidence',lambda p,v:{'status':'ready','vectors':{'s1':[1.,0.]},'duplicate_pairs':[],'sample_sources':{'s1':'another-source'}})
    result=a.calibrate(context[3],SimpleNamespace(run_id='pilot1',revision=0),context[2])
    assert result['casebook']['local_comparison']['status']=='unavailable'
