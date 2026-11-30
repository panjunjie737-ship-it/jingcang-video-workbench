import test from 'node:test';
import assert from 'node:assert/strict';
import {batchGenerationContext} from '../web/voiced-batches.js';

const hash=c=>c.repeat(64);
function fixture(){
 const audio={ready:true,duration:116.3568125,signature:hash('a'),slots:Array.from({length:22},(_,i)=>({id:`S${i+1}`}))};
 const master={master_audio:{ready:true,duration:124.5273125,signature:hash('b')},picture_plan:{signature:hash('c')},batch_generation:{blocked:false,requires_master_binding:true,method:'master-bound-v1',reason:'已核对当前母版'}};
 const finish={saved:true,signature:hash('d'),master_signature:hash('e'),binding:{master_signature:hash('b')},current_binding:{master_signature:hash('b')},stale:false,needs_review:false};
 return {audio,master,finish};
}
test('preserved non-dialogue footage uses the complete 124.53s master and binds every saved layer',()=>{
 const {audio,master,finish}=fixture();const value=batchGenerationContext(audio,master,finish);
 assert.equal(value.duration,124.5273125);assert.equal(value.slotCount,22);assert.equal(value.ready,true);
 assert.deepEqual(value.binding,{audio_signature:hash('a'),master_signature:hash('b'),picture_signature:hash('c'),finishing_signature:hash('d')});
});
test('missing or stale finishing cannot silently become an unstyled batch',()=>{
 const {audio,master,finish}=fixture();
 for(const value of [null,{error:'连接失败'},{...finish,stale:true},{...finish,needs_review:true},{...finish,signature:undefined}]){
  assert.equal(batchGenerationContext(audio,master,value).ready,false);
 }
});
test('finishing from a different master is blocked even if every layer is individually available',()=>{
 const {audio,master,finish}=fixture();const value=batchGenerationContext(audio,master,{...finish,binding:{master_signature:hash('e')}});
 assert.equal(value.ready,false);assert.match(value.reason,/尚未对应当前母版/);
});
test('no saved finishing is explicit null, different from a failed finishing load',()=>{
 const {audio,master}=fixture();const value=batchGenerationContext(audio,master,{saved:false,stale:false});
 assert.equal(value.ready,true);assert.equal(value.binding.finishing_signature,null);
 assert.equal(batchGenerationContext(audio,master,{error:'服务不可用'}).ready,false);
});
test('missing complete timeline bindings never falls back to the shorter voice axis',()=>{
 const {audio,master,finish}=fixture();
 for(const field of ['master_audio','picture_plan']){
  const value=batchGenerationContext(audio,{...master,[field]:{}},finish);
  assert.equal(value.ready,false);assert.match(value.reason,/完整母版版本尚未就绪/);
 }
});
test('content evidence and review blockers stay visible despite ready narration',()=>{
 const {audio,master,finish}=fixture();master.batch_generation.blocked=true;master.batch_generation.reason='50 个采用镜头待审核';
 const value=batchGenerationContext(audio,master,finish);assert.equal(value.ready,false);assert.match(value.reason,/50 个采用镜头待审核/);
});
test('historical narrated-batch flow keeps its original contract without master fields',()=>{
 const {audio}=fixture();const value=batchGenerationContext(audio,{batch_generation:{blocked:false,reason:'旧流程'}},null);
 assert.equal(value.bound,false);assert.equal(value.ready,true);assert.equal(value.duration,audio.duration);
 assert.deepEqual(value.binding,{audio_signature:audio.signature});
});
test('unreadable master is not ready and keeps the read failure explanation',()=>{
 const {audio}=fixture();const value=batchGenerationContext(audio,{batch_generation:{blocked:true,reason:'母版状态读取失败：timeout'}},null);
 assert.equal(value.ready,false);assert.match(value.reason,/timeout/);
});
test('ready master with no additional reason displays a ready message',()=>{
 const {audio,master,finish}=fixture();master.batch_generation.reason='';
 const value=batchGenerationContext(audio,master,finish);assert.equal(value.ready,true);assert.match(value.reason,/已就绪/);
});
test('finishing bundle digest is distinct from the raw master timeline binding',()=>{
 const {audio,master,finish}=fixture();assert.notEqual(finish.master_signature,master.master_audio.signature);
 assert.equal(batchGenerationContext(audio,master,finish).ready,true);
 assert.equal(batchGenerationContext(audio,master,{...finish,current_binding:{master_signature:hash('f')}}).ready,false);
 assert.equal(batchGenerationContext(audio,master,{...finish,binding:undefined}).ready,false);
});
