// Xianyu Hunter Pro extension service worker.
// Responsibilities:
// 1. Turn local /launch/{id} placeholders into the real Goofish URL.
// 2. Keep the MV3 worker warm enough for handoff messages.
// 3. Close the old Profile window after the new Profile is confirmed ready.

const KEEP_ALIVE_ALARM = 'xianyuHunterKeepAlive';
const RENDER_BLANK_ALARM_PREFIX = 'xianyuHunterRenderBlank:';
const DEFAULT_LOCAL_ORIGIN = 'http://127.0.0.1:8000';
const LAUNCH_INTENT_BLANK_PATTERN = /^(about:blank|chrome:\/\/newtab\/?|edge:\/\/newtab\/?)$/i;
const LAUNCH_PLACEHOLDER_PATTERN = /^https?:\/\/(?:127\.0\.0\.1|localhost):(\d+)\/launch\/([a-zA-Z0-9_-]+)/i;
const LAUNCH_INTENT_FETCH_MAX_ATTEMPTS = 8;
const LAUNCH_INTENT_FETCH_BACKOFF_MS = 500;
const AUTH_STORAGE_KEY = 'hunterBackendAuthToken';
const RENDER_BLANK_FIRST_CHECK_MS = 12000;
const RENDER_BLANK_SAMPLE_GAP_MS = 2800;
const RENDER_BLANK_RECHECK_MS = 6000;
const RENDER_BLANK_MAX_TRACK_MS = 90 * 1000;
const RENDER_BLANK_MAX_RECOVERIES = 3;
const RENDER_BLANK_MIN_WHITE_RATIO = 0.992;
const RENDER_BLANK_MAX_NON_WHITE_RATIO = 0.008;
const RENDER_BLANK_MIN_AVG_CHANNEL = 248;
const BACKEND_BRIDGE_ENDPOINTS = new Set([
  '/api/account_checkin',
  '/api/account_runtime/check',
  '/api/alert',
  '/api/cookie_fuse',
  '/api/get_captcha_result',
  '/api/heartbeat',
  '/api/profile_handoff/status',
  '/api/quick_login_click',
  '/api/random_cookie',
  '/api/report_captcha',
  '/api/rules',
  '/api/settings',
  '/api/switch_profile',
  '/api/sync_state',
  '/api/system_status',
  '/api/upload_item',
]);

const consumedLaunchIds = new Set();
const inflightLaunchIds = new Set();
const managedTabs = new Map();

function ensureKeepAliveAlarm() {
  try {
    if (!chrome.alarms || typeof chrome.alarms.create !== 'function') return;
    chrome.alarms.create(KEEP_ALIVE_ALARM, { periodInMinutes: 0.4 });
  } catch (e) {
    console.warn('[XianyuHunter] keep-alive alarm setup failed', e);
  }
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function localStorageGet(key) {
  return new Promise((resolve) => {
    try {
      chrome.storage.local.get([key], (result) => {
        if (chrome.runtime.lastError) {
          resolve('');
          return;
        }
        resolve(String((result && result[key]) || ''));
      });
    } catch (e) {
      resolve('');
    }
  });
}

function localStorageSet(values) {
  return new Promise((resolve, reject) => {
    try {
      chrome.storage.local.set(values, () => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message || 'storage_write_failed'));
          return;
        }
        resolve();
      });
    } catch (e) {
      reject(e);
    }
  });
}

async function authenticatedBackendRequest(endpoint, method = 'GET', data = null, timeoutMs = 12000) {
  const path = String(endpoint || '');
  const pathname = path.split('?', 1)[0];
  if (!BACKEND_BRIDGE_ENDPOINTS.has(pathname) || !/^\/api\/[a-zA-Z0-9_?&=/%.-]+$/.test(path) || path.includes('..')) {
    throw new Error('invalid_backend_endpoint');
  }
  if (data !== null && data !== undefined && JSON.stringify(data).length > 1_000_000) {
    throw new Error('backend_payload_too_large');
  }
  const token = await localStorageGet(AUTH_STORAGE_KEY);
  if (!token) throw new Error('backend_auth_token_missing');

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), Math.max(1000, Number(timeoutMs) || 12000));
  try {
    const headers = {
      'Accept': 'application/json, text/plain, */*',
      'Authorization': `Bearer ${token}`,
    };
    const options = {
      method: String(method || 'GET').toUpperCase(),
      cache: 'no-store',
      headers,
      signal: controller.signal,
    };
    if (data !== null && data !== undefined) {
      headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(data);
    }
    const response = await fetch(`${DEFAULT_LOCAL_ORIGIN}${path}`, options);
    const text = await response.text();
    let parsed = null;
    try { parsed = text ? JSON.parse(text) : null; } catch (e) {}
    return { ok: response.ok, status: response.status, data: parsed, text };
  } finally {
    clearTimeout(timer);
  }
}

function isBlankUrl(url) {
  if (typeof url !== 'string' || !url) return true;
  return LAUNCH_INTENT_BLANK_PATTERN.test(url.trim());
}

function extractLaunchId(url) {
  if (typeof url !== 'string' || !url) return '';
  const match = url.trim().match(LAUNCH_PLACEHOLDER_PATTERN);
  return match ? match[2] : '';
}

function getLaunchIdFromTab(tab) {
  return extractLaunchId(tab && tab.pendingUrl) || extractLaunchId(tab && tab.url);
}

function getLaunchOriginFromUrl(url) {
  if (typeof url !== 'string' || !url) return '';
  try {
    const parsed = new URL(url);
    const host = (parsed.hostname || '').toLowerCase();
    if ((host === '127.0.0.1' || host === 'localhost') && /^https?:$/.test(parsed.protocol)) {
      return parsed.origin;
    }
  } catch (e) {}
  return '';
}

function getLaunchOriginFromTab(tab) {
  return getLaunchOriginFromUrl(tab && tab.pendingUrl) || getLaunchOriginFromUrl(tab && tab.url) || DEFAULT_LOCAL_ORIGIN;
}

function trimForLog(value, maxLength = 220) {
  const text = String(value || '');
  return text.length > maxLength ? `${text.slice(0, maxLength)}...` : text;
}

function reportQuickLoginClickStatus(phase, status, detail = {}) {
  try {
    authenticatedBackendRequest('/api/quick_login_click', 'POST', Object.assign({
        auth_token: '',
        source: 'background',
        phase: String(phase || ''),
        status: String(status || ''),
        request_id: String(detail.request_id || ''),
        url: String(detail.url || ''),
        frame_url: String(detail.frame_url || ''),
        profile_id: Number(detail.profile_id || 0) || null,
        target: detail.target || {},
        native_result: detail.native_result || {},
        reason: String(detail.reason || ''),
      }, detail.extra || {})).catch(() => {});
  } catch (e) {}
}

function parseUrl(value) {
  try {
    return new URL(String(value || ''));
  } catch (e) {
    return null;
  }
}

function isGoofishHost(hostname) {
  const host = String(hostname || '').toLowerCase();
  return host === 'goofish.com' || host.endsWith('.goofish.com');
}

function getManagedProfileIdFromUrl(url) {
  const parsed = parseUrl(url);
  if (!parsed || !isGoofishHost(parsed.hostname)) return 0;
  return Number(parsed.searchParams.get('hunter_profile_id') || 0) || 0;
}

function shouldSkipRenderBlankCheck(url) {
  const parsed = parseUrl(url);
  if (!parsed || !isGoofishHost(parsed.hostname)) return true;
  if (parsed.searchParams.has('hunter_setup_profile_id')) return true;
  if (!parsed.searchParams.has('hunter_profile_id')) return true;
  const value = `${parsed.hostname}${parsed.pathname}${parsed.search}`.toLowerCase();
  return /passport|login|member|auth|punish|captcha|verify|security|risk/.test(value);
}

function getTabAsync(tabId) {
  return new Promise((resolve) => {
    try {
      if (!chrome.tabs || typeof chrome.tabs.get !== 'function') {
        resolve(null);
        return;
      }
      chrome.tabs.get(tabId, (tab) => {
        if (chrome.runtime.lastError) {
          resolve(null);
          return;
        }
        resolve(tab || null);
      });
    } catch (e) {
      resolve(null);
    }
  });
}

function reloadTabAsync(tabId) {
  return new Promise((resolve) => {
    try {
      chrome.tabs.reload(tabId, { bypassCache: true }, () => {
        resolve(!chrome.runtime.lastError);
      });
    } catch (e) {
      resolve(false);
    }
  });
}

function updateTabUrlAsync(tabId, url) {
  return new Promise((resolve) => {
    try {
      chrome.tabs.update(tabId, { url, active: true }, () => {
        resolve(!chrome.runtime.lastError);
      });
    } catch (e) {
      resolve(false);
    }
  });
}

function activateTabAsync(tabId) {
  return new Promise((resolve) => {
    try {
      if (!chrome.tabs || typeof chrome.tabs.update !== 'function' || typeof tabId !== 'number') {
        resolve(false);
        return;
      }
      chrome.tabs.update(tabId, { active: true }, () => {
        resolve(!chrome.runtime.lastError);
      });
    } catch (e) {
      resolve(false);
    }
  });
}

function getWindowAsync(windowId) {
  return new Promise((resolve) => {
    try {
      if (!chrome.windows || typeof chrome.windows.get !== 'function' || typeof windowId !== 'number' || windowId < 0) {
        resolve(null);
        return;
      }
      chrome.windows.get(windowId, (win) => {
        if (chrome.runtime.lastError) {
          resolve(null);
          return;
        }
        resolve(win || null);
      });
    } catch (e) {
      resolve(null);
    }
  });
}

function updateWindowAsync(windowId, info) {
  return new Promise((resolve) => {
    try {
      if (!chrome.windows || typeof chrome.windows.update !== 'function' || typeof windowId !== 'number' || windowId < 0) {
        resolve(false);
        return;
      }
      chrome.windows.update(windowId, info, () => {
        resolve(!chrome.runtime.lastError);
      });
    } catch (e) {
      resolve(false);
    }
  });
}

function debuggerAttachAsync(target) {
  return new Promise((resolve) => {
    try {
      if (!chrome.debugger || typeof chrome.debugger.attach !== 'function') {
        resolve({ ok: false, reason: 'debugger_api_missing' });
        return;
      }
      chrome.debugger.attach(target, '1.3', () => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, reason: chrome.runtime.lastError.message || 'attach_failed' });
          return;
        }
        resolve({ ok: true });
      });
    } catch (e) {
      resolve({ ok: false, reason: e && e.message ? e.message : 'attach_exception' });
    }
  });
}

function debuggerDetachAsync(target) {
  return new Promise((resolve) => {
    try {
      if (!chrome.debugger || typeof chrome.debugger.detach !== 'function') {
        resolve(false);
        return;
      }
      chrome.debugger.detach(target, () => {
        resolve(!chrome.runtime.lastError);
      });
    } catch (e) {
      resolve(false);
    }
  });
}

function debuggerCommandAsync(target, method, params) {
  return new Promise((resolve) => {
    try {
      chrome.debugger.sendCommand(target, method, params || {}, () => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, reason: chrome.runtime.lastError.message || `${method}_failed` });
          return;
        }
        resolve({ ok: true });
      });
    } catch (e) {
      resolve({ ok: false, reason: e && e.message ? e.message : `${method}_exception` });
    }
  });
}

async function dispatchNativeQuickLoginClick(message, sender) {
  if (!sender || !sender.tab || typeof sender.tab.id !== 'number') {
    return { ok: false, reason: 'missing_sender_tab' };
  }
  const tabId = sender.tab.id;
  const windowId = typeof sender.tab.windowId === 'number' ? sender.tab.windowId : -1;
  const requestId = String(message && message.request_id || '');
  const tabUrl = String((sender.tab && (sender.tab.url || sender.tab.pendingUrl)) || '');
  const frameUrl = String(message && message.frame_url || '');
  const targetInfo = message && message.target ? message.target : {};
  const profileId = getManagedProfileIdFromUrl(tabUrl) || getManagedProfileIdFromUrl(frameUrl);
  const baseLog = {
    request_id: requestId,
    url: trimForLog(tabUrl, 500),
    frame_url: trimForLog(frameUrl, 500),
    profile_id: profileId,
    target: targetInfo,
    extra: {
      tab_id: tabId,
      frame_id: typeof sender.frameId === 'number' ? sender.frameId : null,
      window_id: windowId,
    },
  };
  reportQuickLoginClickStatus('native_received', 'received', baseLog);
  try {
    if (windowId >= 0) await updateWindowAsync(windowId, { focused: true });
    await activateTabAsync(tabId);
  } catch (e) {}

  const target = { tabId };
  const attached = await debuggerAttachAsync(target);
  if (!attached.ok) {
    console.warn('[XianyuHunter] native quick-login attach failed', attached.reason);
    const result = { ok: false, reason: attached.reason || 'attach_failed', request_id: requestId };
    reportQuickLoginClickStatus('native_attach', 'failed', Object.assign({}, baseLog, {
      native_result: result,
      reason: result.reason,
    }));
    return result;
  }

  const results = [];
  try {
    const x = Number(message && message.x);
    const y = Number(message && message.y);
    const canMouseClick = Boolean(message && message.top_frame)
      && Number.isFinite(x)
      && Number.isFinite(y)
      && x >= 0
      && y >= 0;

    if (!canMouseClick) {
      const result = { ok: false, mouse: false, reason: 'invalid_native_coordinates', request_id: requestId, x, y };
      reportQuickLoginClickStatus('native_coordinates', 'failed', Object.assign({}, baseLog, {
        native_result: result,
        reason: result.reason,
        extra: Object.assign({}, baseLog.extra || {}, { x, y }),
      }));
      return result;
    }

    if (canMouseClick) {
      results.push(await debuggerCommandAsync(target, 'Input.dispatchMouseEvent', {
        type: 'mouseMoved',
        x,
        y,
        button: 'none',
        pointerType: 'mouse',
      }));
      await delay(50);
      results.push(await debuggerCommandAsync(target, 'Input.dispatchMouseEvent', {
        type: 'mousePressed',
        x,
        y,
        button: 'left',
        buttons: 1,
        clickCount: 1,
        pointerType: 'mouse',
      }));
      await delay(90);
      results.push(await debuggerCommandAsync(target, 'Input.dispatchMouseEvent', {
        type: 'mouseReleased',
        x,
        y,
        button: 'left',
        buttons: 0,
        clickCount: 1,
        pointerType: 'mouse',
      }));
    }

    const failed = results.filter((item) => item && !item.ok);
    if (failed.length === results.length) {
      const result = { ok: false, mouse: true, reason: failed[0] && failed[0].reason ? failed[0].reason : 'native_input_failed', request_id: requestId, x, y, results };
      reportQuickLoginClickStatus('native_dispatch', 'failed', Object.assign({}, baseLog, {
        native_result: result,
        reason: result.reason,
        extra: Object.assign({}, baseLog.extra || {}, { x, y }),
      }));
      return result;
    }
    const result = { ok: true, mouse: true, reason: '', request_id: requestId, x, y, results };
    reportQuickLoginClickStatus('native_dispatch', 'ok', Object.assign({}, baseLog, {
      native_result: result,
      extra: Object.assign({}, baseLog.extra || {}, { x, y }),
    }));
    return result;
  } finally {
    await debuggerDetachAsync(target);
  }
}

async function nudgeWindowAsync(windowId) {
  const win = await getWindowAsync(windowId);
  if (!win || win.state === 'minimized') return false;
  const restoreState = ['maximized', 'fullscreen', 'normal'].includes(win.state) ? win.state : 'normal';
  const minimized = await updateWindowAsync(windowId, { state: 'minimized' });
  if (!minimized) return false;
  await delay(650);
  return updateWindowAsync(windowId, { state: restoreState, focused: true });
}

function addRenderRecoveryParam(url, attempt) {
  const parsed = parseUrl(url);
  if (!parsed) return url;
  parsed.searchParams.set('_hunter_render_recover', String(Date.now()));
  parsed.searchParams.set('_hunter_recover_attempt', String(attempt || 1));
  return parsed.toString();
}

function renderBlankAlarmName(tabId) {
  return `${RENDER_BLANK_ALARM_PREFIX}${Number(tabId) || 0}`;
}

function getTabIdFromRenderBlankAlarm(name) {
  if (typeof name !== 'string' || !name.startsWith(RENDER_BLANK_ALARM_PREFIX)) return 0;
  return Number(name.slice(RENDER_BLANK_ALARM_PREFIX.length)) || 0;
}

function clearManagedBlankAlarm(tabId) {
  try {
    if (!chrome.alarms || typeof chrome.alarms.clear !== 'function') return;
    chrome.alarms.clear(renderBlankAlarmName(tabId), () => {});
  } catch (e) {}
}

function managedTabStorageKey(tabId) {
  return `renderBlankManagedTab:${Number(tabId) || 0}`;
}

function getSessionStorageArea() {
  try {
    if (chrome.storage && chrome.storage.session) return chrome.storage.session;
  } catch (e) {}
  return null;
}

function serializeManagedState(state) {
  if (!state) return null;
  return {
    tabId: Number(state.tabId || 0),
    windowId: Number(state.windowId || -1),
    origin: state.origin || DEFAULT_LOCAL_ORIGIN,
    expectedUrl: state.expectedUrl || '',
    launchId: state.launchId || '',
    profileId: Number(state.profileId || 0),
    startedAt: Number(state.startedAt || Date.now()),
    recoveries: Number(state.recoveries || 0),
    blankSamples: Number(state.blankSamples || 0),
    captureUnavailableReported: Boolean(state.captureUnavailableReported),
  };
}

function persistManagedState(state) {
  const storage = getSessionStorageArea();
  if (!storage || !state) return;
  try {
    storage.set({ [managedTabStorageKey(state.tabId)]: serializeManagedState(state) }, () => {});
  } catch (e) {}
}

function removePersistedManagedState(tabId) {
  const storage = getSessionStorageArea();
  if (!storage) return;
  try {
    storage.remove(managedTabStorageKey(tabId), () => {});
  } catch (e) {}
}

function readPersistedManagedState(tabId) {
  return new Promise((resolve) => {
    const storage = getSessionStorageArea();
    if (!storage) {
      resolve(null);
      return;
    }
    try {
      const key = managedTabStorageKey(tabId);
      storage.get(key, (items) => {
        if (chrome.runtime.lastError) {
          resolve(null);
          return;
        }
        resolve(items && items[key] ? items[key] : null);
      });
    } catch (e) {
      resolve(null);
    }
  });
}

function scheduleManagedBlankCheck(tabId, delayMs = RENDER_BLANK_RECHECK_MS) {
  const state = managedTabs.get(tabId);
  if (!state) return;
  persistManagedState(state);
  if (state.checkTimer) clearTimeout(state.checkTimer);
  state.checkTimer = setTimeout(() => {
    const current = managedTabs.get(tabId);
    if (current) current.checkTimer = null;
    clearManagedBlankAlarm(tabId);
    runManagedBlankCheck(tabId, 'timer');
  }, Math.max(1000, Number(delayMs) || RENDER_BLANK_RECHECK_MS));
  try {
    if (chrome.alarms && typeof chrome.alarms.create === 'function') {
      chrome.alarms.create(renderBlankAlarmName(tabId), {
        delayInMinutes: Math.max(0.05, (Number(delayMs) || RENDER_BLANK_RECHECK_MS) / 60000),
      });
    }
  } catch (e) {}
}

function clearManagedTab(tabId) {
  const state = managedTabs.get(tabId);
  if (state && state.checkTimer) clearTimeout(state.checkTimer);
  clearManagedBlankAlarm(tabId);
  removePersistedManagedState(tabId);
  managedTabs.delete(tabId);
}

function rememberManagedTab(tabId, intent, origin, targetTab) {
  if (!intent || !intent.url || shouldSkipRenderBlankCheck(intent.url)) return;
  const profileId = Number(intent.profile_id || getManagedProfileIdFromUrl(intent.url) || 0) || 0;
  if (!profileId) return;
  const state = {
    tabId,
    windowId: targetTab && typeof targetTab.windowId === 'number' ? targetTab.windowId : -1,
    origin: origin || DEFAULT_LOCAL_ORIGIN,
    expectedUrl: intent.url,
    launchId: intent.launch_id || '',
    profileId,
    startedAt: Date.now(),
    recoveries: 0,
    blankSamples: 0,
    checking: false,
    checkTimer: null,
    captureUnavailableReported: false,
  };
  managedTabs.set(tabId, state);
  persistManagedState(state);
  scheduleManagedBlankCheck(tabId, RENDER_BLANK_FIRST_CHECK_MS);
}

async function reconstructManagedTabForAlarm(tabId) {
  if (managedTabs.has(tabId)) return managedTabs.get(tabId);
  const tab = await getTabAsync(tabId);
  if (!tab) return null;
  const currentUrl = tab.url || tab.pendingUrl || '';
  if (shouldSkipRenderBlankCheck(currentUrl)) return null;
  const stored = await readPersistedManagedState(tabId);
  const profileId = getManagedProfileIdFromUrl(currentUrl);
  if (!profileId) return null;
  const state = {
    tabId,
    windowId: typeof tab.windowId === 'number' ? tab.windowId : -1,
    origin: (stored && stored.origin) || DEFAULT_LOCAL_ORIGIN,
    expectedUrl: (stored && stored.expectedUrl) || currentUrl,
    launchId: (stored && stored.launchId) || '',
    profileId,
    startedAt: Number(stored && stored.startedAt) || Date.now() - RENDER_BLANK_FIRST_CHECK_MS,
    recoveries: Number(stored && stored.recoveries) || 0,
    blankSamples: Number(stored && stored.blankSamples) || 0,
    checking: false,
    checkTimer: null,
    captureUnavailableReported: Boolean(stored && stored.captureUnavailableReported),
  };
  managedTabs.set(tabId, state);
  persistManagedState(state);
  return state;
}

async function reportRenderBlankEvent(state, tab, type, reason, metrics) {
  const url = (tab && (tab.url || tab.pendingUrl)) || (state && state.expectedUrl) || '';
  const metricText = metrics
    ? ` white=${Number(metrics.whiteRatio || 0).toFixed(4)} nonwhite=${Number(metrics.nonWhiteRatio || 0).toFixed(4)} avg=${Number(metrics.avgChannel || 0).toFixed(1)}`
    : '';
  try {
    await authenticatedBackendRequest('/api/alert', 'POST', {
        auth_token: '',
        type,
        reason: trimForLog(`profile=${state && state.profileId ? state.profileId : ''} ${reason || ''}${metricText}`),
        url: trimForLog(url, 500),
        timestamp: Date.now(),
      });
  } catch (e) {
    console.debug('[XianyuHunter] render blank report failed', e);
  }
}

function captureVisibleTabAsync(windowId) {
  return new Promise((resolve) => {
    try {
      if (!chrome.tabs || typeof chrome.tabs.captureVisibleTab !== 'function') {
        resolve({ ok: false, reason: 'capture_api_missing' });
        return;
      }
      chrome.tabs.captureVisibleTab(windowId, { format: 'jpeg', quality: 45 }, (dataUrl) => {
        if (chrome.runtime.lastError || !dataUrl) {
          resolve({ ok: false, reason: chrome.runtime.lastError ? chrome.runtime.lastError.message : 'empty_capture' });
          return;
        }
        resolve({ ok: true, dataUrl });
      });
    } catch (e) {
      resolve({ ok: false, reason: e && e.message ? e.message : 'capture_exception' });
    }
  });
}

async function analyzeCapturedImage(dataUrl) {
  if (typeof OffscreenCanvas !== 'function' || typeof createImageBitmap !== 'function') {
    return { ok: false, reason: 'image_analysis_unavailable' };
  }
  const resp = await fetch(dataUrl);
  const blob = await resp.blob();
  const bitmap = await createImageBitmap(blob);
  try {
    if (!bitmap || bitmap.width < 24 || bitmap.height < 24) {
      return { ok: false, reason: 'capture_too_small' };
    }
    const width = 80;
    const height = Math.max(24, Math.round((bitmap.height / bitmap.width) * width));
    const canvas = new OffscreenCanvas(width, height);
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    if (!ctx) return { ok: false, reason: 'canvas_context_missing' };
    ctx.drawImage(bitmap, 0, 0, width, height);
    const data = ctx.getImageData(0, 0, width, height).data;
    let total = 0;
    let white = 0;
    let nonWhite = 0;
    let channelSum = 0;
    for (let i = 0; i < data.length; i += 4) {
      const alpha = data[i + 3];
      if (alpha < 16) continue;
      const r = data[i];
      const g = data[i + 1];
      const b = data[i + 2];
      total += 1;
      channelSum += r + g + b;
      if (r >= 246 && g >= 246 && b >= 246) {
        white += 1;
      } else if (r < 238 || g < 238 || b < 238) {
        nonWhite += 1;
      }
    }
    if (total < 500) return { ok: false, reason: 'capture_not_enough_pixels' };
    const whiteRatio = white / total;
    const nonWhiteRatio = nonWhite / total;
    const avgChannel = channelSum / (total * 3);
    return {
      ok: true,
      isBlank:
        whiteRatio >= RENDER_BLANK_MIN_WHITE_RATIO &&
        nonWhiteRatio <= RENDER_BLANK_MAX_NON_WHITE_RATIO &&
        avgChannel >= RENDER_BLANK_MIN_AVG_CHANNEL,
      whiteRatio,
      nonWhiteRatio,
      avgChannel,
    };
  } finally {
    try {
      if (bitmap && typeof bitmap.close === 'function') bitmap.close();
    } catch (e) {}
  }
}

async function recoverManagedBlankTab(state, tab, metrics) {
  const attempt = Math.min(RENDER_BLANK_MAX_RECOVERIES, Number(state.recoveries || 0) + 1);
  state.recoveries = attempt;
  state.blankSamples = 0;
  state.lastRecoveryAt = Date.now();
  persistManagedState(state);

  if (attempt === 1) {
    await reportRenderBlankEvent(state, tab, 'RENDER_BLANK_RECOVERED', 'action=window_nudge', metrics);
    const nudged = await nudgeWindowAsync(state.windowId);
    if (!nudged) await reloadTabAsync(tab.id);
    scheduleManagedBlankCheck(tab.id, RENDER_BLANK_FIRST_CHECK_MS);
    return;
  }

  if (attempt === 2) {
    await reportRenderBlankEvent(state, tab, 'RENDER_BLANK_RECOVERED', 'action=reload_bypass_cache', metrics);
    await reloadTabAsync(tab.id);
    scheduleManagedBlankCheck(tab.id, RENDER_BLANK_FIRST_CHECK_MS);
    return;
  }

  const targetUrl = addRenderRecoveryParam(state.expectedUrl || tab.url || '', attempt);
  await reportRenderBlankEvent(state, tab, 'RENDER_BLANK_RECOVERED', 'action=renavigate_with_cache_buster', metrics);
  if (targetUrl) await updateTabUrlAsync(tab.id, targetUrl);
  scheduleManagedBlankCheck(tab.id, RENDER_BLANK_FIRST_CHECK_MS);
}

async function runManagedBlankCheck(tabId, source) {
  const state = managedTabs.get(tabId);
  if (!state || state.checking) return;
  state.checking = true;
  try {
    const age = Date.now() - Number(state.startedAt || 0);
    if (age > RENDER_BLANK_MAX_TRACK_MS && state.recoveries <= 0) {
      clearManagedTab(tabId);
      return;
    }
    if (age > RENDER_BLANK_MAX_TRACK_MS + 60000) {
      clearManagedTab(tabId);
      return;
    }

    const tab = await getTabAsync(tabId);
    if (!tab) {
      clearManagedTab(tabId);
      return;
    }
    state.windowId = typeof tab.windowId === 'number' ? tab.windowId : state.windowId;
    const currentUrl = tab.url || tab.pendingUrl || state.expectedUrl || '';
    if (shouldSkipRenderBlankCheck(currentUrl)) {
      clearManagedTab(tabId);
      return;
    }
    if (tab.status !== 'complete') {
      scheduleManagedBlankCheck(tabId, RENDER_BLANK_RECHECK_MS);
      return;
    }
    if (tab.active !== true) {
      scheduleManagedBlankCheck(tabId, RENDER_BLANK_RECHECK_MS);
      return;
    }

    const captured = await captureVisibleTabAsync(state.windowId);
    if (!captured.ok) {
      if (!state.captureUnavailableReported) {
        state.captureUnavailableReported = true;
        persistManagedState(state);
        await reportRenderBlankEvent(state, tab, 'RENDER_BLANK_UNAVAILABLE', `capture_failed source=${source || ''} reason=${captured.reason || ''}`, null);
      }
      clearManagedTab(tabId);
      return;
    }

    let metrics = null;
    try {
      metrics = await analyzeCapturedImage(captured.dataUrl);
    } finally {
      captured.dataUrl = '';
    }
    if (!metrics.ok) {
      if (!state.captureUnavailableReported) {
        state.captureUnavailableReported = true;
        persistManagedState(state);
        await reportRenderBlankEvent(state, tab, 'RENDER_BLANK_UNAVAILABLE', `analysis_failed source=${source || ''} reason=${metrics.reason || ''}`, null);
      }
      clearManagedTab(tabId);
      return;
    }

    if (!metrics.isBlank) {
      if (state.blankSamples > 0) state.blankSamples = 0;
      clearManagedTab(tabId);
      return;
    }

    state.blankSamples = Number(state.blankSamples || 0) + 1;
    persistManagedState(state);
    if (state.blankSamples < 2) {
      scheduleManagedBlankCheck(tabId, RENDER_BLANK_SAMPLE_GAP_MS);
      return;
    }

    if (state.recoveries >= RENDER_BLANK_MAX_RECOVERIES) {
      await reportRenderBlankEvent(state, tab, 'RENDER_BLANK_FAILED', 'max_recoveries_reached', metrics);
      clearManagedTab(tabId);
      return;
    }
    await recoverManagedBlankTab(state, tab, metrics);
  } catch (e) {
    console.debug('[XianyuHunter] render blank check failed', e);
    scheduleManagedBlankCheck(tabId, RENDER_BLANK_RECHECK_MS);
  } finally {
    const current = managedTabs.get(tabId);
    if (current) current.checking = false;
  }
}

function checkManagedTabsForBlank(source) {
  for (const tabId of Array.from(managedTabs.keys())) {
    runManagedBlankCheck(tabId, source || 'alarm');
  }
}

function isLaunchCandidate(tab) {
  if (!tab || typeof tab.id !== 'number') return false;
  return !!getLaunchIdFromTab(tab);
}

async function fetchLaunchIntentOnce(launchId = '', origin = DEFAULT_LOCAL_ORIGIN) {
  if (!launchId) return null;
  const base = (origin || DEFAULT_LOCAL_ORIGIN).replace(/\/+$/, '');
  const endpoint = `${base}/api/launch_intent?launch_id=${encodeURIComponent(launchId)}&reader=background`;
  for (let attempt = 0; attempt < LAUNCH_INTENT_FETCH_MAX_ATTEMPTS; attempt++) {
    try {
      const resp = await fetch(endpoint, { cache: 'no-store' });
      if (resp && resp.ok) {
        const json = await resp.json();
        if (json && json.status === 'success' && json.data && typeof json.data.url === 'string') {
          const intent = Object.assign({}, json.data);
          const authToken = String(intent.auth_token || '');
          delete intent.auth_token;
          if (authToken) await localStorageSet({ [AUTH_STORAGE_KEY]: authToken });
          return intent;
        }
      }
    } catch (e) {
      console.debug('[XianyuHunter] launch_intent fetch attempt failed', attempt, e);
    }
    await delay(LAUNCH_INTENT_FETCH_BACKOFF_MS + attempt * 120);
  }
  return null;
}

function removeBlankSiblingTabs(targetTab) {
  try {
    if (!targetTab || typeof targetTab.id !== 'number') return;
    if (typeof targetTab.windowId !== 'number' || targetTab.windowId < 0) return;
    if (!chrome.tabs || typeof chrome.tabs.query !== 'function') return;
    chrome.tabs.query({ windowId: targetTab.windowId }, (tabs) => {
      if (chrome.runtime.lastError || !Array.isArray(tabs)) return;
      const victims = tabs
        .filter((t) => t && typeof t.id === 'number' && t.id !== targetTab.id)
        .filter((t) => isBlankUrl(t.url) && isBlankUrl(t.pendingUrl))
        .map((t) => t.id);
      if (!victims.length) return;
      chrome.tabs.remove(victims, () => {
        if (chrome.runtime.lastError) {
          console.debug('[XianyuHunter] blank sibling cleanup failed', chrome.runtime.lastError);
        }
      });
    });
  } catch (e) {
    console.debug('[XianyuHunter] blank sibling cleanup threw', e);
  }
}

async function consumeLaunchIntentForTab(tab) {
  if (!tab || typeof tab.id !== 'number') return;
  if (!isLaunchCandidate(tab)) return;
  if (!chrome.tabs || typeof chrome.tabs.update !== 'function') return;
  const launchId = getLaunchIdFromTab(tab);
  if (!launchId || consumedLaunchIds.has(launchId) || inflightLaunchIds.has(launchId)) return;
  inflightLaunchIds.add(launchId);
  try {
    const origin = getLaunchOriginFromTab(tab);
    const intent = await fetchLaunchIntentOnce(launchId, origin);
    if (!intent || !intent.url) {
      inflightLaunchIds.delete(launchId);
      return;
    }
    chrome.tabs.update(tab.id, { url: intent.url, active: true }, () => {
      try {
        if (chrome.runtime.lastError) {
          console.warn('[XianyuHunter] launch_intent navigate failed', chrome.runtime.lastError);
          return;
        }
        consumedLaunchIds.add(launchId);
        rememberManagedTab(tab.id, intent, origin, tab);
        removeBlankSiblingTabs(tab);
      } finally {
        inflightLaunchIds.delete(launchId);
      }
    });
  } catch (e) {
    console.debug('[XianyuHunter] launch_intent consume failed', e);
    inflightLaunchIds.delete(launchId);
  }
}

function pickInitialLaunchTabAndConsume() {
  try {
    if (!chrome.tabs || typeof chrome.tabs.query !== 'function') return;
    chrome.tabs.query({ currentWindow: true }, (tabs) => {
      if (chrome.runtime.lastError || !Array.isArray(tabs) || !tabs.length) return;
      const candidate = tabs.find((t) => isLaunchCandidate(t));
      if (!candidate) return;
      consumeLaunchIntentForTab(candidate);
    });
  } catch (e) {
    console.debug('[XianyuHunter] pickInitialLaunchTabAndConsume threw', e);
  }
}

function closeWindowAggressively(sender) {
  const tab = sender && sender.tab;
  if (!tab || typeof tab.id !== 'number') return;
  const windowId = typeof tab.windowId === 'number' ? tab.windowId : -1;

  const fallbackCloseTab = () => {
    try {
      if (typeof chrome.tabs.remove === 'function') {
        chrome.tabs.remove(tab.id, () => {
          if (chrome.runtime.lastError) {
            console.warn('[XianyuHunter] tabs.remove fallback failed', chrome.runtime.lastError);
          }
        });
      }
    } catch (e) {
      console.warn('[XianyuHunter] tabs.remove threw', e);
    }
  };

  const tryRemoveAllTabsThenWindow = () => {
    try {
      if (windowId < 0 || !chrome.tabs || typeof chrome.tabs.query !== 'function') {
        fallbackCloseTab();
        return;
      }
      chrome.tabs.query({ windowId }, (tabs) => {
        if (chrome.runtime.lastError || !tabs || tabs.length === 0) {
          fallbackCloseTab();
          return;
        }
        const ids = tabs.map((t) => t.id).filter((id) => typeof id === 'number');
        if (ids.length === 0) {
          fallbackCloseTab();
          return;
        }
        chrome.tabs.remove(ids, () => {
          if (chrome.runtime.lastError) {
            console.warn('[XianyuHunter] tabs.remove(all) failed, retrying tab close', chrome.runtime.lastError);
            fallbackCloseTab();
          }
        });
      });
    } catch (e) {
      console.warn('[XianyuHunter] tryRemoveAllTabsThenWindow threw', e);
      fallbackCloseTab();
    }
  };

  if (windowId >= 0 && chrome.windows && typeof chrome.windows.remove === 'function') {
    chrome.windows.remove(windowId, () => {
      if (chrome.runtime.lastError) {
        console.warn('[XianyuHunter] windows.remove failed, falling back', chrome.runtime.lastError);
        tryRemoveAllTabsThenWindow();
      }
    });
    return;
  }
  tryRemoveAllTabsThenWindow();
}

ensureKeepAliveAlarm();

if (chrome.alarms && chrome.alarms.onAlarm) {
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (!alarm || !alarm.name) return;
    if (alarm.name === KEEP_ALIVE_ALARM) {
      pickInitialLaunchTabAndConsume();
      checkManagedTabsForBlank('alarm');
      return;
    }
    const renderBlankTabId = getTabIdFromRenderBlankAlarm(alarm.name);
    if (renderBlankTabId > 0) {
      (async () => {
        await reconstructManagedTabForAlarm(renderBlankTabId);
        runManagedBlankCheck(renderBlankTabId, 'alarm');
      })();
    }
  });
}

if (chrome.runtime && chrome.runtime.onInstalled) {
  chrome.runtime.onInstalled.addListener(() => {
    ensureKeepAliveAlarm();
    pickInitialLaunchTabAndConsume();
  });
}

if (chrome.runtime && chrome.runtime.onStartup) {
  chrome.runtime.onStartup.addListener(() => {
    consumedLaunchIds.clear();
    inflightLaunchIds.clear();
    ensureKeepAliveAlarm();
    pickInitialLaunchTabAndConsume();
  });
}

if (chrome.tabs && chrome.tabs.onUpdated && typeof chrome.tabs.onUpdated.addListener === 'function') {
  chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
    const managed = managedTabs.get(tabId);
    if (managed && changeInfo) {
      if (tab && typeof tab.windowId === 'number') managed.windowId = tab.windowId;
      if (changeInfo.url) {
        managed.blankSamples = 0;
        if (shouldSkipRenderBlankCheck(changeInfo.url)) {
          clearManagedTab(tabId);
        } else {
          scheduleManagedBlankCheck(tabId, RENDER_BLANK_FIRST_CHECK_MS);
        }
      } else if (changeInfo.status === 'loading') {
        managed.blankSamples = 0;
        scheduleManagedBlankCheck(tabId, RENDER_BLANK_FIRST_CHECK_MS);
      } else if (changeInfo.status === 'complete') {
        scheduleManagedBlankCheck(tabId, RENDER_BLANK_RECHECK_MS);
      }
    }

    if (!tab || typeof tab.id !== 'number') return;
    if (!isLaunchCandidate(tab)) return;
    if (changeInfo && (changeInfo.status === 'complete' || changeInfo.status === 'loading' || changeInfo.url)) {
      consumeLaunchIntentForTab(tab);
    }
  });
}

if (chrome.tabs && chrome.tabs.onRemoved && typeof chrome.tabs.onRemoved.addListener === 'function') {
  chrome.tabs.onRemoved.addListener((tabId) => {
    clearManagedTab(tabId);
  });
}

if (chrome.runtime && chrome.runtime.onMessage) {
  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (!message) return false;
    if (message.type === 'xianyuHunterBackendRequest') {
      const senderUrl = parseUrl((sender && sender.url) || (sender && sender.tab && sender.tab.url) || '');
      const senderHost = senderUrl ? senderUrl.hostname : '';
      const trustedSender = isGoofishHost(senderHost)
        || senderHost === 'taobao.com' || senderHost.endsWith('.taobao.com')
        || senderHost === 'alicdn.com' || senderHost.endsWith('.alicdn.com');
      if (!sender || !sender.tab || !trustedSender) {
        sendResponse({ ok: false, status: 0, reason: 'untrusted_sender' });
        return false;
      }
      const method = String(message.method || 'GET').toUpperCase();
      if (!['GET', 'POST', 'PUT', 'DELETE'].includes(method)) {
        sendResponse({ ok: false, status: 0, reason: 'invalid_method' });
        return false;
      }
      authenticatedBackendRequest(message.endpoint, method, message.data, message.timeout_ms)
        .then((result) => sendResponse(result))
        .catch((error) => sendResponse({
          ok: false,
          status: 0,
          reason: error && error.message ? error.message : 'backend_request_failed',
        }));
      return true;
    }
    if (message.type === 'xianyuHunterNativeQuickLoginClick') {
      dispatchNativeQuickLoginClick(message, sender)
        .then((result) => sendResponse(result))
        .catch((error) => sendResponse({ ok: false, reason: error && error.message ? error.message : 'native_click_exception' }));
      return true;
    }
    if (message.type !== 'xianyuHunterCloseCurrentTab') return false;
    if (!message.handoff_id || !message.close_token || !message.profile_id) return false;
    if (!sender.tab || typeof sender.tab.id !== 'number') return false;
    closeWindowAggressively(sender);
    return false;
  });
}

pickInitialLaunchTabAndConsume();
