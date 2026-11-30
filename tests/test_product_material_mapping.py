from datetime import datetime, timezone
import pytest
import httpx
from test_workbench import context, asset_fixture, PASSWORD
from test_framework_integration import payload, node_projection
from test_product_browser import source
from workbench import db, service, frameworks


def body(context):
    return dict(source_product_id='recProduct', material_product_id=context[3],
                expected_material_revision=1, mapping_confirmed=True,
                evidence='人工核对产品归属；多个框架共用')


@pytest.fixture
def fresh_source(source,monkeypatch):
    source[0].update(is_demo=False, stale=False, source_updated_at=datetime.now(timezone.utc).isoformat())
    def handle(request):
        source[1].append(str(request.url))
        metadata={key:source[0][key] for key in ['protocol_version','source_system','source_kind','source_updated_at','stale','is_demo']}
        identifier=request.url.path.rsplit('/',1)[1]
        return httpx.Response(200,json=metadata|{'product':next(p for p in source[0]['items'] if p['product_id']==identifier)})
    monkeypatch.setattr(frameworks,'_client',lambda:httpx.Client(transport=httpx.MockTransport(handle)))
    return source


def test_product_mapping_without_framework_is_idempotent_and_preserves_business(context, fresh_source):
    client=context[0]
    asset_fixture(context)
    tables=['products','assets','jobs','review_events','sources','framework_links']
    before={t:db.rows('SELECT * FROM '+t) for t in tables}
    response=client.post('/api/integrations/product-material',json=body(context))
    assert response.status_code==200, response.text
    assert response.json()['mapping']['selection_version']==0
    assert client.post('/api/integrations/product-material',json=body(context)).status_code==200
    assert len(db.rows('SELECT * FROM framework_mappings'))==1
    assert client.get('/api/browser/products/recProduct').json()['product']['material']['id']==context[3]
    assert client.get('/api/browser/products/recOtherProduct').json()['product']['material'] is None
    assert {t:db.rows('SELECT * FROM '+t) for t in tables}==before
    assert not any('/frameworks/' in call for call in fresh_source[1])


@pytest.mark.parametrize('change,status',[(dict(mapping_confirmed=False),422),
    (dict(expected_material_revision=9),409),(dict(evidence='  '),422)])
def test_mapping_requires_explicit_current_identity(context,fresh_source,change,status):
    assert context[0].post('/api/integrations/product-material',json=body(context)|change).status_code==status
    assert db.rows('SELECT * FROM framework_mappings')==[]


def test_mapping_cannot_overwrite_or_change_framework_selection(context,fresh_source):
    client=context[0]
    assert client.post('/api/integrations/product-material',json=body(context)).status_code==200
    with db.transaction() as c:
        c.execute('UPDATE framework_mappings SET selection_version=7')
    assert client.post('/api/integrations/product-material',json=body(context)).json()['mapping']['selection_version']==7
    other=service.create_product('另一产品',service.template(),context[2])
    assert client.post('/api/integrations/product-material',json=body(context)|{'material_product_id':other}).status_code==409


def test_mapping_blocks_stale_demo_and_viewer(context,fresh_source):
    client=context[0]
    fresh_source[0]['is_demo']=True
    assert client.post('/api/integrations/product-material',json=body(context)).status_code==409
    fresh_source[0]['is_demo']=False
    fresh_source[0]['source_updated_at']='2020-01-01T00:00:00Z'
    assert client.post('/api/integrations/product-material',json=body(context)).status_code==409
    client.post('/api/users',json={'name':'viewer','password':PASSWORD,'role':'viewer'})
    client.post('/api/login',json={'name':'viewer','password':PASSWORD})
    assert client.post('/api/integrations/product-material',json=body(context)).status_code==403
