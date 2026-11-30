import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import os from 'node:os';
import {fileURLToPath} from 'node:url';
import {EventEmitter} from 'node:events';

const candidateAdapter=fileURLToPath(new URL('../legacy/openai_fetch_bootstrap.cjs',import.meta.url));
const adapterPath=process.env.WORKBENCH_COPY_ADAPTER_TEST_PATH||(fs.existsSync(candidateAdapter)?candidateAdapter:path.join(os.homedir(),'Documents','批量抓取视频框架','scripts','openai_fetch_bootstrap.cjs'));
const code=fs.readFileSync(adapterPath,'utf8');
function fixture({enabled=true,header='12',curlStatus=0,curlError='',proxy='http://proxy.invalid',proxyHeaders='HTTP/1.1 503 Busy\r\nRetry-After: 11\r\nSet-Cookie: secret-cookie\r\nAuthorization: private-token\r\n'}={}){
  const calls=[],nativeCalls=[],proxyCalls=[];
  const env={OPENAI_BASE_URL:'https://service.invalid/v1',HTTPS_PROXY:proxy};
  if(enabled)env.WORKBENCH_COPY_RETRY_AFTER='1';
  const globals={fetch:async(...args)=>{nativeCalls.push(args);return new Response('{}',{status:503,headers:{'Retry-After':'9'}});}};
  const spawn=(command,args)=>{
    calls.push({command,args});
    const child=new EventEmitter();child.stdout=new EventEmitter();child.stderr=new EventEmitter();
    child.stdout.setEncoding=child.stderr.setEncoding=()=>{};child.kill=()=>{};
    child.stdin={end:()=>queueMicrotask(()=>{
      const format=args[args.indexOf('-w')+1];
      child.stdout.emit('data','{"error":"private response"}\n__HTTP_STATUS__:503'+(format.includes('%header{retry-after}')?'\n__WORKBENCH_RETRY_AFTER__:'+header:''));
      child.stderr.emit('data',curlError);child.emit('close',curlStatus);
    })};return child;
  };
  const require=name=>{
    if(name==='node:child_process')return {spawn};
    if(name==='node:path')return path;
    if(name.endsWith('hhm_node_proxy_request.cjs'))return {requestThroughHttpProxy:async args=>{proxyCalls.push(args);return {exitCode:0,status:503,text:'{}',responseHeaders:proxyHeaders};}};
    throw Error('unexpected dependency');
  };
  vm.runInNewContext(code,{require,global:globals,process:{env,cwd:()=>path.resolve('fixture')},Response,Headers,Promise,Error,Number,String,Object,Math});
  return {fetch:globals.fetch,calls,nativeCalls,proxyCalls};
}
test('opt-in curl requests only Retry-After and preserves body/status',async()=>{
  const h=fixture(),response=await h.fetch('https://service.invalid/v1/chat/completions',{method:'POST',body:'{}'});
  assert.equal(response.status,503);assert.equal(response.headers.get('retry-after'),'12');
  assert.deepEqual([...response.headers.keys()].sort(),['content-type','retry-after']);
  assert.equal(await response.text(),'{"error":"private response"}');
  assert.equal(h.calls.length,1);assert.equal(h.calls[0].args[h.calls[0].args.indexOf('--retry')+1],'0');
  assert.ok(h.calls[0].args.some(value=>value.includes('%header{retry-after}')));
});
test('default transport is unchanged and does not request or expose Retry-After',async()=>{
  const h=fixture({enabled:false}),response=await h.fetch('https://service.invalid/v1/responses');
  assert.equal(response.status,503);assert.equal(response.headers.get('retry-after'),null);
  assert.equal(h.calls[0].args[h.calls[0].args.indexOf('-w')+1],'\n__HTTP_STATUS__:%{http_code}');
  assert.equal(await response.text(),'{"error":"private response"}');
});
test('HTTP date passes through curl without other headers',async()=>{
  const date='Thu, 15 Oct 2026 04:00:10 GMT',h=fixture({header:date});
  const response=await h.fetch('https://service.invalid/v1/responses');
  assert.equal(response.headers.get('retry-after'),date);
});
test('missing or multiline Retry-After is not exposed',async()=>{
  for(const header of ['', '12\r\nAuthorization: private-token']){
    const h=fixture({header}),response=await h.fetch('https://service.invalid/v1/responses');
    assert.equal(response.headers.get('retry-after'),null);assert.equal(response.headers.get('authorization'),null);
  }
});
test('large valid numeric Retry-After is retained for stop policy rather than silently ignored',async()=>{
  const header='9'.repeat(129),h=fixture({header}),response=await h.fetch('https://service.invalid/v1/responses');
  assert.equal(response.headers.get('retry-after'),header);
});
test('TLS proxy fallback forwards only opted-in Retry-After',async()=>{
  const h=fixture({curlStatus:35,curlError:'TLS handshake private-secret'}),response=await h.fetch('https://service.invalid/v1/responses');
  assert.equal(h.proxyCalls.length,1);assert.equal(response.headers.get('retry-after'),'11');
  assert.deepEqual([...response.headers.keys()].sort(),['content-type','retry-after']);
});
test('TLS proxy fallback retains old headers when opt-in is absent',async()=>{
  const h=fixture({enabled:false,curlStatus:35,curlError:'TLS handshake private-secret'}),response=await h.fetch('https://service.invalid/v1/responses');
  assert.equal(h.proxyCalls.length,1);assert.equal(response.headers.get('retry-after'),null);
  assert.deepEqual([...response.headers.keys()],['content-type']);
});
test('TLS native fallback preserves actual Retry-After without altering its request',async()=>{
  const h=fixture({proxy:'',curlStatus:35,curlError:'TLS handshake'});
  const init={method:'POST',body:'{}'},response=await h.fetch('https://service.invalid/v1/responses',init);
  assert.equal(response.headers.get('retry-after'),'9');assert.equal(h.nativeCalls.length,1);
  assert.strictEqual(h.nativeCalls[0][1],init);assert.equal(h.proxyCalls.length,0);
});
