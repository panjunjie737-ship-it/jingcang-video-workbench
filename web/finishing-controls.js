// Pure edits shared by the inspector and its interaction tests. None saves remotely.
export const offerLines=['กดสั่งซื้อเลย','ส่วนลด 50 บาท','ซื้อ 2 ขวด ถูกกว่าเดิม'];
const clone=value=>JSON.parse(JSON.stringify(value));
export function selectedRange(slots,cue,duration){
  const slot=slots.find(item=>item.id===cue?.slot_id);
  const start=slot?.start ?? cue?.start ?? 0,end=slot?.end ?? cue?.end ?? duration;
  if(!Number.isFinite(start)||!Number.isFinite(end)||start<0||end<=start||end>duration+1e-7)throw Error('当前段尚无有效时轴，请先核对母版。');
  return {start,end};
}
export function bindMusicToCurrent(item,slots,cue,duration){
  const slot=slots.find(row=>row.id===cue?.slot_id);
  if(!slot)throw Error('当前段尚无有效时轴，请先核对母版。');
  return {...item,...selectedRange(slots,cue,duration),timing_binding:{start_slot_id:slot.id,end_slot_id:slot.id}};
}
export function editMusicTime(item,field,value){
  if(!['start','end'].includes(field)||!Number.isFinite(value))throw Error('配乐时间无效。');
  const next={...item,[field]:value};delete next.timing_binding;return next;
}
export function editableMusicSegments(model){
  if(Array.isArray(model.bgm_segments))return clone(model.bgm_segments);
  return model.bgm?.enabled?[{...clone(model.bgm),id:'B001'}]:[];
}
export function adoptEffectSuggestion(items,proposal,id){
  if(!proposal||!['transition_soft','notice_soft','complete_soft'].includes(proposal.asset_id)||!Number.isFinite(proposal.start)||proposal.start<0)throw Error('音效建议不可用，请重新读取。');
  return [...(items||[]),{id,enabled:true,asset_id:proposal.asset_id,start:proposal.start,gain_db:Number.isFinite(proposal.gain_db)?proposal.gain_db:-16}];
}
export function changeAudioAsset(item,asset_id){
  const next={...item,asset_id};delete next.source_sha256;return next;
}
export function packagingActive(packaging,resolved,time){
  return Boolean(packaging?.enabled&&Number.isFinite(time)&&Number.isFinite(resolved?.start)&&Number.isFinite(resolved?.end)&&Math.round(time*32000)>=Math.round(resolved.start*32000)&&Math.round(time*32000)<Math.round(resolved.end*32000));
}
export function editablePackaging(value){
  return {enabled:false,image_ids:[],texts:[...offerLines],timing:{anchor:'product_intro',slot_id:'',offset:0},layout:'safe_vertical_v1',...clone(value||{}),timing:{anchor:'product_intro',slot_id:'',offset:0,...clone(value?.timing||{})}};
}
export function samePackaging(a,b){
  return JSON.stringify(editablePackaging(a))===JSON.stringify(editablePackaging(b));
}
export function selectProductImage(ids,id,checked){
  const next=checked?[...new Set([...ids,id])]:ids.filter(value=>value!==id);
  if(next.length>2)throw Error('一条框架最多显示两张商品图，请先取消一张。');
  return next;
}
export function imageUploadIssue(file){
  if(!file)return '请先选择商品图片。';
  if(!/\.(png|jpe?g)$/i.test(file.name)||!['image/png','image/jpeg'].includes(file.type))return '只支持 PNG 或 JPG 商品图片。';
  if(!Number.isFinite(file.size)||file.size<=0||file.size>8*1024*1024)return '请使用 8 MB 以内的有效商品图片。';
  return '';
}

export const placementBases={images:{x:36,y:820,w:270,h:180},top_offer:{x:36,y:180,w:548,h:130},bottom_offer:{x:322,y:830,w:262,h:170}};
export function placementValue(packaging,key){
  const base=placementBases[key];
  if(!base)throw Error('请选择字幕、商品图或优惠文字。');
  return {x:base.x/720,y:base.y/1280,scale:1,...packaging?.placements?.[key]};
}
export function placedPackaging(packaging,resolved){
  if(!resolved)return null;
  const rect=key=>{const base=placementBases[key],p=placementValue(packaging,key);return {x:Math.round(p.x*720),y:Math.round(p.y*1280),w:Math.round(base.w*p.scale),h:Math.round(base.h*p.scale)};};
  const group=rect('images'),p=placementValue(packaging,'images');
  return {...resolved,top_text_rect:rect('top_offer'),bottom_text_rect:rect('bottom_offer'),image_rects:[0,140].map(x=>({x:group.x+Math.round(x*p.scale),y:group.y,w:Math.round(130*p.scale),h:Math.round(180*p.scale)}))};
}
export function changePlacement(packaging,key,patch){
  const base=placementBases[key],p={...placementValue(packaging,key),...patch};
  if(!base||Object.values(p).some(value=>!Number.isFinite(value)))throw Error('位置和缩放必须是有效数字。');
  p.scale=Math.max(.35,Math.min(2,p.scale,720/base.w,1280/base.h));
  p.x=Math.max(0,Math.min(1-base.w*p.scale/720,p.x));
  p.y=Math.max(0,Math.min(1-base.h*p.scale/1280,p.y));
  return {...packaging,placements:{...packaging.placements,[key]:p}};
}
export function moveCaption(style,dx,dy){
  const left=style.margin_l??50,right=style.margin_r??120;
  const shift=Math.max(Math.max(20-left,right-180),Math.min(Math.min(180-left,right-20),dx));
  return {...style,margin_l:Math.round(left+shift),margin_r:Math.round(right-shift),margin_v:Math.round(Math.max(120,Math.min(620,style.margin_v-dy)))};
}
export function productImageUrl(item,packaging){
  return packaging.image_variants?.[item.id]==='cutout'&&item.cutout?.url?item.cutout.url:item.url;
}
export function chooseProductImage(packaging,item,checked){
  const ids=selectProductImage(packaging.image_ids,item.id,checked),next={...packaging,image_ids:ids};
  const variants=Object.fromEntries(Object.entries(packaging.image_variants||{}).filter(([id])=>ids.includes(id)));
  if(checked&&item.cutout?.status==='ready')variants[item.id]='cutout';
  if(Object.keys(variants).length)next.image_variants=variants;else delete next.image_variants;
  return next;
}
