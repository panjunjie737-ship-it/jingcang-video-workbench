"""Real FFmpeg multi-source mixing checks, with only local generated fixtures."""
from array import array
import copy
import math
from pathlib import Path
import wave

import pytest

from workbench import finishing, finishing_audio as audio, production, service

FFMPEG = Path(r'F:\视频素材\素材库引擎\tools\ffmpeg\bin\ffmpeg.exe')


def wav(path, seconds, frequency=0, amplitude=5000):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, audio.RATE, 0, 'NONE', 'not compressed'))
        stream.writeframes(array('h', (round(amplitude*math.sin(2*math.pi*frequency*i/audio.RATE))
                            for i in range(round(seconds*audio.RATE)))).tobytes())
    return path


def pcm(path):
    with wave.open(str(path), 'rb') as stream:
        result = array('h')
        result.frombytes(stream.readframes(stream.getnframes()))
        return result


@pytest.fixture
def env(tmp_path_factory, monkeypatch):
    if not FFMPEG.is_file():
        pytest.skip('local FFmpeg required')
    root = tmp_path_factory.mktemp('fa')
    files = {'a'*32: wav(root/'music-a.wav', 6, 440), 'b'*32: wav(root/'music-b.wav', 6, 660)}
    monkeypatch.setattr(service, 'settings', lambda: {'data': root})
    monkeypatch.setattr(finishing, '_ffmpeg', lambda: FFMPEG)
    monkeypatch.setattr(finishing, '_music', lambda key: files[key])
    monkeypatch.setattr(finishing, '_duration', lambda path: audio._wav_samples(path)/audio.RATE)
    monkeypatch.setattr(production, 'read', lambda i,p: {'document': {'segments': []}})
    return root, files


def bed(key='B1', asset='a'*32, start=.5, end=1.5, **extra):
    return {'id':key, 'enabled':True, 'asset_id':asset, 'start':start, 'end':end,
            'source_start':0, 'gain_db':-6, 'ducking':False, 'fade_in':.05, 'fade_out':.05} | extra


def effect(key='E1', asset='notice_soft', start=2., **extra):
    return {'id':key, 'enabled':True, 'asset_id':asset, 'start':start, 'gain_db':-12} | extra


def config(music=None, effects=None, legacy=None, duration=4):
    default = dict(finishing.DEFAULT_BGM)
    result = audio.validate(legacy or default, music, effects or [], [], duration)
    result.update(bgm=legacy or default, binding={'total_samples':round(duration*audio.RATE)})
    if legacy and legacy['enabled']:
        result['bgm_sha256'] = service.file_hash(finishing._music(legacy['asset_id']))
    return result


def freeze(env, value, name='export', frequency=0):
    target = env[0]/name
    target.mkdir()
    wav(target/'voiceover.wav', value['binding']['total_samples']/audio.RATE, frequency)
    fields, hashes = audio.freeze(target, value)
    return target, value | fields, hashes


def test_two_beds_and_effect_each_reach_the_correct_interval_and_keep_original_voice(env):
    value = config([bed(), bed('B2', 'b'*32, 2.5, 3.5)], [effect(start=1.8)])
    root, frozen, hashes = freeze(env, value)
    before = (root/'voiceover.wav').read_bytes()
    output = audio.mix_audio(root, frozen, 4*audio.RATE, FFMPEG)
    samples = pcm(output)
    assert len(samples) == 4*audio.RATE
    assert (root/'voiceover.wav').read_bytes() == before
    assert len(frozen['audio_manifest']['clips']) == 3
    assert 'audio-manifest.json' in hashes and len(hashes) == 4
    def energy(a,b):
        block = samples[round(a*audio.RATE):round(b*audio.RATE)]
        return sum(abs(x) for x in block)/len(block)
    assert energy(.65,1.2) > 40
    assert energy(2.65,3.2) > 40
    def frequency(a,b):
        block = samples[round(a*audio.RATE):round(b*audio.RATE)]
        return sum(left <= 0 < right for left,right in zip(block,block[1:])) / (b-a)
    assert abs(frequency(.7,1.2)-440) < 5
    assert abs(frequency(2.7,3.2)-660) < 5
    assert energy(1.82,1.95) > 20
    assert energy(.05,.3) < 1 and energy(3.7,3.95) < 1
    assert sum(abs(x) for x in samples[round(1.82*audio.RATE):round(1.95*audio.RATE)]) > 0


def test_ducked_music_keeps_exact_odd_sample_count_and_all_tracks(env):
    count = 4*audio.RATE+7
    value = config([bed(ducking=True), bed('B2','b'*32,2.2,3.4,ducking=True)],
                   [effect(start=3.5)], duration=count/audio.RATE)
    root, frozen, _ = freeze(env, value, frequency=220)
    before = service.file_hash(root/'voiceover.wav')
    assert audio._wav_samples(audio.mix_audio(root, frozen, count, FFMPEG)) == count
    assert service.file_hash(root/'voiceover.wav') == before
    assert len(list(root.glob('audio-cut-*.wav'))) == 3


def test_explicit_empty_music_does_not_fall_back_to_legacy_and_disabled_effect_is_not_mixed(env):
    legacy = dict(finishing.DEFAULT_BGM, enabled=True, asset_id='a'*32, start=0,end=3)
    value = config([], [effect(enabled=False)], legacy)
    root, frozen, hashes = freeze(env, value, frequency=330)
    assert frozen['audio_manifest']['clips'] == [] and len(hashes) == 1
    assert audio.mix_audio(root, frozen, 4*audio.RATE, FFMPEG).read_bytes() == (root/'voiceover.wav').read_bytes()


def test_effects_can_coexist_with_unchanged_legacy_single_music(env):
    legacy = dict(finishing.DEFAULT_BGM, enabled=True, asset_id='a'*32, start=0,end=3)
    value = config(None, [effect()], legacy)
    root, frozen, _ = freeze(env, value)
    assert [row['id'] for row in frozen['audio_manifest']['clips']] == ['legacy-bgm','E1']
    assert audio._wav_samples(audio.mix_audio(root, frozen, 4*audio.RATE, FFMPEG)) == 4*audio.RATE


@pytest.mark.parametrize('items,cues,match', [
    ([bed(end=5)], [], '超出母版'),
    ([bed(source_start=5.5)], [], '源片段不足'),
    ([bed(),bed('B2',start=1,end=2)], [], '不能重叠'),
    ([bed(fade_in=.8,fade_out=.8)], [], '淡入淡出'),
    ([bed(),bed('B1',start=2,end=3)], [], '重复'),
    ([bed(gain_db=float('nan'))], [], '有限数值'),
    ([], [effect(start=3.9)], '超出母版'),
    ([], [effect(asset='fake_cleaning')], '声音类型'),
])
def test_invalid_ranges_or_sources_cannot_be_silently_omitted(env, items, cues, match):
    with pytest.raises(service.DomainError, match=match):
        config(items,cues)


def test_stale_changed_source_hash_blocks_freeze_without_accepting_replacement(env):
    value = config([bed()])
    path = env[1]['a'*32]
    wav(path,6,880)
    assert '变化' in audio.stale_reasons(value,4)[0]
    with pytest.raises(service.DomainError, match='声音设置需重新核对'):
        freeze(env,value)


def test_changed_frozen_source_and_missing_manifest_clip_are_rejected(env):
    value = config([bed(),bed('B2','b'*32,2,3)])
    root, frozen, _ = freeze(env,value)
    path = root/frozen['audio_manifest']['clips'][1]['file']
    path.write_bytes(path.read_bytes()+b'changed')
    with pytest.raises(service.DomainError, match='冻结声音文件已变化'):
        audio.mix_audio(root,frozen,4*audio.RATE,FFMPEG)
    # A self-consistent rewritten manifest still cannot omit an enabled choice.
    altered = copy.deepcopy(frozen)
    altered['audio_manifest']['clips'].pop()
    service.atomic_json(root/'audio-manifest.json',altered['audio_manifest'])
    altered['audio_manifest_sha256'] = service.file_hash(root/'audio-manifest.json')
    with pytest.raises(service.DomainError, match='遗漏声音片段'):
        audio.mix_audio(root,altered,4*audio.RATE,FFMPEG)


def test_decoder_short_source_is_rejected_even_when_metadata_claims_long_duration(env, monkeypatch):
    wav(env[1]['a'*32],.5,440)
    monkeypatch.setattr(finishing, '_duration', lambda path: 6)
    value = config([bed()])
    root, frozen, _ = freeze(env,value)
    with pytest.raises(service.DomainError, match='实际片段不足'):
        audio.mix_audio(root,frozen,4*audio.RATE,FFMPEG)
    assert not (root/'mixed-audio.wav').exists()


def test_suggestions_skip_drama_and_remain_disabled_and_sparse(env, monkeypatch):
    roles = ['剧情/产品介绍','产品介绍','产品介绍','优惠','结尾美好','效果证明']
    monkeypatch.setattr(production,'read',lambda i,p:{'document':{'segments':[{'role':r} for r in roles]}})
    master = {'production_id':'p','product_id':'x', 'slots':[{'id':f'S{i:03}'} for i in range(1,7)],
        'timeline':[{'id':f'S{i:03}','kind':'voice','start_sample':(i-1)*audio.RATE,'end_sample':i*audio.RATE} for i in range(1,7)],
        'master_structure':{'picture_groups':[{'slot_ids':['S001']}]} }
    proposed = audio.suggestions('p','x',master)
    assert len(proposed) == 3
    assert [row['slot_id'] for row in proposed] == ['S002','S004','S005']
    assert all(row['enabled'] is False for row in proposed)
    catalog = audio.catalog('p','x')
    assert len(catalog['items']) == 3
    assert all(row['sha256'] and row['duration'] < .5 for row in catalog['items'])


def test_tampered_synthesized_tone_is_not_silently_regenerated(env):
    path = audio.effect_audio('p','x','notice_soft')
    original = path.read_bytes()
    path.write_bytes(original+b'changed')
    with pytest.raises(service.DomainError, match='提示音文件变化'):
        audio.effect_audio('p','x','notice_soft')
    assert path.read_bytes() != original
