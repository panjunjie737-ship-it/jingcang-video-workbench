import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';

const source=readFileSync(new URL('../web/production-workspace.js',import.meta.url),'utf8');
const begin="    root.querySelectorAll('[data-audition]').forEach(button=>button.onclick=async()=>{";
const end="    root.querySelector('#start-production').onclick=";
const bind=source.slice(source.indexOf(begin),source.indexOf(end));
assert.ok(bind.startsWith(begin));

function setup({fails=false,cached=false,current=true}={}){
  const button={dataset:{audition:'0'},disabled:false};
  const classes=new Set(['error-text']);
  const note={textContent:'Old result',classList:{add:x=>classes.add(x),remove:x=>classes.delete(x)}};
  const audio={src:'previous-preview.wav',hidden:false,paused:false,played:0,
    pause(){this.paused=true;},removeAttribute(name){assert.equal(name,'src');delete this.src;},load(){},async play(){this.played++;}};
  const root={querySelector(s){return s.startsWith('[data-preview-status')?note:audio;},querySelectorAll(){return [button];}};
  let called=0;
  const api=async()=>{
    called++;assert.equal(audio.src,undefined);assert.equal(audio.hidden,true);assert.ok(audio.paused);assert.ok(!classes.has('error-text'));
    if(fails)throw new Error('HashSight 网关（HTTP 403，状态 unknown）：服务拒绝访问');
    return {id:'current',cached,usage_characters:12};
  };
  new Function('root','api','audio','note','alive',`
    let previewBusy=false;
    const labels=['speaker'],state={voices:{speaker:'voice'}},voices=[{id:'voice',name:'女1'}],base='/test',query='';
    const stopMedia=()=>{};
    ${bind}
  `)(root,api,audio,note,()=>current);
  return {button,note,audio,classes,called:()=>called};
}

test('failed audition removes the previous playable result and preserves failure context',async()=>{
  const value=setup({fails:true});await value.button.onclick();
  assert.equal(value.called(),1);assert.equal(value.audio.hidden,true);assert.equal(value.audio.played,0);
  assert.equal(value.audio.src,undefined);assert.match(value.note.textContent,/HTTP 403/);
  assert.match(value.note.textContent,/本次未生成新试听/);assert.ok(value.classes.has('error-text'));assert.equal(value.button.disabled,false);
});
test('cached preview resets old failure color and identifies that the gateway was not checked',async()=>{
  const value=setup({cached:true});await value.button.onclick();
  assert.equal(value.audio.hidden,false);assert.equal(value.audio.played,1);assert.ok(!value.classes.has('error-text'));
  assert.match(value.note.textContent,/未请求网关/);assert.match(value.note.textContent,/不能据此确认当前连接可用/);
});
test('completed new audition exposes only its own audio',async()=>{
  const value=setup();await value.button.onclick();
  assert.equal(value.audio.src,'/api/browser/minimax/previews/current');assert.equal(value.audio.played,1);
  assert.match(value.note.textContent,/真实泰语试听已生成/);assert.ok(!value.classes.has('error-text'));
});
