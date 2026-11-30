import copy
import json
import shutil

import pytest

from workbench import finishing as f, finishing_packaging as p, packaging_render, service
from test_finishing import case, body, FF
from test_finishing_packaging import enabled, image
from test_packaging_render import config, execute


def product_png():
    # White background, pale spray head joined to a blue body and enclosed
    # pure-white label. Near-white exterior nozzle pixels must not be erased.
    w, h = 40, 60
    raw = bytearray(b'\xff\xff\xff\xff' * w*h)
    for y in range(5, 52):
        for x in range(12, 28):
            color = b'\xfa\xfb\xfc\xff' if y < 18 else b'\x18\x70\xc0\xff'
            raw[(y*w+x)*4:(y*w+x+1)*4] = color
    for y in range(28, 35):
        for x in range(16, 24):
            raw[(y*w+x)*4:(y*w+x+1)*4] = b'\xff\xff\xff\xff'
    return p._png_bytes(w, h, raw), bytes(raw)


def test_cutout_retains_spray_head_label_and_original_pixels(case,monkeypatch):
    # Test the RGB/alpha storage contract independently of model accuracy on a
    # 40px synthetic drawing. Actual 1200px product images are visual integration
    # evidence in cutout-proof, rather than a fabricated precision assertion.
    import numpy as np
    from types import SimpleNamespace
    class MaskSession:
        def get_inputs(self): return [SimpleNamespace(name='pixels')]
        def run(self, _, inputs):
            pixels=inputs['pixels'][0]
            ys,xs=np.where(np.min(pixels,axis=0)<.495)
            mask=np.zeros((1024,1024),dtype=np.float32)
            mask[ys.min():ys.max()+1,xs.min():xs.max()+1]=1
            return [mask[None,None]]
    monkeypatch.setattr(p,'_cutout_session',lambda:MaskSession())
    content, raw = product_png()
    uploaded = p.image_upload('p', 'product', 'white-product.png', content)
    assert uploaded['cutout']['status'] == 'ready'
    assert p.image_artifact('p', 'product', uploaded['id']).read_bytes() == content
    target = p.image_artifact('p', 'product', uploaded['id'], 'cutout')
    decoded = f._execute([FF, '-v', 'error', '-i', target, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'])
    left,top,width,height=uploaded['cutout']['crop']
    def pixel(x,y):
        start=((y-top)*width+x-left)*4
        return decoded[start:start+4]
    assert pixel(20,10) == b'\xfa\xfb\xfc\xff'  # Pale nozzle interior survives.
    assert pixel(20,31) == b'\xff\xff\xff\xff'  # White label survives.
    for row in range(height):
        for col in range(width):
            offset=(row*width+col)*4; original=((row+top)*40+col+left)*4
            assert decoded[offset:offset+3] == raw[original:original+3]  # No RGB synthesis.
    metadata = json.loads((target.parent/'cutout.json').read_text(encoding='utf-8'))
    assert metadata['source_sha256'] == uploaded['sha256'] and metadata['removed_pixels'] > 0
    first = target.stat().st_mtime_ns
    assert p.image_cutout('p', 'product', uploaded['id'])['cutout']['sha256'] == uploaded['cutout']['sha256']
    assert target.stat().st_mtime_ns == first  # Hash-validated cache reuse.


def test_cutout_real_alpha_and_existing_transparency_untouched():
    raw = bytearray(b'\xff\xff\xff\xff'*400)
    for y in range(4, 16):
        for x in range(4, 16):
            raw[(y*20+x)*4:(y*20+x+1)*4] = b'\x00\x50\x90\xff'
    # Concave product silhouette produces genuine transparent pixels after crop.
    raw[(4*20+4)*4:(4*20+5)*4] = b'\xff\xff\xff\xff'
    result,w,h,crop,removed = p._remove_white(bytes(raw),20,20)
    assert 0 in result[3::4] and 255 in result[3::4]
    translucent = bytearray(raw); translucent[3] = 123
    assert p._remove_white(bytes(translucent),20,20) == (bytes(translucent),20,20,[0,0,20,20],0)


def test_missing_model_reports_review_without_broken_fallback(case,monkeypatch):
    def missing(): raise service.DomainError('本机抠图模型尚未安装',409)
    monkeypatch.setattr(p,'_cutout_session',missing)
    uploaded=p.image_upload('p','product','product.png',product_png()[0])
    assert uploaded['cutout']['status']=='needs_review'
    assert '未安装' in uploaded['cutout']['reason']
    assert p.image_artifact('p','product',uploaded['id']).read_bytes()==product_png()[0]
    assert not (p.image_artifact('p','product',uploaded['id']).parent/'cutout.png').exists()


def test_old_algorithm_cache_is_not_silently_reused(case):
    uploaded=p.image_upload('p','product','product.png',product_png()[0])
    source=p.image_artifact('p','product',uploaded['id'])
    record=json.loads((source.parent/'cutout.json').read_text(encoding='utf-8'))
    record['algorithm']='edge-connected-white-v1'
    record['record_hash']=f.digest({k:v for k,v in record.items() if k!='record_hash'})
    service.atomic_json(source.parent/'cutout.json',record)
    with pytest.raises(service.DomainError,match='尚未生成或已变化'):
        p.image_artifact('p','product',uploaded['id'],'cutout')
    refreshed=p.image_cutout('p','product',uploaded['id'])
    assert refreshed['cutout']['algorithm']==p.CUTOUT_VERSION


def test_cutout_adoption_is_explicit_frozen_and_tamper_checked(case, tmp_path):
    uploaded = p.image_upload('p','product','product.png',product_png()[0])
    value = f.get('p','product',include_music=False)
    package = enabled(value,uploaded)
    original = f.save('p','product',body(value,packaging=package,style=value['style']|{'margin_v':480}))
    assert original['packaging_resolved']['images'][0]['sha256'] == uploaded['sha256']
    adopted = f.save('p','product',body(original,packaging=package|{'image_variants':{uploaded['id']:'cutout'}}))
    assert adopted['signature'] != original['signature']
    out=tmp_path/'frozen';out.mkdir()
    frozen,hashes=p.freeze(out,f.render_config('p','product',case.master))
    assert frozen['images'][0]['source_sha256'] == uploaded['sha256']
    assert hashes['packaging-image-1.png'] == uploaded['cutout']['sha256']
    p.image_artifact('p','product',uploaded['id'],'cutout').write_bytes(b'changed')
    assert f.get('p','product',include_music=False)['stale']
    with pytest.raises(service.DomainError): f.render_config('p','product',case.master)


def test_image_variant_must_be_selected_and_can_restore_original(case):
    uploaded = p.image_upload('p','product','product.png',product_png()[0])
    value = f.get('p','product',include_music=False)
    package = enabled(value,uploaded)
    with pytest.raises(service.DomainError,match='不匹配'):
        f.save('p','product',body(value,packaging=package|{'image_variants':{'f'*32:'cutout'}},
                                style=value['style']|{'margin_v':480}))
    selected = package|{'image_variants':{uploaded['id']:'cutout'}}
    saved = f.save('p','product',body(value,packaging=selected,style=value['style']|{'margin_v':480}))
    restored = f.save('p','product',body(saved,packaging=package|{'image_variants':{uploaded['id']:'original'}}))
    assert restored['packaging_resolved']['images'][0]['sha256'] == uploaded['sha256']
    assert restored['signature'] != saved['signature'] and not restored['stale']


def test_manual_placements_persist_and_legacy_layout_is_identical(case,image):
    value=f.get('p','product',include_music=False)
    package=enabled(value,image)
    assert p.resolve_layout(package) == p.LAYOUT
    saved=f.save('p','product',body(value,packaging=package,style=value['style']|{'margin_v':480}))
    before=saved['signature']
    assert f.get('p','product',include_music=False)['signature']==before
    placements={'images':{'x':.05,'y':.5,'scale':.75},'top_offer':{'x':.05,'y':.15,'scale':.8},
                'bottom_offer':{'x':.45,'y':.5,'scale':.8}}
    changed=f.save('p','product',body(saved,packaging=package|{'placements':placements},style=saved['style']|{'margin_v':260}))
    assert changed['packaging']['placements']==placements
    assert changed['packaging_resolved']['image_rects'][0]=={'x':36,'y':640,'w':98,'h':135}
    assert changed['packaging_resolved']['top_font_size']==38.4
    assert changed['signature']!=before and not changed['stale']


@pytest.mark.parametrize('position',[
    {'x':float('nan'),'y':.1,'scale':1}, {'x':.95,'y':.8,'scale':1},
    {'x':.1,'y':.95,'scale':1}, {'x':0,'y':0,'scale':3}, {'x':0,'y':0,'scale':.1},
])
def test_bad_placement_is_rejected(position):
    with pytest.raises(service.DomainError): p.resolve_layout({'placements':{'images':position}})


def test_actual_caption_overlap_only_after_packaging_start():
    package={'enabled':True,'placements':{},'image_ids':['x']}
    layout=copy.deepcopy(p.LAYOUT)|{'start':2,'end':10}
    display={'captions':[{'slot_id':'S001','start':0,'end':1,'bounds':{'left':40,'right':100,'top':850,'bottom':880}}]}
    p.validate_caption_overlap(display,layout,package)
    display['captions'][0].update(start=3,end=4)
    with pytest.raises(service.DomainError,match='重叠'):p.validate_caption_overlap(display,layout,package)
    p.validate_caption_overlap(display,layout,{'enabled':True,'image_ids':['x']})  # Legacy unaffected.


def test_manual_transform_reaches_real_export_pixels(tmp_path):
    value,font=config(tmp_path)
    value['texts']=['','','']
    value['resolved']=p.resolve_layout({'placements':{'images':{'x':.25,'y':.25,'scale':.5}}})
    layer=packaging_render.make_layer(tmp_path,value,font,FF,lambda args:execute(tmp_path,args))
    raw=execute(tmp_path,[FF,'-v','error','-i',layer,'-f','rawvideo','-pix_fmt','rgba','-'])
    opaque=[i for i,a in enumerate(raw[3::4]) if a>8]
    assert min(i%720 for i in opaque)>=180 and max(i%720 for i in opaque)<245
    assert min(i//720 for i in opaque)>=320 and max(i//720 for i in opaque)<410
    assert raw[(900*720+90)*4+3]==0  # No layer remains at old product position.
