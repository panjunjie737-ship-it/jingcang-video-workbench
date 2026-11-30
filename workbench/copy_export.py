"""Read-only exports of a specific saved script revision, using source timecodes."""
import math
import re
from . import copy_workflow, service

LANGUAGES={'original':'原文案','zh':'中文理解稿','th':'泰文口播稿','all':'三列对照'}


def timestamp(seconds):
    if not isinstance(seconds,(int,float)) or not math.isfinite(seconds) or seconds<0:
        raise service.DomainError('参考时间轴无效，未导出')
    milliseconds=int(round(seconds*1000));hours,remainder=divmod(milliseconds,3600000)
    minutes,remainder=divmod(remainder,60000);whole,fraction=divmod(remainder,1000)
    return f'{hours:02d}:{minutes:02d}:{whole:02d},{fraction:03d}'


def lines(value):
    # Empty lines terminate SRT cues, so normalize paragraph spacing inside a cue.
    return '\r\n'.join(s.strip() for s in str(value).replace('\r\n','\n').replace('\r','\n').split('\n') if s.strip())


def render(identifier,product_id,revision,format,language):
    draft=copy_workflow.get(identifier,product_id)
    if draft['revision']!=revision:raise service.DomainError('文案版本已变化，请刷新后导出',409)
    if not draft['lines']:raise service.DomainError('暂无可导出的文案',409)
    if format not in {'txt','srt'} or language not in LANGUAGES or (format=='srt' and language=='all'):
        raise service.DomainError('请选择 TXT 三列对照/单列，或 SRT 单列文案')
    if language in {'th','all'} and draft['stale_lines']:
        raise service.DomainError('泰文仍待更新。请先更新泰文，或选择原文案/中文理解稿导出。',409)
    keys=('original','zh','th') if language=='all' else (language,)
    blocks=[];previous_end=0
    for index,row in enumerate(draft['lines'],1):
        start=timestamp(row['start']);end=timestamp(row['end'])
        if row['end']<=row['start'] or row['start']<previous_end or start==end:
            raise service.DomainError('参考时间轴重叠或时长无效，未导出')
        previous_end=row['end']
        content=[lines(row[k]) for k in keys]
        if any(not s for s in content):raise service.DomainError('有空白文案，未导出')
        if format=='srt':blocks.append(f'{index}\r\n{start} --> {end}\r\n'+content[0])
        else:
            speaker=draft['speakers'][row['speaker_id']]
            heading=f'[{index:03d}]\r\n{start} --> {end}\r\n说话人：{speaker["label"]}（{speaker["role"]}）'
            blocks.append(heading+'\r\n'+'\r\n'.join(LANGUAGES[k]+'：\r\n'+value for k,value in zip(keys,content)))
    body='\r\n\r\n'.join(blocks)+'\r\n\r\n'
    if format=='txt':body='\ufeff'+draft['title']+f'\r\n文案版本：{revision} · {LANGUAGES[language]}\r\n时间轴：原片参考时码（尚非新口播音轨时间）\r\n\r\n'+body
    title=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',draft['title']).strip(' .')[:80] or '文案'
    filename=f'{title}_{LANGUAGES[language]}_原片参考时码_v{revision}.{format}'
    return body.encode('utf-8'),filename
