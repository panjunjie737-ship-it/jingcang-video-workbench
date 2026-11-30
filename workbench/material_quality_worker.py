"""Local FFmpeg samples + existing Windows OCR. No network or model download."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from . import service,material_quality as quality

def main(request_path):
    request_path=Path(request_path);run=request_path.parent;root=run.parent
    request=json.loads(request_path.read_text(encoding='utf-8'));images=[];verified=set();entries={}
    total=len(request['entries'])*4
    for item in request['entries']:
        path=Path(item['path'])
        if item['asset_id'] not in verified:
            with path.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
            if actual!=item['sha256']:raise RuntimeError('material content changed')
            verified.add(item['asset_id'])
        entry={k:v for k,v in item.items() if k!='path'};entry['frames']=[];entries[item['key']]=entry
        for i,fraction in enumerate((.05,.35,.65,.95)):
            timestamp=item['start']+(item['end']-item['start'])*fraction
            name=f"{item['key']}-{i}.jpg";target=run/name
            subprocess.run([request['ffmpeg'],'-hide_banner','-loglevel','error','-nostdin','-y','-ss',str(timestamp),'-i',str(path),
                '-frames:v','1','-vf','scale=1280:1280:force_original_aspect_ratio=decrease','-q:v','2',str(target)],
                capture_output=True,check=True,timeout=45,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if not target.is_file():raise RuntimeError('frame extraction failed')
            images.append({'key':item['key'],'name':name,'path':str(target),'time':round(timestamp,6)})
        service.atomic_json(root/'status.json',{'status':'running','message':'正在抽取选用区间内的画面','done':len(images),'total':total,'run_id':run.name})
    service.atomic_json(run/'ocr-request.json',{'images':images})
    service.atomic_json(root/'status.json',{'status':'running','message':'正在本机识别抽样画面文字','done':0,'total':total,'run_id':run.name})
    with (run/'ocr.log').open('wb') as log:
        subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(Path(__file__).with_name('windows_ocr.ps1')),
            '-Request',str(run/'ocr-request.json')],check=True,timeout=1200,stdout=log,stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    ocr=json.loads((run/'ocr-result.json').read_text(encoding='utf-8-sig'))
    for frame in ocr['frames']:
        for line in frame['lines']:
            box=line['box'];text=''.join(line['text'].split())
            # A location heuristic only: labels/signs may trigger, upper subtitles may be missed.
            line['subtitle_zone']=len(text)>=4 and box['y']>=.5 and box['width']>=.25
        entries[frame.pop('key')]['frames'].append(frame)
    report={k:request[k] for k in ('method','run_id','signature','revision','created')}
    report.update(entries=entries,languages=ocr['languages'],recognizer_language=ocr['recognizer_language'],limitation=quality.LIMITATION)
    report['summary']=quality.summary(report)
    service.atomic_json(run/'report.json',report)
    current=quality.read_json(root/'status.json',{})
    if current.get('run_id')==run.name and current.get('status')=='running':
        service.atomic_json(root/'report.json',report)
        service.atomic_json(root/'status.json',{'status':'ready','message':'抽样文字检查完成，请核对文字来源与瓶身品牌','done':total,'total':total,'run_id':run.name})

if __name__=='__main__':main(sys.argv[1])
