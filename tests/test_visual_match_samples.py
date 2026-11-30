import hashlib
import json
from pathlib import Path
import pytest
from workbench import visual_match_samples as s

def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()

@pytest.fixture
def case(tmp_path, monkeypatch):
    video = tmp_path/'clip.mp4'; video.write_bytes(b'clip')
    calls=[]
    def extract(path, segments, folder, count):
        calls.append(path); folder.mkdir(parents=True, exist_ok=True)
        row=segments[0]; row['frames']=[]; row['frame_samples']=[]
        for i in range(count):
            target=folder/f'f{i}.jpg'; target.write_bytes(bytes([i]))
            row['frames'].append(str(target)); row['frame_samples'].append({'actual':(i+1)*.25})
        row['frame_quality']='ok'
    monkeypatch.setattr(s,'extract_frames',extract)
    return {'id':'a'*32,'path':str(video),'sha256':digest(video),'actual_duration':1},tmp_path/'cache',calls

def test_imported_clip_gets_distinct_frames_and_reuses_bound_cache(case):
    asset,root,calls=case
    frames=s.material_frames(asset,root)
    assert len(frames)==3 and len(set(frames))==3
    assert s.material_frames(asset,root)==frames and len(calls)==1

def test_source_change_does_not_reuse_old_frames(case):
    asset,root,calls=case; s.material_frames(asset,root)
    Path(asset['path']).write_bytes(b'changed')
    with pytest.raises(ValueError,match='content'):s.material_frames(asset,root)
    assert len(calls)==1

def test_modified_cached_frame_is_rebuilt(case):
    asset,root,calls=case; frames=s.material_frames(asset,root)
    Path(frames[0]).write_bytes(b'corrupt')
    s.material_frames(asset,root)
    assert len(calls)==2

def test_duplicate_pts_are_not_counted_as_multiple_observations(case,monkeypatch):
    asset,root,calls=case; original=s.extract_frames
    def duplicate(*args):
        original(*args)
        args[1][0]['frame_samples']=[{'actual':.25}]*3
    monkeypatch.setattr(s,'extract_frames',duplicate)
    with pytest.raises(ValueError,match='distinct'):s.material_frames(asset,root)

@pytest.mark.parametrize('duration',[0,-1,float('nan'),float('inf')])
def test_bad_duration_rejected(case,duration):
    asset,root,calls=case;asset['actual_duration']=duration
    with pytest.raises(ValueError):s.material_frames(asset,root)
    assert not calls

def test_corrupt_manifest_and_outside_frame_never_used(case,tmp_path):
    asset,root,calls=case; s.material_frames(asset,root)
    manifest=next(root.rglob('samples.json')); body=json.loads(manifest.read_text())
    body['frames'][0]['path']='../../outside.jpg'; manifest.write_text(json.dumps(body))
    s.material_frames(asset,root)
    assert len(calls)==2
