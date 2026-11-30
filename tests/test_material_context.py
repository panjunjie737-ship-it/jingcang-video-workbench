import json
import pytest
from test_workbench import context
from test_material_evaluation import sample
from workbench import service, db

@pytest.fixture
def source(context,sample):
    base,r=sample
    original=context[1]['source_roots'][0]
    from pathlib import Path
    p=Path(original)/'original.mp4';p.write_bytes(b'0123456789-video')
    info={'source_path':str(p),'source_id':service.file_hash(p),'clip_sha256':service.file_hash(base/'clip.mp4')}
    service.atomic_json(base/'provenance.json',{'run_id':r['run_id'],'samples':{'s1':info}})
    return p,info

def url(context):return f'/api/products/{context[3]}/evaluation/context/s1?run_id=pilot1'

def test_context_range_and_source_hash_binding_preserve_reviews(context,sample,source):
    client=context[0];base,_=sample
    before={p.name:p.read_bytes() for p in base.iterdir() if p.is_file()}
    assets=db.rows('SELECT * FROM assets')
    response=client.get(url(context));assert response.status_code==200
    d=response.json();assert d['clip_start']==0 and d['clip_end']==3 and d['context_start']==0 and d['context_end']==5
    assert str(source[0]) not in response.text and 'source_path' not in response.text
    video=client.get(d['video_url'],headers={'Range':'bytes=2-5'})
    assert video.status_code==206 and video.content==b'2345'
    assert {p.name:p.read_bytes() for p in base.iterdir() if p.is_file()}==before
    assert db.rows('SELECT * FROM assets')==assets
    source[0].write_bytes(b'other-source')
    assert client.get(d['video_url']).status_code==409

def test_wrong_batch_missing_source_or_changed_clip(context,sample,source):
    client=context[0];base,r=sample
    assert client.get(url(context).replace('pilot1','old')).status_code==409
    assert client.get(url(context).replace('/s1?','/other?')).status_code==404
    (base/'clip.mp4').write_bytes(b'changed')
    assert client.get(url(context)).status_code==409
    (base/'clip.mp4').write_bytes(b'isolated-video')
    source[0].unlink()
    response=client.get(url(context));assert response.status_code==404
    assert str(source[0]) not in response.text

def test_source_root_and_product_isolation(context,sample,source):
    client=context[0];base,r=sample
    original,info=source
    outside=base/'outside.mp4';outside.write_bytes(original.read_bytes())
    service.atomic_json(base/'provenance.json',{'run_id':'pilot1','samples':{'s1':info|{'source_path':str(outside)}}})
    assert client.get(url(context)).status_code==403
    other=service.create_product('other',service.template(),context[2])
    assert client.get(url(context).replace(context[3],other)).status_code in (404,409)
    with db.transaction() as conn:conn.execute("UPDATE users SET role='viewer' WHERE id=?",(context[2],))
    assert client.get(url(context)).status_code==403

@pytest.mark.parametrize('start,end',[(3,2),(-1,2),(0,float('nan')),(0,float('inf'))])
def test_invalid_source_times_fail_closed(context,sample,source,start,end):
    base,r=sample;r['samples'][0].update(start=start,end=end)
    (base/'report.json').write_text(json.dumps(r),encoding='utf-8')
    assert context[0].get(url(context)).status_code==409

def test_cut_points_are_bound_to_clip_bytes_and_do_not_write_reviews(context,sample,source):
    base,r=sample;r['samples'][0].update(start=10,end=13)
    service.atomic_json(base/'report.json',r)
    visual={'run_id':'visual1','samples':{'s1':{'state':'checked','sha256':source[1]['clip_sha256'],
            'cut_suspects':[{'time':1.2,'detector':'adaptive'},{'time':2.1,'detector':'hsv'}]}}}
    service.atomic_json(base/'visual/report.json',visual)
    before={str(p):p.read_bytes() for p in base.rglob('*.json')}
    d=context[0].get(url(context)).json()
    assert d['cut_points']==[{'relative_time':1.2,'source_time':11.2},{'relative_time':2.1,'source_time':12.1}]
    assert d['cut_evidence_status']=='available'
    assert {str(p):p.read_bytes() for p in base.rglob('*.json')}==before
    visual['samples']['s1']['sha256']='0'*64
    service.atomic_json(base/'visual/report.json',visual)
    d=context[0].get(url(context)).json()
    assert d['cut_points']==[] and d['cut_evidence_status']=='unavailable'
    assert d['read_only'] is True

@pytest.mark.parametrize('bad',[None,'broken',{'samples':[]},{'samples':{'s1':[]}}])
def test_missing_or_broken_cut_report_keeps_source_preview_available(context,sample,source,bad):
    base,_=sample
    if bad is not None:service.atomic_json(base/'visual/report.json',bad)
    response=context[0].get(url(context))
    assert response.status_code==200
    assert response.json()['cut_points']==[]

def test_invalid_duplicate_cut_offsets_never_seek_outside_sample(context,sample,source):
    base,_=sample
    (base/'visual').mkdir(exist_ok=True)
    (base/'visual/report.json').write_text(json.dumps({'samples':{'s1':{'state':'checked','sha256':source[1]['clip_sha256'],
        'cut_suspects':[{'time':1},{'time':1},{'time':0},{'time':3},{'time':-1},{'time':float('nan')},
                        {'time':float('inf')},{'time':'1.5'},{'time':True},None,{}, {'time':2}]}}}),encoding='utf-8')
    d=context[0].get(url(context)).json()
    assert d['cut_points']==[{'relative_time':1,'source_time':1},{'relative_time':2,'source_time':2}]
