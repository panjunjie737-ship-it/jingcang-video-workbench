import json
from types import SimpleNamespace
import pytest
from test_workbench import context
from test_material_evaluation import sample
from workbench import material_evaluation as e, service, db

def payload(context, **kw):return SimpleNamespace(run_id='pilot1',revision=e.get(context[3])['revision'],sample_ids=['s1'],action='approve',**kw)

def test_batch_review_archive_restore_keeps_history(context,sample):
 body=payload(context);v=e.batch(context[3],body,context[2]);assert v['samples'][0]['human']['decision']=='usable'
 old=body;body=payload(context);body.action='delete';v=e.batch(context[3],body,context[2]);assert v['samples'][0]['deleted']
 assert v['samples'][0]['human']['decision']=='usable'
 with pytest.raises(service.DomainError):e.batch(context[3],old,context[2])
 body=payload(context);body.action='restore';v=e.batch(context[3],body,context[2]);assert not v['samples'][0]['deleted']
 assert (sample[0]/'clip.mp4').exists();assert not db.rows('SELECT * FROM assets')

def test_bad_batch_is_atomic(context,sample):
 b=payload(context);b.sample_ids=['s1','foreign']
 with pytest.raises(service.DomainError):e.batch(context[3],b,context[2])
 assert e.get(context[3])['reviewed']==0

def test_calibration_not_fake_accuracy_and_invalidates(context,sample):
 from workbench import material_admission as a
 e.batch(context[3],payload(context),context[2]);r=a.calibrate(context[3],payload(context),context[2])
 assert r['reviewed']==1 and r['auto_approval'] is False
 assert r['classes'][0]['validation_count']<30
 assert not a.status(context[3])['calibration']['stale']
 b=payload(context);b.action='delete';e.batch(context[3],b,context[2]);assert a.status(context[3])['calibration']['stale']

def test_admission_only_approved_idempotent_and_media_checked(context,sample,monkeypatch):
 from workbench import material_admission as a
 from workbench.material_plan import asset_view
 raw=service.settings()['data']/'raw.mp4';raw.write_bytes(b'original')
 s=sample[1]['samples'][0];s['source_id']=service.file_hash(raw)
 (sample[0]/'report.json').write_text(json.dumps(sample[1]),encoding='utf-8')
 service.atomic_json(sample[0]/'provenance.json',{'run_id':'pilot1','samples':{'s1':{'source_path':str(raw),'source_id':s['source_id'],'source_name':'raw.mp4','clip_sha256':service.file_hash(sample[0]/'clip.mp4')}}})
 monkeypatch.setattr(a,'validate_video',lambda p,expected:expected)
 with pytest.raises(service.DomainError):a.admit(context[3],payload(context),context[2])
 e.batch(context[3],payload(context),context[2]);before=e.get(context[3])['revision']
 r=a.admit(context[3],payload(context),context[2]);assert r['admitted']==1
 assets=db.rows('SELECT * FROM assets');assert len(assets)==1 and assets[0]['status']=='approved' and asset_view(assets[0])['eligible']
 assert e.get(context[3])['revision']==before
 assert a.admit(context[3],payload(context),context[2])['existing']==1
 assert len(db.rows('SELECT * FROM assets'))==1
 with pytest.raises(service.DomainError):
  b=payload(context);b.action='delete';e.batch(context[3],b,context[2])
 # Retain original, snapshot and review provenance; do not permit stale edits to an admitted sample.
 with pytest.raises(service.DomainError):e.batch(context[3],payload(context),context[2])
 assert raw.read_bytes()==b'original'
 # The very asset created by admission must be reusable by a saved framework.
 from test_material_plan import setup as plan_setup,payload as plan_payload
 _,url,q=plan_setup(context,monkeypatch)
 plan=context[0].get(url,params=q).json();selection=plan_payload(plan)
 selection['slots'][0]['asset_ids']=[assets[0]['id']]
 saved=context[0].put(url,params=q,json=selection)
 assert saved.status_code==200,saved.text
 loaded=context[0].get(url,params=q).json()
 assert loaded['slots'][0]['asset_ids']==[assets[0]['id']] and loaded['summary']['with_eligible']==1
 with pytest.raises(service.DomainError,match='引用'):a.archive(context[3],[{'id':assets[0]['id'],'revision':1}],False,context[2])

def test_batch_http_permissions(context,sample):
 c=context[0];url=f'/api/products/{context[3]}/evaluation/batch'
 body={'run_id':'pilot1','revision':0,'sample_ids':['s1'],'action':'approve'}
 assert c.post(url,json=body).status_code==200
 assert c.post(url,json=body).status_code==409
 with db.transaction() as conn:conn.execute("UPDATE users SET role='viewer' WHERE id=?",(context[2],))
 assert c.post(url,json=body|{'revision':1}).status_code==403

def test_formal_archive_restore_and_references(context):
 from test_workbench import asset_fixture
 from workbench import material_admission as a
 asset=asset_fixture(context,status='approved');items=[{'id':asset['id'],'revision':asset['revision']}]
 a.archive(context[3],items,False,context[2]);row=db.rows('SELECT * FROM assets')[0]
 assert row['quality']=='archived' and row['status']=='rejected'
 assert context[0].get('/api/assets',params={'product_id':context[3],'status':'all'}).json()['total']==0
 assert context[0].get('/api/assets',params={'product_id':context[3],'status':'trash'}).json()['total']==1
 a.archive(context[3],[{'id':row['id'],'revision':row['revision']}],True,context[2]);row=db.rows('SELECT * FROM assets')[0]
 assert row['status']=='approved' and row['quality']=='ok'
 p=service.settings()['data']/'framework-production'/'test'/'material-plan.json';p.parent.mkdir(parents=True);p.write_text(json.dumps({'asset_ids':[row['id']]}))
 with pytest.raises(service.DomainError,match='引用'):a.archive(context[3],[{'id':row['id'],'revision':row['revision']}],False,context[2])
 assert service.data_path(row['path']).is_file()
