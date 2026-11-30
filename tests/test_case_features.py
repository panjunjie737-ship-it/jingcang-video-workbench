import json
import math
import pytest
from workbench import material_case_features as f


def test_torch_version_literal_without_execution(tmp_path):
    p=tmp_path/'version.py';p.write_text("raise RuntimeError('must not run')\n__version__: str = '2.14.0+cpu'",encoding='utf8')
    assert f.version_literal(p)=='2.14.0+cpu'


def test_dynamic_version_is_rejected(tmp_path):
    p=tmp_path/'version.py';p.write_text("__version__ = dangerous()",encoding='utf8')
    with pytest.raises(ValueError):f.version_literal(p)


def test_mean_feature_requires_five_finite_512_vectors():
    data={'vectors':[[1.]+[0.]*511 for _ in range(5)]}
    assert f.mean_feature(data)==[1.]+[0.]*511
    data['vectors'][0][1]=math.nan
    with pytest.raises(ValueError):f.mean_feature(data)
    with pytest.raises(ValueError):f.mean_feature({'vectors':[[1.]*512]})


def test_missing_cache_never_runs_inference(tmp_path):
    assert f.cached_feature(tmp_path,'method','sha','model',[],'2.14.0+cpu') is None
    assert list(tmp_path.iterdir())==[]


def test_cache_bound_to_model_config_and_runtime(tmp_path):
    key=f.cache_key('method','sha','model',[{'name':'包装'}],'2.14.0+cpu')
    (tmp_path/(key+'.json')).write_text(json.dumps({'vectors':[[1.]+[0.]*511]*5}))
    assert f.cached_feature(tmp_path,'method','sha','model',[{'name':'包装'}],'2.14.0+cpu')[0]==1.
    assert f.cached_feature(tmp_path,'method','sha','another',[{'name':'包装'}],'2.14.0+cpu') is None
    assert f.cached_feature(tmp_path,'method','sha','model',[{'name':'包装'}],'2.14.0') is None


def test_frame_paths_cannot_escape_run(tmp_path):
    with pytest.raises(ValueError):f.frame_paths(tmp_path,'abc',[{'name':'../outside.jpg'}]*5)


def test_empty_or_stale_evidence_does_not_launch_worker():
    assert f.current_evidence('unused',None)['status']=='unavailable'
    assert f.current_evidence('unused',{'stale':True})['status']=='unavailable'


def test_label_only_staleness_does_not_require_model_rerun():
    samples=[{'id':'x','source_id':'src','start':0,'end':1}]
    request={'signature':'old-label-signature','samples':samples,'config':{'categories':['A']}}
    visual={'stale':True,'signature':'old-label-signature','media_stamp':'unchanged'}
    assert f.inputs_match(visual,request,{'samples':samples},['A'],'unchanged')
    assert not f.inputs_match(visual,request,{'samples':samples},['B'],'unchanged')
    assert not f.inputs_match(visual,request,{'samples':samples},['A'],'changed-media')
    assert not f.inputs_match(visual,request,{'samples':[dict(samples[0],end=2)]},['A'],'unchanged')
