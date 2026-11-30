"""Local synthetic PCM only: preservation, provenance, failure and real FFmpeg."""
from array import array
import copy
import json
import math
from pathlib import Path
from types import SimpleNamespace
import wave
import zipfile

import pytest

from workbench import finishing as f, finishing_audio, service, voice_balance as vb
from test_finishing import case, body, FF
from test_master_render import case as render_case


def signal(count, amplitude, phase=0):
    return array('h', (round(amplitude*math.sin((i+phase)*310*2*math.pi/32000)) for i in range(count))).tobytes()


@pytest.fixture
def frozen_source(tmp_path):
    if not FF.is_file(): pytest.skip('local FFmpeg required')
    data = signal(32000, 1300) + signal(32000, 900, 321) + signal(38400, 11000)
    vb._write(tmp_path/'voiceover.wav', data)
    ranges=[{'slot_id':'S001','start_sample':0,'end_sample':32000},
            {'slot_id':'S002','start_sample':64000,'end_sample':102400}]
    config={'voice_balance':{'enabled':True,'method':vb.VERSION},
            'voice_balance_source_sha256':service.file_hash(tmp_path/'voiceover.wav'),
            'voice_balance_segments':ranges,'binding':{'total_samples':102400,'audio_signature':'a'*64}}
    return tmp_path, data, config


def test_real_balance_preserves_source_ranges_gap_and_cache(frozen_source, monkeypatch):
    root, original, config=frozen_source
    fields, hashes=vb.freeze(root,config,config['voice_balance_segments'],FF)
    assert set(hashes)=={vb.OUTPUT,vb.RESULT,vb.MANIFEST}
    result=vb._pcm(root/vb.OUTPUT)
    assert len(result)==len(original)
    assert result[64000:128000]==original[64000:128000]  # Nonzero non-voice audio is copied byte-for-byte.
    assert result[:64000]!=original[:64000] and result[128000:]!=original[128000:]
    assert vb._pcm(root/'voiceover.wav')==original
    report=json.loads((root/vb.RESULT).read_text(encoding='utf8'))
    assert report['non_voice_samples_preserved']==32000
    assert [s['samples'] for s in report['segments']]==[32000,38400]
    levels=[s['measured_output']['input_i'] for s in report['segments']]
    assert max(levels)-min(levels)<2
    assert max(s['measured_output']['input_tp'] for s in report['segments'])<=-1.4
    monkeypatch.setattr(vb,'_run',lambda args:pytest.fail('valid cache must not rerun FFmpeg'))
    assert vb.prepare(root,config|fields,102400,FF)==root/vb.OUTPUT


@pytest.mark.parametrize('mutate',[
    lambda c:c['voice_balance'].update(method='unknown'),
    lambda c:c['voice_balance_segments'][0].update(start_sample=1),
    lambda c:c['binding'].update(audio_signature='b'*64),
    lambda c:c.update(voice_balance_source_sha256='f'*64),
])
def test_frozen_intent_tampering_cannot_reuse_cache(frozen_source,mutate):
    root,_,config=frozen_source
    fields,_=vb.freeze(root,config,config['voice_balance_segments'],FF)
    broken=copy.deepcopy(config|fields);mutate(broken)
    with pytest.raises(service.DomainError): vb.prepare(root,broken,102400,FF)


def test_same_duration_replaced_source_and_corrupt_manifest_are_rejected(frozen_source):
    root,original,config=frozen_source
    fields,_=vb.freeze(root,config,config['voice_balance_segments'],FF)
    vb._write(root/'voiceover.wav',signal(len(original)//2,3000))
    with pytest.raises(service.DomainError,match='已变化'):vb.prepare(root,config|fields,102400,FF)
    vb._write(root/'voiceover.wav',original)
    (root/vb.MANIFEST).write_text('{}',encoding='utf8')
    with pytest.raises(service.DomainError,match='已变化'):vb.prepare(root,config|fields,102400,FF)


@pytest.mark.parametrize('bad',[
    [], [{'slot_id':'../file','start_sample':0,'end_sample':32000}],
    [{'slot_id':'x','start_sample':0,'end_sample':False}],
    [{'slot_id':'x','start_sample':0,'end_sample':32001}],
    [{'slot_id':'x','start_sample':0,'end_sample':16001},{'slot_id':'y','start_sample':16000,'end_sample':32000}],
    [{'slot_id':'x','start_sample':0,'end_sample':16000},{'slot_id':'x','start_sample':16000,'end_sample':32000}],
    [{'id':'x','start':0,'end':0.10001}],
])
def test_missing_invalid_overlapping_or_unsafe_segments_fail(bad):
    with pytest.raises(service.DomainError):vb.segments(bad,32000)


@pytest.mark.parametrize('value',[None,True,{}, {'enabled':1},{'enabled':True,'I':-12},{'enabled':True,'method':'future'}])
def test_algorithm_is_server_fixed_and_switch_strict(value):
    with pytest.raises(service.DomainError):vb.validate(value)


def test_silent_invalid_measurement_fails_without_ready_cache(frozen_source):
    root,_,config=frozen_source
    vb._write(root/'voiceover.wav',bytes(102400*2))
    config['voice_balance_source_sha256']=service.file_hash(root/'voiceover.wav')
    with pytest.raises(service.DomainError,match='响度测量无效'):vb.freeze(root,config,config['voice_balance_segments'],FF)
    assert not (root/vb.OUTPUT).exists() and not (root/vb.RESULT).exists()


def test_short_normalization_is_not_padded_or_trimmed(frozen_source,monkeypatch):
    root,original,config=frozen_source
    real=vb._run
    def short(args):
        result=real(args)
        if str(args[-1]).endswith('-balanced.wav'):
            path=Path(args[-1]);vb._write(path,vb._pcm(path)[:-2])
        return result
    monkeypatch.setattr(vb,'_run',short)
    with pytest.raises(service.DomainError,match='改变了口播段采样长度'):vb.freeze(root,config,config['voice_balance_segments'],FF)
    assert not (root/vb.OUTPUT).exists() and not (root/vb.RESULT).exists()
    assert vb._pcm(root/'voiceover.wav')==original


def test_old_records_and_omitted_payload_preserve_signature(case):
    current=f.get('p','product',include_music=False)
    assert 'voice_balance' not in current and f.render_config('p','product',case.master) is None
    assert current['voice_balance_default']=={'enabled':True,'method':vb.VERSION}
    old=f.save('p','product',body(current))
    effective={'binding':old['binding'],'captions':old['captions'],'style':old['style'],'bgm':old['bgm'],'bgm_sha256':old['bgm_sha256'],
               'caption_renderer':{'version':old['caption_layout_version'],'font_sha256':old['caption_font_sha256'],'texts':[c['text'] for c in old['display_captions']]}}
    assert old['signature']==f.digest(effective)
    assert 'voice_balance' not in f.render_config('p','product',case.master)
    selected=f.save('p','product',body(old,voice_balance={'enabled':True}))
    assert selected['signature']!=old['signature']
    assert selected['voice_balance_segments'][1]['start_sample']==64000
    again=f.save('p','product',body(selected))
    assert again['signature']==selected['signature'] and again['voice_balance']['enabled']
    off=f.save('p','product',body(again,voice_balance={'enabled':False}))
    assert not off['voice_balance']['enabled'] and off['signature']!=again['signature']
    assert 'voice_balance_source_sha256' not in off


def test_balance_without_bgm_preview_export_parity_and_source_change_before_cache(case):
    if not FF.is_file():pytest.skip('local FFmpeg required')
    original=case.voice.read_bytes()
    saved=f.save('p','product',body(f.get('p','product',include_music=False),voice_balance={'enabled':True}))
    value=f.preview('p','product',{'revision':saved['revision'],'signature':saved['signature']})
    path=f.preview_artifact('p','product',value['preview_id'])
    assert path.read_bytes()!=original and case.voice.read_bytes()==original
    assert path.read_bytes()==(path.parent/vb.OUTPUT).read_bytes()
    freeze=json.loads((path.parent/'finishing.json').read_text(encoding='utf8'))
    assert freeze['voice_balance']['enabled'] and freeze['voice_balance_manifest']['segments'][1]['start_sample']==64000
    render=f.render_config('p','product',case.master)
    export=case.root/'export';export.mkdir();(export/'voiceover.wav').write_bytes(original)
    frozen,hashes=f.freeze(export,render,saved['slots'])
    assert {vb.OUTPUT,vb.RESULT,vb.MANIFEST}<=set(hashes)
    assert f.mix_audio(export,frozen,102400,FF).read_bytes()==path.read_bytes()
    # Same duration/signature, new PCM: get must notice before cached-preview return.
    vb._write(case.voice,signal(102400,2600))
    assert f.get('p','product',include_music=False)['stale']
    with pytest.raises(service.DomainError,match='来源已变化'):
        f.preview('p','product',{'revision':saved['revision'],'signature':saved['signature']})


def test_preview_failure_has_no_ready_status_and_cannot_change_original(case,monkeypatch):
    original=case.voice.read_bytes()
    saved=f.save('p','product',body(f.get('p','product',include_music=False),voice_balance={'enabled':True}))
    monkeypatch.setattr(vb,'_run',lambda args:SimpleNamespace(stderr=b'{"input_i":"-inf"}'))
    with pytest.raises(service.DomainError):f.preview('p','product',{'revision':saved['revision'],'signature':saved['signature']})
    root=case.root/'finishing-previews'/saved['signature'][:32]
    assert not (root/'status.json').exists() and not (root/'mixed-audio.wav').exists()
    assert case.voice.read_bytes()==original


def isolated_api(case, monkeypatch):
    from workbench import settings as settings_module
    config={'allowed_hosts':['127.0.0.1'],'local_no_auth':False}
    monkeypatch.setattr(settings_module, 'settings', lambda: config)
    (case.root/'web').mkdir(exist_ok=True)
    monkeypatch.setattr(settings_module, 'ROOT', case.root)
    from workbench import api
    monkeypatch.setattr(api,'settings',lambda:config)
    return api


def test_api_input_optional_field_and_server_validation(case, monkeypatch):
    from pydantic import ValidationError
    api=isolated_api(case,monkeypatch)
    FinishingInput,finishing_save=api.FinishingInput,api.finishing_save
    current=f.get('p','product',include_music=False)
    legacy=FinishingInput(**body(current))
    assert 'voice_balance' not in legacy.model_dump(exclude_none=True)
    request=FinishingInput(**body(current,voice_balance={'enabled':True,'method':vb.VERSION}))
    saved=finishing_save('p','product',request,user={'id':'reviewer'})
    assert saved['voice_balance']['enabled']
    invalid=FinishingInput(**body(saved,voice_balance={'enabled':'yes'}))
    with pytest.raises(service.DomainError):finishing_save('p','product',invalid,user={'id':'reviewer'})
    with pytest.raises(ValidationError):FinishingInput(**body(saved,voice_balance={'enabled':True}),voice_segments=[])


def test_http_balance_put_omission_foreign_ownership_and_invalid_algorithm(case,monkeypatch):
    from fastapi.testclient import TestClient
    api=isolated_api(case,monkeypatch)
    api.app.dependency_overrides[api.reviewer]=lambda:{'id':'test-reviewer','role':'reviewer'}
    client=TestClient(api.app,base_url='http://127.0.0.1',headers={'X-Workbench':'1'})
    url='/api/browser/production/p/finishing?product_id=product'
    try:
        value=f.get('p','product',include_music=False)
        response=client.put(url,json=body(value,voice_balance={'enabled':True,'method':vb.VERSION}))
        assert response.status_code==200,response.text
        value=response.json();signature=value['signature']
        response=client.put(url,json=body(value))
        assert response.status_code==200 and response.json()['signature']==signature
        value=response.json()
        assert client.put(url,json=body(value,voice_balance={'enabled':True,'method':'unknown'})).status_code==422
        assert client.put(url,json=body(value,voice_balance={'enabled':True,'start_sample':0})).status_code==422
        assert client.put(url.replace('product_id=product','product_id=foreign'),json=body(value)).status_code==409
        assert client.put(url,json=body(value),headers={'Origin':'https://outside.invalid'}).status_code==403
    finally:
        client.close();api.app.dependency_overrides.pop(api.reviewer,None)


def test_real_worker_zip_contains_balanced_audio_and_provenance_without_bgm(render_case,monkeypatch):
    from workbench import master_render, batch_render_worker
    c=render_case
    c.master.update(document_digest='a'*64,timeline=[dict(s,kind='voice') for s in c.plan['slots']])
    c.master['audio']['ready']=True
    c.master['master_audio'].update(ready=True,total_samples=c.plan['total_samples'],sample_rate=32000)
    monkeypatch.setattr(f.master_workspace,'get',lambda *args:c.master)
    monkeypatch.setattr(f.master_structure,'enrich',lambda *args:c.master)
    saved=f.save('p','product',body(f.get('p','product',include_music=False),voice_balance={'enabled':True}))
    c.plan['finishing']=f.render_config('p','product',c.master)
    original=(c.audio/'voiceover.wav').read_bytes()
    master_render.start('p','product',c.signature)
    root=master_render.folder('p',c.signature[:32])
    request=json.loads((root/'request.json').read_text(encoding='utf8'))
    assert {vb.OUTPUT,vb.MANIFEST,vb.RESULT}<=set(request['audio_hashes'])
    batch_render_worker.main(root/'request.json')
    assert master_render.get('p','product')['status']=='ready'
    with zipfile.ZipFile(root/'master-video.zip') as z:
        assert {vb.OUTPUT,vb.MANIFEST,vb.RESULT,'voiceover.wav','mixed-audio.wav'}<=set(z.namelist())
        assert z.read('voiceover.wav')==original
        assert z.read(vb.OUTPUT)==z.read('mixed-audio.wav')!=original
        meta=json.loads(z.read(vb.RESULT))
        assert meta['version']==vb.VERSION and meta['non_voice_samples_preserved']==16000
        for name in (vb.OUTPUT,vb.MANIFEST,vb.RESULT):
            assert request['audio_hashes'][name]==__import__('hashlib').sha256(z.read(name)).hexdigest()


def test_product_overlay_preview_with_balance_needs_no_narration_copy(case,monkeypatch):
    from workbench import packaging_render
    from test_finishing_packaging import png, enabled
    image=f.image_upload('p','product','product.png',png())
    value=f.get('p','product',include_music=False)
    saved=f.save('p','product',body(value,voice_balance={'enabled':True},
        packaging=enabled(value,image),style=value['style']|{'margin_v':480}))
    original=case.voice.read_bytes()
    monkeypatch.setattr(vb,'freeze',lambda *a:pytest.fail('Still overlay must not freeze audio'))
    result=packaging_render.preview('p','product',saved['signature'])
    assert result.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    assert not (result.parent/'voiceover.wav').exists()
    assert not (result.parent/vb.OUTPUT).exists()
    assert case.voice.read_bytes()==original
    assert packaging_render.preview('p','product',saved['signature'])==result
