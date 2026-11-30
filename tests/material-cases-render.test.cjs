const assert=require('node:assert/strict'),fs=require('node:fs');
(async()=>{
 const src=fs.readFileSync('web/material-cases.js','utf8');
 const {casebookSummary,casebookIsStale}=await import('data:text/javascript;base64,'+Buffer.from(src).toString('base64'));
 const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 assert.equal(casebookSummary(null,esc),'');
 const cal={stale:false,casebook:{summary:{reviewed:2,category_confirmed:1,category_unconfirmed:1,accepted_short:1},quality:{checked:3,cut_suspects:1,technical_exceptions:0},classification_check:{evaluated:1,correct:1},cases:[{id:'s1',recorded_category:'包装',category_label:null,usability:'unusable',note:'<script>bad</script>',recorded_actions:2}],review_queue:[{id:'s2',category:'包装',reasons:['片内跳变待复核']}]}};
 const html=casebookSummary(cal,esc);
 assert.ok(html.includes('data-case-focus="s2"'));assert.ok(html.includes('分类尚未确认'));
 assert.ok(!html.includes('<script>'));assert.ok(html.includes('&lt;script&gt;'));
 assert.ok(html.includes('不代表独立准确率'));assert.ok(html.includes('自动放行未开启'));
 const stale=casebookSummary({...cal,stale:true},esc);assert.ok(stale.includes('已过期'));assert.ok(!stale.includes('data-case-focus'));
 assert.ok(casebookIsStale({...cal,stale:true},{}));
 assert.ok(casebookIsStale({...cal,casebook:{...cal.casebook,visual_run_id:'old'}},{run_id:'new',stale:false}));
 assert.ok(!casebookIsStale({...cal,casebook:{...cal.casebook,visual_run_id:'same'}},{run_id:'same',stale:false}));
 console.log('PASS case summary: escaping, stale evidence, navigation and honest metrics');
})().catch(e=>{console.error(e);process.exit(1)});
