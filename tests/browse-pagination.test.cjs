const assert = require('node:assert/strict');
const {test} = require('node:test');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../web/browse-app.js'), 'utf8');

function harness(total = 205) {
  const requests = [];
  const listeners = {};
  const submissions = [];
  const confirmations = [];
  const options = {confirm: true, failAt: 0, wait: null};
  const nodes = Object.fromEntries(['#select-all','#batchbar','#selected-count','#selection-summary','#batch-category','#product-select','#toast'].map(key => [key, {value: '', checked: false, disabled: false}]));
  let inputs = [];
  const form = {values: {q: '', category: ''}, addEventListener: (name, handler) => {form[name] = handler;}, querySelector: () => ({disabled: false, isConnected: false})};
  const main = {html: '', set innerHTML(value) {this.html = value; inputs = [...value.matchAll(/data-select="([^"]+)"/g)].map(match => ({dataset: {select: match[1]}, checked: false, closest: () => ({classList: {toggle() {}}})})); form.values.q = value.match(/name="q"[^>]*value="([^"]*)"/)?.[1] || ''; form.values.category = value.match(/<option selected>([^<]*)<\/option>/)?.[1] || '';}, get innerHTML() {return this.html;}};
  const dialog = {innerHTML: '', addEventListener() {}, showModal() {}, close() {}};
  const dataset = Array.from({length: total}, (_, index) => ({id: 'asset-'+index, revision: 1, source_id: 'source', confidence: 0.5, tags: [], video_url: '/video/'+index, category: 'alpha', status: 'pending', source_name: 'needle.mp4', start: index*3, end: index*3+3, actual_duration: 3, roles: [], quality: 'ok', thumbnail_url: '/thumb/'+index}));
  dataset.push({...dataset[0], id: 'other-category', category: 'beta'});
  dataset.push({...dataset[0], id: 'other-status', status: 'approved'});
  const sandbox = vm.createContext({
    document: {querySelector: selector => ({...nodes, '#main': main, '#dialog': dialog, '#filter-form': form, '#review-form': form})[selector] || null, querySelectorAll: selector => selector === '[data-select]' ? inputs : [], addEventListener: (name, handler) => {listeners[name] = handler;}},
    localStorage: {getItem: () => ''}, window: {addEventListener() {}}, location: {hash: '#library'},
    setTimeout() {}, clearTimeout() {}, URLSearchParams, confirm: message => {confirmations.push(message);return options.confirm;},
    FormData: class {constructor(element) {this.values = {...element.values};} get(key) {return this.values[key];}},
    fetch: async (path, request) => {
      if(path === '/api/products') return {ok: true, json: async () => [{id: 'product', name: 'Product', counts: {pending: total}, config: {categories: [{name: 'alpha'},{name: 'beta'}]}}]};
      if(path === '/api/review') {
        const body = JSON.parse(request.body);
        submissions.push(body);
        if(options.wait) await options.wait;
        if(options.failAt === submissions.length) return {ok: false, json: async () => ({detail: 'revision conflict'})};
        assert.ok(body.items.length <= 200);
        for(const item of body.items) {
          const asset = dataset.find(entry => entry.id === item.id);
          assert.equal(item.revision, asset.revision);
          assert.ok(body.status !== 'approved' || asset.quality === 'ok');
          asset.status = body.status;
          asset.revision += 1;
        }
        return {ok: true, json: async () => ({ok: true})};
      }
      if(path === '/api/bootstrap') return new Promise(() => {});
      assert.ok(path.startsWith('/api/assets?'));
      const params = new URLSearchParams(path.split('?')[1]);
      requests.push(Object.fromEntries(params));
      const matches = dataset.filter(item => (!params.get('category') || item.category === params.get('category')) && (params.get('status') === 'all' || item.status === params.get('status')) && (!params.get('q') || item.source_name.includes(params.get('q'))));
      const offset = Number(params.get('offset'));
      return {ok: true, json: async () => ({total: matches.length, items: matches.slice(offset, offset+Number(params.get('limit')))})};
    }
  });
  vm.runInContext(source, sandbox);
  vm.runInContext("state.user={role:'admin'};state.productId='product';state.category='alpha';state.products=[{id:'product',name:'Product',counts:{pending:205},config:{categories:[{name:'alpha'},{name:'beta'}]}}];", sandbox);
  return {
    main, form, requests, dataset, nodes, submissions, confirmations, options, dialog, inputs: () => inputs,
    run: expression => vm.runInContext(expression, sandbox),
    click: async data => {const button = {dataset: data, disabled: false}; await listeners.click({target: {closest: () => button}});},
    submit: () => form.submit({preventDefault() {}})
  };
}

test('100 per page, total pages, next/previous and final page', async () => {
  const app = harness();
  await app.run('render()');
  assert.equal(app.requests.at(-1).limit, '100');
  assert.equal(app.run('state.items.length'), 100);
  assert.match(app.main.html, /第 1 \/ 3 页 · 每页100条/);
  await app.click({action: 'next'});
  assert.equal(app.requests.at(-1).offset, '100');
  assert.equal(app.run('state.items[0].id'), 'asset-100');
  await app.click({action: 'next'});
  assert.equal(app.run('state.items.length'), 5);
  assert.match(app.main.html, /第 3 \/ 3 页/);
  assert.match(app.main.html, /data-action="next" disabled/);
  await app.click({action: 'prev'});
  assert.equal(app.requests.at(-1).offset, '100');
});

test('submitted category, query and status survive both page directions', async () => {
  const app = harness();
  await app.run('render()');
  app.form.values.q = 'needle';
  await app.submit();
  await app.click({status: 'all'});
  await app.click({action: 'next'});
  await app.click({action: 'prev'});
  assert.deepEqual(app.requests.at(-1), {product_id: 'product', status: 'all', category: 'alpha', q: 'needle', offset: '0', limit: '100'});
  assert.match(app.main.html, /value="needle"/);
  assert.match(app.main.html, /<option selected>alpha<\/option>/);
});

test('unsubmitted filters are retained and restart at first filtered page', async () => {
  const app = harness();
  await app.run('render()');
  await app.click({action: 'next'});
  app.form.values = {q: 'needle', category: 'beta'};
  await app.click({action: 'next'});
  assert.equal(app.requests.at(-1).category, 'beta');
  assert.equal(app.requests.at(-1).q, 'needle');
  assert.equal(app.requests.at(-1).offset, '0');
  assert.match(app.main.html, /第 1 \/ 1 页/);
});

test('zero results show zero pages and disable both buttons', async () => {
  const app = harness();
  await app.run('render()');
  app.form.values.q = 'missing';
  await app.submit();
  assert.match(app.main.html, /第 0 \/ 0 页/);
  assert.match(app.main.html, /data-action="prev" disabled/);
  assert.match(app.main.html, /data-action="next" disabled/);
});

test('shrinking results clamp an out-of-range page without losing filters', async () => {
  const app = harness();
  await app.run('state.offset=200;state.q="needle";render()');
  app.dataset.splice(120);
  await app.run('render()');
  assert.equal(app.requests.at(-1).offset, '100');
  assert.equal(app.requests.at(-1).q, 'needle');
  assert.equal(app.run('state.items.length'), 20);
  assert.match(app.main.html, /第 2 \/ 2 页/);
});

test('review workspace shares the same pagination and exact multiples', async () => {
  const app = harness(200);
  await app.run("state.page='review';render()");
  assert.match(app.main.html, /REVIEW STUDIO/);
  assert.match(app.main.html, /第 1 \/ 2 页/);
  await app.click({action: 'next'});
  assert.equal(app.run('state.items.length'), 100);
  assert.match(app.main.html, /data-action="next" disabled/);
});


test('ten selections survive paging, filters, status and restored checkbox states', async () => {
  const app = harness();
  await app.run('render()');
  await app.run('state.items.slice(0,10).forEach(item=>setSelected(item.id,true));syncSelection()');
  assert.equal(app.nodes['#select-all'].indeterminate, true);
  await app.click({action: 'next'});
  await app.run('setSelected(state.items[0].id,true);syncSelection()');
  assert.equal(app.run('state.selected.size'), 11);
  await app.click({action: 'prev'});
  assert.equal(app.inputs().filter(input => input.checked).length, 10);
  app.form.values.q = 'missing';
  await app.submit();
  assert.equal(app.run('state.selected.size'), 11);
  assert.equal(app.nodes['#batchbar'].hidden, false);
  await app.click({status: 'all'});
  assert.equal(app.run('state.selected.size'), 11);
  await app.click({action: 'clear-selection'});
  assert.equal(app.run('state.selected.size'), 0);
});

test('select-all adds/removes only current page and keeps batch category', async () => {
  const app = harness();
  await app.run('render()');
  app.nodes['#select-all'].onchange({target: {checked: true}});
  await app.run("state.batchCategory='beta'");
  await app.click({action: 'next'});
  assert.equal(app.nodes['#batch-category'].value, 'beta');
  app.nodes['#select-all'].onchange({target: {checked: true}});
  assert.equal(app.run('state.selected.size'), 200);
  app.nodes['#select-all'].onchange({target: {checked: false}});
  assert.equal(app.run('state.selected.size'), 100);
  await app.click({action: 'prev'});
  assert.equal(app.inputs().filter(input => input.checked).length, 100);
  assert.equal(app.nodes['#select-all'].checked, true);
  await app.run("state.productId='other';render()");
  assert.equal(app.run('state.selected.size'), 0);
  assert.equal(app.run('state.batchCategory'), '');
});

test('one click reviews all pages in bounded batches', async () => {
  const app = harness();
  await app.run('render()');
  for(let page=0;page<3;page++) {
    app.nodes['#select-all'].onchange({target: {checked: true}});
    if(page<2) await app.click({action: 'next'});
  }
  await app.click({batch: 'approved'});
  assert.deepEqual(app.submissions.map(batch => batch.items.length), [200,5]);
  assert.equal(new Set(app.submissions.flatMap(batch => batch.items.map(item => item.id))).size, 205);
  assert.equal(app.run('state.selected.size'), 0);
});

test('failed later batch preserves remainder without resubmitting successes', async () => {
  const app = harness();
  await app.run('render()');
  for(let page=0;page<3;page++) {
    app.nodes['#select-all'].onchange({target: {checked: true}});
    if(page<2) await app.click({action: 'next'});
  }
  app.options.failAt = 2;
  await app.click({batch: 'approved'});
  assert.equal(app.run('state.selected.size'), 5);
  assert.match(app.nodes['#toast'].textContent, /200.*5.*revision conflict/);
  app.options.failAt = 0;
  await app.click({batch: 'approved'});
  assert.equal(app.submissions[2].items.length, 5);
  assert.equal(app.run('state.selected.size'), 0);
});

test('approval retains quality exceptions, cancellation writes nothing, rejection includes them', async () => {
  const app = harness();
  app.dataset[0].quality = 'duration_exception';
  await app.run('render()');
  await app.run('setSelected("asset-0",true);setSelected("asset-1",true)');
  app.options.confirm = false;
  await app.click({batch: 'approved'});
  assert.equal(app.submissions.length, 0);
  assert.equal(app.run('state.selected.size'), 2);
  app.options.confirm = true;
  await app.click({batch: 'approved'});
  assert.deepEqual(app.submissions[0].items.map(item => item.id), ['asset-1']);
  assert.match(app.confirmations.at(-1), /1 个质量异常/);
  assert.equal(app.run('state.selected.has("asset-0")'), true);
  await app.click({batch: 'approved'});
  assert.equal(app.submissions.length, 1);
  await app.click({batch: 'rejected'});
  assert.equal(app.submissions[1].items[0].id, 'asset-0');
});

test('preview is explicit on every card and never submits a review', async () => {
  const app = harness();
  await app.run('render()');
  assert.equal((app.main.html.match(/aria-label="预览 /g)||[]).length, 100);
  await app.click({preview: 'asset-0'});
  assert.match(app.dialog.innerHTML, /<video controls autoplay preload="metadata" src="\/video\/0"/);
  assert.match(app.dialog.innerHTML, /仅勾选，不提交审核/);
  assert.equal(app.submissions.length, 0);
});

test('snapshot revisions survive revisit and duplicate submissions are blocked', async () => {
  const app = harness();
  await app.run('render()');
  await app.run('setSelected("asset-0",true)');
  app.dataset[0].revision = 2;
  await app.run('render();setSelected("asset-0",true)');
  assert.equal(app.run('state.selected.get("asset-0").revision'), 1);
  app.options.failAt = 1;
  let release;
  app.options.wait = new Promise(resolve => {release=resolve;});
  const first = app.click({batch: 'approved'});
  await app.click({batch: 'approved'});
  assert.equal(app.submissions.length, 1);
  release();
  await first;
  assert.equal(app.run('state.selected.size'), 1);
  assert.equal(app.run('state.reviewBusy'), false);
});
