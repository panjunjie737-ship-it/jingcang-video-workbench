import json
from types import SimpleNamespace
import pytest
from test_workbench import context,asset_fixture
from workbench import material_evaluation as evaluation,db,service


@pytest.fixture
def sample(context):
    base=evaluation.folder(context[3]);base.mkdir(parents=True)
    (base/'clip.mp4').write_bytes(b'isolated-video')
    (base/'thumb.jpg').write_bytes(b'isolated-image')
    category=service.product(context[3])['config']['categories'][0]['name']
    value={'schema':1,'status':'shadow','run_id':'pilot1','product_id':context[3],
        'metrics':{'clips':1},'limitations':['未校准'],
        'samples':[{'id':'s1','source_group':'source1','start':0,'end':3,'category':category,
                    'quality':'ok','confidence':.5,'video':'clip.mp4','thumbnail':'thumb.jpg'}]}
    (base/'report.json').write_text(json.dumps(value),encoding='utf-8')
    return base,value


def test_shadow_read_never_approves_assets(context,sample):
    asset_fixture(context);before=db.rows('SELECT * FROM assets')
    value=evaluation.get(context[3]);assert value['reviewed']==0 and not value['auto_approval']
    assert value['samples'][0]['human'] is None
    assert 'video' not in value['samples'][0]
    assert evaluation.media(context[3],'s1','video').read_bytes()==b'isolated-video'
    assert db.rows('SELECT * FROM assets')==before


def test_explicit_review_keeps_production_approval_separate_and_conflicts(context,sample):
    asset_fixture(context);before=db.rows('SELECT * FROM assets')
    body=SimpleNamespace(run_id='pilot1',sample_id='s1',revision=0,decision='usable',category=sample[1]['samples'][0]['category'],note='动作完整')
    value=evaluation.review(context[3],body,context[2]);assert value['reviewed']==1 and value['revision']==1
    assert value['samples'][0]['human']['review_mode']=='ai_assisted'
    assert db.rows('SELECT * FROM assets')==before
    with pytest.raises(service.DomainError,match='审核已更新'):evaluation.review(context[3],body,context[2])
    body.revision=1;body.sample_id='other'
    with pytest.raises(service.DomainError,match='不属于'):evaluation.review(context[3],body,context[2])


def test_shadow_does_not_expose_paths_or_accept_other_product(context,sample):
    base,value=sample;value['samples'][0]['video']='../secret'
    (base/'report.json').write_text(json.dumps(value),encoding='utf-8')
    with pytest.raises(service.DomainError):evaluation.media(context[3],'s1','video')
    with pytest.raises(service.DomainError):evaluation.media(context[3],'s1','other')
    other=service.create_product('另一个产品',service.template(),context[2])
    assert evaluation.get(other)['status']=='not_started'
    with pytest.raises(service.DomainError):evaluation.media(other,'s1','video')


def test_evaluation_http_contract(context,sample):
    client=context[0];url=f'/api/products/{context[3]}/evaluation'
    assert client.get(url).status_code==200
    assert client.get(url+'/media/s1?kind=video').content==b'isolated-video'
    body=dict(run_id='pilot1',sample_id='s1',revision=0,decision='usable',category=sample[1]['samples'][0]['category'],note='完整')
    assert client.post(url+'/review',json=body|{'decision':'auto_approve'}).status_code==422
    response=client.post(url+'/review',json=body)
    assert response.status_code==200 and response.json()['revision']==1
    assert client.post(url+'/review',json=body).status_code==409
    with db.transaction() as connection:
        connection.execute("UPDATE users SET role='viewer' WHERE id=?",(context[2],))
    assert client.post(url+'/review',json=body|{'revision':1}).status_code==403
