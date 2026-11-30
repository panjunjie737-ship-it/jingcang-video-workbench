import copy,json,re
import pytest
from workbench import copy_export as ex,copy_workflow as cw,framework_intake as intake,service
from test_workbench import context
from test_framework_intake import setup
from test_copy_workflow import draft_state


def test_txt_all_has_speakers_aligned_text_and_time(setup):
    state=draft_state(setup)
    content,name=ex.render(state['id'],state['product_id'],1,'txt','all')
    value=content.decode('utf-8-sig')
    assert '[001]\r\n00:00:00,000 --> 00:00:01,000\r\n说话人：角色1（对话）' in value
    assert '原文案：\r\n先喷\r\n中文理解稿：\r\n先喷\r\n泰文口播稿：\r\nฉีดแล้วล้าง' in value
    assert '[002]' in value and '原片参考时码' in name and name.endswith('.txt')


@pytest.mark.parametrize('language', ['original','zh','th'])
def test_srt_numbered_time_text_only(setup,language):
    state=draft_state(setup)
    content,name=ex.render(state['id'],state['product_id'],1,'srt',language)
    blocks=content.decode('utf-8').strip().split('\r\n\r\n')
    assert len(blocks)==2 and blocks[0].startswith('1\r\n00:00:00,000 --> 00:00:01,000\r\n')
    assert all('说话人' not in b and '角色' not in b for b in blocks)
    assert name.endswith('.srt')


def test_export_guards_revision_stale_translation_and_format(setup):
    state=draft_state(setup,False);i=state['id'];p=state['product_id']
    for args in [(2,'txt','zh'),(1,'txt','all'),(1,'srt','th'),(1,'srt','all'),(1,'html','zh')]:
        with pytest.raises(service.DomainError):ex.render(i,p,*args)
    assert ex.render(i,p,1,'srt','zh')[0]
    with pytest.raises(service.DomainError):ex.render(i,'wrong',1,'txt','zh')


def test_srt_multiline_and_millisecond_rollover(setup):
    assert ex.timestamp(59.9996)=='00:01:00,000'
    assert ex.timestamp(3600.001)=='01:00:00,001'
    assert ex.lines(' 第一行\n\n第二行\r\n')=='第一行\r\n第二行'
    for value in (-1,float('nan'),float('inf')):
        with pytest.raises(service.DomainError):ex.timestamp(value)


def test_export_api_filename_and_no_database_mutation(setup):
    client,_,product=setup;state=draft_state(setup)
    state['copy']['title']='文案 / 测试';intake.write(state)
    before=(intake.folder(state['id'])/'state.json').read_bytes()
    url=f"/api/browser/intake/{state['id']}/copy/export?product_id={product}&revision=1&format=srt&language=th"
    response=client.get(url)
    assert response.status_code==200 and "filename*=UTF-8''" in response.headers['content-disposition']
    assert response.headers['cache-control']=='no-store'
    assert (intake.folder(state['id'])/'state.json').read_bytes()==before
    client.cookies.clear();assert client.get(url).status_code==401


@pytest.mark.parametrize('role,expected', [('功能演示','功能演示／效果证明'),('效果证明','功能演示／效果证明'),('异议处理','信任强化／异议处理'),('信任强化','信任强化／异议处理'),('痛点放大','痛点放大／错误方法'),('错误方法','痛点放大／错误方法'),('功能演示 / 效果证明','功能演示／效果证明'),('cta','CTA')])
def test_classifier_aliases(role,expected):
    value={'lines':[{'id':'one','role':role,'material':'演示画面'}]}
    assert cw.classification_rows(value,[{'id':'one'}])[0]['role']==expected
    with pytest.raises(service.DomainError):cw.classification_rows({'lines':[{'id':'one','role':'不认识的标签','material':'画面'}]},[{'id':'one'}])


def test_exact_invalid_cache_recovery_does_not_call_ai_again(setup,monkeypatch):
    state=draft_state(setup);payload={'lines':[{'id':s['id'],'zh':s['zh'],'speaker_id':s['speaker_id']} for s in state['copy']['lines']]}
    key=cw.digest({'version':cw.AI_CACHE_VERSION,'mode':'classify','payload':payload});directory=intake.folder(state['id'])/'copy-ai';directory.mkdir()
    response={'data':{'lines':[{'id':s['id'],'role':'效果证明','material':'画面'} for s in state['copy']['lines']]},'model':'test'}
    (directory/(key+'.output.invalid-test.json')).write_text(json.dumps(response),encoding='utf-8')
    monkeypatch.setattr(cw.subprocess,'run',lambda *a,**k:pytest.fail('Must reuse exact cache'))
    data,trace=cw.ai(state['id'],'classify',payload)
    assert trace['recovered_cache'] and len(cw.classification_rows(data,payload['lines']))==2


def test_confirming_speaker_keeps_translation_and_classification_current(setup):
    state=draft_state(setup);draft=state['copy'];draft.update(stage='classified',classification={'basis':cw.basis(draft),'lines':[]});intake.write(state)
    edited=copy.deepcopy(draft);edited['speakers']['s1']['uncertain']=False
    result=cw.save(state['id'],state['product_id'],1,edited)
    assert result['stale_lines']==0 and result['stage']=='classified' and result['classification']['basis']==cw.basis(result)
    result['lines'][0]['speaker_id']='s2'
    changed=cw.save(state['id'],state['product_id'],2,result)
    assert changed['stale_lines']==1 and changed['classification'] is None
