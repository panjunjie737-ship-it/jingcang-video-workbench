import json
from pathlib import Path
from workbench import visual_match as v

def test_index_request_binds_managed_video_and_duration(tmp_path, monkeypatch):
    thumb=tmp_path/'thumb.jpg'; thumb.write_bytes(b't')
    video=tmp_path/'clip.mp4'; video.write_bytes(b'v')
    asset={'id':'a'*32,'sha256':'b'*64,'thumbnail':str(thumb),'path':str(video),'actual_duration':1.25}
    monkeypatch.setattr(v,'directory',lambda product:tmp_path/'index')
    monkeypatch.setattr(v,'product_profile',lambda product:{'id':'eye_mask','signature':'s','objects':{},'actions':{}})
    monkeypatch.setattr(v,'status',lambda product:{'status':'not_started'})
    queries=[]
    def rows(sql,*args):
        queries.append(sql)
        selected={key:value for key,value in asset.items() if key in sql}
        return [selected]
    monkeypatch.setattr(v.db,'rows',rows)
    monkeypatch.setattr(v.service,'data_path',lambda p:Path(p).resolve())
    monkeypatch.setattr(v.service,'settings',lambda:{'engine':tmp_path/'engine','data':tmp_path})
    class NoRun:
        def __init__(self,*args,**kwargs): pass
        def start(self): pass
    monkeypatch.setattr(v.threading,'Thread',NoRun)
    v.start('product')
    assert 'path' in queries[0] and 'actual_duration' in queries[0]
    request=json.loads((tmp_path/'index/request.json').read_text())
    assert request['assets'][0]['path']==str(video.resolve())
    assert request['assets'][0]['actual_duration']==1.25

def test_engine_uses_three_video_frames_when_plan_has_only_poster(tmp_path, monkeypatch):
    from workbench import visual_match_engine as engine
    thumb=tmp_path/'thumb.jpg'; thumb.write_bytes(b't')
    asset={'thumbnail':str(thumb),'path':str(tmp_path/'clip.mp4'),'sha256':'b'*64,'actual_duration':2}
    called=[]
    monkeypatch.setattr(engine,'material_frames',lambda a,cache:called.append(a['path']) or ['1.jpg','2.jpg','3.jpg'])
    frames,features=engine.resolve_frames(asset,thumb,{thumb.parent.parent.name:{str(thumb):([str(thumb)],'poster-feature')}},tmp_path)
    assert frames==['1.jpg','2.jpg','3.jpg'] and features is None and called==[asset['path']]

def test_engine_reuses_real_multiframe_bridge_plan(tmp_path, monkeypatch):
    from workbench import visual_match_engine as engine
    thumb=tmp_path/'thumb.jpg'; thumb.write_bytes(b't')
    asset={'thumbnail':str(thumb),'path':'clip.mp4','sha256':'b'*64,'actual_duration':2}
    monkeypatch.setattr(engine,'material_frames',lambda *args:(_ for _ in ()).throw(AssertionError('must not resample')))
    frames,features=engine.resolve_frames(asset,thumb,{thumb.parent.parent.name:{str(thumb):(['1.jpg','2.jpg','3.jpg'],'cached')}},tmp_path)
    assert frames==['1.jpg','2.jpg','3.jpg'] and features=='cached'
