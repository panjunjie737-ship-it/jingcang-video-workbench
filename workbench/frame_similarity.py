"""Conservative sampled-frame similarity, not semantic or platform moderation."""
import hashlib,json
from . import service,visual_match

METHOD='opencv-dct-phash-v1'

def frame_hashes(paths):
    # OpenCV is already installed in the local video engine; no API dependency.
    import cv2
    import numpy as np
    result=[]
    for path in paths:
        raw=cv2.imdecode(np.fromfile(str(path),dtype=np.uint8),cv2.IMREAD_COLOR)
        if raw is None:raise ValueError('Cannot read sampled frame')
        gray=cv2.cvtColor(raw,cv2.COLOR_BGR2GRAY)
        small=cv2.resize(gray,(32,32),interpolation=cv2.INTER_AREA).astype(np.float32)
        dct=cv2.dct(small)[:8,:8].flatten();median=float(np.median(dct[1:]))
        bits=dct>median;bits[0]=False
        value=sum(int(bit)<<i for i,bit in enumerate(bits))
        color=cv2.resize(raw,(4,4),interpolation=cv2.INTER_AREA).flatten().tolist()
        result.append({'phash':f'{value:016x}','color':color,'contrast':round(float(small.std()),2)})
    return result

def frame_close(a,b):
    if min(a['contrast'],b['contrast'])<12:return False
    return (int(a['phash'],16)^int(b['phash'],16)).bit_count()<=6 and sum(abs(x-y) for x,y in zip(a['color'],b['color']))/48<=18

def near(left,right):
    if min(len(left),len(right))<3:return False
    # Monotonic frame pairs avoid counting reversed actions as the same sequence.
    dp=[[0]*(len(right)+1) for _ in range(len(left)+1)]
    for i,a in enumerate(left,1):
        for j,b in enumerate(right,1):
            dp[i][j]=max(dp[i-1][j],dp[i][j-1],dp[i-1][j-1]+int(frame_close(a,b)))
    return dp[-1][-1]>=2

def snapshot(plan,owned):
    path=visual_match.directory(plan['material']['id'])/'index.json';values={}
    data=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    for key in sorted({k for s in plan['slots'] for k in s['asset_ids']}):
        entry=data.get('assets',{}).get(key,{})
        if key in owned and entry.get('sha256')==owned[key]['sha256'] and entry.get('similarity_method')==METHOD and len(entry.get('frame_hashes',[]))>=3:
            values[key]=entry['frame_hashes']
    signature=hashlib.sha256(service.json_text({'method':METHOD,'values':values}).encode()).hexdigest()
    return values,signature
