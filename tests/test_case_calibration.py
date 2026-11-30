import copy
import math
import pytest
from workbench import material_case_calibration as m


def fixture():
    samples=[{'id':str(i),'source_id':f'src{i}','category':'包装' if i<3 else '使用'} for i in range(7)]
    cases=[{'id':str(i),'category_label':'包装' if i<3 else '使用','usability':'usable'} for i in range(5)]
    vectors={str(i):[1.,i*.01] if i<3 else [.01*i,1.] for i in range(7)}
    return samples,cases,vectors


def test_prediction_never_uses_target_source_or_duplicate_chain():
    s,c,v=fixture();s[1]['source_id']=s[0]['source_id']
    out=m.compare(s,c,v,[['1','2']],{})
    row=next(x for x in out['rows'] if x['id']=='0')
    assert not {'0','1','2'} & set(row['reference_ids'])
    assert row['prediction'] is None and row['reason']=='no_competing_categories'
    assert out['auto_approval'] is False and out['independent_accuracy'] is False


def test_unconfirmed_rejections_do_not_teach_classification():
    s,c,v=fixture();c[0]['category_label']=None;c[0]['usability']='unusable'
    out=m.compare(s,c,v,[],{})
    assert '0' not in [r['id'] for r in out['rows']]
    assert all('0' not in r['reference_ids'] for r in out['rows'])


def test_unseen_category_counts_as_unsupported_not_success():
    s,c,v=fixture();c[4]['category_label']='效果'
    out=m.compare(s,c,v,[],{})
    r=next(x for x in out['rows'] if x['id']=='4')
    assert not r['category_supported'] and not r['correct']
    # Both 使用 and 效果 now have one source each, so both held-out labels lack support.
    assert out['metrics']['unsupported']==2 and out['metrics']['labeled']==5


def test_baseline_and_candidate_share_the_same_denominator():
    s,c,v=fixture();out=m.compare(s,c,v,[],{str(i):'包装' for i in range(5)})
    assert out['metrics']['labeled']==5 and out['metrics']['correct']==5
    assert out['metrics']['paired_count']==5 and out['metrics']['baseline_correct']==3
    assert out['metrics']['candidate_paired_correct']==5


@pytest.mark.parametrize('bad',[[1.,math.nan],[0.,0.],[1.,2.,3.]])
def test_invalid_vectors_are_not_silently_compared(bad):
    s,c,v=fixture();v['0']=bad
    with pytest.raises(ValueError):m.compare(s,c,v,[],{})


def test_missing_vectors_visible_in_denominator_and_never_predicted():
    s,c,v=fixture();del v['0'];out=m.compare(s,c,v,[],{})
    assert out['metrics']['labeled']==5 and out['metrics']['missing_features']==1
    assert next(r for r in out['rows'] if r['id']=='0')['prediction'] is None


def test_stratified_queue_prefers_new_groups_and_covers_categories():
    s,c,v=fixture();s[5]['source_id']='src0'
    queue=[{'id':'5','category':'包装','priority':100,'reasons':['跳变']},
           {'id':'6','category':'使用','priority':20,'reasons':['错分']}]
    out=m.sample_plan(s,c,[],queue,limit=2)
    assert [r['id'] for r in out]==['6','5']
    assert out[0]['new_source_group'] is True and out[1]['new_source_group'] is False


def test_sampling_does_not_repeat_groups_or_include_reviewed():
    s,c,v=fixture();s[6]['source_id']=s[5]['source_id']
    q=[{'id':str(i),'category':s[i]['category'],'priority':i,'reasons':[]} for i in range(7)]
    out=m.sample_plan(s,c,[],q,limit=12)
    assert len(out)==1 and out[0]['id']=='6'


def test_uncertain_human_case_remains_eligible_for_sampling():
    s,c,v=fixture();c[0]['usability']='uncertain';c[0]['category_label']=None
    out=m.sample_plan(s,c,[],[{'id':'0','category':'包装','priority':80,'reasons':['人工待核查']}])
    assert len(out)==1 and out[0]['id']=='0'


def test_sampling_can_reassign_source_to_cover_a_scarce_category():
    s=[{'id':'a1','source_id':'src1','category':'A'},{'id':'a2','source_id':'src2','category':'A'},{'id':'b','source_id':'src1','category':'B'}]
    q=[{'id':k,'category':cat,'priority':score,'reasons':[]} for k,cat,score in [('a1','A',100),('a2','A',90),('b','B',80)]]
    out=m.sample_plan(s,[],[],q,limit=2)
    assert {r['id'] for r in out}=={'a2','b'}


def test_inputs_are_unchanged_and_unknown_ids_rejected():
    s,c,v=fixture();before=copy.deepcopy((s,c,v));m.compare(s,c,v,[],{});assert (s,c,v)==before
    with pytest.raises(ValueError):m.compare(s,c,v,[['0','absent']],{})
