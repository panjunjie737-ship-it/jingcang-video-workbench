"""Real local FFmpeg renders, with synthetic media in isolated TEMP only."""
import copy
import json
import subprocess
import zipfile
from types import SimpleNamespace

import pytest
from test_master_render import case as render_case, FF
from test_finishing import wav
from workbench import (master_batch_render as r, master_batches, master_render,
                       voiced_batches, voiced_render, batch_render_worker, db, service, finishing)


@pytest.fixture
def case(render_case,monkeypatch,tmp_path):
    c=render_case
    c.master['picture_plan']={'signature':'e'*64,'bindings':{'material_product_id':'material'}}
    assets={};variants=[]
    for i,color in enumerate(('blue','yellow'),1):
        source=c.root/f'asset{i}.mp4'
        subprocess.run([str(FF),'-v','error','-nostdin','-y','-f','lavfi','-i',
            f'color=c={color}:s=160x240:r=30:d=1','-c:v','libx264','-preset','ultrafast',str(source)],
            check=True,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=30)
        key=str(i)*32
        assets[key]=dict(id=key,product_id='material',status='approved',quality='ok',actual_duration=1.,
                         sha256=service.file_hash(source),path=str(source))
        second=copy.deepcopy(c.plan['segments'][1])
        second.update(kind='asset',asset_id=key,asset_sha256=assets[key]['sha256'],source_start=0.,source_end=.87,pending_review=False)
        variants.append(dict(id=f'V{i:03d}',frames=63,duration=2.1,segments=[copy.deepcopy(c.plan['segments'][0]),second]))
    monkeypatch.setattr(db,'rows',lambda sql,args:[assets[args[0]]] if args[0] in assets else [])
    monkeypatch.setattr(r,'threading',SimpleNamespace(Thread=lambda **kwargs:SimpleNamespace(start=lambda:None)))
    c.root.joinpath('music.wav');wav(c.root/'music.wav',3,120)
    monkeypatch.setattr(finishing,'_music',lambda key:c.root/'music.wav')
    cues=[dict(id=f'C{i:03d}',slot_id=s['id'],start=s['start_sample']/32000,end=s['end_sample']/32000,
               text='ดูตรงนี้\nทดสอบ' if i==1 else s['th']) for i,s in enumerate(c.plan['slots'],1)]
    c.plan['finishing']={'signature':'f'*64,'captions':cues,'style':finishing.DEFAULT_STYLE,
        'bgm':finishing.DEFAULT_BGM|{'enabled':True,'asset_id':'synthetic','start':.2,'end':2.},
        'bgm_sha256':service.file_hash(c.root/'music.wav')}
    bound=master_batches.bindings(c.master,c.plan,c.signature)
    batch=dict(kind='master_bound',id='1'*32,method=master_batches.METHOD,production_id='p',product_id='product',
        stale=False,actual_count=2,variants=variants,total_samples=c.plan['total_samples'],total_frames=c.plan['frames'],
        warnings=['Synthetic isolated render; not real editorial review'],pending_assets=0,
        difference_scope='whole film including story',minimum_difference_actual=.5,minimum_frame_difference_actual=27/63,**bound)
    monkeypatch.setattr(voiced_batches,'get',lambda *args:copy.deepcopy(batch))
    service.atomic_json(voiced_batches.folder('p')/(batch['id']+'.json'),batch)
    monkeypatch.setattr(master_batches,'context',lambda *args:(c.master,c.plan,{'master_signature':'d'*64},c.signature,
        {},assets,[],[],{}, {'blocked':False,'reason':''}))
    return SimpleNamespace(c=c,batch=batch,assets=assets,out=voiced_render.folder('p',batch['id']))


def test_worker_complete_story_silence_full_audio_shared_finishing_and_project(case):
    c=case.c
    value=voiced_render.start('p','product',case.batch['id'])
    assert value['status']=='running'
    request=json.loads((case.out/'request.json').read_text(encoding='utf-8'))
    assert request['kind']=='master_batch_review' and request['total_samples']==66240
    assert request['variants'][0]['timeline'][0]==request['variants'][1]['timeline'][0]
    assert request['slots'][1]['start_sample']==38400  # Silent story tail remains.
    assert request['audio_signature']=='d'*64
    assert request['finishing']['signature']=='f'*64
    batch_render_worker.main(case.out/'request.json')
    state=voiced_render.get('p','product',case.batch['id'])
    assert state['status']=='ready' and len(state['outputs'])==2
    for item in state['outputs']:
        assert item['frames']==63 and abs(item['audio_duration']-2.07)<1/32000
    manifest=json.loads((case.out/'manifest.json').read_text(encoding='utf-8'))
    assert manifest['kind']=='master_batch_review' and not manifest['final_video']
    assert manifest['mixed_audio']['total_samples']==66240
    assert r'ดูตรงนี้\Nทดสอบ' in (case.out/'captions.ass').read_text(encoding='utf-8')
    assert (case.out/'voiceover.wav').read_bytes()==(c.audio/'voiceover.wav').read_bytes()
    assert (case.out/'mixed-audio.wav').read_bytes()!=(c.audio/'voiceover.wav').read_bytes()
    with zipfile.ZipFile(voiced_render.artifact('p','product',case.batch['id'],'voiced-videos.zip')) as z:
        assert {'production-project.json','voiceover.wav','voices/segment.wav','th.srt','zh.srt','finishing.json','captions.ass','mixed-audio.wav'}<=set(z.namelist())
        project=json.loads(z.read('production-project.json'))
        assert project['variants'][0]['timeline'][0]['group_id']=='G001'
        assert project['plan']['total_samples']==66240
        assert z.read('voices/segment.wav')==(c.audio/'segment.wav').read_bytes()
    # Resume uses the immutable frozen plan and media cache, not the old axis.
    old=[o['sha256'] for o in state['outputs']]
    (case.out/'voiced-videos.zip').unlink()
    voiced_render.start('p','product',case.batch['id']);batch_render_worker.main(case.out/'request.json')
    recovered=voiced_render.get('p','product',case.batch['id'])
    assert recovered['status']=='ready' and recovered['cache_hits']==3
    assert [o['sha256'] for o in recovered['outputs']]==old


def test_gap_or_old_axis_rejected_before_freezing(case):
    case.batch['variants'][0]['segments'][1]['start_sample']+=1
    with pytest.raises(service.DomainError,match='时轴不连续'):
        voiced_render.start('p','product',case.batch['id'])
    assert not case.out.exists()


def test_changed_finishing_binding_and_stale_gate_prevent_export(case):
    case.c.plan['finishing']['signature']='9'*64
    with pytest.raises(service.DomainError,match='绑定已变化'):
        voiced_render.start('p','product',case.batch['id'])
    assert not case.out.exists()


def test_worker_checks_frozen_finishing_and_narration_hashes(case):
    voiced_render.start('p','product',case.batch['id'])
    (case.out/'finishing.json').write_text('{}',encoding='utf-8')
    with pytest.raises(RuntimeError,match='changed'):
        batch_render_worker.main(case.out/'request.json')
    assert voiced_render.get('p','product',case.batch['id'])['status']!='ready'
