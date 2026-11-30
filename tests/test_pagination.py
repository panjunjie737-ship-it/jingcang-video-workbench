from test_workbench import context, asset_fixture
from workbench import db, service


def test_hundred_item_pages_keep_all_filters(context):
    client, config, actor, product_id = context
    original = asset_fixture(context)
    category = original['category']
    other_category = service.product(product_id)['config']['categories'][1]['name']
    with db.transaction() as connection:
        connection.execute('UPDATE sources SET name=? WHERE id=?',('pagination-needle.mp4',original['source_id']))
        for index in range(1,208):
            asset = dict(original,id=f'pagination-{index:03}',start=index*3,end=index*3+3)
            if index == 205:
                asset['category'] = other_category
            elif index > 205:
                asset['status'] = 'rejected'
            columns = list(asset)
            connection.execute('INSERT INTO assets ('+','.join(columns)+') VALUES ('+','.join('?' for column in columns)+')',list(asset.values()))
    filters = {'product_id':product_id,'status':'pending','category':category,'q':'pagination-needle','limit':100}
    identifiers = []
    for offset, expected in [(0,100),(100,100),(200,5)]:
        response = client.get('/api/assets',params=dict(filters,offset=offset))
        assert response.status_code == 200
        result = response.json()
        assert result['total'] == 205
        assert len(result['items']) == expected
        assert all(item['category']==category and item['status']=='pending' and item['source_name']=='pagination-needle.mp4' for item in result['items'])
        identifiers.extend(item['id'] for item in result['items'])
    assert len(set(identifiers)) == 205
    assert client.get('/api/assets',params=dict(filters,offset=100)).json()['items'][0]['id'] == identifiers[100]
    empty = client.get('/api/assets',params=dict(filters,q='not-found')).json()
    assert empty == {'items':[],'total':0}
