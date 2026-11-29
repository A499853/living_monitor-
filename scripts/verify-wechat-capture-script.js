/* Local VM checks; no browser, network, WeChat account or Windows settings. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../app/livewatch/wechat_capture.js'), 'utf8')
  .replace('__LIVEWATCH_CAPTURE_ENDPOINT__', JSON.stringify('http://127.0.0.1:13949/capture/test'));

function fixture(outcome = async () => [null, {code: 0}]) {
  let now = 0, next = 1;
  const timers = new Map(), hooks = {}, events = {}, requests = [];
  const data = {object: '18446744073709551611', session: '18446744073709551610', nonce: 'nonce'};
  const wx = {
    check_live_existing() {return [null,
      {id: data.object, objectNonceId: data.nonce, objectDesc: {mediaType: 9},
       contact: {username: 'test@finder', nickname: '测试主播'}, liveInfo: {liveId: data.session}},
      {liveInfo: {liveId: data.session}}];},
    request(request) {requests.push(request); return outcome(request);}
  };
  for (const name of ['onJoinLive', 'onFetchFeedProfile', 'onDOMContentLoaded']) wx[name] = callback => {hooks[name] = callback;};
  const window = {addEventListener(name, callback) {events[name] = callback;}};
  const context = vm.createContext({window, WXU: wx, Date: {now: () => now},
    setTimeout(fn, ms = 0) {const id = next++; timers.set(id, {fn, due: now + ms}); return id;},
    clearTimeout(id) {timers.delete(id);}});
  Object.defineProperty(context, 'document', {get() {throw new Error('Capture must not access DOM or focus');}});
  async function flush() {for (let i = 0; i < 16; i++) await Promise.resolve();}
  async function advance(ms) {
    const end = now + ms;
    await flush();
    for (;;) {
      const ready = [...timers.entries()].filter(([, timer]) => timer.due <= end).sort((a, b) => a[1].due - b[1].due)[0];
      if (!ready) break;
      now = ready[1].due;
      timers.delete(ready[0]);
      ready[1].fn();
      await flush();
    }
    now = end;
    await flush();
  }
  function start() {vm.runInContext(source, context);}
  return {context, data, requests, hooks, events, advance, start};
}

(async () => {
  const successful = fixture();
  successful.start();
  await successful.advance(20000);
  assert.equal(successful.requests.length, 1, 'same session must submit once without a button');
  assert.equal(successful.requests[0].body.object_id, '18446744073709551611');
  assert.deepEqual(Object.keys(successful.requests[0].body).sort(), ['live_id', 'nickname', 'nonce_id', 'object_id', 'username']);
  successful.start();
  await successful.advance(5000);
  assert.equal(successful.requests.length, 1, 'reinjection cannot duplicate the background loop');
  successful.data.session = '888'; successful.data.object = '777';
  successful.hooks.onJoinLive();
  await successful.advance(0);
  assert.equal(successful.requests.length, 2, 'new session imports automatically');
  successful.data.session = '18446744073709551610'; successful.data.object = '18446744073709551611';
  await successful.advance(5000);
  assert.equal(successful.requests.length, 2, 'returning to old session is already acknowledged');
  successful.events.pagehide();
  successful.data.session = '999';
  await successful.advance(10000);
  assert.equal(successful.requests.length, 2, 'page close stops inspection');

  const rejected = fixture(async () => [new Error('offline'), null]);
  rejected.start(); await rejected.advance(120000);
  assert.equal(rejected.requests.length, 4, 'failed requests use bounded backoff, not endless retries');
  const hanging = fixture(() => new Promise(() => {}));
  hanging.start(); await hanging.advance(120000);
  assert.equal(hanging.requests.length, 4, 'hanging upstream request has a deadline and bounded retry count');
  const badCode = fixture(async () => [null, {code: 503}]);
  badCode.start(); await badCode.advance(120000);
  assert.equal(badCode.requests.length, 4, 'HTTP success with application error is retried');
  const unsafe = fixture();
  unsafe.data.object = 18446744073709551611;
  unsafe.start(); await unsafe.advance(10000);
  assert.equal(unsafe.requests.length, 0, 'unsafe uint64 numbers must never be rounded');
  console.log('PASS: automatic capture, no DOM/focus, duplicate/session handling, bounded failures and uint64 identity');
})().catch(error => {console.error(error); process.exitCode = 1;});
