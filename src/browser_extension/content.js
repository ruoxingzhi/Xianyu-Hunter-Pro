// ==UserScript==
// @name         闲鱼猎手 Pro
// @namespace    http://tampermonkey.net/
// @version      5.1
// @description  浏览器环境指纹、验证码处理和商品巡检逻辑。
// @match        *://*.goofish.com/*
// @match        *://*.taobao.com/*
// @match        *://*.alicdn.com/*
// @grant        none
// @run-at       document-start
// ==/UserScript==

// ==========================================
// 浏览器环境指纹处理
// ==========================================
(function spoofEnvironment() {
    'use strict';
    try {
        // 现代浏览器 UA 样本。
        const USER_AGENTS = [
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
            "Mozilla/5.0 (Windows NT 11.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:123.0) Gecko/20100101 Firefox/123.0",
            "Mozilla/5.0 (Windows; U; Windows NT 5.1; en-US; rv:1.9.0.10) Gecko/2009042316 Firefox/3.0.10",
            "Mozilla/5.0 (Windows NT 6.2; Win64; x64; rv:16.0) Gecko/16.0 Firefox/16.0",
            "Mozilla/5.0 (iPhone; U; CPU like Mac OS X; en) AppleWebKit/420  (KHTML, like Gecko) Version/3.0 Mobile/1A543a Safari/419.3",
            "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.30.83 Mobile Safari/537.36; zh-CN",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.92.21 Safari/537.36; zh-CN",
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1; zh-CN",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.32.3 Safari/537.36; zh-CN",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.80.37 Safari/537.36; zh-CN",
            "Mozilla/5.0 (iPad; CPU OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Mobile/15E148 Safari/604.1; zh-CN"
        ];
        const randomUA = USER_AGENTS[Math.floor(Math.random() * USER_AGENTS.length)];
        Object.defineProperty(navigator, 'userAgent', { value: randomUA, writable: false });

        // 清理油猴脚本的外露标记。
        const gmProps = ['GM_info', 'GM_xmlhttpRequest', 'GM_addStyle', 'GM_getValue', 'GM_setValue'];
        gmProps.forEach(prop => Object.defineProperty(window, prop, { value: undefined, writable: false }));

        Object.defineProperty(navigator, 'hardwareConcurrency', { value: [8, 12, 16, 24][Math.floor(Math.random() * 4)] });
        Object.defineProperty(navigator, 'deviceMemory', { value: [8, 16, 32][Math.floor(Math.random() * 3)] });
        
        const PLATFORMS = ['Win32', 'MacIntel', 'Win32']; // Win32 权重更高。
        Object.defineProperty(navigator, 'platform', { value: PLATFORMS[Math.floor(Math.random() * PLATFORMS.length)] });
        Object.defineProperty(navigator, 'webdriver', { value: false, writable: false });

        // Canvas 指纹在单个页面生命周期内保持稳定。
        // 固定偏移量让同一页面多次读取时哈希保持一致。
        const sessionNoiseR = Math.floor(Math.random() * 5) + 1;
        const sessionNoiseG = Math.floor(Math.random() * 5) + 1;
        const sessionNoiseB = Math.floor(Math.random() * 5) + 1;

        const originalGetImageData = CanvasRenderingContext2D.prototype.getImageData;
        CanvasRenderingContext2D.prototype.getImageData = new Proxy(originalGetImageData, {
            apply(target, thisArg, argumentsList) {
                const data = Reflect.apply(target, thisArg, argumentsList);
                // 少量像素使用固定偏移，保留画面主体数据。
                for (let i = 0; i < data.data.length; i += 40) {
                    data.data[i] = (data.data[i] + sessionNoiseR) % 256;
                    data.data[i+1] = (data.data[i+1] + sessionNoiseG) % 256;
                    data.data[i+2] = (data.data[i+2] + sessionNoiseB) % 256;
                }
                return data;
            }
        });
        // toString 保持原生函数外观。
        CanvasRenderingContext2D.prototype.getImageData.toString = () => "function getImageData() { [native code] }";

        // WebGL 渲染信息使用稳定样本。
        const originalGetParameter = WebGLRenderingContext.prototype.getParameter;
        const randomRenderer = ['ANGLE (Intel, Intel(R) UHD Graphics 770 Direct3D11 vs_5_0 ps_5_0, D3D11)', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)'][Math.floor(Math.random() * 2)];
        WebGLRenderingContext.prototype.getParameter = new Proxy(originalGetParameter, {
            apply(target, thisArg, argumentsList) {
                const pname = argumentsList[0];
                if (pname === 37445) return 'Google Inc. (NVIDIA)'; // 厂商。
                if (pname === 37446) return randomRenderer; // 渲染器。
                return Reflect.apply(target, thisArg, argumentsList);
            }
        });
        WebGLRenderingContext.prototype.getParameter.toString = () => "function getParameter() { [native code] }";

    } catch (e) { console.error("环境伪装注入失败", e); }
})();

// ==========================================
// 监控业务逻辑
// ==========================================
(function() {
    'use strict';

    window.__HUNTER_PAUSED__ = false;
    window.__HUNTER_PAUSE_REASON__ = '';
    window.__CAPTCHA_REPORTED__ = false;
    
    let __PAUSE_TIMEOUT__ = null;
    const PAUSE_MAX_DURATION = 5 * 60 * 1000; 
    
    function autoResumeFromPause(delayMs = PAUSE_MAX_DURATION) {
        if (__PAUSE_TIMEOUT__) { clearTimeout(__PAUSE_TIMEOUT__); __PAUSE_TIMEOUT__ = null; }
        __PAUSE_TIMEOUT__ = setTimeout(() => {
            if (window.__HUNTER_PAUSED__) {
                console.log('[闲鱼猎手] ⏰ 超时自动恢复，防止永久卡死');
                window.__HUNTER_PAUSED__ = false;
                window.__HUNTER_PAUSE_REASON__ = '';
                __PAUSE_TIMEOUT__ = null;
                if (typeof executeSwitchAndRun === 'function') { setTimeout(executeSwitchAndRun, 1000); }
            }
        }, Math.max(5000, Number(delayMs) || PAUSE_MAX_DURATION));
    }

    const SCRIPT_VERSION = '4.8.5';
    const BACKEND_BRIDGE_NONCE = typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('');
    const BACKEND_REQUEST_EVENT = 'xianyuHunterBackendRequest';
    const BACKEND_RESPONSE_EVENT = 'xianyuHunterBackendResponse';
    const __BACKEND_PENDING_REQUESTS__ = new Map();
    const registerBackendBridge = () => {
        window.dispatchEvent(new window.CustomEvent('xianyuHunterBackendRegister', {
            detail: { nonce: BACKEND_BRIDGE_NONCE }
        }));
    };
    window.addEventListener('xianyuHunterBackendBridgeReady', registerBackendBridge, { once: true });
    window.addEventListener('xianyuHunterBackendBridgeAccepted', () => {
        window.removeEventListener('xianyuHunterBackendBridgeReady', registerBackendBridge);
    }, { once: true });
    registerBackendBridge();
    window.addEventListener(BACKEND_RESPONSE_EVENT, (event) => {
        const detail = event && event.detail ? event.detail : {};
        if (detail.nonce !== BACKEND_BRIDGE_NONCE) return;
        const pending = __BACKEND_PENDING_REQUESTS__.get(String(detail.request_id || ''));
        if (!pending) return;
        __BACKEND_PENDING_REQUESTS__.delete(String(detail.request_id));
        clearTimeout(pending.timer);
        pending.resolve(detail.result || { ok: false, status: 0, reason: 'empty_backend_response' });
    });

    function backendRequest(endpoint, method = 'GET', data = null, timeoutMs = 12000) {
        return new Promise((resolve, reject) => {
            const requestId = `${Date.now()}-${crypto.getRandomValues(new Uint32Array(2)).join('-')}`;
            const timer = setTimeout(() => {
                __BACKEND_PENDING_REQUESTS__.delete(requestId);
                reject(new Error('backend_bridge_timeout'));
            }, Math.max(1000, Number(timeoutMs) || 12000) + 1000);
            __BACKEND_PENDING_REQUESTS__.set(requestId, { resolve, reject, timer });
            window.dispatchEvent(new window.CustomEvent(BACKEND_REQUEST_EVENT, {
                detail: {
                    nonce: BACKEND_BRIDGE_NONCE,
                    request_id: requestId,
                    endpoint,
                    method,
                    data,
                    timeout_ms: timeoutMs
                }
            }));
        });
    }
    let panel;
    let __CURRENT_COOKIE_ID__ = null;   // 当前 Cookie 兜底账号 ID。
    let __COOKIE_ID_PENDING_FUSE__ = null;
    let __CURRENT_PROFILE_ID__ = null;  // 当前浏览器 Profile 账号 ID。
    const __URL_PARAMS__ = new URLSearchParams(window.location.search || '');
    const __HUNTER_SETUP_MODE__ = __URL_PARAMS__.has('hunter_setup_profile_id');
    try {
        __CURRENT_COOKIE_ID__ = parseInt(localStorage.getItem('hunter_current_cookie_id')) || null;
        __CURRENT_PROFILE_ID__ = __HUNTER_SETUP_MODE__
            ? (parseInt(__URL_PARAMS__.get('hunter_setup_profile_id')) || null)
            : (parseInt(__URL_PARAMS__.get('hunter_profile_id')) || parseInt(localStorage.getItem('hunter_current_profile_id')) || null);
        if (__CURRENT_PROFILE_ID__) localStorage.setItem('hunter_current_profile_id', String(__CURRENT_PROFILE_ID__));
    } catch(e) {}
    // Round 10 Bug 1 诊断日志：模块初始化时把关键身份/锁字段全部打到 F12 Console，
    // 用 [Hunter诊断] 前缀便于过滤。下次复现"到点不切"时可以立即看到：
    //   - __CURRENT_PROFILE_ID__ 是不是 null（跨域跳转后丢失会让 ensureAccountRuntime 静默 return true）
    //   - __HUNTER_SETUP_MODE__ 是不是 true（setup 模式不查 runtime）
    //   - localStorage 里是哪个账号（跟 URL 参数不一致会暴露身份漂移）
    try {
        console.log('[Hunter诊断] init profile_id=', __CURRENT_PROFILE_ID__,
            'setup_mode=', __HUNTER_SETUP_MODE__,
            'url_param=', __URL_PARAMS__.get('hunter_profile_id'),
            'ls=', localStorage.getItem('hunter_current_profile_id'),
            'href=', location.href);
    } catch (e) {}
    let __SWITCHING_ACCOUNT__ = false; // 换号并发锁。
    let __RISK_CHECK_RUNNING__ = false;
    let __RISK_SWITCH_IN_PROGRESS__ = false;
    let __LAST_RISK_DIAG_LOG_AT__ = 0;

    // 最早期的 passport 回跳：document_start 阶段就尝试，避免等 window.load 卡死。
    // 注意：依赖的 isPassportHost / buildHomeReturnUrl / maybeRedirectFromPassport
    // 在下面定义，但 JS 函数声明会被 hoist，所以这里能调用。
    try {
        if (!__HUNTER_SETUP_MODE__ && window === window.top && /passport|^login\.|^member\.|^auth\./i.test(location.hostname || '')) {
            // 异步触发，让函数定义先 hoist 完成。
            setTimeout(() => {
                try { if (typeof maybeRedirectFromPassport === 'function') maybeRedirectFromPassport(); } catch (_) {}
            }, 0);
        }
    } catch (_) {}

    function releaseAgentRunning() { window.__AGENT_RUNNING__ = false; }

    let __QUICK_LOGIN_CLICKED_AT__ = 0;
    let __QUICK_LOGIN_LAST_ATTEMPT_AT__ = 0;
    let __QUICK_LOGIN_CLICK_IN_FLIGHT__ = false;
    const QUICK_LOGIN_NATIVE_RESPONSE_EVENT = 'xianyuHunterNativeQuickLoginClickResult';
    const QUICK_LOGIN_TOP_REQUEST_MESSAGE = 'xianyuHunterTopNativeQuickLoginClick';
    const QUICK_LOGIN_TOP_RESULT_MESSAGE = 'xianyuHunterTopNativeQuickLoginClickResult';
    const QUICK_LOGIN_NATIVE_TIMEOUT_MS = 1800;
    // 后端状态、watchdog 与扩展统一以 8 秒为一个 Profile 心跳周期。
    const PROFILE_HEARTBEAT_INTERVAL_MS = 8000;

    function installGoofishBlankRecovery() {
        try {
            if (window !== window.top) return;
            if (!/\.?goofish\.com$/i.test(location.hostname || '')) return;
            const key = 'hunter_blank_recovery_' + location.pathname + location.search;
            setTimeout(() => {
                try {
                    if (window.__HUNTER_PAUSED__ || __SWITCHING_ACCOUNT__) return;
                    const bodyText = ((document.body && document.body.innerText) || '').trim();
                    const meaningfulDom = document.querySelector(
                        'a[href*="item"], a[href*="detail"], img[src*="alicdn"], [class*="item"], [class*="card"], [class*="search"], [class*="feeds"], [class*="login"]'
                    );
                    const tooEmpty = !document.body || document.body.children.length <= 2 || bodyText.length < 20;
                    if (!tooEmpty || meaningfulDom) return;
                    const last = Number(sessionStorage.getItem(key) || '0');
                    if (Date.now() - last < 120000) return;
                    sessionStorage.setItem(key, String(Date.now()));
                    try { console.log('[Hunter诊断] goofish blank page detected, reloading once', location.href); } catch (_) {}
                    try {
                        backendRequest('/api/alert', 'POST', {
                                auth_token: '',
                                type: 'DOM_BLANK_RECOVERY',
                                reason: 'dom_empty_reload profile=' + (__CURRENT_PROFILE_ID__ || ''),
                                url: location.href,
                                timestamp: Date.now()
                            }).catch(() => {});
                    } catch (_) {}
                    location.reload();
                } catch (_) {}
            }, 15000);
        } catch (_) {}
    }
    installGoofishBlankRecovery();

    function visible(el) {
        if (!el) return false;
        if (el.disabled === true) return false;
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        if (style.pointerEvents === 'none') return false;
        return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0';
    }

    function readElementText(el) {
        if (!el) return '';
        return [
            el.innerText,
            el.textContent,
            el.getAttribute && el.getAttribute('aria-label'),
            el.getAttribute && el.getAttribute('title'),
        ].filter(Boolean).join(' ').trim();
    }

    function isActionElement(el) {
        return !!(el && el.closest && el.closest('button, a, [role="button"], [onclick], input, .fm-button, .fm-submit, div[class*="button"], div[class*="btn"]'));
    }

    function findTextElement(text, selectors = 'button, a, [role="button"], div, span, input') {
        const nodes = Array.from(document.querySelectorAll(selectors));
        const exactLike = nodes.find((el) => {
            if (!visible(el)) return false;
            const elText = readElementText(el);
            return isActionElement(el) && (elText === text || (elText.includes(text) && elText.length <= text.length + 20));
        });
        if (exactLike) return exactLike;
        return nodes.find((el) => visible(el) && isActionElement(el) && readElementText(el).includes(text));
    }

    function findQuickLoginElement() {
        const quickTexts = ['快速进入', '立即进入', '一键进入', '一键登录', '确认登录', '授权登录'];
        const quickRegex = /^(快速进入|立即进入|一键进入|一键登录|确认登录|授权登录)\s*$/;
        // 真实 DOM：<button type="submit" tabindex="1" class="fm-button fm-submit ">快速进入</button>
        // 注意页面上可能有多个同结构按钮（包裹层 / 弹窗 / 隐藏 placeholder），取第一个可见且文本匹配的。
        const directSelectors = [
            'button.fm-button.fm-submit',
            'button[type="submit"].fm-submit',
            '.fm-button.fm-submit',
            '[data-spm-anchor-id] button.fm-submit',
            '.fm-btn > button.fm-submit',
            'button.next-btn-primary[type="submit"]',
            'button.next-btn.next-btn-primary',
        ];
        for (const selector of directSelectors) {
            const nodes = document.querySelectorAll(selector);
            for (const el of nodes) {
                if (!visible(el)) continue;
                const txt = (readElementText(el) || el.value || '').trim();
                if (quickRegex.test(txt) || quickTexts.some(t => txt === t)) {
                    return el;
                }
            }
        }
        for (const text of quickTexts) {
            const el = findClickableTextElement(text);
            if (el) return el;
        }
        // 兜底：扫所有候选，但要求文本严格等于其中一个 quickText（避免误点 "立即进入活动会场" 之类）。
        const candidates = Array.from(document.querySelectorAll('button, a, [role="button"], [onclick], input, .fm-button, .fm-submit, div[class*="button"], div[class*="btn"]'));
        return candidates.find((el) => {
            if (!visible(el)) return false;
            if (!isActionElement(el)) return false;
            const text = readElementText(el);
            const value = (el.value || '').trim();
            const combined = (text || value || '').trim();
            return quickRegex.test(combined);
        }) || null;
    }

    function findClickableTextElement(text) {
        const el = findTextElement(text);
        if (!el) return null;
        const clickable = el.closest('button, a, [role="button"], [onclick], div[class*="button"], div[class*="btn"]');
        return clickable && visible(clickable) ? clickable : null;
    }

    function highlightQuickLoginElement(el) {
        if (!el) return false;
        try {
            if (el.getAttribute('data-hunter-quick-login-highlight') === '1') return true;
            el.setAttribute('data-hunter-quick-login-highlight', '1');
            el.style.setProperty('background-color', '#ff3b30', 'important');
            el.style.setProperty('background-image', 'none', 'important');
            el.style.setProperty('color', '#ffffff', 'important');
            el.style.setProperty('outline', '3px solid #ffd60a', 'important');
            el.style.setProperty('outline-offset', '2px', 'important');
            el.style.setProperty('transition', 'none', 'important');
            return true;
        } catch (_) {
            return false;
        }
    }

    function describeQuickLoginElement(el) {
        try {
            if (!el) return {};
            const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
            return {
                tag: String(el.tagName || '').toLowerCase(),
                id: el.id || '',
                className: el.className || '',
                text: readElementText(el).slice(0, 80),
                rect: rect ? {
                    left: Math.round(rect.left),
                    top: Math.round(rect.top),
                    width: Math.round(rect.width),
                    height: Math.round(rect.height)
                } : null,
                frameUrl: location.href,
                outerHTML: (el.outerHTML || '').replace(/\s+/g, ' ').slice(0, 220)
            };
        } catch (_) {
            return {};
        }
    }

    function reportQuickLoginClickStatus(phase, status, detail = {}) {
        try {
            const payload = Object.assign({
                auth_token: '',
                source: 'content',
                phase: String(phase || ''),
                status: String(status || ''),
                mode_label: String(detail.modeLabel || detail.mode_label || ''),
                profile_id: Number(__CURRENT_PROFILE_ID__ || 0) || null,
                request_id: String(detail.request_id || ''),
                url: location.href,
                frame_url: location.href,
                page_state: String(detail.page_state || ''),
                script_version: SCRIPT_VERSION,
                target: detail.target || {},
                native_result: detail.native_result || {},
                reason: String(detail.reason || '')
            }, detail.extra || {});
            backendRequest('/api/quick_login_click', 'POST', payload).catch(() => {});
            if (__HUNTER_SETUP_MODE__) {
                fetch('http://127.0.0.1:65432/api/quick_login_click', {
                    method: 'POST',
                    cache: 'no-store',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                }).catch(() => {});
            }
        } catch (_) {}
    }

    function sendNativeQuickLoginClickRequest(detail) {
        return new Promise((resolve) => {
            try {
                if (typeof window.CustomEvent !== 'function') {
                    resolve({ ok: false, reason: 'custom_event_unavailable' });
                    return;
                }
                const requestId = String(detail.request_id || `${Date.now()}-${Math.random().toString(16).slice(2)}`);
                let done = false;
                const cleanup = () => {
                    try { window.removeEventListener(QUICK_LOGIN_NATIVE_RESPONSE_EVENT, onResult); } catch (_) {}
                };
                const finish = (result) => {
                    if (done) return;
                    done = true;
                    cleanup();
                    resolve(Object.assign({
                        ok: false,
                        reason: 'unknown_native_result',
                        request_id: requestId,
                        x: detail.x,
                        y: detail.y,
                        top_frame: Boolean(detail.top_frame)
                    }, result || {}));
                };
                const onResult = (event) => {
                    try {
                        const responseDetail = event && event.detail ? event.detail : {};
                        if (String(responseDetail.request_id || '') !== requestId) return;
                        finish(responseDetail.result || {});
                    } catch (_) {}
                };
                window.addEventListener(QUICK_LOGIN_NATIVE_RESPONSE_EVENT, onResult);
                setTimeout(() => finish({ ok: false, reason: 'native_response_timeout' }), QUICK_LOGIN_NATIVE_TIMEOUT_MS);
                window.dispatchEvent(new window.CustomEvent('xianyuHunterNativeQuickLoginClick', {
                    detail: Object.assign({}, detail, {
                        request_id: requestId,
                        top_frame: Boolean(detail.top_frame),
                    })
                }));
            } catch (e) {
                resolve({ ok: false, reason: e && e.message ? e.message : 'native_request_exception' });
            }
        });
    }

    function requestTopFrameNativeQuickLoginClick(el, x, y) {
        return new Promise((resolve) => {
            try {
                if (window === window.top || !window.top || typeof window.postMessage !== 'function') {
                    resolve({ ok: false, reason: 'top_frame_relay_unavailable' });
                    return;
                }
                const requestId = `${Date.now()}-${Math.random().toString(16).slice(2)}`;
                let done = false;
                const finish = (result) => {
                    if (done) return;
                    done = true;
                    try { window.removeEventListener('message', onMessage); } catch (_) {}
                    resolve(Object.assign({
                        ok: false,
                        reason: 'top_frame_relay_unknown_result',
                        request_id: requestId,
                        relayed: true
                    }, result || {}));
                };
                const onMessage = (event) => {
                    try {
                        const data = event && event.data ? event.data : {};
                        if (!data || data.type !== QUICK_LOGIN_TOP_RESULT_MESSAGE) return;
                        if (String(data.request_id || '') !== requestId) return;
                        finish(data.result || {});
                    } catch (_) {}
                };
                window.addEventListener('message', onMessage);
                setTimeout(() => finish({ ok: false, reason: 'top_frame_relay_timeout' }), QUICK_LOGIN_NATIVE_TIMEOUT_MS + 600);
                window.top.postMessage({
                    type: QUICK_LOGIN_TOP_REQUEST_MESSAGE,
                    request_id: requestId,
                    x: Number(x),
                    y: Number(y),
                    frame_url: location.href,
                    target: describeQuickLoginElement(el)
                }, '*');
            } catch (e) {
                resolve({ ok: false, reason: e && e.message ? e.message : 'top_frame_relay_exception' });
            }
        });
    }

    function requestNativeQuickLoginClick(el, x, y) {
        if (!el) return Promise.resolve({ ok: false, reason: 'missing_element' });
        const topPoint = (() => {
            let px = Number(x);
            let py = Number(y);
            let win = window;
            try {
                while (win && win !== win.top) {
                    const frame = win.frameElement;
                    if (!frame) return { ok: false, x: px, y: py };
                    const rect = frame.getBoundingClientRect();
                    px += rect.left;
                    py += rect.top;
                    win = win.parent;
                }
                return { ok: true, x: px, y: py };
            } catch (_) {
                return { ok: false, x: px, y: py };
            }
        })();
        if (!topPoint.ok) {
            return requestTopFrameNativeQuickLoginClick(el, x, y);
        }
        return sendNativeQuickLoginClickRequest({
            request_id: `${Date.now()}-${Math.random().toString(16).slice(2)}`,
            x: topPoint.x,
            y: topPoint.y,
            top_frame: true,
            frame_url: location.href,
            target: describeQuickLoginElement(el),
        });
    }

    function findFrameElementForSource(sourceWindow) {
        try {
            const frames = Array.from(document.querySelectorAll('iframe, frame'));
            for (const frame of frames) {
                try {
                    if (frame.contentWindow === sourceWindow) return frame;
                } catch (_) {}
            }
        } catch (_) {}
        return null;
    }

    function isValidQuickLoginRelayData(data) {
        try {
            const target = data && data.target ? data.target : {};
            const text = String(target.text || '').trim();
            const frameUrl = String(data && data.frame_url || '').toLowerCase();
            return /^(快速进入|立即进入|一键进入|一键登录|确认登录|授权登录)$/.test(text)
                && /(passport|login|member|auth|goofish|taobao)/.test(frameUrl);
        } catch (_) {
            return false;
        }
    }

    function installTopFrameQuickLoginRelay() {
        try {
            if (window !== window.top || window.__HUNTER_TOP_QUICK_LOGIN_RELAY__) return;
            window.__HUNTER_TOP_QUICK_LOGIN_RELAY__ = true;
            window.addEventListener('message', async (event) => {
                try {
                    const data = event && event.data ? event.data : {};
                    if (!data || data.type !== QUICK_LOGIN_TOP_REQUEST_MESSAGE) return;
                    const requestId = String(data.request_id || '');
                    if (!isValidQuickLoginRelayData(data)) return;
                    const frame = findFrameElementForSource(event.source);
                    if (!frame) {
                        try {
                            event.source && event.source.postMessage({
                                type: QUICK_LOGIN_TOP_RESULT_MESSAGE,
                                request_id: requestId,
                                result: { ok: false, reason: 'source_frame_not_found', request_id: requestId }
                            }, event.origin || '*');
                        } catch (_) {}
                        return;
                    }
                    const rect = frame.getBoundingClientRect();
                    const topX = rect.left + Number(data.x || 0);
                    const topY = rect.top + Number(data.y || 0);
                    const result = await sendNativeQuickLoginClickRequest({
                        request_id: requestId,
                        x: topX,
                        y: topY,
                        top_frame: true,
                        frame_url: String(data.frame_url || ''),
                        target: data.target || {},
                    });
                    try {
                        event.source && event.source.postMessage({
                            type: QUICK_LOGIN_TOP_RESULT_MESSAGE,
                            request_id: requestId,
                            result: Object.assign({}, result, { relayed: true, x: topX, y: topY })
                        }, event.origin || '*');
                    } catch (_) {}
                } catch (_) {}
            });
        } catch (_) {}
    }
    installTopFrameQuickLoginRelay();

    function confirmQuickLoginState(modeLabel, options = {}) {
        const silent = Boolean(options.silent);
        const confirmTimeoutMs = Math.max(1200, Number(options.confirmTimeoutMs) || 5000);
        const confirmPollMs = Math.max(250, Number(options.confirmPollMs) || 400);
        const deadline = Date.now() + confirmTimeoutMs;
        return new Promise((resolve) => {
            const poll = () => {
                try {
                    const state = detectSetupPageState();
                    if (state === 'normal_or_logged_in') {
                        __QUICK_LOGIN_CLICKED_AT__ = Date.now();
                        __QUICK_LOGIN_LAST_ATTEMPT_AT__ = 0;
                        __QUICK_LOGIN_CLICK_IN_FLIGHT__ = false;
                        if (!silent) {
                            updateLog(`${modeLabel || '监控模式'}: quick login confirmed.`);
                            reportProfileCheckin('quick_login_clicked');
                        }
                        resolve(true);
                        return;
                    }
                    if (state === 'quick_login_available' || state === 'loading') {
                        if (Date.now() < deadline) {
                            setTimeout(poll, confirmPollMs);
                            return;
                        }
                    }
                    if (state === 'risk_or_captcha') {
                        __QUICK_LOGIN_CLICK_IN_FLIGHT__ = false;
                        resolve(false);
                        return;
                    }
                    if (Date.now() >= deadline) {
                        __QUICK_LOGIN_CLICK_IN_FLIGHT__ = false;
                        try {
                            console.log('[Hunter诊断] quick login not confirmed', modeLabel || '', {
                                state,
                                quickLogin: describeQuickLoginElement(findQuickLoginElement())
                            });
                        } catch (_) {}
                        resolve(false);
                        return;
                    }
                } catch (_) {}
                setTimeout(poll, confirmPollMs);
            };
            poll();
        });
    }

    function describeRiskElement(el) {
        try {
            if (!el) return {};
            return {
                tag: String(el.tagName || '').toLowerCase(),
                id: String(el.id || '').slice(0, 80),
                className: String(el.className || '').replace(/\s+/g, ' ').slice(0, 140),
                text: readElementText(el).replace(/\s+/g, ' ').slice(0, 120),
                outerHTML: String(el.outerHTML || '').replace(/\s+/g, ' ').slice(0, 220)
            };
        } catch (_) {
            return {};
        }
    }

    function resolveQuickLoginClickTarget(el) {
        if (!el) return null;
        try {
            if (el.matches && el.matches('button.fm-button.fm-submit, button[type="submit"].fm-submit')) return el;
            const button = el.querySelector && el.querySelector('button.fm-button.fm-submit, button[type="submit"].fm-submit');
            if (button && visible(button)) return button;
        } catch (_) {}
        return el;
    }

    function hasCaptchaStructure(el) {
        if (!el) return false;
        try {
            const text = readElementText(el);
            if (/滑动|拖动|验证码|验证|拼图|人机|向右滑动|安全验证/.test(text)) return true;
            if (el.querySelector && el.querySelector('canvas, [id*="n1z"], .slidetounlock, .nc_iconfont, [class*="slider"], [class*="captcha"], [class*="geetest"], [class*="yidun"], img[src^="data:image"], img[src*="captcha"]')) return true;
            return false;
        } catch (_) {
            return false;
        }
    }

    function logRiskDiagnosis(signals, score, confirmed) {
        try {
            if (!signals || !signals.length) return;
            const now = Date.now();
            if (!confirmed && now - __LAST_RISK_DIAG_LOG_AT__ < 8000) return;
            __LAST_RISK_DIAG_LOG_AT__ = now;
            console.log('[Hunter诊断] risk check', {
                confirmed,
                score,
                href: location.href,
                signals
            });
        } catch (_) {}
    }

    function dispatchDomQuickLoginClick(el, x, y, win) {
        if (!el) return false;
        try {
            const PointerCtor = win.PointerEvent || window.PointerEvent;
            if (typeof PointerCtor === 'function') {
                ['pointerover', 'pointermove', 'pointerdown', 'pointerup'].forEach((type) => {
                    try {
                        el.dispatchEvent(new PointerCtor(type, {
                            bubbles: true,
                            cancelable: true,
                            clientX: x,
                            clientY: y,
                            pointerId: 1,
                            pointerType: 'mouse',
                            isPrimary: true
                        }));
                    } catch (_) {}
                });
            }
        } catch (_) {}
        ['mouseover', 'mousemove', 'mousedown', 'mouseup'].forEach((type) => {
            try {
                el.dispatchEvent(new win.MouseEvent(type, {
                    bubbles: true,
                    cancelable: true,
                    view: win,
                    clientX: x,
                    clientY: y
                }));
            } catch (_) {}
        });
        try {
            el.click();
            return true;
        } catch (_) {
            try {
                el.dispatchEvent(new win.MouseEvent('click', {
                    bubbles: true,
                    cancelable: true,
                    view: win,
                    clientX: x,
                    clientY: y
                }));
                return true;
            } catch (__) {
                return false;
            }
        }
    }

    async function clickElement(el, modeLabel, options = {}) {
        if (!el) return { ok: false, reason: 'missing_element' };
        highlightQuickLoginElement(el);
        const doc = el.ownerDocument || document;
        const win = doc.defaultView || window;
        try { el.scrollIntoView({ block: 'center', inline: 'center' }); } catch (_) {}
        try { el.focus && el.focus({ preventScroll: true }); } catch (_) {
            try { el.focus && el.focus(); } catch (__) {}
        }
        try {
            const rect = el.getBoundingClientRect();
            const x = rect.left + rect.width / 2;
            const y = rect.top + rect.height / 2;
            const target = describeQuickLoginElement(el);
            reportQuickLoginClickStatus('native_request', 'started', {
                modeLabel,
                target,
                extra: { x: Math.round(x), y: Math.round(y) }
            });
            const nativeResult = await requestNativeQuickLoginClick(el, x, y);
            const nativeOk = Boolean(nativeResult && nativeResult.ok && nativeResult.mouse);
            reportQuickLoginClickStatus('native_result', nativeOk ? 'dispatched' : 'failed', {
                modeLabel,
                request_id: nativeResult && nativeResult.request_id,
                target,
                native_result: nativeResult || {},
                reason: nativeResult && nativeResult.reason,
                extra: { x: Math.round(x), y: Math.round(y) }
            });
            if (nativeOk) {
                return { ok: true, method: 'native', native_result: nativeResult, target };
            }

            const domOk = dispatchDomQuickLoginClick(el, x, y, win);
            reportQuickLoginClickStatus('dom_fallback', domOk ? 'dispatched' : 'failed', {
                modeLabel,
                request_id: nativeResult && nativeResult.request_id,
                target,
                native_result: nativeResult || {},
                reason: domOk ? 'native_failed_dom_dispatched' : 'native_failed_dom_failed',
                extra: { x: Math.round(x), y: Math.round(y) }
            });
            return { ok: domOk, method: 'dom_fallback', native_result: nativeResult, target };
        } catch (e) {
            try {
                el.click();
                return { ok: true, method: 'dom_exception_fallback', reason: e && e.message ? e.message : 'click_exception' };
            } catch (_) {
                return { ok: false, reason: e && e.message ? e.message : 'click_exception' };
            }
        }
    }

    function hasLoggedInEvidence(allText) {
        const text = allText || '';
        const strongTextPatterns = [
            /退出登录/,
            /账号管理/
        ];
        if (strongTextPatterns.some(pattern => pattern.test(text))) return true;

        const cookieText = document.cookie || '';
        return /(^|;\s*)(unb|tracknick|_nk_|cookie17|sgcookie|_l_g_|lgc)=/.test(cookieText);
    }

    function buildSetupHomeUrl() {
        const url = new URL('https://www.goofish.com/');
        if (__CURRENT_PROFILE_ID__) {
            url.searchParams.set('hunter_profile_id', String(__CURRENT_PROFILE_ID__));
            url.searchParams.set('hunter_setup_profile_id', String(__CURRENT_PROFILE_ID__));
            url.searchParams.set('hunter_setup_mode', '1');
        }
        return url.toString();
    }

    function isPassportHost() {
        const host = (location.hostname || '').toLowerCase();
        if (!host) return false;
        if (host.includes('passport')) return true;
        // 闲鱼/淘宝/阿里登录中转页常见 host：login.taobao.com / login.m.taobao.com /
        // member.taobao.com / auth.alibaba.com 等。这些页面 content.js 注入后
        // 会触发自动回跳避免卡死。注意：手动登录二次验证也会被回跳——
        // 这是用户明确要求的策略（彻底解决卡死优先于二次验证）。
        if (/^(login|member|auth)\./.test(host)) return true;
        if (host === 'login.taobao.com' || host === 'login.m.taobao.com') return true;
        if (host === 'member.taobao.com' || host === 'auth.alibaba.com') return true;
        if (host === 'www.passport.com' || host === 'passport.com') return true;
        return false;
    }

    function buildHomeReturnUrl() {
        const url = new URL('https://www.goofish.com/');
        if (__CURRENT_PROFILE_ID__) {
            url.searchParams.set('hunter_profile_id', String(__CURRENT_PROFILE_ID__));
        }
        return url.toString();
    }

    // 给任意 goofish 系 URL 追加 hunter_profile_id。
    // 修法 H1：之前 runAgent 跳到下一个关键词时直接拼字符串，
    // hunter_profile_id 完全不带过去 —— 跨 origin 跳转 + localStorage 隔离时
    // __CURRENT_PROFILE_ID__ 会变成 null，所有 ensureAccountRuntime 静默 return true，
    // 时间切换永远不触发。这里在所有跳转出口统一注入 profile_id 兜住这种情况。
    function appendProfileToUrl(rawUrl) {
        if (!rawUrl) return rawUrl;
        if (!__CURRENT_PROFILE_ID__) return rawUrl;
        try {
            // 相对地址会被 URL 构造器抛错，按当前 origin 解析一次。
            const base = (typeof location !== 'undefined' && location.href) ? location.href : 'https://www.goofish.com/';
            const u = new URL(rawUrl, base);
            const host = (u.hostname || '').toLowerCase();
            // 只为 goofish 系子域追加，避免污染外链或第三方跳转。
            if (host !== 'goofish.com' && !host.endsWith('.goofish.com')) {
                return rawUrl;
            }
            u.searchParams.set('hunter_profile_id', String(__CURRENT_PROFILE_ID__));
            return u.toString();
        } catch (_) {
            return rawUrl;
        }
    }

    function maybeRedirectFromPassport() {
        // 监控模式下被跳转到 passport/login/member/auth 系列时主动回跳到闲鱼首页。
        // 不等 window.load——passport 页加载慢/卡死时 load 永远不会触发。
        if (__HUNTER_SETUP_MODE__) return false;
        if (window !== window.top) return false;
        if (!isPassportHost()) return false;
        try {
            const counterKey = 'hunter_passport_redirect_count';
            const tsKey = 'hunter_passport_redirect_ts';
            const now = Date.now();
            let count = parseInt(sessionStorage.getItem(counterKey) || '0', 10) || 0;
            const lastTs = parseInt(sessionStorage.getItem(tsKey) || '0', 10) || 0;
            // 5 分钟内累计回跳次数；窗口期外重置。
            if (now - lastTs > 5 * 60 * 1000) count = 0;
            count += 1;
            sessionStorage.setItem(counterKey, String(count));
            sessionStorage.setItem(tsKey, String(now));
            if (count > 3) {
                console.warn('[闲鱼猎手] passport 死循环防护：5 分钟内回跳超过 3 次，停止回跳并请求换号。');
                try {
                    backendRequest('/api/alert', 'POST', {
                        auth_token: '', type: 'PASSPORT_LOOP', reason: 'passport_redirect_loop'
                    }).catch(() => {});
                } catch (_) {}
                return false;
            }
        } catch (_) {}
        try {
            window.location.replace(buildHomeReturnUrl());
        } catch (_) {
            try { window.location.href = buildHomeReturnUrl(); } catch (__) {}
        }
        return true;
    }

    function detectSetupPageState() {
        const href = location.href || '';
        const host = (location.hostname || '').toLowerCase();

        if (!document.body || document.readyState === 'loading') return 'loading';
        const text = (document.body && document.body.innerText) ? document.body.innerText : '';
        const title = document.title || '';
        const allText = text + '\n' + title;

        const setupRiskPath = `${location.hostname || ''}${location.pathname || ''}`.toLowerCase();
        if (
            /滑动验证|人机验证|拼图验证|点选验证|行为验证|访问被拒绝/i.test(allText)
            || /(?:^|[./_-])(punish|captcha|baxia|sufei)(?:[./?&=_-]|$)/i.test(setupRiskPath)
        ) return 'risk_or_captcha';

        if (host.includes('passport') && !findQuickLoginElement()) return 'abnormal_login_redirect';
        const quickLoginBtn = findQuickLoginElement();
        if (quickLoginBtn) {
            return 'quick_login_available';
        }
        if (/login|passport|member\.taobao\.com|login\.taobao\.com/i.test(href)) return 'login_required';
        if (/手机扫码安全登录|扫码登录|手机淘宝扫码|二维码登录/.test(allText)) return 'qr_login_required';
        if (/其他账号登录|密码登录|短信登录|立即登录|请先登录|登录后|未登录/.test(allText)) return 'login_modal_detected';

        if (hasLoggedInEvidence(allText)) return 'normal_or_logged_in';
        return 'unknown_login_state';
    }

    function setHunterPaused(reason, delayMs = PAUSE_MAX_DURATION) {
        window.__HUNTER_PAUSED__ = true;
        window.__HUNTER_PAUSE_REASON__ = reason || 'paused';
        autoResumeFromPause(delayMs);
    }

    function clearHunterPause(reason) {
        window.__HUNTER_PAUSED__ = false;
        window.__HUNTER_PAUSE_REASON__ = reason || '';
        if (__PAUSE_TIMEOUT__) { clearTimeout(__PAUSE_TIMEOUT__); __PAUSE_TIMEOUT__ = null; }
    }

    function isLoginRecoveryState(state) {
        return state === 'normal_or_logged_in'
            || state === 'quick_login_clicked'
            || state === 'quick_login_available'
            || state === 'login_modal_detected'
            || state === 'login_required'
            || state === 'qr_login_required'
            || state === 'loading';
    }

    function shouldAllowLoginRecoveryWhilePaused(state) {
        if (!window.__HUNTER_PAUSED__) return true;
        if (__HUNTER_SETUP_MODE__) return true;
        const reason = String(window.__HUNTER_PAUSE_REASON__ || '');
        if (
            reason === 'profile_switch'
            || reason === 'profile_switch_timeout'
            || reason === 'profile_switch_failed'
            || reason === 'runtime_expired'
        ) return false;
        return isLoginRecoveryState(state || detectSetupPageState());
    }

    async function performQuickLoginClickAttempt(target, modeLabel, options = {}) {
        let clickResult = null;
        try {
            clickResult = await clickElement(target, modeLabel, options);
            try { console.log('[Hunter诊断] quick login click result', modeLabel || '', clickResult); } catch (_) {}
            if (!clickResult || !clickResult.ok) {
                __QUICK_LOGIN_CLICK_IN_FLIGHT__ = false;
                reportQuickLoginClickStatus('dispatch_result', 'failed', {
                    modeLabel,
                    target: describeQuickLoginElement(target),
                    native_result: clickResult && clickResult.native_result,
                    reason: clickResult && clickResult.reason
                });
                return false;
            }
            const confirmed = await confirmQuickLoginState(modeLabel, options);
            const finalState = (() => {
                try { return detectSetupPageState(); } catch (_) { return 'unknown'; }
            })();
            reportQuickLoginClickStatus('confirm', confirmed ? 'confirmed' : 'not_confirmed', {
                modeLabel,
                target: clickResult.target || describeQuickLoginElement(target),
                native_result: clickResult.native_result || {},
                reason: confirmed ? '' : 'page_state_not_changed',
                page_state: finalState
            });
            return confirmed;
        } catch (e) {
            __QUICK_LOGIN_CLICK_IN_FLIGHT__ = false;
            reportQuickLoginClickStatus('dispatch_result', 'exception', {
                modeLabel,
                target: describeQuickLoginElement(target),
                native_result: clickResult && clickResult.native_result,
                reason: e && e.message ? e.message : 'quick_login_attempt_exception'
            });
            return false;
        }
    }

    function clickQuickLoginIfPresent(modeLabel, options = {}) {
        const now = Date.now();
        if (now - __QUICK_LOGIN_CLICKED_AT__ <= 8000) {
            try { console.log('[Hunter诊断] quick login click skipped by throttle', modeLabel || '', describeQuickLoginElement(findQuickLoginElement())); } catch (_) {}
            return false;
        }
        if (__QUICK_LOGIN_CLICK_IN_FLIGHT__) {
            return false;
        }
        if (now - __QUICK_LOGIN_LAST_ATTEMPT_AT__ <= 1200) {
            return false;
        }
        const btn = findQuickLoginElement();
        const target = resolveQuickLoginClickTarget(btn);
        if (!target) return false;
        __QUICK_LOGIN_LAST_ATTEMPT_AT__ = now;
        __QUICK_LOGIN_CLICK_IN_FLIGHT__ = true;
        try { console.log('[Hunter诊断] quick login click dispatched', modeLabel || '', describeQuickLoginElement(target)); } catch (_) {}
        performQuickLoginClickAttempt(target, modeLabel, options).catch(() => {
            __QUICK_LOGIN_CLICK_IN_FLIGHT__ = false;
        });
        return true;
    }

    function tryAutoClickQuickLogin(modeLabel) {
        const state = detectSetupPageState();
        if (state !== 'quick_login_available') return false;
        return clickQuickLoginIfPresent(modeLabel);
    }

    function reportProfileCheckin(overrideState) {
        if (!__CURRENT_PROFILE_ID__) return;
        const state = overrideState || detectSetupPageState();
        if (!shouldAllowLoginRecoveryWhilePaused(state)) return;
        const payload = {
            auth_token: '',
            profile_id: __CURRENT_PROFILE_ID__,
            url: window.location.href,
            page_state: state,
            title: document.title || '',
            script_version: SCRIPT_VERSION
        };
        if (__HUNTER_SETUP_MODE__) {
            fetch('http://127.0.0.1:65432/api/profile_checkin', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            }).catch(()=>{});
            return;
        }
        fetch('http://127.0.0.1:65432/api/profile_checkin', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        }).catch(()=>{});
        backendRequest('/api/account_checkin', 'POST', payload).catch(()=>{});
    }

    function isTrustedProfileHeartbeatUrl() {
        try {
            const u = new URL(location.href || '');
            const host = (u.hostname || '').toLowerCase();
            const path = (u.pathname || '').toLowerCase();
            if (!(host === 'goofish.com' || host.endsWith('.goofish.com'))) return false;
            if (host.includes('passport')) return false;
            return !/(^|[./_-])(login|member|auth|passport|punish|captcha|verify|security|risk)([./?&=_-]|$)/.test(host + '/' + path);
        } catch (_) {
            return false;
        }
    }

    function detectProfileHeartbeatState() {
        const state = detectSetupPageState();
        if ((state === 'loading' || state === 'unknown_login_state' || state === 'normal') && isTrustedProfileHeartbeatUrl()) {
            return 'normal_or_logged_in';
        }
        return state;
    }

    function startProfileHeartbeatLoop() {
        if (!__CURRENT_PROFILE_ID__ || isEmbeddedFrame()) return;
        if (window.__HUNTER_PROFILE_HEARTBEAT_LOOP__) return;
        window.__HUNTER_PROFILE_HEARTBEAT_LOOP__ = true;
        const loop = async () => {
            try {
                if (__HUNTER_SETUP_MODE__) {
                    handleSetupMode();
                } else {
                    const state = detectProfileHeartbeatState();
                    if (!window.__HUNTER_PAUSED__ || shouldAllowLoginRecoveryWhilePaused(state)) {
                        reportProfileCheckin(state);
                        await ensureMonitorLoginReady({ state, report: false });
                    }
                }
            } catch (_) {}
            setTimeout(loop, PROFILE_HEARTBEAT_INTERVAL_MS);
        };
        loop();
    }

    function handleSetupMode() {
        if (!__HUNTER_SETUP_MODE__) return;
        const state = detectSetupPageState();
        if (state === 'abnormal_login_redirect') {
            reportProfileCheckin(state);
            const recoverKey = 'hunter_passport_recovered_' + (__CURRENT_PROFILE_ID__ || 'unknown');
            if (!sessionStorage.getItem(recoverKey)) {
                sessionStorage.setItem(recoverKey, '1');
                updateLog('账号配置模式：检测到异常 passport.goofish.com 跳转，正在回到闲鱼首页重新触发登录...', true);
                setTimeout(() => { window.location.replace(buildSetupHomeUrl()); }, 1200);
            } else {
                updateLog('账号配置模式：仍停留在异常 passport.goofish.com，请手动返回闲鱼首页或重新打开 Profile。', true);
            }
            return;
        }
        if (clickQuickLoginIfPresent('账号配置模式')) {
            setTimeout(() => reportProfileCheckin(), 3000);
            return;
        }
        reportProfileCheckin(state);
    }

    function startSetupQuickLoginAutoClickLoop() {
        const quickLoginAutoClickLoop = async () => {
            try {
                if (__HUNTER_SETUP_MODE__ && !__SWITCHING_ACCOUNT__) {
                    clickQuickLoginIfPresent('账号配置模式');
                }
            } catch (_) {}
            setTimeout(quickLoginAutoClickLoop, 1500 + Math.floor(Math.random() * 700));
        };
        setTimeout(quickLoginAutoClickLoop, 1500);
    }

    function isEmbeddedFrame() {
        try {
            return window !== window.top;
        } catch (_) {
            return true;
        }
    }

    function isLikelyQuickLoginFrame() {
        const host = (location.hostname || '').toLowerCase();
        const path = (location.pathname || '').toLowerCase();
        if (!isEmbeddedFrame()) return false;
        if (host.includes('passport') || host.startsWith('login.') || host.startsWith('member.') || host.startsWith('auth.')) return true;
        return /mini_login|login|passport/.test(host + path);
    }

    function startFrameQuickLoginAutoClickLoop() {
        if (!isLikelyQuickLoginFrame()) return;
        if (window.__HUNTER_FRAME_QUICK_LOGIN_LOOP__) return;
        window.__HUNTER_FRAME_QUICK_LOGIN_LOOP__ = true;
        let attemptTimer = null;
        let lastAttemptAt = 0;

        const attempt = () => {
            try {
                lastAttemptAt = Date.now();
                const btn = findQuickLoginElement();
                if (btn) {
                    clickQuickLoginIfPresent('login-frame', { silent: true });
                }
            } catch (_) {}
        };

        const scheduleAttempt = (delayMs = 150) => {
            if (attemptTimer) return;
            const elapsed = Date.now() - lastAttemptAt;
            const wait = Math.max(delayMs, 300 - elapsed);
            attemptTimer = setTimeout(() => {
                attemptTimer = null;
                attempt();
            }, wait);
        };

        const isOwnQuickLoginMutation = (mutation) => {
            try {
                if (!mutation || mutation.type !== 'attributes') return false;
                const attr = mutation.attributeName || '';
                if (attr !== 'style' && attr !== 'data-hunter-quick-login-highlight') return false;
                const target = mutation.target;
                return !!(target && target.getAttribute && target.getAttribute('data-hunter-quick-login-highlight') === '1');
            } catch (_) {
                return false;
            }
        };

        const startObserver = () => {
            try {
                const root = document.documentElement || document.body;
                if (!root || typeof MutationObserver !== 'function') return;
                const observer = new MutationObserver((mutations) => {
                    if (mutations && mutations.length && mutations.every(isOwnQuickLoginMutation)) return;
                    scheduleAttempt();
                });
                observer.observe(root, {
                    childList: true,
                    subtree: true,
                    attributes: true,
                    attributeFilter: ['class', 'style', 'hidden', 'aria-hidden', 'disabled', 'data-hunter-quick-login-highlight'],
                    characterData: true
                });
            } catch (_) {}
        };

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', () => {
                attempt();
                startObserver();
            }, { once: true });
        } else {
            attempt();
            startObserver();
        }

        const loop = () => {
            attempt();
            setTimeout(loop, 1000 + Math.floor(Math.random() * 500));
        };
        setTimeout(loop, 300);
    }

    async function ensureMonitorLoginReady(options = {}) {
        const state = options.state || detectSetupPageState();
        const report = options.report !== false;
        if (!shouldAllowLoginRecoveryWhilePaused(state)) return false;
        if (state === 'normal_or_logged_in') {
            if (window.__HUNTER_PAUSED__ && shouldAllowLoginRecoveryWhilePaused(state)) {
                clearHunterPause('login_recovered');
            }
            if (report) reportProfileCheckin(state);
            return true;
        }
        if (state === 'loading') {
            if (report) reportProfileCheckin(state);
            updateLog('页面仍在加载，暂缓确认登录态...');
            return false;
        }

        if (state === 'quick_login_available') {
            clickQuickLoginIfPresent('监控模式');

            for (let i = 0; i < 12; i++) {
                await new Promise(r => setTimeout(r, 1000));
                const nextState = detectSetupPageState();
                reportProfileCheckin(nextState);
                if (nextState === 'normal_or_logged_in') return true;
                if (nextState === 'risk_or_captcha' || nextState === 'qr_login_required' || nextState === 'login_required' || nextState === 'abnormal_login_redirect') break;
            }

            updateLog('账号仍在登录确认中，继续尝试自动点击快速进入，暂不进入扫描...');
            return false;
        }

        if (state === 'qr_login_required' || state === 'login_required' || state === 'login_modal_detected' || state === 'abnormal_login_redirect' || state === 'unknown_login_state') {
            if (report) reportProfileCheckin(state);
            clickQuickLoginIfPresent('监控模式');
            updateLog('检测到登录相关页面，继续保持自动点击快速进入，暂不进入扫描。');
            return false;
        }

        if (state === 'risk_or_captcha') {
            if (report) reportProfileCheckin(state);
            return true;
        }

        return true;
    }

    if (!isEmbeddedFrame()) {
        reportProfileCheckin();
        startProfileHeartbeatLoop();
        if (__HUNTER_SETUP_MODE__) {
            if (document.readyState === 'loading') {
                document.addEventListener('DOMContentLoaded', () => setTimeout(handleSetupMode, 1000), { once: true });
            } else {
                setTimeout(handleSetupMode, 1000);
            }
        }
    }
    if (isEmbeddedFrame()) {
        startFrameQuickLoginAutoClickLoop();
    }

    function randomNormal(mean, stdDev) {
        let u = 1 - Math.random(); let v = Math.random();
        let z = Math.sqrt(-2.0 * Math.log(u)) * Math.cos(2.0 * Math.PI * v);
        return Math.max(10, z * stdDev + mean);
    }

    function safeSleepNormal(mean, stdDev) {
        return new Promise(resolve => {
            const checkResume = () => {
                if (!window.__HUNTER_PAUSED__) resolve();
                else setTimeout(checkResume, 500);
            };
            setTimeout(checkResume, randomNormal(mean, stdDev));
        });
    }

    function sleepAnyState(ms) {
        return new Promise(resolve => setTimeout(resolve, Math.max(0, Number(ms) || 0)));
    }

    function humanClick(el, percentX = 50, percentY = 50) {
        const rect = el.getBoundingClientRect();
        const cx = rect.left + (rect.width * percentX / 100);
        const cy = rect.top + (rect.height * percentY / 100);

        el.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true }));
        el.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
        el.dispatchEvent(new MouseEvent('mousemove', { clientX: cx, clientY: cy, bubbles: true }));

        setTimeout(() => {
            el.dispatchEvent(new MouseEvent('mousedown', { clientX: cx, clientY: cy, bubbles: true }));
            setTimeout(() => {
                el.dispatchEvent(new MouseEvent('mouseup', { clientX: cx, clientY: cy, bubbles: true }));
                el.click();
            }, randomNormal(80, 20));
        }, randomNormal(150, 50));
    }
    function parseAndSetCookie(cookieStr) {
    // 当前域下的旧 cookie 会先被清理。
    document.cookie.split(";").forEach(function(c) {
        const eqPos = c.indexOf("=");
        const name = eqPos > -1 ? c.substr(0, eqPos).trim() : c.trim();
        if (name) {
            document.cookie = name + "=;expires=Thu, 01 Jan 1970 00:00:00 GMT;path=/";
        }
    });
    
    // 新 cookie 写回当前域。
    cookieStr.split(";").forEach(function(pair) {
        const parts = pair.trim().split("=");
        if (parts.length >= 2) {
            const key = parts[0].trim();
            const value = parts.slice(1).join("=").trim();
            if (key && value) {
                document.cookie = key + "=" + value + ";path=/";
            }
        }
    });
}
    function generateBezierTrajectory(startX, startY, endX, endY, numPoints = 50) {
        let trajectory = [];
        let ctrl1X = startX + (endX - startX) * (0.2 + Math.random() * 0.2) + (Math.random() * 30 - 15);
        let ctrl1Y = startY + (endY - startY) * (0.2 + Math.random() * 0.2) + (Math.random() * 30 - 15);
        let ctrl2X = startX + (endX - startX) * (0.6 + Math.random() * 0.2) + (Math.random() * 30 - 15);
        let ctrl2Y = startY + (endY - startY) * (0.6 + Math.random() * 0.2) + (Math.random() * 30 - 15);

        for (let i = 0; i <= numPoints; i++) {
            let t = i / numPoints;
            let easeT = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;

            let x = Math.pow(1 - easeT, 3) * startX + 3 * Math.pow(1 - easeT, 2) * easeT * ctrl1X + 3 * (1 - easeT) * Math.pow(easeT, 2) * ctrl2X + Math.pow(easeT, 3) * endX;
            let y = Math.pow(1 - easeT, 3) * startY + 3 * Math.pow(1 - easeT, 2) * easeT * ctrl1Y + 3 * (1 - easeT) * Math.pow(easeT, 2) * ctrl2Y + Math.pow(easeT, 3) * endY;
            x += (Math.random() - 0.5) * 5; y += (Math.random() - 0.5) * 5;
            trajectory.push({ x: x, y: y });
        }
        return trajectory;
    }
    
    async function switchProfileAccount(returnURL, reason = 'risk_detected') {
        if (!__CURRENT_PROFILE_ID__) {
            try { console.log('[Hunter诊断] switchProfileAccount 早返：profile_id=null reason=', reason); } catch (e) {}
            return false;
        }
        try {
            // Round 10 Bug 1 诊断日志：在请求前打一行，便于跟 backend "switch_profile: 请求换号" 对齐。
            try { console.log('[Hunter诊断] switchProfileAccount 发起请求 profile_id=', __CURRENT_PROFILE_ID__, 'reason=', reason); } catch (e) {}
            updateLog("🔄 正在请求后端切换浏览器 Profile...", true);
            const res = await req('/api/switch_profile', 'POST', {
                auth_token: '',
                current_profile_id: __CURRENT_PROFILE_ID__,
                return_url: returnURL || window.location.href,
                reason: reason
            }, 1);
            if (res && res.status === 'success') {
                try { console.log('[Hunter诊断] switch_profile 后端返回 success new_profile_id=', res.data && res.data.account_no, 'handoff_id=', res.data && res.data.handoff_id); } catch (e) {}
                updateLog("✅ 已启动新 Profile 浏览器窗口，当前页面停止继续扫描", true);
                setHunterPaused('profile_switch', Math.max(15000, (Number((res.data || {}).handoff_timeout_seconds) || 300) * 1000));
                const closed = await waitForProfileHandoffAndClose(res.data || {});
                if (closed) return true;
                if (__CURRENT_PROFILE_ID__) {
                    updateLog("⚠️ 新 Profile 接管确认超时，旧 Profile 保持暂停，避免双窗口同时扫描。", true);
                    setHunterPaused('profile_switch_timeout', 15000);
                    return true;
                }
                clearHunterPause('profile_switch_recovered');
                releaseAgentRunning();
                updateLog("⚠️ 新 Profile 未确认接管，旧窗口恢复运行。", true);
                return false;
            }
            try { console.log('[Hunter诊断] switch_profile 后端返回非 success:', res && res.status); } catch (e) {}
        } catch (e) {
            try { console.log('[Hunter诊断] switch_profile 请求异常:', e && e.message, 'profile_id=', __CURRENT_PROFILE_ID__); } catch (_) {}
            if (__CURRENT_PROFILE_ID__) {
                updateLog("⚠️ Profile 切换请求失败，保持当前 Profile 暂停等待恢复。", true);
                setHunterPaused(reason === 'runtime_expired' ? 'runtime_expired' : 'profile_switch_failed', reason === 'runtime_expired' ? 15000 : PAUSE_MAX_DURATION);
                return true;
            }
            updateLog("⚠️ Profile 切换不可用，降级尝试 Cookie 兜底", true);
        }
        return false;
    }

    async function waitForProfileHandoffAndClose(data) {
        const handoffId = data && data.handoff_id ? String(data.handoff_id) : '';
        if (!handoffId || !data.close_old_after_ready) return false;
        const timeoutSeconds = Number(data.handoff_timeout_seconds) || 300;
        const deadline = Date.now() + Math.max(30000, timeoutSeconds * 1000);
        let closeRequested = false;
        while (Date.now() < deadline) {
            await sleepAnyState(2000 + Math.floor(Math.random() * 300));
            try {
                const status = await req('/api/profile_handoff/status', 'POST', {
                    auth_token: '',
                    handoff_id: handoffId,
                    current_profile_id: __CURRENT_PROFILE_ID__
                }, 1);
                if (status && status.close_current) {
                    if (!closeRequested) {
                        updateLog("New Profile is ready. Closing old Profile tab.", true);
                        const closeToken = status.close_token || '';
                        if (!closeToken) {
                            return false;
                        }
                        closeRequested = true;
                        window.dispatchEvent(new CustomEvent('xianyuHunterCloseCurrentTab', {
                            detail: { handoff_id: handoffId, profile_id: __CURRENT_PROFILE_ID__, close_token: closeToken }
                        }));
                        setTimeout(() => {
                            try { window.close(); } catch (e) {}
                        }, 600);
                    }
                    continue;
                }
                if (status && (status.status === 'expired' || status.status === 'ignored')) {
                    return false;
                }
            } catch (e) {
                await sleepAnyState(3000 + Math.floor(Math.random() * 500));
            }
        }
        return false;
    }

    async function switchAccount(returnURL, reason = 'risk_detected') {
    if (__SWITCHING_ACCOUNT__) {
        // Round 10 Bug 1 诊断日志：换号锁命中是"到点不切"的另一个常见诱因。
        // 一旦 __SWITCHING_ACCOUNT__ 卡死（finally 没跑到、上一轮换号未完成），
        // 后续所有 ensureAccountRuntime 触发的 switchAccount 都会立刻 return true，
        // 表面看起来"已经在切了"实际上谁也没切。
        try { console.log('[Hunter诊断] switchAccount 命中并发锁 __SWITCHING_ACCOUNT__=true，跳过本次换号 reason=', reason); } catch (e) {}
        console.log("[换号] 已有换号任务进行中");
        return true;
    }
    __SWITCHING_ACCOUNT__ = true;
    try { console.log('[Hunter诊断] switchAccount 开始 reason=', reason, 'profile_id=', __CURRENT_PROFILE_ID__, 'paused=', window.__HUNTER_PAUSED__); } catch (e) {}

    try {
        if (await switchProfileAccount(returnURL, reason)) {
            return true;
        }

        try { console.log('[Hunter诊断] switchProfileAccount 失败，进入 cookie 兜底分支 reason=', reason); } catch (e) {}
        updateLog("🔄 Profile 不可用，正在从 Cookie 兜底账号池获取新帐号...", true);
        let res = await req('/api/random_cookie');
        if (!res || res.status !== 'success' || !res.data) {
            updateLog("❌ 没有可用的帐号，所有帐号均已风控", true);
            return false; // 保留人工验证码流程。
        }

        const previousCookieId = __CURRENT_COOKIE_ID__;
        const newCookie = res.data;
        updateLog("🔑 已获取新帐号 (尾号:" + newCookie.phone_tail + ")，准备切换...", true);
        __CURRENT_PROFILE_ID__ = null;
        try { localStorage.removeItem('hunter_current_profile_id'); } catch(e) {}

        // 验证码弹窗先临时隐藏，退出入口才容易点到。
        const modalSelectors = [
            '.bx-pu-qrcode-wrap', '.nc_wrapper', '.su_captcha_container',
            '.geetest_panel', '.tcaptcha-panel', '[class*="captcha"]', '[id*="nc_"]'
        ];
        modalSelectors.forEach(sel => {
            const el = document.querySelector(sel);
            if (el) {
                el.style.display = 'none';
                el.setAttribute('data-hunter-hidden', '1');
            }
        });

        // 闲鱼退出入口的候选选择器。
        const logoutBtn = document.querySelector('[class*="logout"], [class*="sign-out"], [class*="退出登录"]');
        if (logoutBtn) {
            logoutBtn.click();
            await safeSleepNormal(1500, 300); // 留出页面响应时间。
        } else {
            // 没有退出入口时直接替换 cookie 并回到首页。
            updateLog("⚠️ 未找到退出按钮，直接清除登录状态", true);
            parseAndSetCookie(newCookie.cookie_text);
            __COOKIE_ID_PENDING_FUSE__ = previousCookieId;
            __CURRENT_COOKIE_ID__ = newCookie.id;
            try { localStorage.setItem('hunter_current_cookie_id', String(newCookie.id)); } catch(e) {}
            window.top.location.href = "https://www.goofish.com/";
            return true;
        }

        // 等待页面回到非登录页或首页。
        let attempts = 0;
        while (attempts < 30) {
            await safeSleepNormal(500, 100);
            // 登录按钮消失时视为已登出。
            const loginBtn = document.querySelector('[class*="login"], [class*="登录"]');
            if (!loginBtn) break;
            attempts++;
        }

        // 注入新 cookie。
        parseAndSetCookie(newCookie.cookie_text);
        __COOKIE_ID_PENDING_FUSE__ = previousCookieId;
        __CURRENT_COOKIE_ID__ = newCookie.id;
        try { localStorage.setItem('hunter_current_cookie_id', String(newCookie.id)); } catch(e) {}
        updateLog("✅ 新帐号已注入，返回任务页", true);

        // 回到被中断的搜索页。
        if (returnURL && returnURL.includes('goofish.com/search')) {
            window.top.location.href = returnURL;
        } else {
            window.top.location.href = "https://www.goofish.com/";
        }

        return true;
    } catch (e) {
        updateLog("❌ 换号失败: " + e.message, true);
        return false;
    } finally {
        __SWITCHING_ACCOUNT__ = false;
    }
}
    async function humanDrag(dragBtn, containerEl, percentX, percentY) {
        const btnRect = dragBtn.getBoundingClientRect();
        const containerRect = containerEl.getBoundingClientRect();
        const startX = btnRect.left + btnRect.width / 2;
        const startY = btnRect.top + btnRect.height / 2;
        const endX = containerRect.left + (containerRect.width * percentX / 100);
        const endY = startY + (Math.random() * 10 - 5);

        dragBtn.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true, clientX: startX, clientY: startY }));
        dragBtn.dispatchEvent(new MouseEvent('mouseover', { bubbles: true, clientX: startX, clientY: startY }));
        dragBtn.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, clientX: startX, clientY: startY }));

        await safeSleepNormal(150, 40);

        let pointsCount = Math.floor(randomNormal(50, 10)); 
        let trajectory = generateBezierTrajectory(startX, startY, endX, endY, pointsCount);

        for (let point of trajectory) {
            dragBtn.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: point.x, clientY: point.y }));
            await safeSleepNormal(12, 3); 
        }

        await safeSleepNormal(200, 50);
        let finalPoint = trajectory[trajectory.length - 1];
        dragBtn.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: finalPoint.x, clientY: finalPoint.y }));
    }

    function initUI() {
        if (window !== window.top) return;
        if (!document.body) { setTimeout(initUI, 100); return; }
        if (panel && !document.body.contains(panel)) {
            document.body.appendChild(panel);
            return;
        }
        if (panel) return;

        panel = document.createElement('div');
        panel.style.cssText = `
            position: fixed; bottom: 20px; left: 20px; z-index: 999999;
            background: rgba(0, 0, 0, 0.85); color: #00FF00;
            padding: 12px 18px; border-radius: 10px; font-family: monospace;
            font-size: 14px; box-shadow: 0 4px 15px rgba(0,0,0,0.4); pointer-events: none;
            border: 1px solid #00FF00; font-weight: bold;
        `;
        panel.innerHTML = '🤖 猎手引擎: 工业级启动...';
        document.body.appendChild(panel);
    }

    function updateLog(msg, isAlert = false) {
        console.log(`[闲鱼猎手] ${msg}`);
        initUI(); 
        if (window.__HUNTER_PAUSED__ && !isAlert) return;
        if (panel) {
            panel.innerHTML = `🤖 猎手引擎: ${msg}`;
            if (isAlert) {
                panel.style.background = 'rgba(255, 0, 0, 0.95)';
                panel.style.border = '3px solid #FFF';
                panel.style.color = '#FFFFFF';
            }
        }
    }
    
    async function req(endpoint, method="GET", data=null, maxRetries=3) {
        if (__HUNTER_SETUP_MODE__ && !['/api/report_captcha', '/api/get_captcha_result', '/api/alert'].includes(endpoint)) {
            return null;
        }
        const isWhiteList = ['/api/report_captcha', '/api/get_captcha_result', '/api/alert', '/api/sync_state', '/api/profile_handoff/status'].includes(endpoint);
        await new Promise(r => setTimeout(r, Math.random() * 500 + 100));

        for (let attempt = 1; attempt <= maxRetries; attempt++) {
            if (window.__HUNTER_PAUSED__ && !isWhiteList) {
                return new Promise((resolve) => { setTimeout(() => resolve(null), 30000); });
            }
            try {
                const timeoutMs = endpoint === '/api/upload_item' ? 20000 : 12000;
                const response = await backendRequest(endpoint, method, data, timeoutMs);
                if (!response.ok) {
                    throw new Error(response.reason || `backend_http_${response.status || 0}`);
                }
                const text = response.text || '';

                if (window.__HUNTER_PAUSED__ && !isWhiteList) return;

                let json;
                try { json = JSON.parse(text); } catch(e) { return text; }

                let retStr = JSON.stringify(json.ret || []);
                if (retStr.includes("FAIL_SYS_USER_VALIDATE")) {
                    updateLog("🚨 警告！API接口底层抛出 FAIL_SYS_USER_VALIDATE，遭遇系统级验证拦截！", true);
                    setHunterPaused('api_waf_block');
                    req('/api/alert', 'POST', {
                        auth_token: '',
                        type: "API_WAF_BLOCK",
                        reason: "FAIL_SYS_USER_VALIDATE",
                        url: window.location.href
                    }).catch(()=>{});
                    return null; 
                }
                return json;

            } catch (err) {
                if (window.__HUNTER_PAUSED__ && !isWhiteList) return;
                if (attempt < maxRetries) {
                    let delay = Math.min(10000 * Math.pow(2, attempt - 1), 60000);
                    updateLog(`⚠️ 网络波动，${delay/1000}秒后重试...`);
                    await safeSleepNormal(delay, delay * 0.1);
                } else { throw err; }
            }
        }
    }

    let __LAST_CONTROL_CHECK__ = 0;

    function syncState(state, keyword = "", timeLeft = 0, extra = {}) {
        req('/api/sync_state', 'POST', {
            auth_token: '',
            state: state,
            keyword: keyword || "",
            time_left: Math.max(0, Number(timeLeft) || 0),
            message: extra.message || "",
            sleep_type: extra.sleep_type || "",
            poll_min: Number(extra.poll_min) || 0,
            poll_max: Number(extra.poll_max) || 0,
            rest_time: Number(extra.rest_time) || 0,
            next_index: Number(extra.next_index) || 0,
            total_tasks: Number(extra.total_tasks) || 0
        }).catch(()=>{});
    }

    async function ensureCrawlerEnabled(forceCheck = false) {
        const now = Date.now();
        if (!forceCheck && now - __LAST_CONTROL_CHECK__ < 4000) return true;
        __LAST_CONTROL_CHECK__ = now;

        try {
            const status = await req('/api/system_status', 'GET', null, 1);
            if (status && status.enabled === false) {
                const msg = "⏸️ 指挥端已停止爬虫，暂停扫描与跳转，等待启动指令...";
                updateLog(msg);
                syncState('stopped', '', 0, { message: '爬虫已停止，等待启动指令', sleep_type: 'manual_stop' });
                window.__AGENT_RUNNING__ = false;
                setTimeout(() => {
                    if (!window.__HUNTER_PAUSED__) executeSwitchAndRun();
                }, 5000);
                return false;
            }
        } catch (e) {
            updateLog("⚠️ 无法确认启停状态，保持当前生命周期...");
        }
        return true;
    }

    let __LAST_RUNTIME_CHECK__ = 0;

    async function ensureAccountRuntime(forceCheck = false) {
        if (!__CURRENT_PROFILE_ID__) {
            // Round 10 Bug 1 诊断日志：profile_id 丢失是"到点不切"最常见诱因之一。
            // 跨域跳转 + localStorage 隔离时，__CURRENT_PROFILE_ID__ 会变成 null，
            // 导致 ensureAccountRuntime 静默 return true，永远查不到 expired。
            try { console.log('[Hunter诊断] ensureAccountRuntime 早返：profile_id=null forceCheck=', forceCheck, 'href=', location.href); } catch (e) {}
            return true;
        }
        const now = Date.now();
        if (!forceCheck && now - __LAST_RUNTIME_CHECK__ < 10000) return true;
        __LAST_RUNTIME_CHECK__ = now;

        try {
            const res = await req('/api/account_runtime/check', 'POST', {
                auth_token: '',
                profile_id: __CURRENT_PROFILE_ID__
            }, 1);
            const data = res && res.data ? res.data : null;
            if (!data || !data.expired) return true;
            // Round 10 Bug 1 诊断日志：backend 返回 expired=true 时立刻落盘，
            // 跟"⏱️ 当前账号已达到固定运行时间"这条 updateLog 互为印证。
            try { console.log('[Hunter诊断] expired=true profile_id=', __CURRENT_PROFILE_ID__, 'duration=', data.run_duration_seconds, 'elapsed=', data.elapsed_seconds, 'started_at=', data.run_started_at); } catch (e) {}
            updateLog(`⏱️ 当前账号已达到固定运行时间 ${data.run_duration_seconds} 秒，自动切换账号...`, true);
            const switched = await switchAccount(window.location.href, 'runtime_expired');
            if (!switched) {
                try { console.log('[Hunter诊断] switchAccount 返回 false，没有可用账号'); } catch (e) {}
                updateLog("⚠️ 固定运行时间已到，但没有可用账号可切换，继续保持当前账号。", true);
                return true;
            }
            return false;
        } catch (e) {
            try { console.log('[Hunter诊断] ensureAccountRuntime 异常:', e && e.message); } catch (_) {}
            updateLog("⚠️ 无法确认账号固定运行时间，保持当前生命周期...");
            return true;
        }
    }

    async function handleCaptchaAndReport() {
        if (window.__CAPTCHA_REPORTED__) return;
        window.__CAPTCHA_REPORTED__ = true;
        updateLog("🕵️ 正在潜入底层提取验证码画面...", true);
        await new Promise(r => setTimeout(r, 1500));

        let b64 = ""; let targetEl = null;
        let img = document.querySelector('.bx-pu-qrcode-wrap img[src^="data:image"]');
        if (img) { b64 = img.src; targetEl = img; }
        else {
            let canvas = document.querySelector('#nc_1_wrapper canvas, .su_captcha_container canvas');
            if (canvas && canvas.width > 0) { b64 = canvas.toDataURL('image/png'); targetEl = canvas; }
        }

        if (!b64 || !targetEl) { updateLog("❌ 画面提取失败，维持物理挂起保护状态", true); return; }

        try {
            await req('/api/report_captcha', 'POST', { auth_token: '', image_base64: b64 });
            updateLog("📡 验证码已传输至指挥官终端！请求火力覆盖...", true);
        } catch (e) { updateLog("❌ 卫星通信失败", true); return; }

        const captchaDeadline = Date.now() + PAUSE_MAX_DURATION;
        while (true) {
            if (Date.now() > captchaDeadline) {
                updateLog("⏱️ 验证码等待超时，停止轮询，等待自动恢复或下一次风控上报。", true);
                window.__CAPTCHA_REPORTED__ = false;
                return;
            }
            await new Promise(r => setTimeout(r, 800));
            try {
                let res = await req('/api/get_captcha_result');
                if (res && res.status === 'solved') {
                    updateLog(`🎯 锁定坐标 X:${res.x.toFixed(2)}%, Y:${res.y.toFixed(2)}%，执行致命打击！`, true);
                    let sliderBtn = document.querySelector('#nc_1_n1z, .slidetounlock, .nc_iconfont'); 
                    if (sliderBtn) await humanDrag(sliderBtn, targetEl, res.x, res.y);
                    else humanClick(targetEl, res.x, res.y);
                    updateLog("✅ 射击完毕！5秒后自动刷新战场...", true);
                    await new Promise(r => setTimeout(r, 5000));
                    window.top.location.reload(); return;
                }
                if (res && res.status === 'cancelled') {
                    updateLog("⏸️ App 已取消验证码处理，当前页面保持挂起，等待自动恢复或换号。", true);
                    window.__CAPTCHA_REPORTED__ = false;
                    return;
                }
            } catch(e) {}
        }
    }

    async function checkRisk() {
        if (window.__HUNTER_PAUSED__) return true;
        if (__RISK_SWITCH_IN_PROGRESS__) return true;
        if (__RISK_CHECK_RUNNING__) return false;
        __RISK_CHECK_RUNNING__ = true;
        try {
        let isBlocked = false; let reason = "";
        let riskScore = 0;
        const signals = [];
        const pushSignal = (level, score, reasonText, extra = {}) => {
            riskScore += score;
            signals.push(Object.assign({ level, score, reason: reasonText }, extra));
        };

        const highRiskSelectors = [
            '.bx-pu-qrcode-wrap',
            '.nc_wrapper',
            '.su_captcha_container',
            '.geetest_panel',
            '.tcaptcha-panel',
            '.yidun-slider',
            '.yidun-captcha',
            '#nc_1'
        ];
        for (let sel of highRiskSelectors) {
            const el = document.querySelector(sel);
            if (el && visible(el) && hasCaptchaStructure(el)) {
                pushSignal('high', 4, `验证码DOM:${sel}`, { selector: sel, element: describeRiskElement(el) });
                break;
            }
        }

        const mediumRiskSelectors = [ '.security-check', '.risk-notice', '[id*="captcha"]', '[id*="nc_"]' ];
        for (let sel of mediumRiskSelectors) {
            const el = document.querySelector(sel);
            if (el && visible(el)) {
                const structured = hasCaptchaStructure(el);
                pushSignal(structured ? 'high' : 'medium', structured ? 3 : 1, `${structured ? '验证码结构DOM' : '疑似风控DOM'}:${sel}`, { selector: sel, element: describeRiskElement(el) });
                break;
            }
        }

        const iframes = document.querySelectorAll('iframe');
        for (let ifr of iframes) {
            const src = (ifr.src || "").toLowerCase(); const id = (ifr.id || "").toLowerCase();
            if (src.includes('_____tmd_____') || src.includes('punish') || src.includes('baxia') || src.includes('sufei') || id.includes('baxia') || id.includes('sufei')) {
                pushSignal('high', 4, '风控Iframe', { src: ifr.src || '', id: ifr.id || '' });
                break;
            }
            if (src.includes('security')) {
                pushSignal('medium', 1, '疑似安全Iframe', { src: ifr.src || '', id: ifr.id || '' });
                break;
            }
        }

        if (document.body && document.body.innerText) {
            const bodyText = document.body.innerText;
            const highRiskTexts = ['访问被拒绝', '滑动验证', '拼图验证', '点选验证', '人机验证', '行为验证', '向右滑动'];
            for (let txt of highRiskTexts) {
                if (bodyText.includes(txt)) { pushSignal('high', 4, `风控文案:${txt}`, { value: txt }); break; }
            }
            const mediumRiskTexts = ['访问受限', '安全提示', '风险'];
            for (let txt of mediumRiskTexts) {
                if (bodyText.includes(txt)) { pushSignal('medium', 1, `疑似风控文案:${txt}`, { value: txt }); break; }
            }
            const lowRiskTexts = ['系统繁忙', '稍后再试'];
            for (let txt of lowRiskTexts) {
                if (bodyText.includes(txt)) { pushSignal('low', 0.5, `弱异常文案:${txt}`, { value: txt }); break; }
            }
        }

        const riskPath = `${location.hostname || ''}${location.pathname || ''}`.toLowerCase();
        if (/(?:^|[./_-])(punish|captcha|baxia|sufei)(?:[./?&=_-]|$)/.test(riskPath)) {
            pushSignal('high', 4, '风控URL', { value: riskPath });
        } else if (/(?:^|[./_-])(verify|security)(?:[./?&=_-]|$)/.test(riskPath)) {
            pushSignal('medium', 1, '疑似安全校验URL', { value: riskPath });
        }

        const hasHighSignal = signals.some(s => s.level === 'high');
        const hasStructuredSignal = signals.some(s => /验证码结构DOM|验证码DOM/.test(s.reason || ''));
        const mediumScore = signals.reduce((sum, s) => sum + (s.level !== 'high' ? s.score : 0), 0);
        if (hasHighSignal && (riskScore >= 4 || hasStructuredSignal)) {
            isBlocked = true;
        } else if (mediumScore >= 3) {
            isBlocked = false;
        }
        logRiskDiagnosis(signals, riskScore, isBlocked);
        reason = signals.map(s => s.reason).join(' + ') || '未知风控信号';

        if (isBlocked) {
    // 风控出现后先走自动换号。
    __RISK_SWITCH_IN_PROGRESS__ = true;
    const switched = await switchAccount(window.location.href);
    __RISK_SWITCH_IN_PROGRESS__ = false;
    if (switched) {
        // 只让被替换下来的旧账号进入风控冷却。
        const fuseCookieId = __COOKIE_ID_PENDING_FUSE__;
        __COOKIE_ID_PENDING_FUSE__ = null;
        if (fuseCookieId) {
            req('/api/cookie_fuse', 'POST', { 
                auth_token: '',
                cookie_id: fuseCookieId
            }).catch(()=>{});
        }
        // 页面即将跳转，当前检测流程可以结束。
        return true;
    }
    
    // 换号失败时进入人工验证码流程。
    setHunterPaused('risk_or_captcha');
    updateLog(`🛑 风控挂起，原因: [${reason}]，5分钟后自动恢复`, true);
    req('/api/alert', 'POST', { auth_token: '', type: "RISK_DETECTED", reason: reason, url: window.location.href }).catch(()=>{});
    handleCaptchaAndReport();
    return true;
}
        return false;
        } finally {
            __RISK_CHECK_RUNNING__ = false;
            if (!__SWITCHING_ACCOUNT__) __RISK_SWITCH_IN_PROGRESS__ = false;
        }
    }

    const FALLBACK_ITEM_IMAGE = 'https://img.alicdn.com/tfs/TB1O4sEwpXXXXbZXpXXXXXXXXXX-200-200.png';

    function normalizeItemImageUrl(rawUrl) {
        let url = String(rawUrl || '').trim();
        if (!url) return '';
        if ((url.startsWith('"') && url.endsWith('"')) || (url.startsWith("'") && url.endsWith("'"))) {
            url = url.slice(1, -1).trim();
        }
        const lower = url.toLowerCase();
        if (
            lower.startsWith('data:image') ||
            lower.startsWith('blob:') ||
            lower.startsWith('about:') ||
            lower.includes('transparent') ||
            lower.includes('blank.gif') ||
            lower.includes('placeholder')
        ) {
            return '';
        }
        if (url.startsWith('//')) return 'https:' + url;
        if (url.startsWith('/')) return location.origin + url;
        if (url.startsWith('http://')) return 'https://' + url.slice(7);
        if (/^[a-z0-9.-]+\.[a-z]{2,}\//i.test(url)) return 'https://' + url;
        if (!/^https:\/\//i.test(url)) return '';
        return url;
    }

    function firstSrcsetUrl(srcset) {
        const raw = String(srcset || '').trim();
        if (!raw) return '';
        const first = raw.split(',').map(part => part.trim()).find(Boolean);
        return first ? first.split(/\s+/)[0] : '';
    }

    function imageElementScore(el) {
        if (!el) return 0;
        const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : { width: 0, height: 0 };
        const width = Math.max(Number(rect.width) || 0, Number(el.naturalWidth) || 0, Number(el.clientWidth) || 0);
        const height = Math.max(Number(rect.height) || 0, Number(el.naturalHeight) || 0, Number(el.clientHeight) || 0);
        if (width <= 0 || height <= 0) return 0;
        const maxSide = Math.max(width, height);
        const minSide = Math.min(width, height);
        let score = Math.min(100, (width * height) / 120);
        if (maxSide < 50 || minSide < 40) score -= 90;
        if (width >= 80 && height >= 80) score += 80;
        const ratio = width / height;
        if (ratio >= 0.55 && ratio <= 1.9) score += 20;
        const classText = [
            el.className,
            el.parentElement && el.parentElement.className,
            el.closest && el.closest('[class*="feeds-image-container"]') ? 'feeds-image-container' : '',
        ].join(' ').toLowerCase();
        if (classText.includes('feeds-image')) score += 220;
        if (classText.includes('feeds-image-container')) score += 160;
        return score;
    }

    function imageUrlScore(url) {
        const lower = String(url || '').toLowerCase();
        if (!lower) return -999;
        if (/(?:^|[\W_])(avatar|logo|icon|sprite|qrcode|qr_|captcha|loading|default|empty|transparent|blank|placeholder)(?:[\W_]|$)/.test(lower)) {
            return -180;
        }
        let score = 0;
        if (/\/bao\/uploaded\/|\/imgextra\/|\/i\d+\//.test(lower)) score += 140;
        if (/\/bao\/uploaded\/.*xy_item/.test(lower)) score += 240;
        if (/xy_item\.(heic|jpg|jpeg|png|webp)/.test(lower)) score += 180;
        if (/_\d+x\d+q\d+\.(jpg|jpeg|png|webp|heic)/.test(lower)) score += 60;
        if (/\/\/(img|gw|g)\.alicdn\.com\//.test(lower)) score += 90;
        if (/alicdn|alicdnusercontent|taobaocdn/.test(lower)) score += 50;
        if (/\.(jpg|jpeg|png|webp|heic)(_|\.|\?|$)/.test(lower)) score += 25;
        if (/_\d+x\d+/.test(lower) || /_\d+x\d+q\d+/i.test(lower)) score += 15;
        return score;
    }

    function collectImageUrls(img) {
        const urls = [];
        if (!img) return urls;
        [
            'data-src',
            'data-ks-lazyload',
            'data-lazy-src',
            'data-original',
            'data-img',
            'data-image',
            'data-url',
            'data-lazyload',
            'data-oss-src',
            'src',
        ].forEach(attr => urls.push(img.getAttribute(attr)));
        urls.push(firstSrcsetUrl(img.getAttribute('srcset')));
        urls.push(img.currentSrc);
        urls.push(img.src);
        const source = img.closest('picture') ? img.closest('picture').querySelector('source') : null;
        if (source) urls.push(firstSrcsetUrl(source.getAttribute('srcset')));
        return urls;
    }

    function pickItemImageUrl(linkEl) {
        const candidates = [];
        if (!linkEl) return FALLBACK_ITEM_IMAGE;

        const directFeedImg = linkEl.querySelector('[class*="feeds-image-container"] img, img[class*="feeds-image"]');
        if (directFeedImg) {
            const feedCandidates = collectImageUrls(directFeedImg)
                .map(normalizeItemImageUrl)
                .filter(Boolean)
                .sort((a, b) => imageUrlScore(b) - imageUrlScore(a));
            const bestFeedUrl = feedCandidates.find(url => imageUrlScore(url) >= 100);
            if (bestFeedUrl) return bestFeedUrl;
        }

        const scopes = [linkEl];
        let parent = linkEl.parentElement;
        for (let depth = 0; parent && parent !== document.body && depth < 4; depth += 1) {
            const imgCount = parent.querySelectorAll('img').length;
            const linkCount = parent.querySelectorAll('a').length;
            if (imgCount > 0 && imgCount <= 8 && linkCount <= 6) {
                scopes.push(parent);
            }
            parent = parent.parentElement;
        }
        const uniqueScopes = Array.from(new Set(scopes));

        uniqueScopes.forEach((scope, scopeIndex) => {
            Array.from(scope.querySelectorAll('img')).forEach((img, imgIndex) => {
                collectImageUrls(img).forEach((rawUrl, urlIndex) => {
                    const normalized = normalizeItemImageUrl(rawUrl);
                    if (!normalized) return;
                    candidates.push({
                        url: normalized,
                        score: imageUrlScore(normalized) + imageElementScore(img) - scopeIndex * 20 - imgIndex * 3 - urlIndex,
                    });
                });
            });

            Array.from(scope.querySelectorAll('[style*="background"]')).forEach((el, bgIndex) => {
                const match = String(el.getAttribute('style') || '').match(/url\((['"]?)(.*?)\1\)/i);
                if (!match) return;
                const normalized = normalizeItemImageUrl(match[2]);
                if (!normalized) return;
                candidates.push({
                    url: normalized,
                    score: imageUrlScore(normalized) + imageElementScore(el) - scopeIndex * 20 - bgIndex * 5,
                });
            });
        });

        const deduped = [];
        const seen = new Set();
        candidates
            .sort((a, b) => b.score - a.score)
            .forEach(candidate => {
                if (seen.has(candidate.url)) return;
                seen.add(candidate.url);
                deduped.push(candidate);
            });

        const best = deduped.find(candidate => candidate.score >= 50);
        if (best) {
            return best.url;
        }
        return FALLBACK_ITEM_IMAGE;
    }

    function extractItems() {
        if (window.__HUNTER_PAUSED__) return [];
        const results = [];
        const seen = new Set();
        document.querySelectorAll('a[href]').forEach(a => {
            const href = a.href || "";
            const idMatch = href.match(/[?&]id=(\d+)/) || href.match(/\/item\/(\d+)/) || href.match(/itemId=(\d+)/);
            if (!idMatch) return;
            const id = idMatch[1];
            if (!id || seen.has(id)) return;

            let scope = a;
            let parent = a.parentElement;
            for (let depth = 0; parent && parent !== document.body && depth < 5; depth += 1) {
                const parentText = parent.innerText || "";
                const linkCount = parent.querySelectorAll('a[href]').length;
                if ((parentText.includes('¥') || parentText.includes('￥')) && linkCount <= 8) {
                    scope = parent;
                    break;
                }
                parent = parent.parentElement;
            }

            const text = (scope.innerText || a.innerText || "").replace(/\s+/g, " ").trim();
            const priceMatch = text.match(/[¥￥]\s*([0-9]+(?:\.[0-9]+)?)/);
            if (!priceMatch) return;

            const price = parseFloat(priceMatch[1]);
            if (!Number.isFinite(price)) return;

            let title = text
                .slice(0, Math.max(0, priceMatch.index || 0))
                .replace(/包邮/g, '')
                .replace(/全新/g, '')
                .trim();
            if (!title) {
                title = (a.getAttribute('title') || a.getAttribute('aria-label') || a.innerText || '').replace(/\s+/g, ' ').trim();
            }
            title = title.replace(/[¥￥].*$/, '').trim();

            let want_count = "0";
            const wantMatch = text.match(/(\d+)人想要/) || text.match(/(\d+)人浏览/) || text.match(/想要\s*(\d+)/);
            if (wantMatch) want_count = wantMatch[1];

            if (title) {
                seen.add(id);
                results.push({
                    item_id: id,
                    title: title.substring(0, 100),
                    price,
                    image_url: pickItemImageUrl(scope),
                    want_count,
                });
            }
        });
        return results;
    }

    async function runAgent() {
        if (__HUNTER_SETUP_MODE__) {
            updateLog("账号配置模式：已加载脚本，正在检测登录状态...");
            handleSetupMode();
            return;
        }
        // 单页面并发锁，同一个页面只执行一次扫描流程。
        if (window.__AGENT_RUNNING__) return;
        window.__AGENT_RUNNING__ = true;

        if (!(await ensureMonitorLoginReady({ report: false }))) {
            releaseAgentRunning();
            setTimeout(() => { if (!window.__HUNTER_PAUSED__) runAgent(); }, 5000);
            return;
        }

        if (await checkRisk()) { 
            window.__AGENT_RUNNING__ = false; 
            return; 
        }

        if (!(await ensureAccountRuntime(true))) { releaseAgentRunning(); return; }
        if (!(await ensureCrawlerEnabled(true))) { releaseAgentRunning(); return; }

        updateLog("连接中枢...");
        const urlParams = new URLSearchParams(window.location.search);
        const currentKeyword = urlParams.get('q');

        if (currentKeyword) {
            syncState('scanning', currentKeyword, 0, { message: `正在扫描 [${currentKeyword}]` });
            updateLog(`正在扫描: [${currentKeyword}]`);
            
            // ==============================================================
            // 搜索结果页的随机游走滚动
            // ==============================================================
            let maxScrollHeight = document.body.scrollHeight - window.innerHeight;
            let currentScroll = 0;
            // 本轮滚动停顿次数。
            let wanderSteps = Math.floor(Math.random() * 5) + 3; 

            for (let i = 0; i < wanderSteps; i++) {
                if (window.__HUNTER_PAUSED__) break;
                if (!(await ensureAccountRuntime())) { releaseAgentRunning(); return; }
                if (!(await ensureCrawlerEnabled())) { releaseAgentRunning(); return; }
                
                // 多数时间向下浏览，少量回滚。
                let scrollDirection = Math.random() > 0.8 ? -1 : 1;
                // 单次滚动幅度保持随机。
                let scrollAmount = (Math.random() * 500 + 100) * scrollDirection;
                
                currentScroll = Math.max(0, Math.min(maxScrollHeight, currentScroll + scrollAmount));
                window.scrollTo({ top: currentScroll, behavior: 'smooth' });
                
                // 滚动后停顿一小段时间。
                await safeSleepNormal(1200 + Math.random() * 800, 300);
            }
            
            // 游走结束后有一定概率触底，触发更多结果加载。
            if (Math.random() > 0.5) {
                window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
                await safeSleepNormal(1500, 400);
            }
            // ==============================================================
            
            if (!(await ensureAccountRuntime(true))) { releaseAgentRunning(); return; }
            if (!(await ensureCrawlerEnabled(true))) { releaseAgentRunning(); return; }
            const items = extractItems();
            if (window.__HUNTER_PAUSED__) { window.__AGENT_RUNNING__ = false; return; }

            updateLog(`榨取到 ${items.length} 个数据，上传中...`);
            for(let item of items) {
                if (window.__HUNTER_PAUSED__) { window.__AGENT_RUNNING__ = false; return; }
                if (!(await ensureAccountRuntime())) { releaseAgentRunning(); return; }
                if (!(await ensureCrawlerEnabled())) { releaseAgentRunning(); return; }
                await new Promise(r => setTimeout(r, Math.random() * 300 + 50));
                try {
                    await req('/api/upload_item', 'POST', { auth_token: '', keyword: currentKeyword, item_data: item, scrape_timestamp: Math.floor(Date.now() / 1000) });
                } catch (err) {
                    updateLog(`⚠️ 上传单条数据网络超时，跳过并继续保持生命周期...`);
                }
            }
        }
        
        let rulesRes, settingsRes;
        try {
            rulesRes = await req('/api/rules');
            settingsRes = await req('/api/settings');
            req('/api/heartbeat', 'POST').catch(e=>{});
        } catch(e) {
            updateLog("⚠️ 中枢连接失败，等待自动重试...");
            window.__AGENT_RUNNING__ = false;
            if (!window.__HUNTER_PAUSED__) setTimeout(() => window.top.location.reload(), 10000); return;
        }

        if (!rulesRes || !rulesRes.data) {
            updateLog("💤 无法获取规则数据，可能网络阻塞...");
            window.__AGENT_RUNNING__ = false;
            if (!window.__HUNTER_PAUSED__) setTimeout(() => window.top.location.reload(), 10000); return;
        }

        const tasks = rulesRes.data.map(r => r.keyword);
        const settings = settingsRes.data || {poll_min: 10, poll_max: 20, rest_time: 30};

        if (tasks.length === 0) {
            syncState('idle', '', 30, { message: '未部署规则，待命中', sleep_type: 'no_rules' });
            updateLog("💤 未部署规则，待命...");
            window.__AGENT_RUNNING__ = false;
            setTimeout(() => window.top.location.reload(), 30000);
            return;
        }

        let nextIdx = parseInt(localStorage.getItem('next_task_idx')) || 0;
        if (nextIdx >= tasks.length) {
            localStorage.setItem('next_task_idx', 0);
            let restLeft = Number(settings.rest_time) || 30;
            syncState('resting', '', restLeft, {
                message: `本轮巡航完毕，大轮询休眠 ${restLeft} 秒`,
                sleep_type: 'round_rest',
                rest_time: settings.rest_time,
                total_tasks: tasks.length
            });
            const restTimer = setInterval(async () => {
                if (await checkRisk()) { clearInterval(restTimer); releaseAgentRunning(); return; }
                if (!(await ensureAccountRuntime())) { clearInterval(restTimer); releaseAgentRunning(); return; }
                if (!(await ensureCrawlerEnabled())) { clearInterval(restTimer); releaseAgentRunning(); return; }
                restLeft--;
                req('/api/heartbeat', 'POST').catch(()=>{});
                if(restLeft > 0) {
                    updateLog(`🏁 本轮巡航完毕，防风控大休眠: ${restLeft} 秒`);
                    syncState('resting', '', restLeft, {
                        message: `本轮巡航完毕，大轮询休眠 ${restLeft} 秒`,
                        sleep_type: 'round_rest',
                        rest_time: settings.rest_time,
                        total_tasks: tasks.length
                    });
                }
                else {
                    clearInterval(restTimer);
                    if (!(await ensureAccountRuntime(true))) { releaseAgentRunning(); return; }
                    if (!(await ensureCrawlerEnabled(true))) { releaseAgentRunning(); return; }
                    syncState('scanning', tasks[0], 0, { message: `大轮询休眠结束，准备扫描 [${tasks[0]}]` });
                    // 修法 H1：所有跨页面跳转都注入 hunter_profile_id，
                    // 防止跨 origin 跳转 + localStorage 隔离时 profile_id 丢失。
                    window.top.location.href = appendProfileToUrl(`https://www.goofish.com/search?q=${encodeURIComponent(tasks[0])}`);
                }
            }, 1000);
            return;
        }

        const nextKeyword = tasks[nextIdx];
        localStorage.setItem('next_task_idx', nextIdx + 1);

        const pollMin = Number(settings.poll_min) || 10;
        const pollMax = Number(settings.poll_max) || pollMin;
        const baseSleep = Math.max(0, pollMax - pollMin);
        const sleepTime = Math.floor(pollMin + (Math.random() * baseSleep * 0.5));

        syncState('sleeping', nextKeyword, sleepTime, {
            message: `准备扫描 [${nextKeyword}]，普通休眠 ${sleepTime} 秒`,
            sleep_type: 'keyword_sleep',
            poll_min: pollMin,
            poll_max: pollMax,
            rest_time: settings.rest_time,
            next_index: nextIdx + 1,
            total_tasks: tasks.length
        });
        updateLog(`⏳ 准备收割 [${nextKeyword}]，随机伪装休眠: ${sleepTime} 秒`);

        const targetTime = Date.now() + sleepTime * 1000;
        let lastSyncTimeLeft = sleepTime; 

        const timer = setInterval(async () => {
            if (await checkRisk()) { clearInterval(timer); releaseAgentRunning(); return; }
            if (!(await ensureAccountRuntime())) { clearInterval(timer); releaseAgentRunning(); return; }
            if (!(await ensureCrawlerEnabled())) { clearInterval(timer); releaseAgentRunning(); return; }

            const now = Date.now();
            let timeLeft = Math.ceil((targetTime - now) / 1000);

            req('/api/heartbeat', 'POST').catch(()=>{});

            if(timeLeft > 0) {
                updateLog(`⏳ 准备收割 [${nextKeyword}]，随机伪装休眠: ${timeLeft} 秒`);

                if (lastSyncTimeLeft - timeLeft >= 5) {
                    syncState('sleeping', nextKeyword, timeLeft, {
                        message: `准备扫描 [${nextKeyword}]，普通休眠 ${timeLeft} 秒`,
                        sleep_type: 'keyword_sleep',
                        poll_min: pollMin,
                        poll_max: pollMax,
                        rest_time: settings.rest_time,
                        next_index: nextIdx + 1,
                        total_tasks: tasks.length
                    });
                    lastSyncTimeLeft = timeLeft; 
                }
            } else { 
                clearInterval(timer); 
                if (!(await ensureAccountRuntime(true))) { releaseAgentRunning(); return; }
                if (!(await ensureCrawlerEnabled(true))) { releaseAgentRunning(); return; }
                syncState('scanning', nextKeyword, 0, { message: `正在跃迁至 [${nextKeyword}]` });
                updateLog(`🚀 正在跃迁至战场...`);
                const randomParam = Math.random().toString(36).substring(7);
                // 修法 H1：跨关键词跳转保留 hunter_profile_id，避免 profile_id 丢失。
                window.top.location.href = appendProfileToUrl(`https://www.goofish.com/search?q=${encodeURIComponent(nextKeyword)}&t=${randomParam}`);
            }
        }, 1000 + Math.floor(Math.random() * 500));
    }

    async function executeSwitchAndRun() {
        if (await checkRisk()) return;
        if (!(await ensureAccountRuntime(true))) return;
        if (!(await ensureCrawlerEnabled())) return;
        try {
            let isSearchPage = window.location.href.includes('search');
            if (!isSearchPage && !document.querySelector('span[class*="search-select-title--"]')) {
                updateLog("🏠 当前不在搜索页，唤醒主程序获取任务..."); runAgent(); return;
            }
            updateLog("🕵️ 扫描顶部菜单，确认排序状态...");
            let titleSpans = Array.from(document.querySelectorAll('span[class*="search-select-title--"]'));
            if (titleSpans.length === 0) { runAgent(); return; }

            if (titleSpans.some(span => span.textContent.trim() === "最新")) {
                updateLog("✅ 当前已是【最新】排序，开始收割！"); runAgent(); return;
            }
            let newPublishSpan = titleSpans.find(span => span.textContent.trim() === "新发布");
            if (newPublishSpan) {
                updateLog("👉 锁定【新发布】，触发下拉菜单...");
                let containerDiv = newPublishSpan.closest('div[class*="search-select-title-container"]') || newPublishSpan.parentElement;
                containerDiv.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true }));
                containerDiv.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));

                let retry = 40;
                while (retry > 0) {
                    if (await checkRisk()) return;
                    await safeSleepNormal(100, 20);
                    let options = Array.from(document.querySelectorAll('div[class*="search-select-item--"]'));
                    let latestOption = options.find(el => el.textContent.trim() === "最新");
                    if (latestOption) {
                        updateLog("🎯 揪出隐藏的【最新】，实施拟真点击！");
                        latestOption.style.cssText = "display: block !important; z-index: 99999 !important; font-weight: bold !important;";
                        humanClick(latestOption);
                        updateLog("⏳ 强锁完成，休眠等待洗牌...");
                        await safeSleepNormal(2500, 500);
                        if (!window.__HUNTER_PAUSED__) runAgent(); return;
                    }
                    retry--;
                }
                updateLog("❌ 超时未找到最新选项，强行抓取保底..."); if (!window.__HUNTER_PAUSED__) runAgent();
            } else { if (!window.__HUNTER_PAUSED__) runAgent(); }
        } catch (error) {
            updateLog(`❌ 致命排序错误: ${error.message}，强制启动主程序！`); if (!window.__HUNTER_PAUSED__) runAgent();
        }
    }

    window.addEventListener('load', async () => {
        if (isEmbeddedFrame()) {
            startFrameQuickLoginAutoClickLoop();
            return;
        }
        initUI();
        if (__HUNTER_SETUP_MODE__) {
            handleSetupMode();
            startSetupQuickLoginAutoClickLoop();
            return;
        }
        if (isPassportHost()) {
            updateLog('检测到异常 passport/login 跳转，正在返回闲鱼首页...', true);
            maybeRedirectFromPassport();
            return;
        }
        const getRandomInterval = () => Math.floor(Math.random() * 500 + 300);
        let intervalTime = getRandomInterval();

        const riskCheckLoop = async () => {
            await checkRisk();
            intervalTime = getRandomInterval();
            setTimeout(riskCheckLoop, intervalTime);
        };
        setTimeout(riskCheckLoop, 1000);
        await checkRisk();

        // 监控模式自动点击"快速进入"。配置模式由 handleSetupMode 单独处理。
        // 用户明确要求：任何时候出现快速进入按钮都要自动点击。
        const quickLoginAutoClickLoop = async () => {
            try {
                const state = detectSetupPageState();
                if (shouldAllowLoginRecoveryWhilePaused(state) && !__SWITCHING_ACCOUNT__) {
                    clickQuickLoginIfPresent('监控模式');
                }
            } catch (_) {}
            setTimeout(quickLoginAutoClickLoop, 1500 + Math.floor(Math.random() * 700));
        };
        setTimeout(quickLoginAutoClickLoop, 1500);

        if (window === window.top) {
            let lastUrl = location.href;
            const observerConfig = { subtree: true, childList: true, attributes: Math.random() > 0.7, characterData: Math.random() > 0.8 };
            new MutationObserver(async () => {
                const url = location.href;
                if (url !== lastUrl) {
                    lastUrl = url;
                    if (!(await checkRisk())) setTimeout(executeSwitchAndRun, randomNormal(2000, 800));
                }
            }).observe(document, observerConfig);

            if (!(await checkRisk())) setTimeout(executeSwitchAndRun, randomNormal(2500, 600));
        }
    // 首次运行时从后端恢复当前激活账号 ID。
try {
    const statusRes = await req('/api/system_status');
    if (statusRes && statusRes.cookie_pool && statusRes.cookie_pool.正常 > 0) {
        // 这里仅保留状态读取，不主动覆盖本地账号。
    }
} catch(e) {}
    });

})();
