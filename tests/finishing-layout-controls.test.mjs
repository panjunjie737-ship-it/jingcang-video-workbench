import test from 'node:test';
import assert from 'node:assert/strict';
import {chooseProductImage,changePlacement,placedPackaging,moveCaption,productImageUrl} from '../web/finishing-controls.js';

test('transparent choice follows selection and removing it never leaves an invalid variant',()=>{
  const original={image_ids:['a'],image_variants:{a:'cutout'}};
  const result=chooseProductImage(original,{id:'a'},false);
  assert.deepEqual(result,{image_ids:[]});assert.deepEqual(original.image_ids,['a']);
  const added=chooseProductImage(result,{id:'b',cutout:{status:'ready'}},true);
  assert.deepEqual(added,{image_ids:['b'],image_variants:{b:'cutout'}});
  assert.throws(()=>chooseProductImage({image_ids:['a','b']},{id:'c'},true));
});
test('moving subtitle preserves line width, clamps to supported edges, leaves saved style intact',()=>{
  const saved={margin_l:50,margin_r:120,margin_v:480,font_size:32};
  const result=moveCaption(saved,40,70);
  assert.deepEqual(result,{margin_l:90,margin_r:80,margin_v:410,font_size:32});
  assert.equal(result.margin_l+result.margin_r,170);assert.equal(saved.margin_v,480);
  const edge=moveCaption(saved,900,900);
  assert.equal(edge.margin_r,20);assert.equal(edge.margin_v,120);
});
test('product placement moves a group without touching independent text placements',()=>{
  const saved={image_ids:['a'],placements:{top_offer:{x:.1,y:.2,scale:.8}}};
  const edited=changePlacement(saved,'images',{x:.2,y:.6,scale:.5});
  const resolved=placedPackaging(edited,{start:20,end:125});
  assert.deepEqual(resolved.image_rects,[{x:144,y:768,w:65,h:90},{x:214,y:768,w:65,h:90}]);
  assert.equal(resolved.top_text_rect.x,72);assert.equal(resolved.start,20);
  assert.equal(saved.placements.images,undefined);
  const edge=changePlacement(edited,'top_offer',{x:1,y:1,scale:2});
  const bounded=placedPackaging(edge,{}).top_text_rect;
  assert.ok(bounded.x+bounded.w<=720);assert.ok(bounded.y+bounded.h<=1280);
});
test('preview uses explicit adopted variant only and legacy positions remain identical',()=>{
  const image={id:'a',url:'original.jpg',cutout:{url:'transparent.png',status:'ready'}};
  assert.equal(productImageUrl(image,{}),'original.jpg');
  assert.equal(productImageUrl(image,{image_variants:{a:'cutout'}}),'transparent.png');
  assert.deepEqual(placedPackaging({},{}).bottom_text_rect,{x:322,y:830,w:262,h:170});
});
