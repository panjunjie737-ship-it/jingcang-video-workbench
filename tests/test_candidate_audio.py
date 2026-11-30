"""Candidate TTS is an audition, never formal text/audio adoption."""
import copy
import hashlib
import importlib
import importlib.util
import json
import threading
import wave

import pytest

from test_alignment_review import context as review_context, _body as review_body
from workbench import alignment_review, minimax_audio, production, service


def module():
    assert importlib.util.find_spec('workbench.candidate_audio') is not None, '候选配音试听模块尚未实现'
    return importlib.import_module('workbench.candidate_audio')


@pytest.fixture
def env(review_context, monkeypatch, tmp_path):
    env = review_context
    candidate = alignment_review.save_candidate(env['id'], env['product'], 'S003', review_body(env), 'editor')['candidate']
    env['candidate'] = candidate
    env['body'] = {'plan_id': env['plan']['plan_id'], 'document_digest': env['plan']['document_digest'],
                   'candidate_id': candidate['candidate_id'], 'revision': candidate['revision']}
    source = tmp_path / 'provider-audition.wav'
    def wav(seconds=4):
        with wave.open(str(source), 'wb') as audio:
            audio.setparams((1, 2, 32000, 0, 'NONE', 'not compressed'))
            audio.writeframes(b'\x01\x00' * round(seconds * 32000))
    wav(); calls = []
    monkeypatch.setattr(minimax_audio, 'configured', lambda: True)
    monkeypatch.setattr(minimax_audio, 'cache_scope', lambda: 'private-account-scope-A')
    def preview(text, voice):
        calls.append((text, voice))
        if env.get('during_request'): env['during_request']()
        return {'id': 'c' * 64, 'cached': False, 'text': text, 'provider': 'hashsight', 'usage_characters': 40}
    monkeypatch.setattr(minimax_audio, 'preview', preview)
    monkeypatch.setattr(minimax_audio, 'preview_file', lambda identifier: source)
    monkeypatch.setattr(minimax_audio, 'request', lambda *args: pytest.fail('real paid request forbidden'))
    env.update(provider_file=source, calls=calls, wav=wav)
    return env


def formal_bytes(env):
    return {name: (env['root'] / name).read_bytes() for name in ('state.json', 'master-alignment-plan.json', 'alignment-review.json')}


def test_get_missing_is_read_only_and_does_not_generate(env):
    api = module(); before = sorted(env['root'].iterdir())
    result = api.get(env['id'], env['product'], 'S003')
    assert result['status'] == 'missing' and not env['calls']
    assert sorted(env['root'].iterdir()) == before


def test_generate_uses_complete_saved_text_real_wav_duration_and_bounded_alignment(env):
    api = module(); before = formal_bytes(env)
    result = api.generate(env['id'], env['product'], 'S003', env['body'], 'editor')
    assert result['status'] == 'ready' and len(result['audio_id']) == 64
    assert result['duration_sec'] == 4.0 and result['usage_characters'] == 40
    assert env['calls'] == [(env['candidate']['th'], 'test')]
    assert result['text'] == env['candidate']['th'] and result['voice'] == 'test'
    assert result['preview_only'] and not result['committed']
    fit = result['alignment']
    assert fit['source_duration_sec'] == 2 and fit['required_voice_speed'] == 2
    assert fit['voice_speed'] == 1.5 and fit['picture_speed'] == .8
    assert fit['output_duration_sec'] == pytest.approx(8 / 3)
    assert fit['gap_sec'] == pytest.approx(1 / 6) and fit['status'] == 'gap'
    assert '未剪气口' in result['message']
    assert formal_bytes(env) == before
    assert alignment_review.get(env['id'], env['product'])['slots'][2]['candidate']['status'] == 'pending'


def test_repeated_generate_uses_validated_cache_and_artifact_is_owned(env):
    api = module()
    first = api.generate(env['id'], env['product'], 'S003', env['body'], 'editor')
    second = api.generate(env['id'], env['product'], 'S003', env['body'], 'editor')
    assert second['audio_id'] == first['audio_id'] and second['cached']
    assert len(env['calls']) == 1
    path = api.artifact(env['id'], env['product'], 'S003', first['audio_id'])
    assert path.read_bytes() == env['provider_file'].read_bytes()
    loaded = api.get(env['id'], env['product'], 'S003')
    assert loaded['audio_id'] == first['audio_id'] and loaded['status'] == 'ready'
    assert 'private-account' not in json.dumps(loaded) and 'provider-audition' not in json.dumps(loaded)
    with pytest.raises(service.DomainError): api.artifact(env['id'], env['product'], 'S002', first['audio_id'])
    with pytest.raises(service.DomainError): api.artifact(env['id'], 'wrong-product', 'S003', first['audio_id'])
    with pytest.raises(service.DomainError): api.artifact(env['id'], env['product'], 'S003', '../source')


@pytest.mark.parametrize('seconds,voice,picture', [(1, 1, 1), (2.4, 1.2, 1), (3.6, 1.5, 5/6)])
def test_alignment_prefers_voice_speed_and_only_then_slows_picture(env, seconds, voice, picture):
    env['wav'](seconds)
    result = module().generate(env['id'], env['product'], 'S003', env['body'], 'editor')
    assert result['alignment']['voice_speed'] == pytest.approx(voice)
    assert result['alignment']['picture_speed'] == pytest.approx(picture)
    assert result['alignment']['gap_sec'] == pytest.approx(0)
    assert result['alignment']['status'] == 'fits'


@pytest.mark.parametrize('changes', [{'candidate_id':'0'*32}, {'revision':0}, {'plan_id':'0'*64},
                                   {'document_digest':'0'*64}, {'text':'arbitrary'}, {'revision': True}])
def test_stale_or_arbitrary_request_is_rejected_before_paid_request(env, changes):
    with pytest.raises(service.DomainError):
        module().generate(env['id'], env['product'], 'S003', env['body'] | changes, 'editor')
    assert not env['calls']


def test_rejected_candidate_is_not_synthesized_but_accepted_candidate_can_audition(env):
    api = module()
    review = env['body'] | {'decision':'reject', 'comment':'needs work'}
    alignment_review.record_review(env['id'], env['product'], 'S003', review, 'editor')
    with pytest.raises(service.DomainError): api.generate(env['id'], env['product'], 'S003', env['body'] | {'revision':2}, 'editor')
    assert not env['calls']
    alignment_review.record_review(env['id'], env['product'], 'S003', review | {'revision':2, 'decision':'accept'}, 'editor')
    result = api.generate(env['id'], env['product'], 'S003', env['body'] | {'revision':3}, 'editor')
    assert result['status'] == 'ready' and not result['committed']


def test_long_candidate_is_rejected_whole_instead_of_truncated(env):
    latest = alignment_review.save_candidate(env['id'], env['product'], 'S003', review_body(env,
        revision=1, th=env['candidate']['th'] + 'ก' * 181), 'editor')['candidate']
    with pytest.raises(service.DomainError, match='180'):
        module().generate(env['id'], env['product'], 'S003', env['body'] | {'candidate_id':latest['candidate_id'], 'revision':2}, 'editor')
    assert not env['calls']


@pytest.mark.parametrize('change', ['voice', 'candidate', 'account', 'plan'])
def test_request_completion_rechecks_bindings_before_publishing(env, monkeypatch, change):
    api = module()
    def mutate():
        if change == 'voice':
            state=production.read(env['id'], env['product']); state['voices']['女声']='different'; production.write(state)
        elif change == 'candidate':
            alignment_review.save_candidate(env['id'], env['product'], 'S003', review_body(env, revision=1, notes='updated'), 'editor')
        elif change == 'account': monkeypatch.setattr(minimax_audio, 'cache_scope', lambda:'private-account-scope-B')
        else:
            plan=copy.deepcopy(env['plan']); plan['plan_id']='0'*64
            service.atomic_json(env['root']/'master-alignment-plan.json', plan)
    env['during_request']=mutate
    with pytest.raises(service.DomainError): api.generate(env['id'], env['product'], 'S003', env['body'], 'editor')
    assert not list((env['root']/'candidate-audio').glob('**/manifest.json'))


def test_provider_failure_never_publishes_or_changes_formal_state(env, monkeypatch):
    api=module(); before=formal_bytes(env)
    monkeypatch.setattr(minimax_audio, 'preview', lambda *args: (_ for _ in ()).throw(service.DomainError('provider unavailable',503)))
    with pytest.raises(service.DomainError): api.generate(env['id'], env['product'], 'S003', env['body'], 'editor')
    assert formal_bytes(env)==before
    assert not list((env['root']/'candidate-audio').glob('**/manifest.json'))


def test_corrupted_audio_never_served_or_charged_again_silently(env):
    api=module(); result=api.generate(env['id'], env['product'], 'S003', env['body'], 'editor')
    path=api.artifact(env['id'], env['product'], 'S003', result['audio_id']); path.write_bytes(b'corrupt')
    for call in (lambda:api.get(env['id'], env['product'], 'S003'),
                 lambda:api.artifact(env['id'], env['product'], 'S003', result['audio_id']),
                 lambda:api.generate(env['id'], env['product'], 'S003', env['body'], 'editor')):
        with pytest.raises(service.DomainError): call()
    assert len(env['calls'])==1


def test_synthesis_does_not_hold_production_lock_and_duplicate_request_does_not_charge(env):
    api=module(); state_reads=[]; duplicates=[]
    def during():
        thread=threading.Thread(target=lambda:state_reads.append(production.read(env['id'],env['product'])['stage']))
        thread.start(); thread.join(timeout=2)
        assert not thread.is_alive(), 'TTS must not hold production.LOCK'
        def duplicate():
            try: api.generate(env['id'],env['product'],'S003',env['body'],'editor')
            except service.DomainError as error: duplicates.append(error.status)
        other=threading.Thread(target=duplicate); other.start(); other.join(timeout=2)
        assert not other.is_alive(), 'duplicate should be rejected promptly'
    env['during_request']=during
    api.generate(env['id'],env['product'],'S003',env['body'],'editor')
    assert state_reads==['audio_ready'] and duplicates==[409] and len(env['calls'])==1


def test_speech_window_excludes_five_seconds_of_leading_picture_silence(env):
    api = module()
    plan = copy.deepcopy(env['plan'])
    plan['slots'][2]['source_start'] = 1.0
    assert plan['slots'][2]['speech_source_start'] == 6.0
    service.atomic_json(env['root'] / 'master-alignment-plan.json', plan)
    candidate = alignment_review.save_candidate(env['id'], env['product'], 'S003',
        review_body(env, revision=1), 'editor')['candidate']
    result = api.generate(env['id'], env['product'], 'S003',
        env['body'] | {'candidate_id': candidate['candidate_id'], 'revision': 2}, 'editor')
    assert result['alignment']['source_duration_sec'] == 2.0
    assert result['alignment']['required_voice_speed'] == 2.0
    assert result['alignment']['status'] == 'gap'
    assert result['alignment']['gap_sec'] == pytest.approx(1 / 6)


def test_busy_existing_voice_connection_rejects_promptly_instead_of_queuing(env):
    api = module(); occupied = threading.Event(); release = threading.Event(); outcomes = []
    def holder():
        with minimax_audio.CONNECTION_LOCK:
            occupied.set(); release.wait(timeout=5)
    holder_thread = threading.Thread(target=holder); holder_thread.start()
    assert occupied.wait(timeout=2)
    def request():
        try: api.generate(env['id'], env['product'], 'S003', env['body'], 'editor')
        except service.DomainError as error: outcomes.append(error.status)
    worker = threading.Thread(target=request); worker.start()
    try:
        worker.join(timeout=.5)
        assert not worker.is_alive(), 'busy voice connection must not leave HTTP requests queued'
        assert outcomes == [409] and not env['calls']
    finally:
        release.set(); holder_thread.join(timeout=2); worker.join(timeout=2)


@pytest.mark.parametrize('invalid', ['wrong_format', 'empty', 'too_long', 'truncated'])
def test_invalid_provider_wav_is_not_published_or_adopted(env, invalid):
    before = formal_bytes(env)
    if invalid == 'wrong_format': env['provider_file'].write_bytes(b'not audio')
    elif invalid == 'empty': env['wav'](0)
    elif invalid == 'too_long': env['wav'](121)
    else: env['provider_file'].write_bytes(env['provider_file'].read_bytes()[:-20])
    with pytest.raises(service.DomainError):
        module().generate(env['id'], env['product'], 'S003', env['body'], 'editor')
    assert formal_bytes(env) == before
    assert not list((env['root'] / 'candidate-audio').glob('**/manifest.json'))
