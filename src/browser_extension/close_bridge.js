window.addEventListener('xianyuHunterCloseCurrentTab', (event) => {
  try {
    const detail = event && event.detail ? event.detail : {};
    if (!detail.handoff_id || !detail.close_token || !detail.profile_id) return;
    chrome.runtime.sendMessage({
      type: 'xianyuHunterCloseCurrentTab',
      handoff_id: String(detail.handoff_id),
      close_token: String(detail.close_token),
      profile_id: Number(detail.profile_id),
    });
  } catch (error) {
    console.warn('[XianyuHunter] failed to request tab close', error);
  }
});

window.addEventListener('xianyuHunterNativeQuickLoginClick', (event) => {
  try {
    const detail = event && event.detail ? event.detail : {};
    const requestId = String(detail.request_id || '');
    chrome.runtime.sendMessage({
      type: 'xianyuHunterNativeQuickLoginClick',
      request_id: requestId,
      x: Number(detail.x),
      y: Number(detail.y),
      top_frame: Boolean(detail.top_frame),
      frame_url: String(detail.frame_url || ''),
      target: detail.target || {},
    }, (response) => {
      try {
        const result = chrome.runtime.lastError
          ? { ok: false, reason: chrome.runtime.lastError.message || 'native_message_failed' }
          : (response || { ok: false, reason: 'empty_native_response' });
        window.dispatchEvent(new window.CustomEvent('xianyuHunterNativeQuickLoginClickResult', {
          detail: {
            request_id: requestId,
            result,
          },
        }));
      } catch (error) {
        console.warn('[XianyuHunter] failed to deliver native quick-login result', error);
      }
    });
  } catch (error) {
    console.warn('[XianyuHunter] failed to request native quick-login click', error);
  }
});

let backendBridgeNonce = '';
let backendReadyAttempts = 0;
const backendReadyTimer = setInterval(() => {
  if (backendBridgeNonce || backendReadyAttempts >= 40) {
    clearInterval(backendReadyTimer);
    return;
  }
  backendReadyAttempts += 1;
  window.dispatchEvent(new window.CustomEvent('xianyuHunterBackendBridgeReady'));
}, 50);

window.addEventListener('xianyuHunterBackendRegister', (event) => {
  if (backendBridgeNonce) return;
  const detail = event && event.detail ? event.detail : {};
  const nonce = String(detail.nonce || '');
  if (/^[a-f0-9-]{32,64}$/i.test(nonce)) {
    backendBridgeNonce = nonce;
    clearInterval(backendReadyTimer);
    window.dispatchEvent(new window.CustomEvent('xianyuHunterBackendBridgeAccepted'));
  }
});

window.addEventListener('xianyuHunterBackendRequest', (event) => {
  try {
    const detail = event && event.detail ? event.detail : {};
    const requestId = String(detail.request_id || '');
    if (!backendBridgeNonce || detail.nonce !== backendBridgeNonce) return;
    if (!requestId || typeof detail.endpoint !== 'string') return;
    chrome.runtime.sendMessage({
      type: 'xianyuHunterBackendRequest',
      request_id: requestId,
      endpoint: detail.endpoint,
      method: detail.method,
      data: detail.data,
      timeout_ms: detail.timeout_ms,
    }, (response) => {
      const result = chrome.runtime.lastError
        ? { ok: false, status: 0, reason: chrome.runtime.lastError.message || 'backend_bridge_failed' }
        : (response || { ok: false, status: 0, reason: 'empty_backend_response' });
      window.dispatchEvent(new window.CustomEvent('xianyuHunterBackendResponse', {
        detail: { nonce: backendBridgeNonce, request_id: requestId, result },
      }));
    });
  } catch (error) {
    console.warn('[XianyuHunter] failed to bridge backend request', error);
  }
});
