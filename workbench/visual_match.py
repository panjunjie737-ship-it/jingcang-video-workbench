"""Local frame-facet retrieval. Scores are retrieval signals, not approval."""
import json,re,threading,subprocess,os,hashlib
from pathlib import Path
from . import db,service,material_plan,production
from .material_taxonomy import profile_id, BATH_CATEGORIES
LOCK=threading.RLock()
OBJECTS={
 'basin':('洗手池','A close-up of a bathroom washbasin sink bowl and its drain.'),
 'toilet':('马桶','A close-up of a toilet bowl, toilet seat or dirty toilet rim.'),
 'grout':('瓷砖缝','A close-up of narrow grout lines between ceramic tiles with black mold or yellow dirt.'),
 'tiles':('瓷砖墙面','A tiled bathroom wall with large ceramic tiles.'),
 'glass':('玻璃／镜子','A shower glass door or bathroom mirror with reflections.'),
 'faucet':('龙头／花洒','A close-up of a shiny metal faucet, tap or shower head.'),
 'floor':('地面','A bathroom floor or floor drain viewed from above.'),
 'bottle':('产品瓶身','A close-up of a cleaning spray bottle and its packaging label.'),
 'person':('人物讲解','A person talking to the camera or holding a product.'),
 'laundry':('散落／整理衣服','A pile of laundry and scattered clothes being collected or folded in a messy room.'),
 'room':('合租／居家场景','Roommates talking together in a living room or entering a messy rented bedroom.'),
 'other':('其他物体','Unrelated objects, outdoor scenery or an unclear scene.')}
ACTIONS={
 'stained':('清洁前污渍','A dirty surface with yellow stains, dark mold or limescale before cleaning.'),
 'spraying':('喷涂泡沫','A hand actively spraying cleaning foam onto a surface.'),
 'wiping':('擦洗／刷洗','A hand wiping, scrubbing or brushing a surface with a cloth or brush.'),
 'rinsing':('冲水','Water flowing over a surface to rinse off cleaning foam.'),
 'clean':('清洁后结果','A clean spotless shiny surface after cleaning, without foam, brushes or dirty water.'),
 'foam':('泡沫覆盖中','A surface covered with thick cleaning foam during cleaning.'),
 'talking':('人物口播','A person speaking to camera, giving a testimonial or holding a product.'),
 'tidying':('收拾房间／衣服','A person collecting laundry or tidying up scattered clothes in a room.')}

EYE_OBJECTS={
 'eye_area':('眼周皮肤','A close-up of the skin under and around human eyes.'),
 'patch':('眼膜片','A translucent crescent shaped gel under-eye patch held in hand or taken from a jar.'),
 'packaging':('产品包装','A close-up of skincare eye patch packaging, a cosmetic jar, box or label.'),
 'serum':('精华质地','A close-up of glossy skincare serum or essence on skin or a cosmetic tool.'),
 'person':('人物','A person showing their face or talking to the camera.'),
 'other':('其他物体','Unrelated objects or an unclear scene.')}
EYE_ACTIONS={
 'before':('使用前眼周问题','A person showing dark circles, eye bags or tired under-eye skin before skincare.'),
 'taking':('取出眼膜','A hand taking a gel eye patch from a cosmetic jar with a tool.'),
 'applying':('贴敷／调整／按摩','Hands applying or adjusting under-eye patches, or massaging skin around the eyes.'),
 'wearing':('佩戴眼膜','A person wearing gel patches under both eyes without applying or removing them.'),
 'removing':('撕下眼膜','A person peeling a gel under-eye patch off their face.'),
 'after':('使用后效果','A close-up showing smooth under-eye skin after removing skincare eye patches.'),
 'display':('展示产品／质地','Hands displaying skincare packaging or serum texture.'),
 'talking':('人物口播','A person talking to the camera about a skincare product.')}
GENERIC_OBJECTS={'product':('产品','A close-up of a product or its packaging.'),
 'person':('人物','A person visible in the scene.'),'other':('其他物体','Other objects or an unclear scene.')}
GENERIC_ACTIONS={'talking':('人物口播','A person speaking to the camera.'),
 'display':('产品展示','A person holding or displaying a product.')}

def profile(names):
    names=sorted(set(names or []));kind=profile_id(names)
    objects,actions=(EYE_OBJECTS,EYE_ACTIONS) if kind=='eye_mask' else (OBJECTS,ACTIONS) if kind=='bathroom' else (GENERIC_OBJECTS,GENERIC_ACTIONS)
    signature=hashlib.sha256(service.json_text({'version':1,'id':kind,'names':names,'objects':objects,'actions':actions}).encode()).hexdigest()
    return {'id':kind,'signature':signature,'names':names,'objects':objects,'actions':actions}

def product_profile(product):
    return profile([c['name'] for c in service.product(product)['config']['categories']])

def compatible(index, current):
    if index.get('profile_signature'):
        return index['profile_signature']==current['signature']
    # Older indexes only defined the original bathroom vocabulary. They must
    # never be silently reinterpreted for a skincare or renamed category set.
    assets=index.get('assets',{})
    return (current['id']=='bathroom' and set(current['names'])==set(BATH_CATEGORIES)
        and bool(assets) and all(set(a.get('objects',{}))==set(OBJECTS)
        and set(a.get('actions',{}))==set(ACTIONS) for a in assets.values()))

def directory(product):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',product):raise service.DomainError('素材产品编号无效',422)
    return service.settings()['data']/'visual-match'/product

def defaults(slot,names=None):
    # None preserves old callers; production callers pass current categories.
    current=profile(BATH_CATEGORIES if names is None else names)
    text=(str(slot.get('zh',''))+' ' if names is None else '')+str(slot.get('requirement',''))
    if current['id']=='eye_mask':
        obj=next((key for words,key in [(['包装','瓶身','产品罐','产品盒'],'packaging'),(['精华','料体'],'serum'),(['取出眼膜','眼膜特写','眼膜片'],'patch'),(['眼周','眼袋','黑眼圈','贴敷','佩戴眼膜','撕下眼膜'],'eye_area'),(['人物口播','人物讲解'],'person')] if any(w in text for w in words)), '')
        action=next((key for words,key in [(['取出眼膜','取眼膜'],'taking'),(['贴敷','调整眼膜','按摩眼周','眼周按摩'],'applying'),(['佩戴眼膜','戴着眼膜'],'wearing'),(['撕下眼膜','揭下眼膜','取下眼膜'],'removing'),(['使用后效果','使用后眼周','敷后效果'],'after'),(['眼袋','黑眼圈','眼周问题'],'before'),(['人物口播','人物讲解'],'talking')] if any(w in text for w in words)), '')
        return {'object':obj,'action':action}
    if current['id']=='generic':return {'object':'','action':''}
    obj=next((key for words,key in [(['洗手池','洗脸池','洗手盆'],'basin'),(['瓷砖缝','砖缝'],'grout'),(['衣服','脏衣'],'laundry'),(['合租','舍友','收拾'],'room'),(['玻璃','镜子'],'glass'),(['马桶'],'toilet'),(['龙头','花洒'],'faucet'),(['包装','瓶身'],'bottle'),(['瓷砖'],'tiles')] if any(w in text for w in words)), '')
    action='tidying' if obj=='laundry' else next((key for words,key in [(['清洁后','清理干净','清洁效果'],'clean'),(['喷洒','喷涂'],'spraying'),(['擦拭','刷洗','用力刷'],'wiping'),(['水垢','黄垢','发黑','发霉'],'stained')] if any(w in text for w in words)), '')
    return {'object':obj,'action':action}

def status(product):
    current=product_profile(product);p=directory(product)/'status.json';index_path=p.parent/'index.json'
    result=json.loads(p.read_text(encoding='utf-8')) if p.exists() else {'status':'not_started','message':'尚未建立对象与动作索引'}
    # A running task must finish before replacement, even if its vocabulary is
    # outdated. Completed or failed old indexes stay on disk but are not usable.
    if result['status'] not in {'running','failed'} and index_path.exists():
        index=json.loads(index_path.read_text(encoding='utf-8'))
        if not compatible(index,current):result=result|{'status':'stale','message':'产品分类或检索词已变化，请重建本地对象与动作索引；已有素材与候选保留。'}
    return result|{'profile_id':current['id'],'profile_signature':current['signature'],
        'objects':{k:v[0] for k,v in current['objects'].items()},'actions':{k:v[0] for k,v in current['actions'].items()}}

def start(product):
    with LOCK:
        current=product_profile(product);prior=status(product)
        if prior['status']=='running':return prior
        assets=db.rows("SELECT id,sha256,thumbnail,path,actual_duration FROM assets WHERE product_id=? AND quality='ok' AND status<>'rejected'",(product,))
        if not assets:raise service.DomainError('先完成素材切割，再建立精细索引',409)
        root=directory(product);root.mkdir(parents=True,exist_ok=True)
        # Imported clips may have no original bridge plan. Sample their managed
        # video instead of pretending a single poster is multi-frame evidence.
        for a in assets:
            a['thumbnail']=str(service.data_path(a['thumbnail']))
            a['path']=str(service.data_path(a['path']))
        service.atomic_json(root/'request.json',{'engine':str(service.settings()['engine']),'cache':str(service.settings()['data']/'cache'),'assets':assets,
            'objects':current['objects'],'actions':current['actions'],'profile_id':current['id'],'profile_signature':current['signature'],
            'output':str(root/'index.json'),'status':str(root/'status.json')})
        service.atomic_json(root/'status.json',{'status':'running','message':'排队建立本地对象与动作索引','total':len(assets),'done':0,
            'profile_id':current['id'],'profile_signature':current['signature']})
        threading.Thread(target=run,args=(product,),daemon=True).start();return status(product)

def run(product):
    root=directory(product);config=service.settings()
    try:
        with (root/'engine.log').open('ab') as log:
            completed=subprocess.run([str(config['engine_python']),'-B','-m','workbench.visual_match_engine',str(root/'request.json')],cwd=Path(__file__).resolve().parent.parent,
                env=dict(os.environ,PYTHONUTF8='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1'),stdout=log,stderr=log,timeout=1200,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if completed.returncode:raise RuntimeError('local index failed')
    except Exception:
        service.atomic_json(root/'status.json',{'status':'failed','message':'本地索引未完成，原素材与候选安排保持；可重试。'})

def recover():
    root=service.settings()['data']/'visual-match'
    for p in root.glob('*/status.json'):
        s=json.loads(p.read_text(encoding='utf-8'))
        if s['status']=='running':service.atomic_json(p,{'status':'failed','message':'服务重启，索引任务需要重试；旧索引和素材保留。'})

def search(identifier,product_id,slot_id,obj='',action='',offset=0,limit=12):
    plan=material_plan.get(identifier,product_id)
    if not plan['material']:raise service.DomainError('先关联同产品素材库',409)
    slot=next((s for s in plan['slots'] if s['id']==slot_id),None)
    if not slot:raise service.DomainError('分镜不存在',404)
    product=plan['material']['id'];current=product_profile(product)
    if (obj and obj not in current['objects']) or (action and action not in current['actions']):raise service.DomainError('检索条件不属于当前产品',422)
    index_path=directory(product)/'index.json'
    if not index_path.exists():raise service.DomainError('先建立本地对象与动作索引',409)
    index=json.loads(index_path.read_text(encoding='utf-8'));items=[];unindexed=0
    if not compatible(index,current):raise service.DomainError('产品分类或检索词已变化，请重建本地对象与动作索引；已有素材与候选保留。',409)
    for a in db.rows("SELECT a.*,s.name AS source_name FROM assets a JOIN sources s ON s.id=a.source_id WHERE a.product_id=? AND a.quality='ok' AND a.status<>'rejected'",(product,)):
        entry=index['assets'].get(a['id'])
        if not entry or entry['sha256']!=a['sha256']:unindexed+=1;continue
        if not material_plan.asset_view(a)['available']:continue
        filters=[('objects',obj),('actions',action)];scores=[];support=[]
        for field,key in filters:
            if not key:continue
            info=entry.get(field,{}).get(key)
            if not info:break
            # Conservative frame agreement, no conversion to accuracy percentage.
            if info['support']<2 or info['score']<.20:break
            scores.append(info['score']);support.append(info['support'])
        else:
            v=material_plan.asset_view(a)|{'source_name':a['source_name'],'score':round(sum(scores)/len(scores),4) if scores else 0,
                'support':min(support) if support else None,'indexed_frames':entry['frames']}
            items.append(v)
    items.sort(key=lambda a:(-a['score'],a['id']))
    return {'items':items[offset:offset+limit],'total':len(items),'offset':offset,'limit':limit,'unindexed':unindexed,'defaults':defaults(slot,current['names']),
            'object':obj,'action':action,'method':'本地OpenCLIP代表帧对象／动作检索；至少2帧支持。分数只用于排序，不是准确率。',
            'message':'没有满足条件的候选，请补充对应画面或调整检索条件；不会用普通人物或其他对象补足。' if not items else '请预览对象与动作是否相符，再加入本段。'}
