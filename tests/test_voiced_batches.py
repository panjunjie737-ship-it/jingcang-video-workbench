import json
from collections import Counter

import pytest

from test_workbench import context
from test_batch_plans import setup
from workbench import audio_timeline, batch_plans, db, material_plan, production, service
from workbench import voiced_batches as v


def arranged(context, monkeypatch, duration=3.5, count=3):
    body, choices = setup(context, monkeypatch)
    identifier, product = body['request_id'], body['product_id']
    # Existing batch fixtures deliberately share one placeholder file. These
    # fixtures use real distinct hashes so file-integrity checks are exercised.
    with db.transaction() as conn:
        for row in conn.execute("SELECT * FROM assets WHERE id LIKE 'clip%'").fetchall():
            path = context[1]['data'] / (row['id'] + '.mp4')
            path.write_bytes(('unique-video-fixture:' + row['id']).encode())
            conn.execute('UPDATE assets SET path=?,sha256=? WHERE id=?',
                (str(path), service.file_hash(path), row['id']))
    state = production.read(identifier, product)
    plan = material_plan.get(identifier, product)
    cursor, slots = 0, []
    for slot in plan['slots']:
        samples = round(duration * 32000)
        slots.append({'id': slot['id'], 'start': cursor / 32000, 'end': (cursor + samples) / 32000,
            'start_sample': cursor, 'end_sample': cursor + samples, 'zh': slot['zh'], 'th': slot['th']})
        cursor += samples
    audio = {'slots': slots, 'audio_identity': 'b' * 64, 'audio_sha256': 'c' * 64,
        'audio_source': 'test_segments', 'subtitle_hashes': {'zh': 'd' * 64, 'th': 'e' * 64},
        'total_samples': cursor}
    current = {'signature': 'a' * 64}
    monkeypatch.setattr(audio_timeline, 'load', lambda i, p: (production.read(i, p), production.folder(i), audio, current['signature']))
    choices.update(count=count, minimum_clip_seconds=1, audio_signature=current['signature'])
    return identifier, product, choices, current, audio


def test_real_timeline_multi_shot_constraints_and_no_source_mutation(context, monkeypatch):
    identifier, product, options, _, audio = arranged(context, monkeypatch)
    state_before = (production.folder(identifier) / 'state.json').read_bytes()
    plan_before = material_plan.path(identifier).read_bytes()
    result = v.generate(identifier, product, options, context[2])
    assert result['actual_count'] == 3 and not result['stale'] and result['render_ready']
    assert result['pending_assets'] and not result['final_video']
    assert result['minimum_difference_actual'] >= .4
    assert result['total_samples'] == audio['total_samples']
    assert len(result['slots']) == 6
    assert result['rows'][0]['required_frames'] == 105
    for variant in result['variants']:
        clips = variant['clips']
        assert len(clips) == 12 and len({c['asset_id'] for c in clips}) == 12
        assert clips[0]['timeline_start_frame'] == 0 and clips[-1]['timeline_end_frame'] == 630
        assert all(a['timeline_end_frame'] == b['timeline_start_frame'] for a, b in zip(clips, clips[1:]))
        assert all(c['frames'] >= 30 and c['end'] <= 3 and c['start'] == 0 for c in clips)
        sources = [result['assets'][c['asset_id']]['source_id'] for c in clips]
        assert all(a != b for a, b in zip(sources, sources[1:]))
        source_frames = Counter()
        for c, source in zip(clips, sources):
            source_frames[source] += c['frames']
        assert max(source_frames.values()) / variant['frames'] <= options['max_source_share']
        for slot in result['slots']:
            own = [c for c in clips if c['slot_id'] == slot['id']]
            assert own[0]['timeline_start_frame'] == slot['start_frame']
            assert own[-1]['timeline_end_frame'] == slot['end_frame']
    assert state_before == (production.folder(identifier) / 'state.json').read_bytes()
    assert plan_before == material_plan.path(identifier).read_bytes()
    assert 'path' not in str(result)
    assert v.listing(identifier, product)['items'][0]['id'] == result['id']


def test_actual_missing_capacity_returned_without_fake_long_shot(context, monkeypatch):
    identifier, product, options, _, audio = arranged(context, monkeypatch, duration=13)
    result = v.generate(identifier, product, options, context[2])
    assert result['actual_count'] == 0 and not result['render_ready']
    assert not result['variants'] and len(result['rows']) == 6
    assert all(row['audio_seconds'] == 13 and row['missing_seconds_lower_bound'] == 1 for row in result['rows'])
    assert all(row['capacity_upper_bound_seconds'] == 12 and not row['fit_found'] for row in result['rows'])


def test_audio_material_visual_and_physical_file_change_make_batch_stale(context, monkeypatch):
    identifier, product, options, current, _ = arranged(context, monkeypatch, count=1)
    result = v.generate(identifier, product, options, context[2])
    args = identifier, product, result['id']
    current['signature'] = 'f' * 64
    assert v.get(*args)['stale']
    with pytest.raises(service.DomainError, match='口播版本'):
        v.generate(identifier, product, options, context[2])
    current['signature'] = options['audio_signature']
    assert not v.get(*args)['stale']
    key = next(iter(result['assets']))
    file = service.data_path(db.rows('SELECT path FROM assets WHERE id=?', (key,))[0]['path'])
    previous = file.read_bytes()
    file.write_bytes(b'changed without database update')
    assert key in v.get(*args)['changed_assets']
    file.write_bytes(previous)
    with db.transaction() as conn:
        conn.execute("UPDATE assets SET status='approved',revision=revision+1 WHERE id=?", (key,))
    assert v.get(*args)['stale']
    with db.transaction() as conn:
        conn.execute("UPDATE assets SET status='pending',revision=revision-1 WHERE id=?", (key,))
    assert not v.get(*args)['stale']
    with monkeypatch.context() as patch:
        patch.setattr(v.frame_similarity, 'snapshot', lambda *a: ({}, 'new visual signature'))
        assert v.get(*args)['stale']
    raw = json.loads(material_plan.path(identifier).read_text(encoding='utf-8'))
    raw['slots'][0]['asset_ids'] = raw['slots'][0]['asset_ids'][1:]
    service.atomic_json(material_plan.path(identifier), raw)
    assert v.get(*args)['stale']


def test_noop_revision_and_permissions_preserve_history(context, monkeypatch):
    identifier, product, options, _, _ = arranged(context, monkeypatch, count=1)
    result = v.generate(identifier, product, options, context[2])
    path = v.folder(identifier) / (result['id'] + '.json')
    prior = path.read_bytes()
    raw = json.loads(material_plan.path(identifier).read_text(encoding='utf-8'))
    raw['revision'] += 4
    service.atomic_json(material_plan.path(identifier), raw)
    checked = v.get(identifier, product, result['id'])
    assert not checked['stale'] and checked['current_material_revision'] == 5
    assert path.read_bytes() == prior
    with pytest.raises(service.DomainError):
        v.get(identifier, 'other-product', result['id'])
    with pytest.raises(service.DomainError):
        v.get(identifier, product, '../state')
    with pytest.raises(service.DomainError, match='素材安排'):
        v.generate(identifier, product, options, context[2])


def test_difference_ignores_order_and_extra_shots_do_not_hide_containment():
    same = {'a': {'a', 'same-a'}, 'same-a': {'a', 'same-a'}, 'b': {'b'}, 'c': {'c'}, 'd': {'d'}}
    assert v.difference(['a', 'b'], ['b', 'same-a'], same) == 0
    assert v.difference(['a', 'b'], ['a', 'b', 'c', 'd'], same) == 0
    assert v.difference(['a', 'b'], ['same-a', 'c'], same) == .5


def test_short_utterances_use_cumulative_frame_rounding(context, monkeypatch):
    identifier, product, options, _, audio = arranged(context, monkeypatch, duration=.107, count=1)
    result = v.generate(identifier, product, options, context[2])
    assert result['actual_count'] == 1 and result['total_frames'] == 20
    assert abs(result['total_frames'] / 30 - audio['total_samples'] / 32000) < 1 / 30
    assert [s['end_frame'] for s in result['slots']] == [4, 7, 10, 13, 17, 20]


def test_impossible_source_share_and_search_budget_never_fabricate_variants(context, monkeypatch):
    identifier, product, options, _, _ = arranged(context, monkeypatch, count=1)
    options['max_source_share'] = .1
    result = v.generate(identifier, product, options, context[2])
    assert not result['variants'] and all(row['fit_found'] for row in result['rows'])
    assert result['search_limited']
    options['max_source_share'] = .4
    ticks = iter(range(100000))
    monkeypatch.setattr(v.time, 'monotonic', lambda: next(ticks) * .5)
    result = v.generate(identifier, product, options, context[2])
    assert result['search_limited'] and result['actual_count'] == 0
    assert any(row['search_limited'] for row in result['rows'])
    assert all(row['missing_seconds_lower_bound'] == 0 for row in result['rows'])


@pytest.mark.parametrize('mode', ['same_picture', 'source_overlap'])
def test_duplicates_and_source_overlap_are_not_added_as_capacity(context, monkeypatch, mode):
    identifier, product, options, _, _ = arranged(context, monkeypatch, duration=3.5, count=1)
    original = db.rows("SELECT * FROM assets WHERE id='clip0-0'")[0]
    with db.transaction() as conn:
        if mode == 'same_picture':
            conn.execute("UPDATE assets SET sha256=?,path=? WHERE id LIKE 'clip0-%'", (original['sha256'], original['path']))
        else:
            conn.execute("UPDATE assets SET source_id='source0',start=0,end=3 WHERE id LIKE 'clip0-%'")
    result = v.generate(identifier, product, options, context[2])
    assert result['actual_count'] == 0 and not result['rows'][0]['fit_found']
    # Raw upper bound is not falsely promoted to deduplicated usable footage.
    assert result['rows'][0]['capacity_upper_bound_seconds'] == 12
    assert result['rows'][0]['found_capacity_seconds'] == 3
    assert result['rows'][0]['missing_seconds_lower_bound'] == 0


def test_saved_trim_ranges_and_minimum_shot_length_are_preserved(context, monkeypatch):
    identifier, product, options, _, _ = arranged(context, monkeypatch, duration=2.1, count=1)
    raw = json.loads(material_plan.path(identifier).read_text(encoding='utf-8'))
    for slot in raw['slots']:
        slot['ranges'] = {key: {'start': .5, 'end': 1.7} for key in slot['asset_ids']}
        slot['ranges'][slot['asset_ids'][0]] = {'start': 0, 'end': .4}
    service.atomic_json(material_plan.path(identifier), raw)
    result = v.generate(identifier, product, options, context[2])
    assert result['actual_count'] == 1 and len(result['excluded']) == 6
    assert all(c['start'] == .5 and c['end'] <= 1.7 and c['frames'] >= 30 for c in result['variants'][0]['clips'])
    assert all(len([c for c in result['variants'][0]['clips'] if c['slot_id'] == s['id']]) == 2 for s in result['slots'])


@pytest.mark.parametrize('change', [{'audio_signature': ''}, {'count': 101}, {'minimum_difference': .2},
    {'minimum_clip_seconds': float('nan')}, {'max_source_share': 0}, {'seed': -1}])
def test_options_reject_invalid_input(change):
    with pytest.raises(service.DomainError):
        v.options({'revision': 0, 'audio_signature': 'a' * 64} | change)


def synthetic_search(tmp_path,monkeypatch,durations,choices,needed,share=.4,count=1):
    from workbench import master_workspace
    # These are pure combinatorial fixtures without a persisted production owner;
    # policy/ownership gating is exercised using real state in test_master_workspace.
    monkeypatch.setattr(master_workspace,'ensure_batch_generation_allowed',lambda *a:None)
    owned={key:dict(id=key,source_id=key,source_name=key,start=0,end=duration,actual_duration=duration,sha256=key,
        revision=1,category='fixture',status='pending',quality='ok') for key,duration in durations.items()}
    slots=[dict(id=f'S{i+1:03}',speaker='A',zh='文案',th='ภาษาไทย',requirement='fixture',asset_ids=keys,ranges={}) for i,keys in enumerate(choices)]
    cursor=0;audio_slots=[]
    for slot,seconds in zip(slots,needed):
        end=cursor+round(seconds*32000)
        audio_slots.append(dict(id=slot['id'],start=cursor/32000,end=end/32000,start_sample=cursor,end_sample=end));cursor=end
    audio=dict(slots=audio_slots,total_samples=cursor,audio_identity='b'*64,audio_sha256='c'*64,audio_source='fixture',subtitle_hashes={'zh':'d'*64,'th':'e'*64})
    plan=dict(slots=slots,revision=1,framework_digest='fixture',material={'id':'material'},
              usage_status='ready',usage_schema=1,usage_signature='f'*64,
              usage_snapshot={'fixture':'pure combinatorial solver'},usage_reason='synthetic fixture')
    monkeypatch.setattr(audio_timeline,'load',lambda *a:({'name':'fixture'},tmp_path,audio,'a'*64))
    monkeypatch.setattr(batch_plans,'inspect',lambda *a:(plan,owned,choices,[],[]))
    monkeypatch.setattr(v.frame_similarity,'snapshot',lambda *a:({},'visual'))
    monkeypatch.setattr(v,'asset_unchanged',lambda *a:True)
    monkeypatch.setattr(v,'folder',lambda *a:tmp_path)
    monkeypatch.setattr(v,'get',lambda i,p,b:json.loads((tmp_path/(b+'.json')).read_text(encoding='utf-8')))
    monkeypatch.setattr(material_plan,'usable_range',lambda slot,a:{'start':0,'duration':a['actual_duration']})
    return v.generate('production','product',dict(revision=1,audio_signature='a'*64,count=count,minimum_clip_seconds=1,minimum_difference=.4,max_source_share=share,seed=1,avoid_adjacent_source=True),'actor')


def test_fair_options_leave_shared_key_for_constrained_later_slot(tmp_path,monkeypatch):
    keys=[f'k{i:02}' for i in range(40)]
    result=synthetic_search(tmp_path,monkeypatch,{key:1 for key in keys},[keys,['k00']],[3,1],count=3)
    assert result['actual_count']==3
    assert result['minimum_difference_actual']>=.4
    for variant in result['variants']:
        assert variant['clips'][-1]['asset_id']=='k00'
        assert all(clip['asset_id']!='k00' for clip in variant['clips'][:-1])
        assert len(set(variant['asset_ids']))==4
        assert variant['clips'][0]['timeline_start_frame']==0 and variant['clips'][-1]['timeline_end_frame']==120


def test_frame_allocation_can_add_shot_to_satisfy_source_share(tmp_path,monkeypatch):
    result=synthetic_search(tmp_path,monkeypatch,{key:5 for key in 'ABC'},[list('ABC')],[6])
    assert result['actual_count']==1
    clips=result['variants'][0]['clips']
    assert len(clips)==3 and sum(c['frames'] for c in clips)==180
    assert all(30<=clip['frames']<=72 for clip in clips)
    assert result['variants'][0]['max_source_share_actual']<=.4


def test_diversity_bound_uses_full_eligible_union_and_searches_one(tmp_path,monkeypatch):
    result=synthetic_search(tmp_path,monkeypatch,{key:1 for key in 'ABCDEF'},[list('ABC'),list('DEF')],[3,3],share=1,count=3)
    bound=result['diversity_bound']
    assert bound['eligible_unique_candidates']==6 and bound['minimum_shots_per_variant']==6
    assert bound['pairwise_difference_upper_bound']==0
    assert bound['required_candidates_at_current_minimum']==9 and bound['additional_candidates_at_current_minimum']==3
    assert result['actual_count']==1 and result['searched_count']==1 and result['requested_count']==3
    assert result['count_limited_by_diversity']
    assert not result['search_limited']  # A proved count limit is not a timeout.


def test_diversity_upper_bound_is_safe_for_unequal_variant_lengths():
    import itertools
    universe=list('ABCDEFG');minimum=4
    alternatives=[set(keys) for length in range(minimum,len(universe)+1) for keys in itertools.combinations(universe,length)]
    upper=v.diversity_upper_bound(len(universe),minimum)
    for a in alternatives:
        for b in alternatives:
            actual=1-len(a&b)/min(len(a),len(b))
            assert actual<=upper+1e-9
    assert v.difference(list('ABCDE'),list('ABCDEFG'),{key:{key} for key in universe})==0
    assert v.diversity_upper_bound(100,4)==1 and v.diversity_upper_bound(3,4)==0


def test_partial_difference_uses_largest_possible_denominator_and_keeps_boundary():
    bits = {key: 1 << i for i, key in enumerate('ABCDEFGHI')}
    def group(keys):
        return {'mask': sum(bits[key] for key in keys), 'clips': list(keys)}
    previous = group('ABCDE')['mask']
    # The long alternative remains possible even though a short alternative
    # would have a smaller denominator and a much lower difference.
    upper = v.partial_difference_upper_bound(bits['A'], [[group('B'), group('FGHI')]], previous)
    assert upper == pytest.approx(.8)
    boundary = v.partial_difference_upper_bound(group('ABC')['mask'], [[group('F')], [group('G')]], previous)
    assert boundary == pytest.approx(.4)
    assert not boundary + 1e-9 < .4


def test_partial_difference_never_prunes_a_feasible_exhaustive_completion():
    import itertools
    import random
    rng = random.Random(10202)
    universe = list(range(9))
    checked = 0
    for _ in range(300):
        previous = set(rng.sample(universe, rng.randint(3, 7)))
        selected = set(rng.sample(universe, rng.randint(0, 2)))
        available = sorted(set(universe) - selected)
        domains = [[set(rng.sample(available, rng.randint(1, 3)))
                    for _ in range(rng.randint(1, 4))]
                   for _ in range(rng.randint(1, 3))]
        mask = lambda keys: sum(1 << key for key in keys)
        remaining = [[{'mask': mask(keys), 'clips': list(keys)} for keys in groups] for groups in domains]
        upper = v.partial_difference_upper_bound(mask(selected), remaining, mask(previous))
        for completion in itertools.product(*domains):
            ids = selected | set().union(*completion)
            if len(ids) != len(selected) + sum(map(len, completion)):
                continue  # Complete variants cannot repeat the same ID.
            actual = 1 - len(ids & previous) / min(len(ids), len(previous))
            assert upper + 1e-9 >= actual
            checked += 1
    assert checked > 300


def test_generate_prunes_impossible_reuse_before_reaching_difference_leaf(tmp_path, monkeypatch):
    pruned = []
    original = v.partial_difference_upper_bound
    def audited_bound(*args):
        value = original(*args)
        if value + 1e-9 < .4:
            pruned.append(value)
        return value
    monkeypatch.setattr(v, 'partial_difference_upper_bound', audited_bound)
    # Four forced IDs out of five always means at most 20% difference, despite
    # the full union being large enough to pass the coarse count upper bound.
    monkeypatch.setattr(v, 'difference', lambda *args: pytest.fail('Impossible branch reached a complete comparison'))
    result = synthetic_search(tmp_path, monkeypatch, {key: 1 for key in 'ABCDEFGH'},
        [['A'], ['B'], ['C'], ['D'], list('EFGH')], [1] * 5, share=1, count=2)
    assert result['actual_count'] == 1 and pruned
    assert not result['count_limited_by_diversity']
    assert all(value == pytest.approx(.2) for value in pruned)
    assert result['visited'] < 220


def test_generate_retains_a_pair_at_exactly_forty_percent(tmp_path, monkeypatch):
    result = synthetic_search(tmp_path, monkeypatch, {key: 1 for key in 'ABCDEFG'},
        [['A'], ['B'], ['C'], list('DF'), list('EG')], [1] * 5, share=1, count=2)
    assert result['actual_count'] == 2
    assert result['minimum_difference_actual'] == pytest.approx(.4)
    assert all(len(variant['asset_ids']) == 5 for variant in result['variants'])


def test_partial_id_bound_still_defers_near_picture_rejection_to_final_matching(tmp_path, monkeypatch):
    aliases = {'X': 'C', 'Y': 'D'}
    monkeypatch.setattr(batch_plans, 'same_picture',
        lambda a, b: aliases.get(a['id'], a['id']) == aliases.get(b['id'], b['id']))
    checked = []
    original = v.difference
    def audited_difference(*args):
        result = original(*args)
        checked.append(result)
        return result
    monkeypatch.setattr(v, 'difference', audited_difference)
    result = synthetic_search(tmp_path, monkeypatch, {key: 1 for key in 'ABCDXY'},
        [['A'], ['B'], list('CX'), list('DY')], [1] * 4, share=1, count=2)
    # Different IDs alone could look 50% different, but all four pictures match.
    assert result['actual_count'] == 1
    assert checked and max(checked) == 0
