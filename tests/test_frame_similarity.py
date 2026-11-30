import copy
from test_workbench import context
from test_batch_plans import setup
from workbench import frame_similarity as f,batch_plans as b,visual_match,service,db,material_plan

def frame(code='123456789abcdef0',color=80,contrast=40):return {'phash':code,'color':[color]*48,'contrast':contrast}

def test_ordered_distinct_frame_support_and_blank_guard():
    a=frame();other=frame('edcba9876543210f')
    assert f.near([a,a,a],[a,a,other])
    assert not f.near([a,a,a],[a,other,other])
    assert not f.near([a,a,a],[frame(contrast=0)]*3)
    assert not f.near([a,a,a],[frame(color=150)]*3)
    assert not f.near([a],[a,a,a])

def index_every_slot(context,body):
    plan=material_plan.get(body['request_id'],body['product_id']);rows={a['id']:a for a in db.rows('SELECT * FROM assets')};entries={}
    for i,s in enumerate(plan['slots']):
        for key in s['asset_ids']:
            entries[key]={'sha256':rows[key]['sha256'],'similarity_method':f.METHOD,'frame_hashes':[frame(color=i*35)]*3}
    path=visual_match.directory(context[3])/'index.json';path.parent.mkdir(parents=True,exist_ok=True);service.atomic_json(path,{'assets':entries})
    return path,entries

def test_cross_file_reencodes_do_not_inflate_variants(context,monkeypatch):
    body,opts=setup(context,monkeypatch);path,entries=index_every_slot(context,body)
    opts.update(max_source_share=1,avoid_adjacent_source=False)
    result=b.generate(body['request_id'],body['product_id'],opts,context[2])
    # 4 source files per slot, all visually alike: permutations cannot produce 12 different videos.
    assert result['actual_count']==1 and result['visual_fingerprinted_candidates']==24
    assert not result['stale']
    first=next(iter(entries));entries[first]['frame_hashes'][0]['color']=[5]*48
    service.atomic_json(path,{'assets':entries})
    assert b.get(body['request_id'],body['product_id'],result['id'])['stale']

def test_same_visual_not_reused_inside_one_variant(context,monkeypatch):
    body,opts=setup(context,monkeypatch);path,entries=index_every_slot(context,body)
    for key in entries:entries[key]['frame_hashes']=[frame()]*3
    service.atomic_json(path,{'assets':entries})
    result=b.generate(body['request_id'],body['product_id'],opts,context[2]);assert result['actual_count']==0

def test_stale_content_hash_not_fingerprinted(context,monkeypatch):
    body,opts=setup(context,monkeypatch);path,entries=index_every_slot(context,body)
    for value in entries.values():value['sha256']='old-content'
    service.atomic_json(path,{'assets':entries})
    result=b.generate(body['request_id'],body['product_id'],opts,context[2]);assert result['visual_fingerprinted_candidates']==0
    assert any('没有有效画面指纹' in w for w in result['warnings'])
