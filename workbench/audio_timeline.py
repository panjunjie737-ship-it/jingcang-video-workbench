"""Sample-accurate narration identity shared by API and externally made recordings."""
import hashlib
import json
import re
import wave
from . import service, production, material_plan

FILES = {'voiceover.wav', 'zh.srt', 'th.srt', 'production-package.zip', 'production-project.json'}

def identity(state):
    return hashlib.sha256(service.json_text([material_plan.fingerprint(state['document']), state['voices']]).encode()).hexdigest()

def directory(state):
    bundle = state.get('audio_bundle')
    if bundle and not re.fullmatch(r'[a-f0-9]{32}', bundle):
        raise service.DomainError('口播版本编号无效', 409)
    return production.folder(state['id']) / 'audio-bundles' / bundle if bundle else production.folder(state['id'])

def samples(path):
    try:
        with wave.open(str(path), 'rb') as stream:
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, 32000):
                raise ValueError('format')
            count = stream.getnframes()
            if count <= 0 or len(stream.readframes(count)) != count * 2:
                raise ValueError('truncated')
            return count
    except (OSError, ValueError, EOFError, wave.Error) as error:
        raise service.DomainError('音频文件无效或不完整，请重新导入或生成', 409) from error

def seal(state, directory, project, source):
    cursor = 0
    for row, slot in zip(state['document']['segments'], project['slots']):
        path = directory / slot['voice']
        count = samples(path)
        slot.update(start_sample=cursor, end_sample=cursor+count, voice_sha256=service.file_hash(path),
                    speaker=next(iter(production.speaker_map({'segments':[row]}))))
        cursor += count
    if samples(directory / 'voiceover.wav') != cursor:
        raise service.DomainError('整条口播与分段长度不一致', 409)
    project.update(schema=2, audio_identity=identity(state), audio_source=source, sample_rate=32000,
        total_samples=cursor, audio_sha256=service.file_hash(directory/'voiceover.wav'),
        subtitle_hashes={lang:service.file_hash(directory/(lang+'.srt')) for lang in ('zh','th')})
    return project

def load(identifier, product_id):
    state, _ = material_plan.context(identifier, product_id)
    if state['stage'] != 'audio_ready':
        raise service.DomainError('尚无当前文案的真实口播；可生成口播或导入已制作的分段音频。', 409)
    root = directory(state)
    try:
        project = json.loads((root/'production-project.json').read_text(encoding='utf-8'))
        if project.get('audio_identity') != identity(state):
            raise service.DomainError('音轨未绑定当前文案与音色安排，请重新生成或导入。', 409)
        rows = state['document']['segments']
        if len(rows) != len(project['slots']): raise ValueError('rows')
        cursor = 0
        for i, (row, slot) in enumerate(zip(rows, project['slots']), 1):
            if slot['id'] != f'S{i:03d}' or slot['zh'] != row['script_zh'] or slot['th'] != row['script_th']:
                raise ValueError('script')
            path = service.safe_path(root/slot['voice'], [root])
            count = samples(path)
            if slot['start_sample'] != cursor or slot['end_sample'] != cursor+count or service.file_hash(path) != slot['voice_sha256']:
                raise ValueError('segment')
            if abs(slot['start']-cursor/32000)>1e-7 or abs(slot['end']-(cursor+count)/32000)>1e-7:
                raise ValueError('time')
            cursor += count
        if cursor != project['total_samples'] or samples(root/'voiceover.wav') != cursor or service.file_hash(root/'voiceover.wav') != project['audio_sha256']:
            raise ValueError('audio')
        if any(service.file_hash(root/(lang+'.srt')) != project['subtitle_hashes'][lang] for lang in ('zh','th')):
            raise ValueError('subtitles')
    except (OSError, KeyError, ValueError, TypeError) as error:
        raise service.DomainError('口播文件、字幕或分段时轴缺失/变化，请重新生成或导入。', 409) from error
    signature = hashlib.sha256(service.json_text(project).encode()).hexdigest()
    return state, root, project, signature

def get(identifier, product_id):
    # Ownership errors must not be disguised as merely missing audio.
    production.read(identifier, product_id)
    try:
        state, root, project, signature = load(identifier, product_id)
        return {'ready':True, 'signature':signature, 'source':project['audio_source'],
            'duration':project['total_samples']/32000, 'sample_rate':32000,
            'slots':[{k:s[k] for k in ('id','start','end','start_sample','end_sample','speaker','zh','th')} for s in project['slots']],
            'message':'时轴来自实际音频采样；导入录音的语言、内容与音色仍需试听核对。', 'render_ready':False}
    except service.DomainError as error:
        return {'ready':False, 'slots':[], 'message':str(error), 'render_ready':False}

def artifact(identifier, product_id, name):
    if name not in FILES: raise service.DomainError('制作文件不存在', 404)
    state, root, _, _ = load(identifier, product_id)
    path = root/name
    if not path.is_file(): raise service.DomainError('制作文件缺失', 404)
    return path
