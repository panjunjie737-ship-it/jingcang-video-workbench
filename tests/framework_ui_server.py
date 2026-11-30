"""Synthetic UI fixture. Binds a random loopback port and never uses production data."""
import argparse
import base64
import copy
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

import httpx
import uvicorn


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port-file',required=True)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='framework-ui-fixture-') as directory:
        os.environ['MATERIAL_DATA']=directory
        os.environ['MATERIAL_LOCAL_NO_AUTH']='1'
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        from workbench import api, db, frameworks, service
        db.init()
        product=service.create_product('隔离测试产品（合成）',service.template(),'fixture')
        data=Path(directory)
        (data/'fixture.mp4').write_bytes(b'fixture-not-a-real-video')
        (data/'fixture.png').write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j5WQAAAAASUVORK5CYII='))
        with db.transaction() as connection:
            connection.execute('INSERT INTO sources VALUES(?,?,?,?,?,?)',('fixture-source',str(data/'fixture.mp4'),'fixture','fixture.mp4',24,db.now()))
            connection.execute('''INSERT INTO assets(id,product_id,source_id,start,end,duration,actual_duration,path,sha256,category,roles,tags,status,quality,revision,created)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',('fixture-asset',product,'fixture-source',0,3,3,3,str(data/'fixture.mp4'),'test-hash',service.template()['categories'][0]['name'],'[]','[]','pending','ok',1,db.now()))
            connection.execute('UPDATE assets SET confidence=0.5,predicted_category=category')
            connection.execute('UPDATE assets SET thumbnail=?',(str(data/'fixture.png'),))
        root=Path.home()/'Documents'/'产品框架表 2'
        node=Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe'
        script=(f'import {{projectFramework}} from {json.dumps((root/"scripts/lib/framework-integration.mjs").as_uri())};'
                f'import {{fixtureSnapshot}} from {json.dumps((root/"scripts/fixtures/framework-integration-fixture.mjs").as_uri())};'
                'process.stdout.write(JSON.stringify(projectFramework(fixtureSnapshot(),"recFramework")));')
        payload=json.loads(subprocess.check_output([str(node),'--input-type=module','-e',script],encoding='utf-8',timeout=15))
        payload.update(is_demo=False,stale=False,source_updated_at=datetime.now(timezone.utc).isoformat(),product_ids=['recProduct23','recProduct24'])
        mode={'value':'fresh'}
        @api.app.post('/fixture/source/{value}')
        def change(value:str):
            mode['value']=value
            return {'mode':value}
        def respond(request):
            assert request.url.host=='127.0.0.1' and request.url.port==64329
            if mode['value']=='offline':raise httpx.ConnectError('Synthetic offline fixture',request=request)
            item=copy.deepcopy(payload)
            if mode['value']=='changed':item['revision']='e'*64
            if mode['value']=='stale':item['source_updated_at']='2000-01-01T00:00:00Z'
            if mode['value']=='historical':item['is_current']=False
            if request.url.path=='/api/integration/v1/frameworks':
                source=request.url.params['product_id'];offset=int(request.url.params['offset']);limit=int(request.url.params['limit'])
                result={key:item[key] for key in ['protocol_version','source_system','source_kind','source_updated_at','stale','is_demo']}
                items=[{'framework_id':f'recFramework{n}','name':'合成同名框架','revision':item['revision'],'review_status':item['review_status'],'requirement_count':len(item['requirements'])} for n in range(21)] if source in item['product_ids'] else []
                result.update(product_id=source,total=len(items),offset=offset,limit=limit,items=items[offset:offset+limit])
                return httpx.Response(200,json=result)
            item['framework_id']=request.url.path.rsplit('/',1)[-1]
            return httpx.Response(200,json=item)
        frameworks._client=lambda:httpx.Client(transport=httpx.MockTransport(respond),trust_env=False)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0))
            listener.listen()
            Path(args.port_file).write_text(str(listener.getsockname()[1]))
            server=uvicorn.Server(uvicorn.Config(api.app,host='127.0.0.1',log_level='warning',access_log=False))
            server.run(sockets=[listener])


if __name__=='__main__':main()
