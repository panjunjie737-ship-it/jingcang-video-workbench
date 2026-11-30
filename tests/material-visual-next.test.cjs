const assert=require('node:assert/strict'),fs=require('node:fs');
(async()=>{
 const code=fs.readFileSync(require('node:path').join(__dirname,'../web/material-visual.js'),'utf8');
 const m=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
 const esc=s=>String(s??'').replaceAll('<','&lt;').replaceAll('>','&gt;');
 const d={samples:[{id:'x'}],visual:{experiment:{model:'local',samples:{x:{state:'checked',result:{category:'取出眼膜与眼膜特写',observations:[{frame:1,text:'<img src=x onerror=x>'}],uncertainties:[],package_text:'不可读',mixed_content:false},seconds:10}},summary:'小样本实验',stale:false}}};
 assert.match(m.visualSummary(d,esc),/深度识别试验/);
 assert.match(m.visualEvidence(d,{id:'x'},esc),/取出眼膜/);
 assert.ok(!m.visualEvidence(d,{id:'x'},esc).includes('<img src=x onerror=x>'));
 d.visual.experiment.stale=true;
 assert.match(m.visualEvidence(d,{id:'x'},esc),/已过期/);
 assert.ok(!m.visualEvidence(d,{id:'absent'},esc).includes('取出眼膜'));
 console.log('PASS: trial visibility, per-sample evidence, HTML escaping, stale evidence, absent sample');
})().catch(e=>{console.error(e);process.exitCode=1});
