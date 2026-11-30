const assert=require('node:assert/strict'),fs=require('node:fs');
(async()=>{
 const {localComparison}=await import('data:text/javascript;base64,'+Buffer.from(fs.readFileSync('web/material-cases.js','utf8')).toString('base64'));
 const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 assert.equal(localComparison(null,esc),'');
 const unavailable=localComparison({status:'unavailable',reason:'<bad>'},esc);
 assert.ok(unavailable.includes('&lt;bad&gt;'));assert.ok(!unavailable.includes('data-case-focus'));
 const d={status:'ready',feature_count:200,group_count:19,metrics:{labeled:19,correct:14,missing_features:0,unsupported:1,paired_count:19,baseline_correct:13,candidate_paired_correct:14},categories:[{category:'包装',labeled:13,groups:9,correct:13,unsupported:0}],rows:[{id:'s1',correct:false,expected:'使用',prediction:'包装'}],sample_plan:[{id:'s2',category:'包装',new_source_group:true,reasons:['<script>']}]};
 const html=localComparison(d,esc);
 assert.ok(html.includes('data-case-focus="s2"')&&html.includes('data-case-focus="s1"'));
 assert.ok(!html.includes('<script>'));assert.ok(html.includes('14 / 19')&&html.includes('13 / 19'));
 assert.ok(html.includes('不是独立盲测'));assert.ok(html.includes('1 条'));
 console.log('PASS local comparison: evidence, targeted navigation, escaping and unavailable state');
})().catch(e=>{console.error(e);process.exit(1)});
