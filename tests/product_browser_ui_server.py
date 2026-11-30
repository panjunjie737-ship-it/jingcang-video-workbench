"""Disposable synthetic browsing fixture; no production writes or workers."""
import base64
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import httpx
import uvicorn

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
directory=tempfile.TemporaryDirectory(prefix='pb-ui-')
os.environ['MATERIAL_DATA']=directory.name
os.environ['MATERIAL_LOCAL_NO_AUTH']='1'
from workbench import api,db,frameworks,service
from workbench.settings import settings

db.init()
material=service.create_product('隔离测试产品（合成）',service.template(),'fixture')
other=service.create_product('其他产品素材（合成）',service.template(),'fixture')
data=Path(directory.name)
video=data/'fixture.mp4'
subprocess.run([str(settings()['engine']/'tools/ffmpeg/bin/ffmpeg.exe'),'-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc2=size=320x240:rate=24','-t','3','-c:v','libx264','-pix_fmt','yuv420p','-movflags','+faststart',str(video)],check=True,timeout=30)
image=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j5WQAAAAASUVORK5CYII=')
(data/'fixture.png').write_bytes(image)
from workbench import material_evaluation
evaluation_dir=material_evaluation.folder(material);evaluation_dir.mkdir(parents=True)
import shutil
shutil.copy2(video,evaluation_dir/'fixture.mp4');shutil.copy2(data/'fixture.png',evaluation_dir/'fixture.png')
(evaluation_dir/'report.json').write_text(json.dumps(dict(schema=1,status='shadow',run_id='synthetic-pilot',product_id=material,
    metrics=dict(unique_sources=1,successful_sources=1,clips=200,duration_exceptions=0),limitations=['合成验收样本'],
    samples=[dict(id=f's{i}',source_id=service.file_hash(video),source_group='synthetic',start=0,end=3,category=service.template()['categories'][0]['name'],quality='ok',confidence=.5,video='fixture.mp4',thumbnail='fixture.png') for i in range(200)])),encoding='utf-8')
service.atomic_json(evaluation_dir/'provenance.json',{'run_id':'synthetic-pilot','samples':{f's{i}':{'source_id':service.file_hash(video),'source_path':str(video),'source_name':'fixture.mp4','clip_sha256':service.file_hash(video)} for i in range(200)}})
with db.transaction() as connection:
    connection.execute('INSERT INTO sources VALUES(?,?,?,?,?,?)',('fixture-source',str(video),'fixture','fixture.mp4',video.stat().st_size,db.now()))
    for n in range(206):
        connection.execute('''INSERT INTO assets(id,product_id,source_id,start,end,duration,actual_duration,path,thumbnail,sha256,category,roles,tags,status,quality,revision,created,confidence,predicted_category)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(f'fixture-{n:03}',material if n<205 else other,'fixture-source',0,3,3,3,str(video),str(data/'fixture.png'),'synthetic-'+str(n),service.template()['categories'][0]['name'],'[]','[]','pending','ok',1,db.now(),0.5,'fixture'))
    connection.execute('INSERT INTO framework_mappings VALUES(?,?,?,?,?,?,?,?)',('product-framework','recProduct',material,'confirmed','fixture',db.now(),'Synthetic explicit mapping; not production',0))
node=Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe'
frame=ROOT/'framework'
if not frame.exists():frame=Path.home()/'Documents/产品框架表 2'
script=(f'import {{projectFramework}} from {json.dumps((frame/"scripts/lib/framework-integration.mjs").as_uri())};'
        f'import {{fixtureSnapshot}} from {json.dumps((frame/"scripts/fixtures/framework-integration-fixture.mjs").as_uri())};'
        'process.stdout.write(JSON.stringify(projectFramework(fixtureSnapshot(),"recFramework")));')
payload=json.loads(subprocess.check_output([str(node),'--input-type=module','-e',script],encoding='utf-8'))
metadata={key:payload[key] for key in ['protocol_version','source_system','source_kind','source_updated_at','stale','is_demo']}
products=[dict(product_id=identifier,name='同名合成产品',category='日用',grade='A',description='隔离验收用',specification='合成规格',source_row=23+i,has_image=True,revision='a'*64,framework_count=1 if i==0 else 0,approved_framework_count=0) for i,identifier in enumerate(['recProduct','recOtherProduct'])]
def respond(request):
    assert request.method=='GET' and request.url.host=='127.0.0.1' and request.url.port==64329
    path=request.url.path
    if path.endswith('/image'):return httpx.Response(200,content=image,headers={'Content-Type':'image/png'})
    if path=='/api/integration/v1/products':return httpx.Response(200,json=dict(metadata,total=2,offset=0,limit=100,items=products))
    if '/products/' in path:return httpx.Response(200,json=dict(metadata,product=next(p for p in products if p['product_id']==path.rsplit('/',1)[1])))
    if path=='/api/integration/v1/frameworks':
        source=request.url.params['product_id'];offset=int(request.url.params['offset']);limit=int(request.url.params['limit'])
        items=[dict(framework_id=payload['framework_id'],name=payload['name'],revision=payload['revision'],review_status=payload['review_status'],requirement_count=1)] if source=='recProduct' else []
        return httpx.Response(200,json=dict(metadata,product_id=source,total=len(items),offset=offset,limit=limit,items=items[offset:offset+limit]))
    return httpx.Response(200,json=payload)
frameworks._client=lambda:httpx.Client(transport=httpx.MockTransport(respond),trust_env=False)
with socket.socket() as listener:
    listener.bind(('127.0.0.1',0));listener.listen()
    (ROOT/'browser-ui-port.json').write_text(json.dumps(dict(port=listener.getsockname()[1],material=material,other=other)))
    uvicorn.Server(uvicorn.Config(api.app,host='127.0.0.1',log_level='warning',access_log=False)).run(sockets=[listener])
