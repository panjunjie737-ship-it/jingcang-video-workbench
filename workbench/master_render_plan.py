"""Compile an enriched master snapshot without I/O, state changes or media paths.

All boundaries are half-open. Audio samples are authoritative; video boundaries
are ceil(cumulative samples * 30 / 32000), never rounded per clip. This plan is
for an internal review render, not evidence of editorial approval. The caller
must still resolve owned media and verify hashes/durations before rendering.
"""
import math
import re

RATE = 32000
FPS = 30
MAX_SAMPLES = RATE * 600


class _Invalid(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise _Invalid(message)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _frame(sample):
    return (sample * FPS + RATE - 1) // RATE


def _axis(row, total, prefix=''):
    a, b = row.get(prefix + 'start_sample'), row.get(prefix + 'end_sample')
    _require(type(a) is int and type(b) is int and 0 <= a < b <= total,
             '母版采样范围无效')
    for key, value in (('start', a), ('end', b)):
        if prefix + key in row:
            seconds = row[prefix + key]
            _require(_number(seconds) and abs(seconds - value / RATE) < 1e-7,
                     '母版秒数与采样范围不一致')
    return a, b


def _span(start, end):
    _require(_number(start) and _number(end) and 0 <= start < end <= 3600,
             '媒体局部范围无效')
    return float(start), float(end)


def _id(value, prefix):
    _require(isinstance(value, str) and re.fullmatch(prefix + r'[0-9]{3}', value),
             '母版段落或剧情组编号无效')
    return value


def _stamp(a, b):
    return {'start': a / RATE, 'end': b / RATE, 'start_sample': a, 'end_sample': b,
            'start_frame': _frame(a), 'end_frame': _frame(b)}


def compile(master):
    """Return a path-free, sample-exact plan; invalid snapshots fail closed.

    ``segments`` plus ``gaps`` partition the whole master. ``slots`` contains
    only the voice rows on the new master axis, so inserted silent footage does
    not acquire invented subtitles. Pending assets are allowed in a review
    render, while any gap, stale binding or sub-frame segment blocks it.
    """
    result = {'total_samples': 0, 'sample_rate': RATE, 'frames': 0, 'segments': [],
              'slots': [], 'gaps': [], 'can_render_review': False,
              'blocking_reasons': [], 'pending_assets': [],
              'warnings': ['仅为内部母版检查计划，不代表内容、品牌、字幕或音画已经审核通过。']}
    try:
        _require(isinstance(master, dict), '母版数据格式无效')
        audio = master.get('master_audio', {})
        _require(isinstance(audio, dict), '母版音轨信息无效')
        total = audio.get('total_samples')
        _require(type(total) is int and 0 < total <= MAX_SAMPLES, '真实母版采样总数尚不可用')
        result.update(total_samples=total, frames=_frame(total))
        _require(audio.get('sample_rate') == RATE, '母版音轨必须为 32000Hz')
        original_audio = master.get('audio', {})
        _require(isinstance(original_audio, dict), '原口播信息格式无效')
        _require(audio.get('ready') is True and original_audio.get('ready') is True,
                 '真实母版音轨或原口播尚未就绪')
        structures = master.get('master_structure', {})
        plan = master.get('picture_plan', {})
        _require(isinstance(structures, dict) and isinstance(plan, dict), '母版结构或画面计划格式无效')
        for label, value in [('母版', master), ('母版结构', structures),
                             ('保留策略', master.get('policy', {})), ('画面计划', plan),
                             ('音画对齐', master.get('alignment', {}))]:
            _require(isinstance(value, dict), label + '格式无效')
            _require(not value.get('stale'), label + '已过期，请重新核对')
        _require(plan.get('available') is not False, '画面计划当前不可用')
        for record, expected in [
                (structures, {'document_digest': master.get('document_digest'),
                              'audio_signature': master.get('audio_signature')}),
                (plan.get('bindings', {}), {'document_digest': master.get('document_digest'),
                   'audio_signature': master.get('audio_signature'),
                   'master_signature': structures.get('signature') or audio.get('signature')})]:
            _require(isinstance(record, dict), '母版版本绑定格式无效')
            for key, current in expected.items():
                _require(key not in record or record[key] == current, '母版版本绑定不一致：' + key)
        if plan.get('saved_bindings') is not None:
            _require(plan['saved_bindings'] == plan.get('bindings'), '已保存画面计划绑定已变化')
        if structures.get('signature'):
            _require(structures['signature'] == audio.get('signature'), '母版结构与音轨签名不一致')

        timeline, source_slots = master.get('timeline'), master.get('slots')
        _require(isinstance(timeline, list) and 1 <= len(timeline) <= 400,
                 '真实母版时轴缺失')
        _require(isinstance(source_slots, list) and 1 <= len(source_slots) <= 200,
                 '母版文案段落缺失')
        indexed = {}
        for row in source_slots:
            _require(isinstance(row, dict), '母版文案段落格式无效')
            key = _id(row.get('id'), 'S')
            _require(key not in indexed, '母版文案段落重复')
            indexed[key] = row
        rows, voice_ids, seen, cursor = {}, [], set(), 0
        for row in timeline:
            _require(isinstance(row, dict) and row.get('kind') in ('voice', 'reference_only'),
                     '母版时轴段类型无效')
            key = _id(row.get('id'), 'S' if row['kind'] == 'voice' else 'I')
            _require(key not in seen, '母版时轴段编号重复')
            seen.add(key)
            a, b = _axis(row, total)
            _require(a == cursor, '母版时轴存在缺段、重叠或顺序错误')
            rows[key], cursor = row, b
            if row['kind'] == 'voice':
                _require(key in indexed, '母版时轴包含不属于当前文案的口播')
                _require(_axis(indexed[key], total, 'master_') == (a, b), '口播与母版时轴范围不一致')
                voice_ids.append(key)
                _require(all(isinstance(row.get(k, ''), str) for k in ('zh', 'th', 'speaker')),
                         '母版字幕或说话人格式无效')
                speech_a = row.get('speech_start_sample', indexed[key].get('speech_start_sample', a))
                speech_b = row.get('speech_end_sample', indexed[key].get('speech_end_sample', b))
                _require(type(speech_a) is int and type(speech_b) is int and
                         a <= speech_a < speech_b <= b, '实际发声范围超出母版片段')
                result['slots'].append({'id': key, **_stamp(speech_a, speech_b),
                                        **{k: row.get(k, '') for k in ('zh', 'th', 'speaker')}})
        _require(cursor == total and voice_ids == list(indexed), '母版时轴未完整覆盖当前口播及总时长')

        reference = master.get('reference', {})
        _require(isinstance(reference, dict), '原片信息格式无效')
        ref_ready = reference.get('available') is True and _number(reference.get('duration'))
        ref_duration = reference.get('duration') if ref_ready else 0
        used_rows, memberships, group_at = set(), {}, {}
        groups = structures.get('picture_groups', [])
        insertions = structures.get('insertions', [])
        _require(isinstance(groups, list) and len(groups) <= 20 and isinstance(insertions, list)
                 and len(insertions) <= 20, '剧情组或独立插入段格式无效')
        group_media = plan.get('group_media', [])
        _require(isinstance(group_media, list) and len(group_media) <= 1, '剧情组净版列表无效')
        variants = {}
        for media in group_media:
            _require(isinstance(media, dict) and media.get('group_id') == 'G001' and
                     media.get('applied') is True and not media.get('stale') and
                     media.get('available') is True and media.get('mapping') == 'identity-pts-v1',
                     '剧情组净版未生效或已过期')
            for field in ('variant_id', 'variant_sha256', 'original_sha256', 'mapping_signature'):
                _require(isinstance(media.get(field), str) and re.fullmatch(r'[a-f0-9]{64}', media[field]),
                         '剧情组净版内容绑定无效')
            _require(media['variant_id'] == media['variant_sha256'] and
                     media['original_sha256'] == reference.get('sha256'), '净版来源或原片绑定不一致')
            variants[media['group_id']] = media
        declared_insertions = {}
        for item in insertions:
            _require(isinstance(item, dict), '独立原片段格式无效')
            key = _id(item.get('id'), 'I')
            _require(key not in declared_insertions, '独立原片段重复')
            declared_insertions[key] = item
        timeline_ids = [r['id'] for r in timeline]
        group_ids = set()
        for group in groups:
            _require(isinstance(group, dict), '连续剧情组格式无效')
            gid = _id(group.get('id'), 'G')
            _require(gid not in group_ids and group.get('mode') == 'locked', '连续剧情组重复或未锁定')
            group_ids.add(gid)
            members = group.get('slot_ids')
            _require(isinstance(members, list) and members and all(isinstance(k, str) and k in indexed for k in members)
                     and len(set(members)) == len(members), '连续剧情组口播编号无效')
            _require(not set(members).intersection(memberships), '口播被重复归入剧情组')
            group_rows = [r for r in timeline if (r.get('master_group_id') or r.get('picture_group_id')) == gid]
            _require([r['id'] for r in group_rows if r['kind'] == 'voice'] == members,
                     '连续剧情组与母版口播映射不一致')
            tails = [r for r in group_rows if r['kind'] == 'reference_only']
            _require(len(tails) <= 1 and (not tails or group_rows[-1] is tails[0]), '剧情组无台词余量位置错误')
            expected_ids = members + [r['id'] for r in tails]
            pos = timeline_ids.index(members[0])
            _require(timeline_ids[pos:pos + len(expected_ids)] == expected_ids,
                     '连续剧情组在母版时轴中不连续')
            _require(not set(expected_ids).intersection(declared_insertions), '剧情组与独立插入重复')
            a, b = group_rows[0]['start_sample'], group_rows[-1]['end_sample']
            start, end = _span(group.get('reference_start'), group.get('reference_end'))
            _require(abs((end - start) - (b - a) / RATE) < 1e-7, '连续剧情组时长与原片范围不一致')
            for row in group_rows:
                expected_start = start + (row['start_sample'] - a) / RATE
                expected_end = start + (row['end_sample'] - a) / RATE
                _require(_number(row.get('master_reference_start')) and _number(row.get('master_reference_end'))
                         and abs(row['master_reference_start'] - expected_start) < 1e-7
                         and abs(row['master_reference_end'] - expected_end) < 1e-7,
                         '连续剧情组源画面映射有遗漏或重复')
            for key in members:
                selection = indexed[key].get('picture_plan', {})
                _require(isinstance(selection, dict), '分段画面计划格式无效')
                _require(not selection.get('stale') and selection.get('status') not in ('assigned', 'stale'),
                         '保留剧情组不能被单段画面计划覆盖')
                memberships[key] = gid
            media = variants.get(gid)
            if media:
                _require(media.get('source_start') == start and media.get('source_end') == end,
                         '剧情组净版不能改变保留区间')
            group_at[members[0]] = (group, a, b, start, end, expected_ids)
            used_rows.update(expected_ids)

        _require(set(variants).issubset(group_ids), '净版引用不存在的剧情组')
        pieces, pending = [], set()

        def gap(key, a, b, reason):
            if a < b:
                value = {'slot_id': key, 'kind': 'gap', **_stamp(a, b), 'reason': reason}
                result['gaps'].append(value)
                pieces.append(value)

        def segment(key, kind, a, b, start, end, playback_rate=1, **extra):
            start, end = _span(start, end)
            _require(_number(playback_rate) and .8 <= playback_rate <= 1 and
                     (kind == 'reference' or playback_rate == 1), '原片画面最低0.8倍，其他素材保持原速')
            _require(abs((end - start) / playback_rate - (b - a) / RATE) <= 1 / RATE,
                     key + '媒体范围与母版采样长度不一致')
            if kind == 'reference':
                _require(ref_ready and end <= ref_duration + 1e-7, key + '原片不可用或选用范围越界')
            value = {'slot_id': key, 'kind': kind, 'source_start': start, 'source_end': end,
                     'playback_rate': playback_rate, **_stamp(a, b), 'pending_review': True, **extra}
            if (b - a) * FPS < RATE or value['end_frame'] <= value['start_frame']:
                result['blocking_reasons'].append(key + '包含不足一帧的画面片段，不能静默丢弃或补帧')
            if kind == 'asset' and value['pending_review']:
                pending.add(value['asset_id'])
            result['segments'].append(value)
            pieces.append(value)

        previous_voice = None
        for row in timeline:
            key, a, b = row['id'], row['start_sample'], row['end_sample']
            if row['kind'] == 'voice':
                previous_voice = key
            if key in group_at:
                group, a, b, start, end, ids = group_at[key]
                variant = variants.get(group['id'])
                extra = ({k: variant[k] for k in ('variant_id', 'variant_sha256', 'original_sha256', 'mapping_signature')}
                         if variant else {})
                segment(key, 'reference', a, b, start, end, group_id=group['id'],
                        slot_ids=list(group['slot_ids']), timeline_ids=list(ids), **extra)
                continue
            if key in used_rows:
                continue
            _require(not (row.get('master_group_id') or row.get('picture_group_id')),
                     '母版时轴引用未声明的连续剧情组')
            if row['kind'] == 'reference_only':
                item = declared_insertions.pop(key, None)
                _require(item is not None and item.get('mode') == 'locked' and item.get('audio_mode') == 'silent'
                         and item.get('after_slot') == previous_voice, '独立原片插入位置或声明不一致')
                start, end = _span(item.get('reference_start'), item.get('reference_end'))
                _require(row.get('master_reference_start') == start and row.get('master_reference_end') == end,
                         '独立原片源范围与母版映射不一致')
                segment(key, 'reference', a, b, start, end, after_slot=previous_voice)
                continue
            slot = indexed[key]
            selection = slot.get('picture_plan', {})
            _require(isinstance(selection, dict), '分段画面计划格式无效')
            status = selection.get('status', 'unassigned')
            _require(not selection.get('stale') and status != 'stale', key + '已选画面计划过期')
            _require(status in ('assigned', 'unassigned', 'locked'), key + '画面计划状态无效')
            if status == 'assigned':
                clips = selection.get('segments')
                _require(selection.get('applied') is True and isinstance(clips, list) and 1 <= len(clips) <= 100,
                         key + '已选画面尚未应用或片段缺失')
                cursor = a
                for clip in clips:
                    _require(isinstance(clip, dict) and clip.get('kind') in ('asset', 'reference', 'gap'),
                             key + '已选画面片段格式无效')
                    ca, cb = _axis(clip, total)
                    _require(ca == cursor and cb <= b, key + '已选画面存在缺段、重叠或越界')
                    _require(clip.get('playback_rate', 1) == 1, '当前母版只支持原速画面')
                    if clip['kind'] == 'gap':
                        gap(key, ca, cb, '已选画面不足当前口播时长')
                    else:
                        extra = {'pending_review': clip.get('pending_review') is not False}
                        if clip['kind'] == 'asset':
                            _require(isinstance(clip.get('asset_id'), str)
                                     and re.fullmatch(r'[a-f0-9]{32}', clip['asset_id'])
                                     and isinstance(clip.get('asset_sha256'), str)
                                     and re.fullmatch(r'[a-f0-9]{64}', clip['asset_sha256']),
                                     key + '素材编号或内容签名无效')
                            extra.update(asset_id=clip['asset_id'], asset_sha256=clip['asset_sha256'])
                            if clip.get('asset_status') not in (None, 'approved'):
                                extra['pending_review'] = True
                        segment(key, clip['kind'], ca, cb, clip.get('source_start'), clip.get('source_end'), **extra)
                    cursor = cb
                gap(key, cursor, b, '已选画面没有覆盖本段剩余时长')
            else:
                start = row.get('master_reference_start', slot.get('master_reference_start', slot.get('reference_start')))
                end = row.get('master_reference_end', slot.get('master_reference_end', slot.get('reference_end')))
                covered = row.get('master_covered_duration', slot.get('master_covered_duration'))
                if start is None or end is None or not ref_ready:
                    gap(key, a, b, '原片画面范围缺失或原片不可用')
                    continue
                start, end = _span(start, end)
                rate = row.get('picture_playback_rate', slot.get('picture_playback_rate', 1))
                _require(_number(rate) and .8 <= rate <= 1, key + '原片画面倍率必须在0.8至1之间')
                available = max(0, min(end, ref_duration) - start) / rate
                if covered is not None:
                    _require(_number(covered) and covered >= 0, '原片可用画面时长无效')
                    available = min(available, covered)
                count = min(b - a, math.floor(available * RATE + 1e-7))
                # Aligned PCM boundaries are quantized to whole samples. A
                # fractional sample is not a missing frame; retain the exact
                # source endpoint instead of borrowing beyond its half-open span.
                aligned = 'picture_playback_rate' in row or 'picture_playback_rate' in slot
                if aligned and 0 < b - a - available * RATE <= 1 + 1e-7:
                    count = b - a
                if count:
                    source_stop = min(end, ref_duration, start + count / RATE * rate)
                    segment(key, 'reference', a, a + count, start, source_stop, playback_rate=rate)
                gap(key, a + count, b, '原片画面短于当前口播，需补充画面')
        _require(not declared_insertions, '独立原片声明未出现在母版时轴')
        cursor = 0
        for piece in pieces:
            _require(piece['start_sample'] == cursor, '编译后的画面计划存在缺段或重复')
            cursor = piece['end_sample']
        _require(cursor == total, '编译后的画面计划未覆盖母版总长度')
        if result['gaps']:
            result['blocking_reasons'].append('母版仍有画面缺口，不能导出完整检查片')
        result['pending_assets'] = sorted(pending)
        if pending:
            result['warnings'].append('使用了待审核素材；检查片不改变素材审核状态。')
        if any(s['kind'] == 'reference' for s in result['segments']):
            result['warnings'].append('仍包含原片画面；硬字幕、品牌和语义需另行核对。')
        result['blocking_reasons'] = list(dict.fromkeys(result['blocking_reasons']))
        result['can_render_review'] = not result['blocking_reasons']
    except _Invalid as error:
        result.update(segments=[], slots=[], pending_assets=[], can_render_review=False,
                      blocking_reasons=[str(error)])
        total = result['total_samples']
        result['gaps'] = ([{'slot_id': None, 'kind': 'gap', **_stamp(0, total),
                           'reason': '输入母版未通过一致性检查'}] if total else [])
    return result
