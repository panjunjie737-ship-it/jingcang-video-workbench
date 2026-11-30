import copy
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from workbench import packaging_render as p, service, voiced_render, finishing, master_render, batch_render_worker
from test_master_render import case as render_case

FF=Path(r'F:\视频素材\素材库引擎\tools\ffmpeg\bin\ffmpeg.exe')


def execute(root, args):
    result=subprocess.run([str(x) for x in args],cwd=root,capture_output=True,timeout=60)
    assert result.returncode==0,result.stderr.decode('utf-8',errors='replace')
    return result.stdout


def config(root):
    from workbench.finishing_packaging import LAYOUT, TEXTS
    image=root/'packaging-image-1.png'
    execute(root,[FF,'-v','error','-y','-f','lavfi','-i','color=c=blue:s=100x160','-frames:v','1','-threads','1','-update','1',image])
    font=voiced_render.thai_font();shutil.copyfile(font['path'],root/'ThaiFont.ttf')
    value={'enabled':True,'texts':list(TEXTS),'resolved':copy.deepcopy(LAYOUT)|{'start':1.2,'end':2.07},
           'images':[{'file':image.name,'sha256':service.file_hash(image),'width':100,'height':160}]}
    return value,font


def test_transparent_layer_has_exact_thai_and_avoids_platform_regions(tmp_path):
    value,font=config(tmp_path)
    result=p.make_layer(tmp_path,value,font,FF,lambda args:execute(tmp_path,args))
    rgba=execute(tmp_path,[FF,'-v','error','-i',result,'-f','rawvideo','-pix_fmt','rgba','-'])
    assert len(rgba)==720*1280*4
    opaque=[i for i,a in enumerate(rgba[3::4]) if a>10]
    assert opaque
    xs=[i%720 for i in opaque];ys=[i//720 for i in opaque]
    assert min(xs)>=30 and max(xs)<600
    assert min(ys)>=170 and max(ys)<=1010
    assert b'\x00'*1 == rgba[3:4]
    assert r'ซื้อ 2 ขวด\Nถูกกว่าเดิม' in (tmp_path/'packaging.ass').read_text(encoding='utf-8')


def test_changed_product_source_rejected(tmp_path):
    value,font=config(tmp_path)
    (tmp_path/value['images'][0]['file']).write_bytes(b'changed')
    with pytest.raises(service.DomainError,match='变化'):
        p.make_layer(tmp_path,value,font,FF,lambda args:execute(tmp_path,args))


def test_actual_worker_includes_packaging_and_preserves_plot_before_intro(render_case,monkeypatch):
    c=render_case
    package,font=config(c.audio)
    from workbench.finishing_packaging import TEXTS
    finish={'signature':'f'*64,'style':dict(finishing.DEFAULT_STYLE,margin_v=480),'bgm':dict(finishing.DEFAULT_BGM),
            'captions':[{'slot_id':s['id'],'start':s['start_sample']/32000,'end':s['end_sample']/32000,'text':s['th']} for s in c.plan['slots']],
            'packaging':package,'binding':{},'warnings':[]}
    c.plan['finishing']=finish
    real_freeze=finishing.freeze
    def freeze(root,value,slots):
        # This fixture already contains a validated frozen package, isolate worker behavior.
        value=copy.deepcopy(value);package=value.pop('packaging')
        frozen,hashes=real_freeze(root,value,slots)
        for item in package['images']:
            shutil.copyfile(c.audio/item['file'],root/item['file']);hashes[item['file']]=item['sha256']
        frozen['packaging']=package
        service.atomic_json(root/'finishing.json',frozen);hashes['finishing.json']=service.file_hash(root/'finishing.json')
        return frozen,hashes
    monkeypatch.setattr(finishing,'freeze',freeze)
    master_render.start('p','product',c.signature)
    out=master_render.folder('p',c.signature[:32]);batch_render_worker.main(out/'request.json')
    state=master_render.get('p','product');assert state['status']=='ready'
    video=out/state['outputs'][0]['name']
    def pixel(t):
        return execute(out,[FF,'-v','error','-ss',str(t),'-i',video,'-vf','crop=2:2:90:900','-frames:v','1','-f','rawvideo','-pix_fmt','rgb24','-'])[:3]
    before,after=pixel(.3),pixel(1.5)
    assert before[1]>before[2]+40  # Original green plot, no product layer.
    assert after[2]>after[0]+80   # The frozen blue product image appears at intro.
    assert abs(state['outputs'][0]['audio_duration']-2.07)<1/32000
    with zipfile.ZipFile(out/'master-video.zip') as z:
        assert {'packaging.ass','packaging-overlay.png','packaging-image-1.png'}<=set(z.namelist())
        assert z.read('voiceover.wav')==(c.audio/'voiceover.wav').read_bytes()
