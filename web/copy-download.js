export const exportMarkup='<section class="copy-export panel" aria-label="导出文案"><div><strong>导出文案</strong><p class="muted">TXT 含时间轴、说话人和分段文案；SRT 仅含序号、时间轴和文案。当前使用原片参考时码。</p></div><label>格式<select id="copy-export-format"><option value="txt">文本 TXT</option><option value="srt">字幕 SRT</option></select></label><label>文案内容<select id="copy-export-language"><option value="all">三列对照（原文／中文／泰文）</option><option value="original">原文案</option><option value="zh">中文理解稿</option><option value="th">泰文口播稿</option></select></label><button type="button" id="copy-export-download">下载文案</button></section>';

export function wireExport({root},endpoint,query,{getDraft,saveIfDirty,message},selection){
  const format=root.querySelector('#copy-export-format'),language=root.querySelector('#copy-export-language'),button=root.querySelector('#copy-export-download');
  format.value=selection.format;language.value=selection.language;
  function sync(){language.querySelector('[value=all]').disabled=format.value==='srt';if(format.value==='srt'&&language.value==='all')language.value='th';selection.format=format.value;selection.language=language.value;}
  format.onchange=sync;language.onchange=sync;sync();
  button.onclick=async()=>{
    button.disabled=true;
    try{
      await saveIfDirty();const draft=getDraft();
      const response=await fetch('/api'+endpoint+'/export'+query+'&'+new URLSearchParams({revision:draft.revision,format:selection.format,language:selection.language}),{headers:{'X-Workbench':'1'}});
      if(!response.ok){const error=await response.json();throw Error(error.detail||'导出未完成');}
      const header=response.headers.get('Content-Disposition')||'';
      const filename=decodeURIComponent(header.split("filename*=UTF-8''")[1]||'文案.'+selection.format);
      const url=URL.createObjectURL(await response.blob());const anchor=document.createElement('a');anchor.href=url;anchor.download=filename;document.body.appendChild(anchor);anchor.click();anchor.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
      message('已导出 '+filename);
    }catch(error){message(error.message,true);}finally{button.disabled=false;}
  };
}
