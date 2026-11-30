"""Real UI -> Python -> Node -> durable fake Feishu records, fully isolated."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import uvicorn
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
data=tempfile.TemporaryDirectory(prefix='editor-ui-');os.environ['MATERIAL_DATA']=data.name;os.environ['MATERIAL_LOCAL_NO_AUTH']='1'
from workbench import api,db,frameworks,service
db.init();service.create_product('隔离素材产品',service.template(),'fixture')
node=Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe'
source=ROOT/'framework'
if not source.exists():source=Path.home()/'Documents/产品框架表 2'
process=subprocess.Popen([str(node),str(ROOT/'tests/editor-source-fixture.mjs'),str(source)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding='utf-8')
try:
    info=json.loads(process.stdout.readline());frameworks.SOURCE_URL='http://127.0.0.1:'+str(info['port'])
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',0));listener.listen()
        (ROOT/'editor-ui-port.json').write_text(json.dumps(dict(port=listener.getsockname()[1],source=info)))
        uvicorn.Server(uvicorn.Config(api.app,host='127.0.0.1',log_level='warning',access_log=False)).run(sockets=[listener])
finally:process.terminate();process.wait(timeout=10)
