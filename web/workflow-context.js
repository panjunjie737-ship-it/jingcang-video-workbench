// Only navigation context is persisted here. Drafts and approval remain server owned.
const storageKey='workbench-workflow-context-v2';
const viewKey='workbench-workflow-view-v2:';
const identifier=/^[A-Za-z0-9_-]{1,160}$/;
let memory=null;
const views=new Map();
const valid=value=>typeof value==='string'&&identifier.test(value);
const encode=encodeURIComponent;
export const workflowNavigation=[
  ['products','产品与框架','library'],['path','框架制作路径','tasks'],['copy','文案整理','copy'],
  ['voices','口播制作','voice'],['master','画面编排','film'],
  ['sound','配乐与音效','music'],['captions','字幕与贴图','captions'],
  ['batches','批量产出','publish']
];
function notify(){if(typeof window!=='undefined')window.dispatchEvent(new Event('workbench-context-change'));}
function readStored(){
  try{const value=JSON.parse(sessionStorage.getItem(storageKey)||'null');return value&&valid(value.productId)?value:null;}catch{return null;}
}
export function getWorkflowContext(productId){
  const value=memory||readStored();
  return value&&(!productId||value.productId===productId)?{...value}:null;
}
export function rememberWorkflowContext(patch){
  if(!valid(patch?.productId))return null;
  const previous=getWorkflowContext(patch.productId)||{};
  const value={...previous,...patch,productId:patch.productId};
  if(!valid(value.productionId)){value.productionId=null;value.frameworkName='';}
  memory=value;
  try{sessionStorage.setItem(storageKey,JSON.stringify(value));}catch{}
  notify();return {...value};
}
export function clearWorkflowContext(){
  memory=null;views.clear();
  try{sessionStorage.removeItem(storageKey);for(let i=sessionStorage.length-1;i>=0;i--){const key=sessionStorage.key(i);if(key?.startsWith(viewKey))sessionStorage.removeItem(key);}}catch{}
  notify();
}
export function workflowDestination(step,context=getWorkflowContext()){
  if(step==='products')return 'products';
  if(!workflowNavigation.some(([key])=>key===step))return null;
  return valid(context?.productId)&&valid(context?.productionId)
    ?'products/source/'+encode(context.productId)+'/production/'+encode(context.productionId)+'/'+step
    :'workflow-select/'+step;
}
export function activeWorkflowStep(route){
  const [path,query='']=String(route||'').split('?');
  if(path.startsWith('workflow-select/'))return path.split('/')[1];
  const parts=path.split('/');
  if(parts[0]!=='products')return null;
  if(parts[3]==='production')return ({reference:'copy',audio:'voices',policy:'master',materials:'master'})[parts[5]]||parts[5]||'master';
  if(['extract','edit','new'].includes(parts[3])&&new URLSearchParams(query).has('production'))return 'copy';
  return 'products';
}
function keyFor(productId,productionId){return valid(productId)&&valid(productionId)?viewKey+productId+':'+productionId:null;}
export function getWorkflowView(productId,productionId){
  const key=keyFor(productId,productionId);if(!key)return {};
  try{return {...(views.get(key)||JSON.parse(sessionStorage.getItem(key)||'{}'))};}catch{return {};}
}
export function saveWorkflowView(productId,productionId,patch){
  const key=keyFor(productId,productionId);if(!key||!patch||typeof patch!=='object')return {};
  const value={...getWorkflowView(productId,productionId),...patch};
  if(value.playbackTime!=null&&(!Number.isFinite(value.playbackTime)||value.playbackTime<0))delete value.playbackTime;
  views.set(key,value);try{sessionStorage.setItem(key,JSON.stringify(value));}catch{}return {...value};
}
