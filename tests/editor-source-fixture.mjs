import {createServer} from 'node:http';
import {mkdtemp,mkdir,writeFile} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {pathToFileURL,fileURLToPath} from 'node:url';
const stage=path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const source=process.argv[2];
const {createFrameworkEditor}=await import(pathToFileURL(path.join(source,'scripts/lib/framework-editor.mjs')));
const {fixtureSnapshot}=await import(pathToFileURL(path.join(source,'scripts/fixtures/framework-integration-fixture.mjs')));
const {integrationResponse}=await import(pathToFileURL(path.join(source,'scripts/lib/framework-integration.mjs')));
const {productBrowserResponse}=await import(pathToFileURL(path.join(source,'scripts/lib/product-browser.mjs')));
const root=await mkdtemp(path.join(os.tmpdir(),'editor-source-'));await mkdir(path.join(root,'runtime'));
const data=fixtureSnapshot();data.tables.tasks={records:[]};data.is_demo=true;let sequence=0;
const persist=()=>writeFile(path.join(root,'runtime/base-snapshot.json'),JSON.stringify(data));await persist();
const db={schema:async key=>[...new Set([...data.tables[key].records.flatMap(r=>Object.keys(r.fields)),'框架编号','段落编号','时长秒','中文爆款框架','泰文爆款框架','审核记录','适用产品'])].map(name=>({name,type:'text'})),table:async key=>structuredClone(data.tables[key]),snapshot:async()=>{data.generatedAt=new Date().toISOString();await persist();return structuredClone(data);},write:async(key,fields,id)=>{let row=data.tables[key].records.find(r=>r.recordId===id);if(!row){row={recordId:'recWritten'+(++sequence),fields:{}};data.tables[key].records.push(row);}Object.assign(row.fields,structuredClone(fields));await writeFile(path.join(root,'synthetic-feishu.json'),JSON.stringify(data));return {record_id:row.recordId};}};
const editor=createFrameworkEditor(db,root);
const server=createServer(async(req,res)=>{
  try{
    const url=new URL(req.url,'http://localhost');let result;
    if(url.pathname.endsWith('/editor/session'))result={token:'e'.repeat(64)};
    else if(url.pathname.startsWith('/api/integration/v1/editor')){
      if(req.headers['x-workbench-token']!=='e'.repeat(64))throw Error('token missing');
      if(req.method==='POST'){let body='';for await(const chunk of req)body+=chunk;result=await editor.submit(JSON.parse(body),req.headers['x-workbench-actor']);}
      else if(url.pathname.includes('/jobs/'))result=await editor.status(url.pathname.split('/').pop(),url.searchParams.get('product_id'));
      else result=await editor.get(url.searchParams.get('product_id'),url.searchParams.get('framework_id'));
    }else if(url.pathname.startsWith('/api/integration/v1/products'))result=await productBrowserResponse(req.method,url,root);
    else result=await integrationResponse(req.method,url,root);
    res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(result));
  }catch(error){res.writeHead(error.status||500,{'Content-Type':'application/json'});res.end(JSON.stringify({error:error.message}));}
});
server.listen(0,'127.0.0.1',()=>console.log(JSON.stringify({port:server.address().port,root})));
