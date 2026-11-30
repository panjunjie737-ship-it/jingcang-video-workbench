"""Compile the already selected preview into an editable, unapproved draft.

Never selects clips, changes the master, infers review, or fills a missing frame.
Original alignment editing retains its existing protection against replacements.
"""
import copy
import math
from . import master_alignment, master_picture, picture_usage, service

RATE=32000

def require(condition,message):
    if not condition: raise service.DomainError(message,409)

def prepare(identifier,product_id):
    record=master_picture._read(identifier,product_id)
    if not record or not (record['slots'] or record.get('group_media')):
        return None
    base=master_alignment._structure_base(identifier,product_id)
    view=master_picture.get(identifier,product_id,base)
    require(not view.get('stale') and view.get('available'),'替换画面计划已过期或不可用，请重新核对。')
    require(view.get('signature')==record['signature'],'替换画面计划版本已变化。')
    require(not view.get('group_media'),'本次替换工程尚不支持连续画面组结构。')
    require(not view.get('audio_edit_reviews'),'口播变化后尚未完成画面核对。')
    checks=view.get('usage_check',{}).get('checks',[])
    require(not any(not c.get('allowed') and c.get('code') in picture_usage.CONFLICT_CODES for c in checks),
            '替换画面存在已确认的用途冲突，请重新选图。')
    selected={s['id'] for s in record['slots']}
    require(selected==set(view.get('assigned_slots',[])),'已选画面清单与当前预览不一致。')
    rows={s['id']:s for s in view['slots']}
    require(len(rows)==len(view['slots']),'已选画面分段编号重复。')
    assets={}
    for key,item in record['assets'].items():
        require(item.get('status')=='approved' and item.get('quality')=='ok','所选素材尚未通过审核或质量检查。')
        path=service.data_path(item['path'])
        require(path.is_file() and service.file_hash(path)==item['sha256'],'所选素材文件缺失或内容已变化。')
        assets[key]=copy.deepcopy(item)|{'path':str(path)}
    return {'base':base,'selected':sorted(selected),'slots':rows,'assets':assets,
            'binding':{'signature':record['signature'],'revision':record['revision'],
                       'bindings':record['bindings'],'assets':assets,'preview_slots':view['slots'],
                       'usage_check':view.get('usage_check',{})}}

def compile(picture,prepared,source,reference,probe):
    """Exactly mirror selected segments and retain the unselected source mapping."""
    output=[]
    sources={'original':{'path':str(source),'sha256':reference['sha256']}}
    selected=set(picture['selected'])
    require(selected <= {item['row']['id'] for item in prepared},'画面计划包含当前母版以外的片段。')
    for index,item in enumerate(prepared):
        row,slot=item['row'],item['slot']; key=row['id']
        a,b=slot['start_sample'],slot['end_sample']
        if key not in selected:
            output.append({'id':key,'source_id':'original','source_start_us':round(row['source_start']*1e6),
                'source_end_us':probe['duration_us'] if index==len(prepared)-1 else round(row['source_end']*1e6),
                'target_start_us':round(a*1e6/RATE),'target_end_us':round(b*1e6/RATE),
                'approved_video_retime':True,'retime_approval':'既有已试听确认的原片对齐方案'})
            continue
        current=picture['slots'].get(key,{})
        require(current.get('applied') is True and not current.get('stale') and current.get('status')=='assigned',
                key+'替换画面尚未采用或已过期。')
        segments=current.get('segments',[])
        require(isinstance(segments,list) and 0<len(segments)<=200,key+'替换画面缺口，无法导出。')
        cursor=a
        for i,clip in enumerate(segments):
            require(clip.get('kind') in ('asset','reference'),key+'替换画面含缺口，不能补帧或回退原片。')
            ca,cb=clip.get('start_sample'),clip.get('end_sample')
            require(type(ca) is int and type(cb) is int and ca==cursor and ca<cb<=b,key+'替换画面未连续覆盖本段。')
            require(clip.get('playback_rate')==1,key+'替换画面必须与当前网页原速一致。')
            sa,sb=clip.get('source_start'),clip.get('source_end')
            require(all(type(v) in (int,float) and math.isfinite(v) for v in (sa,sb)) and 0<=sa<sb
                    and abs((sb-sa)-(cb-ca)/RATE)<=1/RATE+1e-9,key+'替换画面源范围与目标时长不一致。')
            if clip['kind']=='asset':
                asset_id=clip.get('asset_id');asset=picture['assets'].get(asset_id)
                require(asset and clip.get('asset_sha256')==asset['sha256'],key+'素材内容绑定已变化。')
                require(clip.get('pending_review') is False and clip.get('asset_status')=='approved',key+'素材仍需审核。')
                require(sb<=asset['actual_duration']+1e-7,key+'素材使用范围越界。')
                sources[asset_id]={'path':asset['path'],'sha256':asset['sha256']};source_id=asset_id
            else:
                require(clip.get('reference_sha256')==reference['sha256'] and clip.get('intake_id')==reference['intake_id'],key+'手动原片绑定已变化。')
                require(sb<=reference['duration']+1e-7,key+'原片使用范围越界。');source_id='original'
            output.append({'id':key+'-'+str(i+1),'source_id':source_id,'source_start_us':round(sa*1e6),
                           'source_end_us':round(sb*1e6),'target_start_us':round(ca*1e6/RATE),'target_end_us':round(cb*1e6/RATE),
                           'approved_video_retime':True,'retime_approval':'已采用预览的原速画面；内容仍待验收'})
            cursor=cb
        require(cursor==b,key+'替换画面未完整覆盖本段。')
    return {'sources':sources,'video_segments':output}
