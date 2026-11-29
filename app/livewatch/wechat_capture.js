/* Background Channels identity capture. No DOM, focus, or window changes. */
(() => {
  'use strict';
  const endpoint = __LIVEWATCH_CAPTURE_ENDPOINT__;
  const previous = window.__liveWatchCapture;
  if (previous?.endpoint === endpoint) return;
  if (previous?.stop) previous.stop();
  const sessions = new Map();
  let stopped = false, timer = null, wx = null, initializing = 0, busy = false;
  const control = {endpoint, stop() {stopped = true; clearTimeout(timer);}};
  window.__liveWatchCapture = control;
  function identifier(value) {
    // Never round uint64 identifiers through JavaScript Number.
    if (typeof value === 'string') return value;
    if (Number.isSafeInteger(value)) return String(value);
    return '';
  }
  function current() {
    const [error, profile, live] = wx.check_live_existing({silence: true});
    if (error || !profile || !live || !live.liveInfo) return null;
    if (profile.objectDesc?.mediaType !== 9) return null;
    const contact = profile.contact || profile.anchorContact || {};
    const data = {
      object_id: identifier(profile.id), nonce_id: profile.objectNonceId || '',
      live_id: identifier(live.liveInfo.liveId), username: contact.username || '',
      nickname: (contact.nickname || '').slice(0, 160)
    };
    if (profile.liveInfo?.liveId && identifier(profile.liveInfo.liveId) !== data.live_id) return null;
    return data.object_id && data.nonce_id && data.live_id ? data : null;
  }
  async function inspect() {
    if (stopped || busy || !wx) return;
    let payload;
    try {payload = current();} catch (_) {return;}
    if (!payload) return;
    const key = JSON.stringify([payload.object_id, payload.live_id, payload.username]);
    let state = sessions.get(key);
    if (!state) {
      state = {attempts: 0, done: false, retryAt: 0};
      sessions.set(key, state);
      if (sessions.size > 64) sessions.delete(sessions.keys().next().value);
    }
    if (state.done || state.attempts >= 4 || Date.now() < state.retryAt) return;
    busy = true;
    state.attempts += 1;
    let timeout;
    try {
      const result = await Promise.race([
        Promise.resolve().then(() => wx.request({method: 'POST', url: endpoint, body: payload})),
        new Promise((_, reject) => {timeout = setTimeout(() => reject(new Error('capture deadline')), 8000);})
      ]);
      const [error, response] = result || [];
      // WXU releases may return either the response envelope or its payload.
      if (Array.isArray(result) && !error && (!response || response.code === undefined || response.code === 0)) state.done = true;
    } catch (_) {
      // Bounded retry only. The application reports its import/setup state.
    } finally {
      clearTimeout(timeout);
      state.retryAt = Date.now() + [0, 2000, 5000, 10000, 30000][state.attempts];
      busy = false;
    }
  }
  function tick() {
    if (stopped) return;
    if (!wx) {
      if (typeof WXU !== 'undefined' && typeof WXU.check_live_existing === 'function' && typeof WXU.request === 'function') {
        wx = WXU;
        // Upstream updates its profile in its own handlers; read next turn.
        for (const name of ['onJoinLive', 'onFetchFeedProfile', 'onDOMContentLoaded']) {
          try {if (typeof wx[name] === 'function') wx[name](() => setTimeout(inspect, 0));} catch (_) {}
        }
      } else if (++initializing >= 60) {
        control.stop();
        return;
      }
    }
    inspect();
    timer = setTimeout(tick, wx ? 2000 : 1000);
  }
  window.addEventListener('pagehide', () => control.stop(), {once: true});
  tick();
})();
