from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urlparse

from runtime_paths import app_root


def resolve_project_root() -> Path:
    if getattr(sys, "frozen", False):
        return app_root()
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--project-root", default="")
    args, _ = parser.parse_known_args()
    if args.project_root:
        return Path(args.project_root).resolve()
    return Path(__file__).resolve().parents[2]


PROJECT_ROOT = resolve_project_root()
SERVER_DIR = Path(__file__).resolve().parent if not getattr(sys, "frozen", False) else PROJECT_ROOT
sys.path.insert(0, str(SERVER_DIR))

try:
    import database  # type: ignore
    import profile_launcher  # type: ignore
except Exception as exc:  # pragma: no cover - startup diagnostics
    print("[ERROR] Cannot import server modules:", exc, file=sys.stderr)
    traceback.print_exc()
    raise

database.init_db()

PORT = int(os.environ.get("HUNTER_ACCOUNT_PORT", "65432"))
LOGIN_URL = "https://www.goofish.com/"
SETUP_PROFILE_LEASE_MINUTES = int(os.environ.get("HUNTER_SETUP_PROFILE_LEASE_MINUTES", "30"))


HTML_PAGE = r"""
<!doctype html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>闲鱼猎手 Pro - 账号配置中心</title>
    <style>
        :root {
            /* 配置页色彩变量 */
            --bg-body: #f3f4f6;
            --bg-card: #ffffff;
            --text-main: #1f2937;
            --text-muted: #6b7280;
            --border-light: #e5e7eb;
            --border-focus: #6366f1;
            --primary: #4f46e5;
            --primary-hover: #4338ca;
            --primary-ring: rgba(79, 70, 229, 0.2);
            --danger: #ef4444;
            --danger-hover: #dc2626;
            --danger-ring: rgba(239, 68, 68, 0.2);
            --success-bg: #dcfce7;
            --success-text: #166534;
            --success-border: #bbf7d0;
            --warning-bg: #fef3c7;
            --warning-text: #92400e;
            --warning-border: #fde68a;
            --error-bg: #fee2e2;
            --error-text: #991b1b;
            --error-border: #fecaca;
            --radius-md: 8px;
            --radius-lg: 16px;
            --shadow-sm: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
            --shadow-md: 0 4px 6px -1px rgba(0, 0, 0, 0.1), 0 2px 4px -1px rgba(0, 0, 0, 0.06);
            --transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
        }
        
        * { box-sizing: border-box; }
        
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
            margin: 0;
            background-color: var(--bg-body);
            color: var(--text-main);
            font-size: 14px;
            -webkit-font-smoothing: antialiased;
        }
        
        .wrap {
            max-width: 1200px;
            margin: 0 auto;
            padding: 40px 24px;
        }
        
        .card {
            background: var(--bg-card);
            border: 1px solid var(--border-light);
            border-radius: var(--radius-lg);
            box-shadow: var(--shadow-md);
            padding: 32px;
            margin-bottom: 24px;
            transition: var(--transition);
        }
        
        .card:hover {
            box-shadow: 0 10px 15px -3px rgba(0, 0, 0, 0.1), 0 4px 6px -2px rgba(0, 0, 0, 0.05);
        }
        
        .card:first-child {
            border-top: 5px solid var(--primary);
            padding: 24px 32px;
        }
        
        h1, h2, p { margin-top: 0; }
        
        h1 {
            margin-bottom: 8px;
            font-size: 28px;
            font-weight: 800;
            color: #111827;
            letter-spacing: -0.025em;
        }
        
        h2 {
            margin-bottom: 20px;
            font-size: 18px;
            font-weight: 600;
            color: #111827;
            display: flex;
            align-items: center;
        }
        
        p, li {
            color: var(--text-muted);
            line-height: 1.6;
        }
        
        ol {
            margin: 0 0 24px 0;
            padding-left: 20px;
            background: #f9fafb;
            padding: 16px 16px 16px 36px;
            border-radius: var(--radius-md);
            border: 1px solid var(--border-light);
        }
        
        li { margin: 8px 0; }
        
        label {
            display: block;
            margin-bottom: 8px;
            color: #374151;
            font-size: 14px;
            font-weight: 500;
        }
        
        textarea, input {
            width: 100%;
            border: 1px solid var(--border-light);
            border-radius: var(--radius-md);
            background: #ffffff;
            color: var(--text-main);
            padding: 10px 14px;
            font-size: 14px;
            line-height: 1.5;
            outline: none;
            transition: var(--transition);
            box-shadow: var(--shadow-sm);
        }
        
        textarea:hover, input:hover {
            border-color: #d1d5db;
        }
        
        textarea:focus, input:focus {
            border-color: var(--border-focus);
            box-shadow: 0 0 0 3px var(--primary-ring);
        }
        
        textarea {
            min-height: 120px;
            resize: vertical;
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 13px;
        }
        
        .row {
            margin-bottom: 16px;
        }
        
        .grid2 {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
            gap: 20px;
            margin-bottom: 16px;
        }
        
        .actions {
            display: flex;
            gap: 12px;
            flex-wrap: wrap;
            margin-top: 24px;
            padding-top: 16px;
            border-top: 1px dashed var(--border-light);
        }
        
        button {
            appearance: none;
            border: 1px solid transparent;
            border-radius: var(--radius-md);
            padding: 10px 18px;
            font-size: 14px;
            font-weight: 500;
            cursor: pointer;
            background: var(--primary);
            color: white;
            box-shadow: var(--shadow-sm);
            transition: var(--transition);
            display: inline-flex;
            align-items: center;
            justify-content: center;
        }
        
        button:hover:not(:disabled) {
            background: var(--primary-hover);
            transform: translateY(-1px);
        }
        
        button:active:not(:disabled) {
            transform: translateY(0);
        }
        
        button:focus-visible {
            outline: none;
            box-shadow: 0 0 0 3px var(--primary-ring);
        }
        
        button.secondary {
            background: #ffffff;
            color: #374151;
            border-color: #d1d5db;
        }
        
        button.secondary:hover:not(:disabled) {
            background: #f9fafb;
            border-color: #9ca3af;
        }
        
        button.danger {
            background: var(--danger);
        }
        
        button.danger:hover:not(:disabled) {
            background: var(--danger-hover);
        }
        
        button:disabled {
            opacity: 0.6;
            cursor: not-allowed;
            transform: none;
        }
        
        /* 账号列表表格 */
        .table-container {
            overflow-x: auto;
            border: 1px solid var(--border-light);
            border-radius: var(--radius-md);
        }
        
        table {
            width: 100%;
            border-collapse: collapse;
            font-size: 13px;
            white-space: nowrap;
        }
        
        th, td {
            text-align: left;
            padding: 14px 16px;
            border-bottom: 1px solid var(--border-light);
        }
        
        th {
            background: #f9fafb;
            color: #4b5563;
            font-weight: 600;
            text-transform: uppercase;
            font-size: 12px;
            letter-spacing: 0.05em;
        }
        
        tbody tr {
            background: #ffffff;
            transition: background-color 0.15s ease;
        }
        
        tbody tr:last-child td {
            border-bottom: none;
        }
        
        tbody tr:hover {
            background: #f3f4f6;
        }
        
        td.wrap-text {
            white-space: normal;
            word-break: break-all;
            min-width: 150px;
        }
        
        .muted {
            color: var(--text-muted);
            font-size: 12px;
            margin-top: 4px;
        }
        
        .status {
            display: none;
            margin-top: 16px;
            padding: 16px;
            border-radius: var(--radius-md);
            font-size: 14px;
            line-height: 1.5;
            animation: fadeIn 0.3s ease;
            word-break: break-word;
        }
        
        @keyframes fadeIn {
            from { opacity: 0; transform: translateY(-4px); }
            to { opacity: 1; transform: translateY(0); }
        }
        
        .ok {
            display: block;
            background: var(--success-bg);
            border: 1px solid var(--success-border);
            color: var(--success-text);
        }
        
        .err {
            display: block;
            background: var(--error-bg);
            border: 1px solid var(--error-border);
            color: var(--error-text);
        }
        
        .warn {
            display: block;
            background: var(--warning-bg);
            border: 1px solid var(--warning-border);
            color: var(--warning-text);
        }
        
        code {
            background: #e5e7eb;
            color: #1f2937;
            padding: 2px 6px;
            border-radius: 4px;
            font-family: ui-monospace, monospace;
            font-size: 0.9em;
        }
        
        .badge {
            display: inline-flex;
            align-items: center;
            padding: 2px 10px;
            border-radius: 9999px;
            font-size: 12px;
            font-weight: 500;
            background: #e0e7ff;
            color: #4338ca;
            border: 1px solid #c7d2fe;
        }
        
        .badge-cookie {
            background: #f3f4f6;
            color: #4b5563;
            border: 1px solid #d1d5db;
        }
        .duration-chip {
            display: inline-flex;
            align-items: center;
            min-height: 28px;
            padding: 5px 10px;
            border-radius: 999px;
            color: var(--primary);
            background: #eef2ff;
            border: 1px solid #c7d2fe;
            font-weight: 700;
            white-space: nowrap;
        }
        .check-result {
            min-width: 220px;
            display: grid;
            gap: 6px;
        }
        .check-main {
            display: inline-flex;
            width: fit-content;
            align-items: center;
            gap: 7px;
            padding: 6px 10px;
            border-radius: 999px;
            font-size: 12px;
            font-weight: 800;
            border: 1px solid var(--border-light);
            background: #f9fafb;
            color: var(--text-muted);
        }
        .check-dot {
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background: currentColor;
        }
        .check-result.ok .check-main {
            color: var(--success-text);
            background: var(--success-bg);
            border-color: var(--success-border);
        }
        .check-result.warn .check-main {
            color: var(--warning-text);
            background: var(--warning-bg);
            border-color: var(--warning-border);
        }
        .check-result.bad .check-main {
            color: var(--error-text);
            background: var(--error-bg);
            border-color: var(--error-border);
        }
        .check-detail {
            color: var(--text-main);
            font-weight: 600;
            line-height: 1.35;
            white-space: normal;
        }
        .check-meta {
            color: var(--text-muted);
            font-size: 12px;
            line-height: 1.35;
            white-space: normal;
        }

        /* 小屏布局 */
        @media (max-width: 768px) {
            .wrap { padding: 20px 12px; }
            .card { padding: 20px; }
            .actions { flex-direction: column; }
            button { width: 100%; justify-content: center; }
            .grid2 { grid-template-columns: 1fr; gap: 12px; }
        }
    </style>
</head>
<body>
<div class="wrap">
    <div class="card">
        <h1>闲鱼猎手 Pro - 账号配置中心</h1>
        <p>当前版本使用可复用的账号编号：删除账号 #2 后再次新建，会继续分配 #2，并使用 <code>profiles/acc_002</code>。删除账号会同步删除数据库记录和对应 Profile 文件。配置模式会自动尝试点击“快速进入”，只有回传 <b>READY</b> 的 Profile 才会参与正式监控轮换。</p>
    </div>

    <div class="card">
        <h2>推荐：自动创建 Profile 账号</h2>
        <ol>
            <li>填写手机尾号和备注。</li>
            <li>点击“新建 Profile 并打开登录窗口”。</li>
            <li>如果页面出现“快速进入”，扩展会自动点击；如果只出现扫码登录，请手动扫码。</li>
            <li>账号列表显示 READY 后，该账号才会参与正式监控轮换。</li>
        </ol>
        <div class="grid2">
            <div class="row">
                <label for="profileTail">手机尾号</label>
                <input id="profileTail" placeholder="例如：8321（可选）">
            </div>
            <div class="row">
                <label for="profileNote">备注</label>
                <input id="profileNote" placeholder="例如：主号 / 备用号（可选）">
            </div>
        </div>
        <div class="actions">
            <button onclick="createAndOpenProfile()">新建 Profile 并打开登录窗口</button>
            <button class="secondary" onclick="loadAccounts()">刷新账号列表</button>
        </div>
        <div id="profileStatus" class="status"></div>
    </div>

    <div class="card">
        <h2>兜底：手动 Cookie 导入</h2>
        <p style="margin-bottom: 16px;">仅在 Profile 自动方式不可用时使用。普通 JS/浏览器扩展不能读取 HttpOnly Cookie，所以本工具不会做浏览器 Cookie 数据库解密读取。</p>
        <div class="row">
            <label for="cookie">Cookie 字符串</label>
            <textarea id="cookie" placeholder="例如：cna=abc123; _tb_token_=xyz; ..."></textarea>
        </div>
        <div class="grid2">
            <div class="row">
                <label for="tail">手机尾号</label>
                <input id="tail" placeholder="例如：8321（可选）">
            </div>
            <div class="row">
                <label for="note">备注</label>
                <input id="note" placeholder="Cookie 兜底账号（可选）">
            </div>
        </div>
        <div class="actions">
            <button class="secondary" onclick="saveCookieAccount(false)">保存 Cookie 账号</button>
            <button class="secondary" onclick="saveCookieAccount(true)">保存并继续添加</button>
            <button class="secondary" onclick="clearCookieForm()">清空表单</button>
        </div>
        <div id="cookieStatus" class="status"></div>
    </div>

    <div class="card">
        <h2>当前账号池</h2>
        <div class="table-container">
            <table>
                <thead>
                    <tr>
                        <th>账号</th>
                        <th>类型</th>
                        <th>Profile</th>
                        <th>手机尾号</th>
                        <th>备注</th>
                        <th>状态</th>
                        <th>运行时间</th>
                        <th>脚本回传</th>
                        <th>操作</th>
                    </tr>
                </thead>
                <tbody id="accountBody">
                    <tr><td colspan="9" style="text-align:center; padding: 32px; color: #6b7280;">数据加载中...</td></tr>
                </tbody>
            </table>
        </div>
    </div>
</div>
<script>
function setBox(id, text, type='ok') {
    const el = document.getElementById(id);
    el.textContent = text;
    el.className = 'status ' + type;
}
function clearCookieForm() {
    document.getElementById('cookie').value = '';
    document.getElementById('tail').value = '';
    document.getElementById('note').value = '';
}
async function api(path, options) {
    const resp = await fetch(path, options || {});
    let data = null;
    try { data = await resp.json(); } catch (_) {}
    if (!resp.ok) throw new Error((data && (data.detail || data.msg)) || ('HTTP ' + resp.status));
    return data;
}
async function createAndOpenProfile() {
    const payload = {
        phone_tail: document.getElementById('profileTail').value.trim(),
        note: document.getElementById('profileNote').value.trim()
    };
    try {
        setBox('profileStatus', '正在创建 Profile 账号...', 'warn');
        const data = await api('/api/profiles', {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
        });
        setBox('profileStatus', '已创建账号 #' + data.account_no + '（' + data.profile_dir + '），正在打开登录窗口...', 'warn');
        await api('/api/profiles/' + data.account_no + '/open', { method: 'POST' });
        setBox('profileStatus', '登录窗口已打开。若出现“快速进入”，扩展会自动点击；若显示二维码，请手动扫码。', 'ok');
        document.getElementById('profileTail').value = '';
        document.getElementById('profileNote').value = '';
        setTimeout(loadAccounts, 1500);
    } catch (e) {
        setBox('profileStatus', '创建或打开失败：' + e.message, 'err');
    }
}
async function openProfile(accountNo) {
    try { await api('/api/profiles/' + accountNo + '/open', { method: 'POST' }); }
    catch (e) { alert('打开失败：' + e.message); }
}
async function saveCookieAccount(keepAdding) {
    const cookie = document.getElementById('cookie').value.trim();
    if (!cookie) { setBox('cookieStatus', '请先粘贴 Cookie 字符串。', 'err'); return; }
    const payload = {
        cookie_text: cookie,
        phone_tail: document.getElementById('tail').value.trim(),
        note: document.getElementById('note').value.trim()
    };
    try {
        const data = await api('/api/accounts', {
            method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
        });
        setBox('cookieStatus', 'Cookie 账号已保存，账号编号：#' + data.account_no, 'ok');
        if (!keepAdding) clearCookieForm(); else document.getElementById('cookie').value = '';
        await loadAccounts();
    } catch (e) { setBox('cookieStatus', '保存失败：' + e.message, 'err'); }
}
async function deleteAccount(accountNo) {
    if (!confirm('确定永久删除账号 #' + accountNo + '？该账号的数据库记录和 Profile 文件会被彻底删除，不会保留到 _deleted 目录。')) return;
    try { await api('/api/accounts/' + accountNo, { method: 'DELETE' }); await loadAccounts(); }
    catch (e) { alert('删除失败：' + e.message); }
}
async function unfreezeAccount(accountNo) {
    try { await api('/api/accounts/' + accountNo + '/unfreeze', { method: 'POST' }); await loadAccounts(); }
    catch (e) { alert('解冻失败：' + e.message); }
}
function esc(v) { return String(v == null || v === '' ? '-' : v).replace(/[&<>\"]/g, s => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[s])); }
function formatRunDuration(seconds) {
    const n = Number(seconds || 0);
    if (!Number.isFinite(n) || n <= 0) return '不限制';
    if (n % 3600 === 0) return `${n / 3600} 小时`;
    if (n % 60 === 0) return `${n / 60} 分钟`;
    return `${n} 秒`;
}
function accountType(item) {
    if (item.profile_dir) return '<span class="badge">Profile</span>';
    if (item.cookie_text) return '<span class="badge badge-cookie">Cookie 兜底</span>';
    return '<span class="badge">未知</span>';
}
function showCheckResult(item) {
    const result = String(item.last_check_result || '').trim();
    const parts = result.split('|');
    const kind = parts[0] || '';
    const state = parts[1] || '';
    const pageTitle = parts[2] || '';
    const version = parts[3] || '';
    const stateText = {
        normal: '页面正常，账号可参与监控轮换',
        waiting_login: '等待登录窗口回传',
        normal_or_logged_in: '检测到正常闲鱼页面',
        unknown_login_state: '正在确认登录态',
        loading: '页面加载中',
        quick_login_clicked: '已自动点击快速进入',
        quick_login_available: '检测到快速进入入口',
        setup_opened: '账号配置窗口已打开，等待扩展回传登录状态',
        qr_login_required: '等待扫码登录',
        login_modal_detected: '检测到登录弹窗',
        login_required: '需要登录',
        risk_or_captcha: '检测到验证码或风控',
        blocked: '页面被拦截',
        abnormal_login_redirect: '异常登录跳转',
        untrusted_ready_url: '回传地址不是可信闲鱼页面',
        profile_dir_scan: '从 profiles 目录自动恢复',
        manual_unfreeze: '已手动解冻，等待下次心跳确认',
    };
    let parsed = { tone: 'neutral', title: '暂无脚本回传', detail: '浏览器扩展还没有上报运行状态。' };
    if (kind === 'READY') parsed = { tone: 'ok', title: '脚本已接管', detail: stateText[state] || '账号已就绪' };
    else if (kind === 'WAITING_LOGIN') parsed = { tone: 'warn', title: '等待登录确认', detail: stateText[state] || '账号仍在登录流程中' };
    else if (kind === 'PENDING') parsed = { tone: 'warn', title: '待验证 Profile', detail: stateText[state] || '账号已创建，等待浏览器回传' };
    else if (kind === 'RESTORED') parsed = { tone: 'warn', title: '已恢复 Profile', detail: stateText[state] || '从本地 Profile 目录恢复，等待重新确认登录态' };
    else if (kind === 'RISK') parsed = { tone: 'bad', title: '风控或验证码', detail: stateText[state] || '脚本检测到异常状态' };
    else if (kind === 'ERROR') parsed = { tone: 'bad', title: '回传异常', detail: stateText[state] || '脚本回传了异常状态' };
    else if (result) parsed = { tone: 'neutral', title: '未知回传', detail: result };
    const meta = [
        pageTitle ? `页面：${pageTitle}` : '',
        version ? `脚本版本：${version}` : '',
        item.last_check_time ? `时间：${item.last_check_time}` : ''
    ].filter(Boolean).map(esc).join('<br>');
    return `
        <div class="check-result ${parsed.tone}">
            <div class="check-main"><span class="check-dot"></span>${esc(parsed.title)}</div>
            <div class="check-detail">${esc(parsed.detail)}</div>
            ${meta ? `<div class="check-meta">${meta}</div>` : ''}
        </div>
    `;
}
function readyRestartNotice(rows) {
    const hasReady = rows.some(item => String(item.last_check_result || '').indexOf('READY|') === 0);
    if (hasReady) {
        setBox('profileStatus', '账号已配置成功并显示 READY。请关闭当前 exe 窗口，然后重新双击 XianyuHunterPro.exe 启动正式监控。', 'ok');
    }
}
async function loadAccounts() {
    const body = document.getElementById('accountBody');
    try {
        const data = await api('/api/accounts');
        const rows = Array.isArray(data.data) ? data.data : [];
        if (!rows.length) { body.innerHTML = '<tr><td colspan="9" style="text-align:center; padding: 32px; color: #6b7280;">暂无账号。</td></tr>'; return; }
        readyRestartNotice(rows);
        body.innerHTML = rows.map(item => {
            const accountNo = Number(item.account_no || item.id);
            return `
            <tr>
                <td><strong>#${esc(accountNo)}</strong><div class="muted">db: ${esc(item.id)}</div></td>
                <td>${accountType(item)}</td>
                <td><code style="background:transparent;padding:0;">${esc(item.profile_dir)}</code></td>
                <td>${esc(item.phone_tail)}</td>
                <td class="wrap-text">${esc(item.note)}</td>
                <td>${esc(item.status)}</td>
                <td><span class="duration-chip">${esc(formatRunDuration(item.run_duration_seconds))}</span></td>
                <td class="wrap-text">${showCheckResult(item)}</td>
                <td>
                    <div style="display:flex; gap:6px;">
                        ${item.profile_dir ? `<button class="secondary" style="padding:6px 10px; font-size:12px; min-height:auto;" onclick="openProfile(${accountNo})">打开</button>` : ''}
                        <button class="secondary" style="padding:6px 10px; font-size:12px; min-height:auto;" onclick="unfreezeAccount(${accountNo})">解冻</button>
                        <button class="danger" style="padding:6px 10px; font-size:12px; min-height:auto;" onclick="deleteAccount(${accountNo})">删除</button>
                    </div>
                </td>
            </tr>`;
        }).join('');
    } catch (e) {
        body.innerHTML = '<tr><td colspan="9" class="err" style="text-align:center; padding: 16px;">加载失败：' + esc(e.message) + '</td></tr>';
    }
}
loadAccounts();
setInterval(loadAccounts, 5000);
</script>
</body>
</html>
"""


def _read_json(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length", "0") or 0)
    if length <= 0:
        return {}
    return json.loads(handler.rfile.read(length) or b"{}")


def _path_int(path: str, index: int = 2) -> int:
    return int(path.strip("/").split("/")[index])


def _delete_existing_profile(profile_dir: str):
    profile_launcher.delete_profile(profile_dir)


def _is_trusted_ready_url(raw_url: str) -> bool:
    try:
        parsed = urlparse(raw_url or "")
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    # 与 main.is_trusted_goofish_url 保持一致：放宽到 *.goofish.com 子域。
    return host == "goofish.com" or host.endswith(".goofish.com")


class AccountSetupHandler(BaseHTTPRequestHandler):
    server_version = "HunterAccountSetup/2.1"

    def log_message(self, fmt: str, *args):
        print("[account_setup] " + fmt % args)

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/accounts":
            try:
                self.send_json({"status": "success", "data": database.get_all_cookies()})
            except Exception as exc:
                traceback.print_exc()
                self.send_json({"status": "error", "msg": str(exc)}, 500)
            return
        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/profiles":
                data = _read_json(self)
                reserved = database.reserve_next_profile_account(
                    str(data.get("phone_tail", "")).strip(),
                    str(data.get("note", "")).strip(),
                )
                account_id = int(reserved["id"])
                account_no = int(reserved["account_no"])
                profile_dir = str(reserved["profile_dir"])
                _delete_existing_profile(profile_dir)
                self.send_json({"status": "success", "id": account_id, "account_no": account_no, "profile_dir": profile_dir})
                return

            if parsed.path.startswith("/api/profiles/") and parsed.path.endswith("/open"):
                account_no = _path_int(parsed.path)
                account = database.get_profile_account_by_no(account_no)
                if not account:
                    self.send_json({"status": "error", "msg": "Profile 账号不存在"}, 404)
                    return
                profile_dir = str(account.get("profile_dir") or "").strip()
                if not profile_dir:
                    self.send_json({"status": "error", "msg": "该账号不是 Profile 账号"}, 400)
                    return
                query = urlencode({
                    "hunter_setup_profile_id": account_no,
                    "hunter_setup_mode": "1",
                })
                if not database.force_lease_profile_account(account_no, lease_minutes=SETUP_PROFILE_LEASE_MINUTES):
                    self.send_json({"status": "error", "msg": "无法保护该 Profile，请确认账号仍存在且 profile_dir 有效"}, 409)
                    return
                try:
                    profile_launcher.launch_profile(profile_dir, LOGIN_URL + "?" + query, use_extension_handoff=False)
                except Exception:
                    database.clear_profile_lease_by_account_no(account_no)
                    raise
                database.update_profile_checkin_by_account_no(
                    account_no,
                    LOGIN_URL,
                    "WAITING_LOGIN|setup_opened|Account Setup|account_setup",
                )
                self.send_json({"status": "success"})
                return

            if parsed.path == "/api/profile_checkin":
                data = _read_json(self)
                account_no = int(data.get("profile_id") or 0)
                account = database.get_profile_account_by_no(account_no)
                if not account:
                    self.send_json({"status": "error", "msg": "Profile 账号不存在"}, 404)
                    return
                page_state = str(data.get('page_state', 'unknown') or 'unknown')
                script_version = str(data.get('script_version', '4.8.3') or '4.8.3')
                title = str(data.get('title', '') or '')[:60]
                if page_state == 'normal_or_logged_in' and _is_trusted_ready_url(str(data.get("url", ""))):
                    result = f"READY|normal|{title}|{script_version}"
                    database.update_cookie_status(int(account["id"]), "正常")
                elif page_state == 'normal_or_logged_in':
                    result = f"ERROR|untrusted_ready_url|{title}|{script_version}"
                elif page_state in {'risk_or_captcha', 'blocked'}:
                    result = f"RISK|{page_state}|{title}|{script_version}"
                elif page_state == 'abnormal_login_redirect':
                    result = f"ERROR|{page_state}|{title}|{script_version}"
                elif page_state in {'normal', 'unknown_login_state', 'loading', 'quick_login_clicked', 'quick_login_available', 'qr_login_required', 'login_modal_detected', 'login_required'}:
                    result = f"WAITING_LOGIN|{page_state}|{title}|{script_version}"
                else:
                    result = f"ERROR|{page_state}|{title}|{script_version}"
                database.update_profile_checkin(int(account["id"]), str(data.get("url", "")), result)
                self.send_json({"status": "success", "ready": result.startswith("READY|")})
                return

            if parsed.path == "/api/quick_login_click":
                data = _read_json(self)
                print(
                    "[quick_login_click]",
                    "source=", str(data.get("source", "")),
                    "phase=", str(data.get("phase", "")),
                    "status=", str(data.get("status", "")),
                    "profile_id=", str(data.get("profile_id", "")),
                    "reason=", str(data.get("reason", "")),
                )
                self.send_json({"status": "success"})
                return

            if parsed.path == "/api/accounts":
                data = _read_json(self)
                cookie_text = str(data.get("cookie_text", "")).strip()
                if not cookie_text:
                    self.send_json({"status": "error", "msg": "Cookie 不能为空"}, 400)
                    return
                account_id = database.add_cookie(
                    cookie_text,
                    str(data.get("phone_tail", "")).strip(),
                    str(data.get("note", "")).strip(),
                    "",
                )
                account = database.get_cookie_by_id(account_id) or {}
                self.send_json({"status": "success", "id": account_id, "account_no": account.get("account_no", account_id)})
                return

            if parsed.path.endswith("/unfreeze"):
                account_no = _path_int(parsed.path)
                account = database.get_cookie_by_account_no(account_no)
                if not account:
                    self.send_json({"status": "error", "msg": "账号不存在"}, 404)
                    return
                # 解冻时同步重置 last_check_result，避免回传栏保留旧错误状态。
                database.update_cookie_status(int(account["id"]), "正常", reset_check_result=True)
                self.send_json({"status": "success"})
                return
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"status": "error", "msg": str(exc)}, 500)
            return
        self.send_error(404)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path.startswith("/api/accounts/"):
                account_no = _path_int(parsed.path)
                account = database.get_cookie_by_account_no(account_no)
                if not account:
                    self.send_json({"status": "error", "msg": "账号不存在"}, 404)
                    return
                profile_dir = str(account.get("profile_dir") or "").strip()
                if profile_dir:
                    _delete_existing_profile(profile_dir)
                database.delete_cookie(int(account["id"]))
                self.send_json({"status": "success"})
                return
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"status": "error", "msg": str(exc)}, 500)
            return
        self.send_error(404)


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), AccountSetupHandler)
    url = f"http://127.0.0.1:{PORT}/"
    print("==========================================")
    print("   Xianyu Pro - Account Setup Center v0.1")
    print("==========================================")
    print(f"Project root: {PROJECT_ROOT}")
    print(f"Setup page: {url}")
    print("Flow: create Profile -> login -> extension checkin -> READY")
    print("Press Ctrl+C to stop.")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nAccount setup center stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
