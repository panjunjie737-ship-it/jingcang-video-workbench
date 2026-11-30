import copy
import os

import pytest

from workbench import copy_workflow as cw, service
from test_workbench import context
from test_framework_intake import setup, ready
from test_copy_reliability import payload, response, provider, cache


@pytest.fixture
def tmp_path(tmp_path_factory):
    # Keep Windows atomic cache filenames below MAX_PATH in this focused suite.
    return tmp_path_factory.mktemp('d')


def batch_payload(p, rows):
    part=copy.deepcopy(p)
    part['lines']=rows
    if len(rows)!=len(p['lines']):part['context']={'lines':p['lines']}
    return part


def put_repaired(state, p, rows, rejected):
    repair=cw._repair_payload(p,rows,p['lines'])
    repair['repair'].update(feedback_version=1,rejected=cw._repair_feedback('translate',rejected,rows))
    cache(state,'translate',repair,response('translate',repair))
    return repair


@pytest.mark.parametrize('defect',['extra','missing','reorder','duplicate'])
def test_exact_cached_repair_survives_bad_structure_without_request(setup,monkeypatch,defect):
    state=ready(setup);p=payload(3);bad=response('translate',p)
    if defect=='extra':bad['lines'].append({'id':'not-requested','th':'ข้อมูล'})
    if defect=='missing':bad['lines'].pop()
    if defect=='reorder':bad['lines'].reverse()
    if defect=='duplicate':bad['lines'][-1]=copy.deepcopy(bad['lines'][0])
    old=cache(state,'translate',p,bad,archived=True);before=old.read_bytes()
    put_repaired(state,p,p['lines'],bad)
    calls=provider(monkeypatch,lambda *args:pytest.fail('Exact complete repair must not call provider'))
    result=cw.line_stage(state['id'],'translate',p,[])
    assert result==response('translate',p) and calls==[]
    assert old.read_bytes()==before


def test_current_forty_row_layout_resumes_only_unfinished_last_four(setup,monkeypatch):
    state=ready(setup);p=payload(40);batches=list(cw._line_batches(p['lines']))
    for i in (0,2):
        part=batch_payload(p,batches[i]);cache(state,'translate',part,response('translate',part))
    part=batch_payload(p,batches[1]);bad=response('translate',part)
    bad['lines']+=response('translate',{'lines':batches[2][:3]})['lines']
    cache(state,'translate',part,bad,archived=True);put_repaired(state,p,batches[1],bad)
    calls=provider(monkeypatch)
    result=cw.line_stage(state['id'],'translate',p,[])
    assert len(calls)==1 and calls[0]['payload']['lines']==batches[3]
    assert not calls[0]['payload'].get('repair')
    assert result==response('translate',p)


@pytest.mark.parametrize('change',['context','speaker','rules'])
def test_repair_from_another_basis_is_never_reused(setup,monkeypatch,change):
    state=ready(setup);p=payload(13);rows=p['lines'][:12]
    part=batch_payload(p,rows);bad=response('translate',part);bad['lines'].append({'id':'wrong','th':'ข้อความ'})
    cache(state,'translate',part,bad,archived=True)
    other=copy.deepcopy(p)
    if change=='context':other['lines'][-1]['zh']='人工改过另一句'
    if change=='speaker':other['speakers']['speaker']['role']='不同角色'
    if change=='rules':other['rules']=[{'source':'旧','replacement':'新'}]
    put_repaired(state,other,rows,bad)
    last=batch_payload(p,p['lines'][12:]);cache(state,'translate',last,response('translate',last))
    calls=provider(monkeypatch)
    assert cw.line_stage(state['id'],'translate',p,[])==response('translate',p)
    assert len(calls)==1 and calls[0]['payload'].get('repair')
    assert calls[0]['payload']['context']['lines']==p['lines']
    assert calls[0]['payload']['speakers']==p['speakers'] and calls[0]['payload']['rules']==p['rules']


def test_bad_structure_still_requires_one_valid_repair_before_success(setup,monkeypatch):
    state=ready(setup);p=payload(3);bad=response('translate',p);bad['lines'].reverse()
    cache(state,'translate',p,bad,archived=True)
    calls=provider(monkeypatch,lambda *args:bad)
    with pytest.raises(service.DomainError,match='修复后仍未通过'):
        cw.line_stage(state['id'],'translate',p,[])
    assert len(calls)==1 and calls[0]['payload'].get('repair')


def test_older_structural_rejection_with_completed_repair_is_reused(setup,monkeypatch):
    state=ready(setup);p=payload(3);old_bad=response('translate',p)
    old_bad['lines'].append({'id':'old_extra','th':'ข้อความเก่า'})
    old=cache(state,'translate',p,old_bad,archived=True)
    older=old.with_name(old.name.replace('invalid-fixture','invalid-older'));old.rename(older)
    os.utime(older,(100,100));put_repaired(state,p,p['lines'],old_bad)
    latest=copy.deepcopy(old_bad);latest['lines'][0]['th']='คำใหม่';latest['lines'][-1]['id']='new_extra'
    cache(state,'translate',p,latest,archived=True)
    calls=provider(monkeypatch,lambda *args:pytest.fail('Older exact repair must be reused without retry'))
    assert cw.line_stage(state['id'],'translate',p,[])==response('translate',p)
    assert calls==[]
