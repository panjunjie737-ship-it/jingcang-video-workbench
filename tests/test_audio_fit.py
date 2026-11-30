from workbench import audio_fit as f

def fixtures(durations,needs):
    owned={};slots=[];choices=[];voice=[];cursor=0
    for i,durs in enumerate(durations):
        ids=[]
        for j,dur in enumerate(durs):
            key=f'{i}-{j}';ids.append(key);owned[key]={'id':key,'sha256':key,'source_id':key,'source_name':key,
                'start':0,'end':dur,'actual_duration':dur}
        slot={'id':f'S{i+1:03d}','asset_ids':ids,'speaker':'角色','zh':'测试','th':'ทดสอบ'};slots.append(slot);choices.append(ids)
        count=round(needs[i]*32000);voice.append({'start_sample':cursor,'end_sample':cursor+count,'start':cursor/32000,'end':(cursor+count)/32000});cursor+=count
    return {'slots':slots},owned,choices,{'slots':voice},{}

def test_multiple_shots_fill_real_duration_without_loop_or_tiny_tail():
    args=fixtures([[2.5,2,1.4],[3]],[3.6,2.137]);r=f.fit(*args)
    assert r['fit_found'] and len(r['rows'][0]['clips'])==2
    assert r['total_frames']==173 and abs(r['total_frames']/30-5.737)<1/30
    assert all(c['frames']>=30 and c['frames']<=c['available_frames'] for row in r['rows'] for c in row['clips'])
    assert sum(c['frames'] for row in r['rows'] for c in row['clips'])==r['total_frames']

def test_not_enough_never_stretches_and_cropped_ranges_used():
    args=fixtures([[1.1,1.2]],[4]);args[0]['slots'][0]['ranges']={'0-0':{'start':.1,'end':1.1}}
    r=f.fit(*args);assert not r['fit_found'] and not r['rows'][0]['clips'] and r['rows'][0]['missing_seconds']>=1.8

def test_duplicate_content_not_capacity_and_global_shared_candidate_conflict():
    args=fixtures([[2,2]],[3]);args[1]['0-1']['sha256']='0-0'
    r=f.fit(*args);assert not r['fit_found']
    args=fixtures([[3],[3]],[2,2]);args[1]['1-0']['sha256']='0-0'
    r=f.fit(*args);assert not r['fit_found'] and all(row['fit_found'] for row in r['rows'])

def test_short_real_utterance_permitted_and_no_cumulative_frame_drift():
    args=fixtures([[2]]*50,[.107]*50);r=f.fit(*args)
    assert r['fit_found'] and r['total_frames']==161
    assert all(c['frames']>=3 for row in r['rows'] for c in row['clips'])
