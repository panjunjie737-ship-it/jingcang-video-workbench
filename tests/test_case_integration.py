import json
from types import SimpleNamespace
from test_workbench import context
from test_material_evaluation import sample
from workbench import material_admission as a, material_evaluation as e, material_visual as v, service, db

def test_calibration_carries_cases_and_preserves_reviews(context,sample,monkeypatch):
    p=context[3]
    e.batch(p,SimpleNamespace(run_id='pilot1',revision=0,sample_ids=['s1'],action='approve'),context[2])
    labels=(sample[0]/'labels.json').read_bytes();assets=db.rows('SELECT * FROM assets')
    result=a.calibrate(p,SimpleNamespace(run_id='pilot1',revision=1),context[2])
    assert result['casebook']['summary']['usable']==1
    assert result['casebook']['cases'][0]['category_label']==sample[1]['samples'][0]['category']
    assert (sample[0]/'labels.json').read_bytes()==labels and db.rows('SELECT * FROM assets')==assets
    assert not a.status(p)['calibration']['stale']

def test_visual_changes_invalidate_casebook(context,sample,monkeypatch):
    state={'report':None}
    monkeypatch.setattr(v,'status',lambda p:state)
    p=context[3];a.calibrate(p,SimpleNamespace(run_id='pilot1',revision=0),context[2])
    assert not a.status(p)['calibration']['stale']
    state['report']={'run_id':'visual2','stale':False,'samples':{}}
    assert a.status(p)['calibration']['stale']
