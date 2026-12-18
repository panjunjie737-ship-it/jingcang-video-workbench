import copy
import json
from pathlib import Path

import pytest

from workbench import framework_intake as intake, framework_editor, service
from test_workbench import context


@pytest.fixture
def setup(context,monkeypatch):
    client,config,actor,product=context
    monkeypatch.setattr(intake.product_browser,'detail',lambda p:{'product':{'name':'浴室清洁剂'}})
    monkeypatch.setattr(intake,'start',lambda i:None)
    return client,config,product


def payload():
    return {'title':'真实框架','summary':'产品演示','segments':[{'ids':[1,2],'original':'先喷再冲','zh':'先喷再冲','th':'ฉีดแล้วล้าง','role':'功能演示／效果证明','material':'清洁产品喷洒冲洗','notes':'待核对品牌'}]}


def ready(setup):
    client,config,product=setup
    state=intake.create(product,'upload',name='demo.mp4',size=3)
    raw=[{'id':1,'text':'先喷','start':0.,'end':1.},{'id':2,'text':'再冲','start':1.,'end':2.}]
    state.update(status='ready',revision=1,sha256='a'*64,language='zh',duration=2.,raw_rows=raw,result=intake.validate_translation(payload(),raw))
    intake.write(state)
    return state


def test_upload_retries_do_not_duplicate_bytes_and_require_complete_file(setup):
    client,config,product=setup
    state=intake.create(product,'upload',name='../../demo.mp4',size=6)
    i=state['id']
    assert intake.chunk(i,product,0,b'abc')['received_bytes']==3
    assert intake.chunk(i,product,0,b'abc')['received_bytes']==3
    with pytest.raises(service.DomainError):intake.chunk(i,product,0,b'bad')
    with pytest.raises(service.DomainError):intake.finish(i,product)
    with pytest.raises(service.DomainError):intake.chunk(i,'other-product',3,b'def')
    with pytest.raises(service.DomainError):intake.chunk(i,product,3,b'defg')
    intake.chunk(i,product,3,b'def')
    assert intake.finish(i,product)['status']=='queued'
    assert (intake.folder(i)/'source.video').read_bytes()==b'abcdef'


@pytest.mark.parametrize('url',['http://tiktok.com/video','https://127.0.0.1/x','https://tiktok.com.evil.test/x','file:///C:/foo','https://user:pass@tiktok.com/x','https://tiktok.com:22/x'])
def test_link_boundaries(url):
    with pytest.raises(service.DomainError):intake.source_url(url)


def test_local_file_escape_and_job_traversal(setup,tmp_path):
    _,config,_=setup
    outside=tmp_path/'outside.mp4';outside.write_bytes(b'x')
    with pytest.raises(service.DomainError):intake.source_path(str(outside))
    with pytest.raises(service.DomainError):intake.folder('../../outside')
    good=Path(config['source_roots'][0])/'input.mp4';good.write_bytes(b'x')
    assert intake.source_path(str(good))==good


def test_complete_ordered_coverage_required(setup):
    state=ready(setup);rows=state['raw_rows']
    for ids in ([1],[2,1],[1,1,2],[1,99]):
        result=payload();result['segments'][0]['ids']=ids
        with pytest.raises(service.DomainError):intake.validate_translation(result,rows)
    result=payload();result['segments'][0]['th']='not Thai'
    with pytest.raises(service.DomainError):intake.validate_translation(result,rows)
    result=payload();result['segments'][0]['th']='只要ฉีดแล้วล้าง'
    with pytest.raises(service.DomainError):intake.validate_translation(result,rows)


def test_edit_revision_and_bridge_preserve_provenance(setup):
    client,config,product=setup;state=ready(setup);i=state['id']
    body={'revision':1,'result':payload()};body['result']['segments'][0]['zh']='先喷，然后冲洗。'
    r=client.post(f'/api/browser/intake/{i}/edit?product_id={product}',json=body)
    assert r.status_code==200 and r.json()['revision']==2
    assert client.post(f'/api/browser/intake/{i}/edit?product_id={product}',json=body).status_code==409
    assert client.get(f'/api/browser/intake/{i}?product_id=other').status_code==409
    d=framework_editor.Document.model_validate(intake.document(i,product))
    assert d.segments[0].script_zh=='先喷，然后冲洗。'
    assert d.segments[0].script_original=='先喷再冲'
    assert d.segments[0].start==0 and d.segments[0].end==2
    assert 'source_path' not in r.json()
    assert (intake.folder(i)/'revision-1.json').is_file()


def test_recovery_and_retry_do_not_rewrite_ready_results(setup):
    _,_,product=setup;state=ready(setup)
    other=intake.create(product,'upload',name='other.mp4',size=1);intake.write(other,status='translating')
    intake.recover()
    assert intake.read(state['id'])['status']=='ready'
    assert intake.read(other['id'])['status']=='failed'
    assert intake.retry(other['id'],product)['status']=='queued'
    with pytest.raises(service.DomainError):intake.retry(state['id'],product)


@pytest.mark.parametrize('policy,should_start',[('off',False),('allowed',True)])
def test_intake_respects_copy_policy_after_transcription(setup,monkeypatch,policy,should_start):
    from workbench import copy_workflow
    _,_,product=setup
    state=intake.create(product,'upload',name='source.mp4',size=3)
    directory=intake.folder(state['id'])
    (directory/'source.video').write_bytes(b'abc')
    intake.write(state,sha256=service.file_hash(directory/'source.video'))
    (directory/'asr.json').write_text(json.dumps({'result':{'language':'ms'},'transcription':[
        {'text':'Ayat pertama','offsets':{'from':0,'to':1000}},
        {'text':'Ayat kedua','offsets':{'from':1000,'to':2000}},
    ]}),encoding='utf-8')
    monkeypatch.setattr(intake,'command',lambda *args,**kwargs:json.dumps({'format':{'duration':2},'streams':[{'codec_type':'audio'},{'codec_type':'video'}]}))
    monkeypatch.setenv('AI_API_CALL_POLICY',policy)
    called=[]
    monkeypatch.setattr(copy_workflow,'begin',lambda *args,**kwargs:called.append(args))
    intake.run(state['id'])
    result=intake.read(state['id'])
    assert result['status']=='ready',result['message']
    assert result['raw_rows'][0]['text']=='Ayat pertama'
    assert ('人工整理' in result['message']) is not should_start
    assert bool(called) is should_start
    assert intake.public(result)['auto_copy_enabled'] is should_start


def test_copy_specific_policy_can_enable_three_column_workflow_while_global_ai_stays_off(monkeypatch):
    monkeypatch.setenv('AI_API_CALL_POLICY','off')
    monkeypatch.setenv('MATERIAL_COPY_AI_POLICY','allowed')

    assert intake.automatic_copy_enabled() is True


def test_same_video_can_link_existing_classified_copy_without_reprocessing(setup,monkeypatch):
    from workbench import copy_workflow
    _,_,product=setup
    old=ready(setup)
    current=ready(setup)
    source=b'same source video'
    for state in (old,current):
        (intake.folder(state['id'])/'source.video').write_bytes(source)
        intake.write(state,sha256=service.file_hash(intake.folder(state['id'])/'source.video'),bytes=len(source))
    intake.write(old,copy={'stage':'classified','revision':40,'lines':[{'id':'one'}]})
    monkeypatch.setattr(copy_workflow,'document',lambda state:{'segments':[{'key':'one'}]})
    assert intake.public(intake.read(current['id']))['reusable_copy']=={'id':old['id'],'revision':40,'segments':1}
    (intake.folder(old['id'])/'source.video').write_bytes(b'changed source')
    assert intake.public(intake.read(current['id']))['reusable_copy'] is None
    (intake.folder(old['id'])/'source.video').write_bytes(source)
    intake.write(old,product_id='other-product')
    assert intake.public(intake.read(current['id']))['reusable_copy'] is None


def test_reference_asr_end_is_bounded_by_media_duration():
    rows=intake.normalize_asr({'transcription':[{'text':'最后一句口播','offsets':{'from':96000,'to':97800}}]},97.756)
    assert rows[0]['end']==97.756


def test_repeated_character_asr_hallucination_is_rejected_before_translation():
    raw={'transcription':[{'text':'ව'*160,'offsets':{'from':0,'to':30000}}]}
    with pytest.raises(service.DomainError,match='重复字符'):
        intake.normalize_asr(raw,5.085)


def test_api_mutation_boundary_applies_to_upload(setup):
    client,_,product=setup
    state=intake.create(product,'upload',name='demo.mp4',size=3)
    assert client.post(f"/api/browser/intake/{state['id']}/chunk?product_id={product}&offset=0",content=b'abc',headers={'X-Workbench':'wrong'}).status_code==403
    assert client.post(f"/api/browser/intake/{state['id']}/chunk?product_id={product}&offset=0",content=b'x'*(1024*1024+1)).status_code==413
