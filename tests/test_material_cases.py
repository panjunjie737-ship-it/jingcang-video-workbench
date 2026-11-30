import copy
import pytest
from workbench.material_cases import build

def inputs():
    r={'run_id':'r','samples':[{'id':str(i),'source_id':'src'+str(i),'category':'包装','start':0,'end':.8,'quality':'duration_exception'} for i in range(5)]}
    h={'run_id':'r','revision':4,'items':{
        '0':{'decision':'usable','category':'包装','note':''},
        '1':{'decision':'unusable','category':'包装','note':'属于料体展示'},
        '2':{'decision':'unusable','category':'料体','note':'切割错误'},
        '3':{'decision':'uncertain','category':'包装','note':''}},'history':[{'sample_id':'0','revision':1,'previous':{'decision':'unusable','category':'包装'}}]}
    return r,h

def test_classification_separate_from_rejection_and_notes():
    r,h=inputs();v=build(r,h)
    by={x['id']:x for x in v['cases']}
    assert by['0']['category_label']=='包装'
    assert by['1']['category_label'] is None
    assert by['1']['note']=='属于料体展示'
    assert by['2']['category_label']=='料体' and by['2']['usability']=='unusable'
    assert by['3']['category_label'] is None
    assert not v['auto_approval']

def test_short_accepted_preserved_and_history_retained():
    r,h=inputs();v=build(r,h);a=v['cases'][0]
    assert a['accepted_short'] and a['usability']=='usable'
    assert a['previous_decision']=='unusable' and a['recorded_actions']==1
    assert '0' not in [q['id'] for q in v['review_queue']]

def test_deleted_not_case_or_queue():
    r,h=inputs();h['deleted']={'1':{}};v=build(r,h)
    assert '1' not in [c['id'] for c in v['cases']]
    assert '1' not in [q['id'] for q in v['review_queue']]

def test_stale_visual_not_quality_or_backtest_evidence():
    r,h=inputs();visual={'stale':True,'samples':{'4':{'cut_suspects':[{'time':.3}],'predicted_category':'料体'}}}
    v=build(r,h,visual)
    assert v['quality']['cut_suspects']==0 and v['classification_check']['evaluated']==0

def test_current_cuts_are_recommendations_not_rejections():
    r,h=inputs();visual={'stale':False,'samples':{'4':{'state':'checked','cut_suspects':[{'time':.3,'detector':'adaptive'}],'predicted_category':'包装','frames':[]}}}
    v=build(r,h,visual);assert v['quality']['cut_suspects']==1
    row=next(q for q in v['review_queue'] if q['id']=='4')
    assert '片内跳变待复核' in row['reasons']
    assert not v['auto_approval']

def test_category_backtest_uses_explicit_labels_only():
    r,h=inputs();visual={'stale':False,'samples':{str(i):{'state':'checked','predicted_category':'包装'} for i in range(5)}}
    v=build(r,h,visual)
    assert v['classification_check']['evaluated']==2
    assert v['classification_check']['correct']==1
    assert v['classification_check']['independent_accuracy'] is False

def test_readonly_and_run_guard():
    r,h=inputs();before=copy.deepcopy((r,h));build(r,h);assert (r,h)==before
    h['run_id']='different'
    with pytest.raises(ValueError):build(r,h)

def test_duplicate_ids_rejected():
    r,h=inputs();r['samples'].append(r['samples'][0])
    with pytest.raises(ValueError):build(r,h)

def test_explicit_human_uncertainty_stays_high_priority():
    r,h=inputs();v=build(r,h)
    assert v['review_queue'][0]['id']=='3'
