"""Read-only original footage context, bound to the current product and sample bytes."""
import json
import math
import re
from pathlib import Path
from urllib.parse import quote
from . import material_evaluation as evaluation, service

def resolve(product,identifier,run_id):
    report=evaluation.report(product)
    if report.get('run_id')!=run_id:raise service.DomainError('抽样批次已变化，请刷新后查看原片',409)
    sample=next((s for s in report['samples'] if s['id']==identifier),None)
    if not sample:raise service.DomainError('样本不存在或不属于当前产品',404)
    try:
        start,end=float(sample['start']),float(sample['end'])
        if not math.isfinite(start) or not math.isfinite(end) or not 0<=start<end:raise ValueError()
    except (ValueError,TypeError,KeyError):raise service.DomainError('原片区间无效，保留现有审核，请检查切分依据',409)
    provenance_path=evaluation.folder(product)/'provenance.json'
    if not provenance_path.is_file():raise service.DomainError('尚未保留原片溯源记录，现有片段仍可审核',404)
    try:
        provenance=json.loads(provenance_path.read_text(encoding='utf-8'))
        if provenance['run_id']!=run_id:raise ValueError()
        info=provenance['samples'][identifier]
        if not all(re.fullmatch(r'[a-f0-9]{64}',info.get(k,'')) for k in ('source_id','clip_sha256')):raise ValueError()
        source=service.safe_path(info['source_path'],service.settings()['source_roots'])
    except (KeyError,TypeError,ValueError):raise service.DomainError('原片溯源依据不完整或已变化',409)
    if source.suffix.lower() not in service.VIDEO_EXTENSIONS or not source.is_file():
        raise service.DomainError('原片已移动或不可读取，现有片段与审核保留',404)
    try:
        if service.file_hash(source)!=info['source_id'] or service.file_hash(evaluation.media(product,identifier,'video'))!=info['clip_sha256']:
            raise service.DomainError('原片或片段内容已变化，不能用旧切分位置核对',409)
    except OSError:raise service.DomainError('原片暂不可读取，请检查所在磁盘',404)
    return source,info,start,end

def cut_points(product,identifier,clip_sha256,start,end):
    # Optional read-only evidence. A stale/broken report must not block source playback.
    try:
        visual=json.loads((evaluation.folder(product)/'visual/report.json').read_text(encoding='utf-8'))
        entry=visual['samples'][identifier]
        if entry.get('state')!='checked' or entry.get('sha256')!=clip_sha256:return [],'unavailable'
        cuts=entry['cut_suspects']
        if not isinstance(cuts,list):return [],'unavailable'
        times=sorted({c['time'] for c in cuts if isinstance(c,dict) and type(c.get('time')) in (int,float)
                      and math.isfinite(c['time']) and 0<c['time']<end-start})
        return [{'relative_time':t,'source_time':round(start+t,6)} for t in times[:64]],'available'
    except (OSError,ValueError,KeyError,TypeError,AttributeError):return [],'unavailable'

def describe(product,identifier,run_id):
    _,info,start,end=resolve(product,identifier,run_id)
    url=f'/api/products/{quote(product,safe="")}/evaluation/context/{quote(identifier,safe="")}/video?run_id={quote(run_id,safe="")}&source_sha256={info["source_id"]}'
    points,status=cut_points(product,identifier,info['clip_sha256'],start,end)
    return {'clip_start':start,'clip_end':end,'context_start':max(0,start-2),'context_end':end+2,
            'cut_points':points,'cut_evidence_status':status,
            'video_url':url,'source_sha256':info['source_id'],'read_only':True}

def media(product,identifier,run_id,source_sha256):
    path,info,_,_=resolve(product,identifier,run_id)
    if source_sha256!=info['source_id']:raise service.DomainError('原片依据已变化，请重新打开原片对照',409)
    return path
