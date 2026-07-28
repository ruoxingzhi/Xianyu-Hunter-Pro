<template>
  <view class="app-container">
    <view 
      class="header-glass"
      @touchstart="onHeaderTouchStart"
      @touchmove="onHeaderTouchMove"
      @touchend="onHeaderTouchEnd"
    >
      <view class="pull-down-hint" :style="{ opacity: pullOffsetY / 100, transform: `translateY(${pullOffsetY * 0.2}px)` }">
        <text>↓ 继续下拉展开控制台</text>
      </view>
      <view class="status-indicator" :class="wsConnected ? 'status-online' : 'status-offline'" :style="{ opacity: 1 - (pullOffsetY / 100) }">
  <view class="dot" :class="{ 'pulse-animation': wsConnected }"></view>
  <text class="status-text">{{ wsConnected ? '中枢连接正常 | 监控中' : '中枢连接断开 | 重连中...' }}</text>
</view>
<view class="account-bar" v-if="cookiePoolStats" :style="{ opacity: 1 - (pullOffsetY / 100) }">
  <text class="account-bar-icon">🍪</text>
  <text class="account-bar-text">
    账号池: {{ cookiePoolStats.正常 || 0 }} 可用
    <text v-if="cookiePoolStats['风控冷却中']"> / {{ cookiePoolStats['风控冷却中'] }} 冷却</text>
    <text v-if="cookiePoolStats['已失效']"> / {{ cookiePoolStats['已失效'] }} 失效</text>
  </text>
  <text class="account-bar-separator">|</text>
  <text class="account-bar-current" :class="{ 'account-bar-current-empty': !currentProfileAccountLabel }">
    运行: {{ currentProfileAccountLabel || '--' }}
  </text>
</view>
</view>
    <scroll-view scroll-y class="main-content">
      
      <view class="view-layer fade-in" v-if="currentTab === 'hall'">
        <view class="empty-state" v-if="items.length === 0">
          <view class="radar-loader"></view>
          <text class="empty-text">猎手雷达扫描中...</text>
          <text class="empty-sub">保持后台运行，极品出现将立刻震动提醒</text>
        </view>
        
        <view class="list-container" v-else>
          <view class="item-card slide-up" v-for="(item, index) in items" :key="item.item_id" 
                :style="{ animationDelay: `${index * 0.05}s` }" @click="jump(item.jump_url_buy)" hover-class="card-active">
            <image :src="item.image_url" mode="aspectFill" class="item-img" @error.stop="onItemImageError(item)"></image>
            <view class="item-info">
              <text class="item-title">{{ item.title }}</text>
              <view class="item-bottom">
                <view style="display: flex; align-items: baseline;">
                    <text class="item-price"><text class="rmb">¥</text>{{ item.price }}</text>
                    <text v-if="item.want_count && item.want_count !== '0'" class="item-want">🔥{{ item.want_count }}人想要</text>
                </view>
                <view class="action-btn">立即秒拍</view>
              </view>
            </view>
          </view>
        </view>
      </view>

      <view class="view-layer fade-in" v-if="currentTab === 'rules'">
        <view class="panel-card shadow">
          <text class="panel-title">添加狙击目标</text>
          <view class="input-group">
            <input v-model="ruleForm.keyword" placeholder="核心关键词 (如: J4125)" class="neo-input" placeholder-class="ph-color"/>
          </view>
          <view class="input-row">
            <view class="input-group half">
              <input v-model="ruleForm.min_price" type="number" placeholder="最低价" class="neo-input" placeholder-class="ph-color"/>
            </view>
            <view class="input-group half">
              <input v-model="ruleForm.max_price" type="number" placeholder="最高价" class="neo-input" placeholder-class="ph-color"/>
            </view>
          </view>
          <view class="input-group">
            <input v-model="ruleForm.exclude_words" placeholder="排除垃圾词 (逗号分隔)" class="neo-input" placeholder-class="ph-color"/>
          </view>
          <view class="input-group">
            <picker @change="bindPickerChange" :value="matchModeIndex" :range="matchModeArray">
              <view class="neo-input" style="line-height: 48px; display: flex; justify-content: space-between;">
                <text :class="matchModeIndex === 0 ? '' : 'ph-color'">{{ matchModeArray[matchModeIndex] }}</text>
                <text>▼</text>
              </view>
            </picker>
          </view>
          <view class="visual-upload-panel">
            <view class="visual-upload-copy">
              <text class="set-name">图片识别参考图</text>
              <text class="set-desc">为当前关键词上传同款参考图</text>
            </view>
            <view class="visual-upload-btn" @click="uploadCurrentRuleVisual">上传图片</view>
          </view>
          <view class="btn-primary ripple" @click="saveRule">部署狙击规则</view>
        </view>

        <view class="section-title">已部署规则 ({{ rules.length }})</view>
        <view class="rule-card shadow slide-up" v-for="r in rules" :key="r.keyword" @click="previewRuleVisualImage(r)">
          <view class="rule-left">
            <text class="rule-kw">
              {{ r.keyword }}
              <text class="badge">{{ r.match_mode === 'strict' ? '🎯精准' : '☁️模糊' }}</text>
            </text>
            <text class="rule-price">¥{{ r.min_price }} - ¥{{ r.max_price }}</text>
            <view class="rule-visual-meta" v-if="hasRuleVisualImage(r)">
              <scroll-view scroll-x class="rule-visual-scroll" :show-scrollbar="false" enhanced>
                <view class="rule-visual-strip">
                  <image
                    v-for="(img, idx) in getRuleVisualImages(r)"
                    :key="img.id || img.image_url || idx"
                    :src="img.image_url"
                    mode="aspectFill"
                    class="rule-visual-thumb"
                    @click.stop="previewRuleVisualImage(r, idx)"
                  ></image>
                </view>
              </scroll-view>
              <text class="rule-visual-status" :class="isRuleVisualEffective(r) ? 'rule-visual-ok' : 'rule-visual-warn'">{{ getRuleVisualStatusText(r) }}</text>
            </view>
          </view>
          <view class="rule-actions">
            <view class="rule-upload" :class="isRuleVisualFull(r) ? 'rule-upload-full' : ''" @click.stop="handleRuleVisualUploadTap(r)" hover-class="upload-active">{{ getRuleUploadText(r) }}</view>
            <view class="rule-del" @click.stop="deleteRule(r.keyword)" hover-class="del-active">删除</view>
          </view>
        </view>
      </view>

      <view class="view-layer fade-in" v-if="currentTab === 'config'">
        <view class="panel-card shadow" style="border: 2px solid #3B82F6;">
          <text class="panel-title" style="color: #3B82F6;">🔗 中枢通讯地址</text>
          <view class="setting-item border-none" style="flex-direction: column; align-items: flex-start;">
            <text class="set-desc" style="margin-bottom: 10px;">填入局域网、Tailscale 或 公网映射 地址</text>
            <view class="address-input-wrap">
              <input v-model="serverIP" placeholder="例如: xxxx.yicp.fun:12345" class="neo-input" style="width: 100%; text-align: left; font-weight: bold;" @input="onServerInput" @focus="onServerInputFocus" @blur="onServerInputBlur"/>
              <view v-if="showAddressHistory" class="address-history-pop">
                <view v-for="item in filteredAddressHistory" :key="item.address" class="address-history-item" @touchstart.prevent="selectAddressHistory(item.address)" @click="selectAddressHistory(item.address)">
                  <text class="address-history-main">{{ item.address }}</text>
                  <text class="address-history-sub">{{ item.normalized_url || '已成功连接' }}</text>
                </view>
              </view>
            </view>
            <view class="pairing-status-row">
              <view class="pairing-status" :class="pairingBusy ? 'pairing-status-busy' : authToken ? 'pairing-status-ok' : 'pairing-status-waiting'">
                <view class="pairing-status-dot"></view>
                <text>{{ pairingStatusText }}</text>
              </view>
              <text v-if="authToken" class="pairing-toggle" @click="togglePairingInput">{{ showPairingInput ? '取消' : '重新配对' }}</text>
            </view>
            <view v-if="showPairingInput" class="pairing-form">
              <view class="pairing-input-label">
                <text class="set-name">App 配对码</text>
                <text class="set-desc">电脑管理页顶部显示的 6 位数字</text>
              </view>
              <input
                v-model="pairingCode"
                type="text"
                inputmode="numeric"
                maxlength="6"
                confirm-type="done"
                placeholder="请输入 6 位配对码"
                class="neo-input pairing-code-input"
                @input="onPairingCodeInput"
              />
            </view>
          </view>
          <view class="btn-primary ripple connection-submit" :class="pairingBusy ? 'connection-submit-disabled' : ''" @click="updateServerIP">{{ connectionActionText }}</view>
        </view>

        <view class="panel-card shadow">
          <text class="panel-title">系统频率引擎</text>
          <view class="setting-item">
            <view class="set-info">
              <text class="set-name">单次检索最小休眠</text>
              <text class="set-desc">防风控随机下限</text>
            </view>
            <input v-model="sysConfig.poll_min" type="number" class="set-input"/>
            <text class="unit">秒</text>
          </view>
          <view class="setting-item">
            <view class="set-info">
              <text class="set-name">单次检索最大休眠</text>
              <text class="set-desc">防风控随机上限</text>
            </view>
            <input v-model="sysConfig.poll_max" type="number" class="set-input"/>
            <text class="unit">秒</text>
          </view>
          <view class="setting-item border-none">
            <view class="set-info">
              <text class="set-name">轮询循环大休眠</text>
              <text class="set-desc">所有词搜完后休息</text>
            </view>
            <input v-model="sysConfig.rest_time" type="number" class="set-input"/>
            <text class="unit">秒</text>
          </view>
          <view class="btn-primary ripple" style="margin-top: 20px;" @click="saveSettings">热更新引擎配置</view>
        </view>
      </view>

    </scroll-view>

    <view class="bottom-nav glass-nav">
      <view class="nav-item" :class="{ 'nav-active': currentTab === 'hall' }" @click="switchTab('hall')">
        <text class="nav-icon">🎯</text>
        <text class="nav-label">大厅</text>
      </view>
      <view class="nav-item" :class="{ 'nav-active': currentTab === 'rules' }" @click="switchTab('rules')">
        <text class="nav-icon">📝</text>
        <text class="nav-label">规则</text>
      </view>
      <view class="nav-item" :class="{ 'nav-active': currentTab === 'config' }" @click="switchTab('config')">
        <text class="nav-icon">⚙️</text>
        <text class="nav-label">引擎</text>
      </view>
    </view>

    <view class="captcha-modal fade-in" v-if="showCaptchaModal">
      <view class="captcha-mask"></view>
      <view class="captcha-content">
        <view class="captcha-header">
          <text class="captcha-title">🚨 紧急：需要人工支援</text>
          <text class="captcha-subtitle">前线触发风控，请直接点击下方图片中正确的验证位置</text>
        </view>
        <view class="captcha-image-wrapper">
          <image id="captcha-img" :src="captchaImage" mode="widthFix" class="captcha-img" @tap="handleCaptchaTap"></image>
        </view>
        <view class="btn-cancel ripple" @click="cancelCaptcha">忽略并挂起脚本</view>
      </view>
    </view>

    <view 
      class="terminal-drawer" 
      :class="{ 'is-pulling': isPulling }"
      :style="terminalStyle"
    >
      <view class="terminal-content">
        <view class="terminal-header">
          <text class="terminal-title">🎮 猎手控制中枢</text>
          <view class="terminal-controls">
            <view 
              class="terminal-btn" 
              :class="crawlerEnabled ? 'terminal-btn-stop' : 'terminal-btn-start'"
              @click.stop="toggleCrawler"
            >{{ crawlerEnabled ? '⏹️ 停止' : '▶️ 启动' }}</view>
            <view class="terminal-btn terminal-btn-clear" @click.stop="clearTerminalCache">🧹 清理</view>
            <view class="terminal-btn terminal-btn-ping" @click.stop="pingTerminal">📡 Ping</view>
          </view>
        </view>
        <view class="terminal-status-bar">
          <text class="status-label">状态:</text>
          <text class="status-value" :class="crawlerEnabled ? 'status-running' : 'status-stopped'" style="margin-right: 15px;">
            {{ crawlerEnabled ? '🟢 运行中' : '🔴 已停止' }}
          </text>
          <text class="status-label">动作:</text>
          <text class="status-value" style="color: #60A5FA;">{{ crawlerActionText }}</text>
        </view>
        
        <scroll-view 
          class="terminal-logs" 
          scroll-y 
          :scroll-top="terminalScrollTop"
        >
          <view class="log-entry" v-for="(log, idx) in terminalLogs" :key="log.time + '-' + idx" :class="'log-' + log.level">
            <view class="log-header-info">
                <text class="log-time">{{ formatTerminalTime(log.time) }}</text>
                <text class="log-status" :class="'status-' + log.level">{{ log.level === 'success' ? '✅' : '⚠️' }}</text>
                <text class="log-reason">[{{ log.reason || '系统' }}]</text>
                <text v-if="shouldShowLogPrice(log.price)" class="log-price">¥{{ formatLogPrice(log.price) }}</text>
            </view>
            <text class="log-title">{{ formatLogTitle(log.title) }}</text>
          </view>
          <view class="log-empty" v-if="terminalLogs.length === 0">
            <text>等待引擎连接信号...</text>
          </view>
        </scroll-view>

        <view 
          class="terminal-footer-handle" 
          @touchstart="onTerminalTouchStart" 
          @touchmove="onTerminalTouchMove" 
          @touchend="onTerminalTouchEnd"
          @click="closeTerminal"
        >
          <view class="handle-bar"></view>
          <text class="handle-text">⌃ 上滑收起控制台</text>
        </view>
      </view>
    </view>

  </view>
</template>

<script setup>
import { computed, onErrorCaptured, onMounted, onUnmounted, ref } from 'vue';

const DEFAULT_SETTINGS = { poll_min: 10, poll_max: 30, rest_time: 15 };
const FALLBACK_ITEM_IMAGE = 'https://img.alicdn.com/tfs/TB1O4sEwpXXXXbZXpXXXXXXXXXX-200-200.png';
const MAX_LOGS = 200;

const serverIP = ref(uni.getStorageSync('server_ip') || '');
const authToken = ref(uni.getStorageSync(`auth_token:${serverIP.value}`) || '');
const pairingCode = ref('');
const pairingBusy = ref(false);
const showPairingInput = ref(!authToken.value);
const addressHistory = ref([]);
const addressInputFocused = ref(false);
let addressHistoryHideTimer = null;
const currentTab = ref('hall');
const items = ref([]);
const rules = ref([]);
const sysConfig = ref({ ...DEFAULT_SETTINGS });
const ruleForm = ref({ keyword: '', min_price: 1, max_price: 9999, exclude_words: '', match_mode: 'strict' });

const wsConnected = ref(false);
const cookiePoolStats = ref(null);
const currentProfile = ref(null);
let statsTimer = null;
const crawlerEnabled = ref(true);
const crawlerActionText = ref('等待同步中...');
const showCaptchaModal = ref(false);
const captchaImage = ref('');
const pairingStatusText = computed(() => {
  if (pairingBusy.value) return '正在配对';
  return authToken.value ? '已配对' : '待配对';
});
const connectionActionText = computed(() => {
  if (pairingBusy.value) return '正在配对...';
  return showPairingInput.value ? '保存并配对' : '保存并重连';
});
const normalizeCurrentProfile = (profile) => {
  if (!profile || typeof profile !== 'object') return null;
  const accountNo = String(profile.account_no ?? profile.id ?? '').trim();
  if (!accountNo) return null;
  return { ...profile, account_no: accountNo };
};
const applyProfileStatus = (data = {}) => {
  if (Object.prototype.hasOwnProperty.call(data, 'current_profile')) {
    currentProfile.value = normalizeCurrentProfile(data.current_profile);
  }
  if (data.cookie_pool && typeof data.cookie_pool === 'object' && !Array.isArray(data.cookie_pool)) {
    cookiePoolStats.value = data.cookie_pool;
  }
};
const loadCookiePoolStats = async () => {
  try {
    const res = await request('/api/cookie_pool_stats', 'GET');
    if (res && res.data) {
      cookiePoolStats.value = res.data;
    }
  } catch (e) {
    // 静默处理
  }
};
const loadRuntimeStatus = async (options = {}) => {
  const { silent = true, applyCrawler = false } = options;
  try {
    const res = await request('/api/system_status', 'GET', null);
    const statusData = res?.data && typeof res.data === 'object' ? res.data : res;
    if (applyCrawler) applySystemStatus(statusData || {});
    else applyProfileStatus(statusData || {});
    return statusData;
  } catch (error) {
    if (!silent) throw error;
    await loadCookiePoolStats();
    return null;
  }
};
const terminalOpen = ref(false);
const isPulling = ref(false);
const pullOffsetY = ref(0);
const terminalLogs = ref([]);
const terminalScrollTop = ref(0);

const matchModeArray = ['精准匹配', '模糊匹配'];
const matchModeValues = ['strict', 'loose'];
const matchModeIndex = ref(0);

const filteredAddressHistory = computed(() => {
  const keyword = String(serverIP.value || '').trim().toLowerCase();
  if (keyword.length < 2) return [];
  return addressHistory.value
    .filter((item) => {
      const address = String(item.address || '').toLowerCase();
      const normalized = String(item.normalized_url || '').toLowerCase();
      return address.includes(keyword) || normalized.includes(keyword);
    })
    .slice(0, 6);
});

const showAddressHistory = computed(() => addressInputFocused.value && filteredAddressHistory.value.length > 0);
const currentProfileAccountLabel = computed(() => {
  const accountNo = String(currentProfile.value?.account_no || '').trim();
  return accountNo ? `#${accountNo}` : '';
});

let socketTask = null;
let socketGeneration = 0;
let pingInterval = null;
let pongTimeout = null;
let reconnectTimer = null;
let localSleepTimer = null;
let rulesLoadingPromise = null;
let touchStartY = 0;
let socketConnecting = false;
let socketConnectStartedAt = 0;
let lastSocketActivityAt = Date.now();
let lastWatchdogInterventionAt = 0;
let lastConnectionWarningAt = 0;
let reconnectAttempts = 0;

// 保活和看门狗运行状态。
let watchdogTimer = null;
let globalWakeLock = null;
let keepAliveStarted = false;
let visibilityResumeBound = false;
const NOTIFY_ID = 9999;
const WATCHDOG_CHECK_INTERVAL_MS = 15000;
const WATCHDOG_CONNECT_GRACE_MS = 30000;
const WATCHDOG_RECONNECT_COOLDOWN_MS = 20000;
const WATCHDOG_LOG_COOLDOWN_MS = 60000;
const PING_INTERVAL_MS = 15000;
const PONG_TIMEOUT_MS = 12000;

onErrorCaptured((err, instance, info) => {
  console.error('[app-error]', err, info);
  addSystemLog('页面局部异常，已保留当前数据', 'warning');
  uni.showToast({ title: '页面局部异常', icon: 'none' });
  return false;
});

const addSystemLog = (msg, level = 'success') => {
  const now = new Date().toLocaleTimeString('zh-CN', { hour12: false });
  terminalLogs.value = [
    { time: now, level, reason: '[系统]', title: msg, price: 0 },
    ...terminalLogs.value,
  ].slice(0, MAX_LOGS);
  setTimeout(() => {
    terminalScrollTop.value = terminalScrollTop.value === 0 ? 0.1 : 0;
  }, 50);
};

const addConnectionWarning = (msg, force = false) => {
  const now = Date.now();
  if (!force && now - lastConnectionWarningAt < WATCHDOG_LOG_COOLDOWN_MS) return;
  lastConnectionWarningAt = now;
  addSystemLog(msg, 'warning');
};

const normalizeItemId = (rawItemId) => {
  const raw = String(rawItemId || '').trim();
  if (!raw) return '';
  const match = raw.match(/(?:[?&](?:id|itemId)=|\/item\/)?(\d{6,})/);
  return match ? match[1] : raw;
};

const normalizeItemImageUrl = (rawUrl) => {
  const url = String(rawUrl || '').trim();
  if (!url) return FALLBACK_ITEM_IMAGE;
  if (url.startsWith('//')) return `https:${url}`;
  if (url.startsWith('http://')) return `https://${url.slice(7)}`;
  if (/^https:\/\//i.test(url)) return url;
  return FALLBACK_ITEM_IMAGE;
};

const upsertHitItem = (incomingItem) => {
  if (!incomingItem) return null;
  const itemId = normalizeItemId(incomingItem.item_id);
  if (!itemId) return null;

  const normalizedItem = {
    ...incomingItem,
    item_id: itemId,
    image_url: normalizeItemImageUrl(incomingItem.image_url),
  };
  const duplicatedIndex = items.value.findIndex(
    (existingItem) => normalizeItemId(existingItem?.item_id) === itemId,
  );

  if (duplicatedIndex >= 0) {
    const nextItems = [...items.value];
    nextItems.splice(duplicatedIndex, 1);
    items.value = [normalizedItem, ...nextItems].slice(0, 50);
    return { item: normalizedItem, isDuplicate: true };
  }

  items.value = [normalizedItem, ...items.value].slice(0, 50);
  return { item: normalizedItem, isDuplicate: false };
};

const onItemImageError = (item) => {
  if (item) item.image_url = FALLBACK_ITEM_IMAGE;
};

// ==========================================
// Android 后台保活，使用唤醒锁和常驻通知。
// ==========================================
const enableAndroidKeepAlive = () => {
  // #ifdef APP-PLUS
  if (plus.os.name === 'Android') {
    try {
      const main = plus.android.runtimeMainActivity();
      const Context = plus.android.importClass('android.content.Context');
      const PowerManager = plus.android.importClass('android.os.PowerManager');
      const NotificationManager = plus.android.importClass('android.app.NotificationManager');
      const Build = plus.android.importClass('android.os.Build');
      const Notification = plus.android.importClass('android.app.Notification');
      const NotificationChannel = plus.android.importClass('android.app.NotificationChannel');
      const Intent = plus.android.importClass('android.content.Intent');
      const PendingIntent = plus.android.importClass('android.app.PendingIntent');

      // 获取 CPU 唤醒锁，息屏后仍保留后台心跳。
      const pm = main.getSystemService(Context.POWER_SERVICE);
      globalWakeLock = pm.newWakeLock(1, "Hunter::BackgroundKeepAlive");
      globalWakeLock.acquire();

      // 系统常驻通知用于保持后台运行感知。
      const nm = main.getSystemService(Context.NOTIFICATION_SERVICE);
      const channelId = "hunter_keep_alive";
      
      if (Build.VERSION.SDK_INT >= 26) {
        const channel = new NotificationChannel(channelId, "后台监控保活", 2); // 低优先级通知通道。
        channel.setDescription("保持中枢网络持续连接");
        channel.enableLights(false);
        channel.enableVibration(false);
        nm.createNotificationChannel(channel);
      }

      let builder;
      if (Build.VERSION.SDK_INT >= 26) {
        builder = new Notification.Builder(main, channelId);
      } else {
        builder = new Notification.Builder(main);
      }

      // 通知点击后回到 App。
      const intent = new Intent(main, main.getClass());
      let flags = 134217728; // 复用已有 PendingIntent。
      if (Build.VERSION.SDK_INT >= 23) flags |= 67108864; // Android 12 的不可变标记。
      const pendingIntent = PendingIntent.getActivity(main, 0, intent, flags);

      // 17301569 是安卓系统内置的感叹号图标。
      builder.setSmallIcon(17301569) 
             .setContentTitle("🟢 闲鱼猎手 - 监控中")
             .setContentText("引擎正在后台保持网络心跳，请勿清理后台...")
             .setOngoing(true) // 常驻通知，不会被普通滑动清掉。
             .setContentIntent(pendingIntent);

      nm.notify(NOTIFY_ID, builder.build());
      addSystemLog('🛡️ 物理唤醒锁与常驻通知部署成功！');
    } catch (e) {
      console.error("[Native保活] 部署失败", e);
    }
  }
  // #endif
};

// ==========================================
// 后台连接看门狗。
// ==========================================
const startWatchdog = () => {
  if (watchdogTimer) clearInterval(watchdogTimer);
  // 只在确认断线超过宽限期后介入，避免连接中/短暂后台冻结时误触发。
  watchdogTimer = setInterval(() => {
    if (!serverIP.value || !authToken.value || wsConnected.value) return;
    const now = Date.now();
    if (socketConnecting && socketTask && now - socketConnectStartedAt < WATCHDOG_CONNECT_GRACE_MS) return;
    if (reconnectTimer && now - lastWatchdogInterventionAt < WATCHDOG_RECONNECT_COOLDOWN_MS) return;
    if (now - lastSocketActivityAt < WATCHDOG_CONNECT_GRACE_MS) return;
    if (now - lastWatchdogInterventionAt < WATCHDOG_RECONNECT_COOLDOWN_MS) return;

    lastWatchdogInterventionAt = now;
    addConnectionWarning('看门狗检测到连接长时间断开，正在重连');
    disconnectSocket(true);
    scheduleReconnect(500);
  }, WATCHDOG_CHECK_INTERVAL_MS);
};

const clearTimers = () => {
  if (pingInterval) clearInterval(pingInterval);
  if (pongTimeout) clearTimeout(pongTimeout);
  if (reconnectTimer) clearTimeout(reconnectTimer);
  if (localSleepTimer) clearInterval(localSleepTimer);
  pingInterval = null;
  pongTimeout = null;
  reconnectTimer = null;
  localSleepTimer = null;
};

const isCurrentSocket = (task, generation) => socketTask === task && socketGeneration === generation;

const terminalStyle = computed(() => {
  if (!terminalOpen.value) {
    // 收起状态下抽屉停在屏幕上方。
    const offset = Math.max(0, pullOffsetY.value); 
    return { transform: `translateY(calc(-100% + ${offset}px))` };
  } else {
    // 展开状态下抽屉回到原点。
    const offset = Math.min(0, pullOffsetY.value); 
    return { transform: `translateY(${offset}px)` };
  }
});

const bindPickerChange = (e) => {
  matchModeIndex.value = e.detail.value;
  ruleForm.value.match_mode = matchModeValues[e.detail.value];
};

const parseServerAddress = () => {
  const raw = String(serverIP.value || '').trim();
  if (!raw) return { host: '', protocol: 'http' };

  const schemeMatch = raw.match(/^(https?|wss?):\/\//i);
  const explicitScheme = schemeMatch ? schemeMatch[1].toLowerCase() : '';
  const hostPart = raw
    .replace(/^(https?|wss?):\/\//i, '')
    .split(/[/?#]/)[0]
    .trim();

  if (!hostPart) return { host: '', protocol: 'http' };

  const hostWithoutPort = hostPart.replace(/:\d+$/, '');
  const hasPort = /:\d+$/.test(hostPart);
  const isLocalHost = /^(localhost|127\.|0\.0\.0\.0|10\.|192\.168\.|172\.(1[6-9]|2\d|3[0-1])\.)/i.test(hostWithoutPort);
  const isIpAddress = /^\d{1,3}(\.\d{1,3}){3}$/.test(hostWithoutPort);
  const isPublicDomain = !isLocalHost && !isIpAddress && hostWithoutPort.includes('.');

  const protocol = explicitScheme === 'https' || explicitScheme === 'wss' || (!explicitScheme && !hasPort && isPublicDomain)
    ? 'https'
    : 'http';

  const host = hasPort || protocol === 'https' ? hostPart : `${hostPart}:8000`;
  return { host, protocol };
};

const getFormattedAddress = () => parseServerAddress().host;

const getHttpUrl = () => {
  const { host, protocol } = parseServerAddress();
  return host ? `${protocol}://${host}` : '';
};

const getWsUrl = () => {
  const { host, protocol } = parseServerAddress();
  const wsProtocol = protocol === 'https' ? 'wss' : 'ws';
  const tokenQuery = authToken.value ? `?access_token=${encodeURIComponent(authToken.value)}` : '';
  return host ? `${wsProtocol}://${host}/ws/app${tokenQuery}` : '';
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const loadAddressHistory = async () => {
  try {
    const res = await request('/api/app_connection_history?limit=20', 'GET');
    addressHistory.value = Array.isArray(res?.data) ? res.data : [];
  } catch (error) {}
};

const rememberConnectedAddress = async () => {
  const address = String(serverIP.value || '').trim();
  if (!address) return;
  uni.setStorageSync('server_ip', address);
  try {
    await request('/api/app_connection_history', 'POST', {
      address,
      normalized_url: getHttpUrl(),
    });
    await loadAddressHistory();
  } catch (error) {}
};

const syncPairingStateForAddress = (address) => {
  const storedToken = uni.getStorageSync(`auth_token:${String(address || '').trim()}`) || '';
  authToken.value = storedToken;
  showPairingInput.value = !storedToken;
  pairingCode.value = '';
};

const onServerInput = (event) => {
  if (addressHistoryHideTimer) {
    clearTimeout(addressHistoryHideTimer);
    addressHistoryHideTimer = null;
  }
  const inputAddress = String(event?.detail?.value ?? serverIP.value ?? '').trim();
  const activeAddress = String(uni.getStorageSync('server_ip') || '').trim();
  if (inputAddress !== activeAddress && socketTask) disconnectSocket(false);
  syncPairingStateForAddress(inputAddress);
  addressInputFocused.value = true;
};

const onServerInputFocus = () => {
  if (addressHistoryHideTimer) {
    clearTimeout(addressHistoryHideTimer);
    addressHistoryHideTimer = null;
  }
  addressInputFocused.value = true;
};

const onServerInputBlur = () => {
  if (addressHistoryHideTimer) clearTimeout(addressHistoryHideTimer);
  addressHistoryHideTimer = setTimeout(() => {
    addressInputFocused.value = false;
  }, 180);
};

const selectAddressHistory = (address) => {
  if (addressHistoryHideTimer) clearTimeout(addressHistoryHideTimer);
  serverIP.value = address;
  syncPairingStateForAddress(address);
  addressInputFocused.value = false;
};

const togglePairingInput = () => {
  if (pairingBusy.value) return;
  showPairingInput.value = !showPairingInput.value;
  pairingCode.value = '';
};

const onPairingCodeInput = (event) => {
  const digits = String(event?.detail?.value ?? pairingCode.value ?? '')
    .replace(/\D/g, '')
    .slice(0, 6);
  pairingCode.value = digits;
  return digits;
};

const invalidateAuthToken = (message = '配对已失效，请重新配对') => {
  const address = String(serverIP.value || '').trim();
  const hadToken = !!authToken.value;
  if (address) uni.removeStorageSync(`auth_token:${address}`);
  disconnectSocket(false);
  if (statsTimer) clearInterval(statsTimer);
  statsTimer = null;
  authToken.value = '';
  pairingCode.value = '';
  showPairingInput.value = true;
  currentTab.value = 'config';
  crawlerActionText.value = '需要重新配对';
  if (hadToken) {
    addSystemLog(message, 'warning');
    uni.showToast({ title: message, icon: 'none' });
  }
};

const responseErrorMessage = (resp, fallback) => {
  const body = resp?.data;
  const detail = typeof body === 'object' && body !== null
    ? (body.detail || body.msg || body.message)
    : '';
  return String(detail || fallback || '请求失败');
};

const request = (endpoint, method = 'GET', data = null) =>
  new Promise((resolve, reject) => {
    if (!serverIP.value) {
      reject(new Error('未设置服务器地址'));
      return;
    }

    if (!authToken.value && endpoint !== '/api/auth/pair') {
      const error = new Error('需要先完成 App 配对');
      error.statusCode = 401;
      reject(error);
      return;
    }

    const requestToken = authToken.value;
    uni.request({
      url: getHttpUrl() + endpoint,
      method,
      data,
      header: requestToken ? { Authorization: `Bearer ${requestToken}` } : {},
      timeout: 10000,
      success: (resp) => {
        if (resp.statusCode < 200 || resp.statusCode >= 300) {
          const error = new Error(responseErrorMessage(resp, `HTTP ${resp.statusCode}`));
          error.statusCode = Number(resp.statusCode || 0);
          if (error.statusCode === 401 && endpoint !== '/api/auth/pair' && requestToken) {
            invalidateAuthToken();
          }
          reject(error);
          return;
        }
        resolve(resp.data);
      },
      fail: (err) => reject(err),
    });
  });

const safeReq = async (endpoint, method = 'GET', data = null, expectedType = null) => {
  const res = await request(endpoint, method, data);
  if (!res || res.status !== 'success') {
    throw new Error(res?.msg || res?.detail || `请求失败：${endpoint}`);
  }
  if (expectedType === 'array' && !Array.isArray(res.data)) {
    throw new Error(`返回数组格式无效：${endpoint}`);
  }
  if (expectedType === 'object' && (typeof res.data !== 'object' || res.data === null || Array.isArray(res.data))) {
    throw new Error(`返回对象格式无效：${endpoint}`);
  }
  return res;
};

const handleRequestError = (error, title) => {
  console.error('[request-error]', error);
  const authExpired = Number(error?.statusCode || 0) === 401;
  if (!authExpired) uni.showToast({ title, icon: 'none' });
  addSystemLog(`${title}${error?.message ? `：${error.message}` : ''}`, 'warning');
};

const getRuleVisual = (rule) => rule?.visual || {};

const resolveRuleVisualImageUrl = (imageUrl) => {
  const clean = String(imageUrl || '').trim();
  if (!clean) return '';
  if (/^https?:\/\//i.test(clean)) return clean;
  if (clean.startsWith('/')) {
    const base = getHttpUrl();
    return base ? `${base}${clean}` : '';
  }
  return '';
};

const getRuleVisualImages = (rule) => {
  const visual = getRuleVisual(rule);
  const rawImages = Array.isArray(visual.images) ? visual.images : [];
  const images = rawImages
    .map((item, index) => ({
      id: item?.id || index,
      image_url: resolveRuleVisualImageUrl(item?.image_url),
    }))
    .filter((item) => item.image_url);
  if (images.length) return images;
  const imageUrl = resolveRuleVisualImageUrl(visual.image_url);
  if (!imageUrl) return [];
  return [{ id: 0, image_url: imageUrl }];
};

const getRuleVisualImageUrl = (rule) => getRuleVisualImages(rule)[0]?.image_url || '';

const hasRuleVisualImage = (rule) => Boolean(getRuleVisual(rule).has_image && getRuleVisualImages(rule).length);

const getRuleVisualMaxImages = (rule) => Number(getRuleVisual(rule).max_images || 10);

const isRuleVisualFull = (rule) => getRuleVisualImages(rule).length >= getRuleVisualMaxImages(rule);

const getRuleUploadText = (rule) => {
  if (isRuleVisualFull(rule)) return '已满';
  return hasRuleVisualImage(rule) ? '加图' : '配图';
};

const handleRuleVisualUploadTap = (rule) => {
  if (isRuleVisualFull(rule)) return;
  openRuleVisualSourceSheet(rule.keyword);
};

const findRuleByKeyword = (keyword) => rules.value.find((item) => String(item.keyword || '').trim() === String(keyword || '').trim()) || null;

const isRuleVisualEffective = (rule) => {
  const visual = getRuleVisual(rule);
  if (visual.effective !== undefined) return Boolean(visual.effective);
  return Boolean(visual.enabled && visual.has_image && visual.model_ready);
};

const getRuleVisualStatusText = (rule) => {
  if (!hasRuleVisualImage(rule)) return '';
  const visual = getRuleVisual(rule);
  if (visual.status_text) return String(visual.status_text);
  return isRuleVisualEffective(rule) ? '图片识别生效中' : '图片已配置，模型未就绪';
};

const previewRuleVisualImage = (rule, index = 0) => {
  const urls = getRuleVisualImages(rule).map((item) => item.image_url).filter(Boolean);
  if (!urls.length) return;
  const current = urls[Math.max(0, Math.min(urls.length - 1, Number(index || 0)))] || urls[0];
  uni.previewImage({
    current,
    urls,
  });
};

const chooseRuleVisualImages = (sourceType, count = 1) =>
  new Promise((resolve, reject) => {
    uni.chooseImage({
      count: Math.max(1, Math.min(10, Number(count || 1))),
      sizeType: ['compressed'],
      sourceType: [sourceType],
      success: (res) => {
        const filePaths = Array.isArray(res.tempFilePaths) ? res.tempFilePaths.filter(Boolean) : [];
        filePaths.length ? resolve(filePaths) : reject(new Error('未选择图片'));
      },
      fail: reject,
    });
  });

const uploadRuleVisualImageFile = (keyword, filePath) =>
  new Promise((resolve, reject) => {
    if (!serverIP.value) {
      reject(new Error('未设置服务器地址'));
      return;
    }
    uni.uploadFile({
      url: `${getHttpUrl()}/api/rules/${encodeURIComponent(keyword)}/visual_images/upload`,
      filePath,
      name: 'images',
      timeout: 30000,
      header: authToken.value ? { Authorization: `Bearer ${authToken.value}` } : {},
      formData: {
        auth_token: authToken.value,
        enabled: 'true',
        threshold: '0.79',
      },
      success: (resp) => {
        if (resp.statusCode < 200 || resp.statusCode >= 300) {
          reject(new Error(`HTTP ${resp.statusCode}`));
          return;
        }
        let data = resp.data;
        try {
          data = typeof data === 'string' ? JSON.parse(data) : data;
        } catch (error) {
          reject(new Error('上传响应格式无效'));
          return;
        }
        if (!data || data.status !== 'success') {
          reject(new Error(data?.msg || data?.detail || '上传失败'));
          return;
        }
        resolve(data);
      },
      fail: reject,
    });
  });

const uploadRuleVisualSelectedFiles = async (keyword, filePaths) => {
  if (!keyword) return;
  const uploads = Array.isArray(filePaths) ? filePaths.filter(Boolean) : [];
  if (!uploads.length) return;
  let successCount = 0;
  const failures = [];
  try {
    uni.showLoading({ title: '上传中...' });
    for (const filePath of uploads) {
      try {
        await uploadRuleVisualImageFile(keyword, filePath);
        successCount += 1;
      } catch (error) {
        failures.push(error);
      }
    }
    if (!successCount) {
      throw failures[0] || new Error('上传图片失败');
    }
    let refreshed = true;
    try {
      await loadRules({ silent: true, retries: 3 });
    } catch (refreshError) {
      refreshed = false;
      console.warn('[rule-visual-refresh-error]', refreshError);
    }
    const failCount = failures.length;
    uni.showToast({
      title: failCount > 0
        ? `已上传 ${successCount} 张，失败 ${failCount} 张`
        : `图片已上传 ${successCount} 张`,
      icon: 'none',
    });
    addSystemLog(
      failCount > 0
        ? `规则 [${keyword}] 图片上传完成，成功 ${successCount} 张，失败 ${failCount} 张`
        : `规则 [${keyword}] 已配置图片识别参考图`,
      failCount > 0 ? 'warning' : (refreshed ? 'success' : 'warning')
    );
  } catch (error) {
    if (String(error?.errMsg || '').includes('cancel')) return;
    handleRequestError(error, '上传图片失败');
  } finally {
    uni.hideLoading();
  }
};

const uploadRuleVisualFromSource = async (keyword, sourceType) => {
  if (!keyword) return;
  try {
    const rule = findRuleByKeyword(keyword);
    const maxImages = getRuleVisualMaxImages(rule || {});
    const currentCount = getRuleVisualImages(rule || {}).length;
    const remaining = Math.max(0, maxImages - currentCount);
    if (remaining <= 0) {
      uni.showToast({ title: '参考图已满', icon: 'none' });
      return;
    }
    const filePaths = await chooseRuleVisualImages(sourceType, sourceType === 'camera' ? 1 : remaining);
    await uploadRuleVisualSelectedFiles(keyword, filePaths.slice(0, remaining));
  } catch (error) {
    if (String(error?.errMsg || '').includes('cancel')) return;
    handleRequestError(error, '上传图片失败');
  }
};

const openRuleVisualSourceSheet = (keyword) => {
  const cleanKeyword = String(keyword || '').trim();
  if (!cleanKeyword) {
    uni.showToast({ title: '请先填写关键词', icon: 'none' });
    return;
  }
  if (!serverIP.value) {
    uni.showToast({ title: '请先设置服务器地址', icon: 'none' });
    return;
  }
  const rule = findRuleByKeyword(cleanKeyword);
  if (rule && isRuleVisualFull(rule)) {
    uni.showToast({ title: '参考图已满', icon: 'none' });
    return;
  }
  uni.showActionSheet({
    itemList: ['直接拍摄', '从相册选择'],
    success: (res) => {
      const sourceType = res.tapIndex === 0 ? 'camera' : 'album';
      uploadRuleVisualFromSource(cleanKeyword, sourceType);
    },
    fail: () => {},
  });
};

const ensureCurrentRuleSavedForVisual = async () => {
  const keyword = String(ruleForm.value.keyword || '').trim();
  if (!keyword) {
    uni.showToast({ title: '请先填写关键词', icon: 'none' });
    return '';
  }

  uni.showLoading({ title: '保存规则...' });
  try {
    await safeReq('/api/rules', 'POST', { ...ruleForm.value, keyword });
    try {
      await loadRules({ silent: true, retries: 3 });
    } catch (refreshError) {
      console.warn('[rule-save-refresh-error]', refreshError);
    }
    return keyword;
  } catch (error) {
    handleRequestError(error, '保存规则失败');
    return '';
  } finally {
    uni.hideLoading();
  }
};

const uploadCurrentRuleVisual = async () => {
  const keyword = String(ruleForm.value.keyword || '').trim();
  if (!keyword) {
    uni.showToast({ title: '请先填写关键词', icon: 'none' });
    return;
  }
  if (!serverIP.value) {
    uni.showToast({ title: '请先设置服务器地址', icon: 'none' });
    return;
  }
  uni.showActionSheet({
    itemList: ['直接拍摄', '从相册选择'],
    success: async (res) => {
      const sourceType = res.tapIndex === 0 ? 'camera' : 'album';
      try {
        const savedKeyword = await ensureCurrentRuleSavedForVisual();
        if (!savedKeyword) return;
        const rule = findRuleByKeyword(savedKeyword);
        const maxImages = getRuleVisualMaxImages(rule || {});
        const currentCount = getRuleVisualImages(rule || {}).length;
        const remaining = Math.max(0, maxImages - currentCount);
        if (remaining <= 0) {
          uni.showToast({ title: '参考图已满', icon: 'none' });
          return;
        }
        const filePaths = await chooseRuleVisualImages(sourceType, sourceType === 'camera' ? 1 : remaining);
        await uploadRuleVisualSelectedFiles(savedKeyword, filePaths.slice(0, remaining));
      } catch (error) {
        if (String(error?.errMsg || '').includes('cancel')) return;
        handleRequestError(error, '上传图片失败');
      }
    },
    fail: () => {},
  });
};

const formatTerminalTime = (value) => {
  if (!value) return new Date().toLocaleTimeString('zh-CN', { hour12: false });
  const raw = String(value).trim();
  const timeMatch = raw.match(/\b\d{1,2}:\d{2}:\d{2}\b/);
  if (timeMatch) return timeMatch[0].padStart(8, '0');

  const timestamp = Number(value);
  if (Number.isFinite(timestamp) && timestamp > 0) {
    const date = new Date(timestamp > 1e12 ? timestamp : timestamp * 1000);
    if (!Number.isNaN(date.getTime())) return date.toLocaleTimeString('zh-CN', { hour12: false });
  }

  const parsed = new Date(raw.replace(/-/g, '/'));
  if (!Number.isNaN(parsed.getTime())) return parsed.toLocaleTimeString('zh-CN', { hour12: false });

  return raw.length > 8 ? raw.slice(0, 8) : raw;
};

const formatLogTitle = (title) => {
  const cleanTitle = String(title || '').replace(/\s+/g, ' ').trim();
  if (!cleanTitle) return '无标题消息';
  return cleanTitle.length > 56 ? `${cleanTitle.slice(0, 56)}...` : cleanTitle;
};

const shouldShowLogPrice = (price) => {
  const value = Number(price);
  return Number.isFinite(value) && value > 0;
};

const formatLogPrice = (price) => {
  const value = Number(price);
  if (!Number.isFinite(value)) return price || '';
  return Number.isInteger(value) ? String(value) : value.toFixed(2).replace(/\.00$/, '').replace(/(\.\d)0$/, '$1');
};

const formatCrawlerActionText = (payload, leftOverride = null) => {
  const state = payload?.state || payload?.runtime_state || 'unknown';
  const keyword = payload?.keyword || '';
  const left = Math.max(0, Number(leftOverride ?? payload?.time_left) || 0);
  const message = payload?.message || '';

  if (state === 'stopped') return message || '爬虫已停止，等待启动指令';
  if (state === 'starting') return message || '爬虫已启动，等待节点恢复扫描';
  if (state === 'scanning') return keyword ? `正在扫描 ${keyword}...` : (message || '正在扫描...');
  if (state === 'sleeping') return keyword ? `普通休眠 ${keyword}（${left}秒）` : `普通休眠（${left}秒）`;
  if (state === 'resting') return `大轮询休眠（${left}秒）`;
  if (state === 'idle') return message || `待命中（${left}秒）`;
  return message || crawlerActionText.value || '等待同步中...';
};

const applyCrawlerSync = (payload = {}) => {
  if (localSleepTimer) {
    clearInterval(localSleepTimer);
    localSleepTimer = null;
  }

  const state = payload.state || payload.runtime_state || 'unknown';
  let left = Math.max(0, Number(payload.time_left) || 0);
  crawlerActionText.value = formatCrawlerActionText(payload, left);

  if (state === 'stopped') {
    crawlerEnabled.value = false;
    return;
  }

  if (state === 'starting') {
    crawlerEnabled.value = true;
    return;
  }

  if ((state === 'sleeping' || state === 'resting' || state === 'idle') && left > 0) {
    localSleepTimer = setInterval(() => {
      left -= 1;
      if (left >= 0) {
        crawlerActionText.value = formatCrawlerActionText(payload, left);
      } else {
        clearInterval(localSleepTimer);
        localSleepTimer = null;
      }
    }, 1000);
  }
};

const applySystemStatus = (data = {}) => {
  applyProfileStatus(data);
  if (data.enabled !== undefined) crawlerEnabled.value = !!data.enabled;
  const hasProfileTruth = data.crawler_online !== undefined || data.profile_state !== undefined;
  if (data.enabled !== false && hasProfileTruth && data.crawler_online === false) {
    crawlerActionText.value = data.profile_state === 'offline' ? '账号心跳超时' : '节点离线';
    return;
  }
  if (!hasProfileTruth && data.status === 'offline') {
    crawlerActionText.value = '节点离线';
    return;
  }
  applyCrawlerSync({
    state: data.runtime_state,
    keyword: data.keyword,
    time_left: data.time_left,
    message: data.message,
    sleep_type: data.sleep_type,
  });
};

const onHeaderTouchStart = (e) => {
  touchStartY = e.touches[0].clientY;
  isPulling.value = true;
};

const onHeaderTouchMove = (e) => {
  if (!isPulling.value) return;
  const deltaY = e.touches[0].clientY - touchStartY;
  if (deltaY > 0) pullOffsetY.value = deltaY * 0.6;
};

const onHeaderTouchEnd = () => {
  isPulling.value = false;
  if (pullOffsetY.value > 80) terminalOpen.value = true;
  pullOffsetY.value = 0;
};

const onTerminalTouchStart = (e) => {
  touchStartY = e.touches[0].clientY;
  isPulling.value = true;
};

const onTerminalTouchMove = (e) => {
  if (!isPulling.value) return;
  const deltaY = e.touches[0].clientY - touchStartY;
  if (deltaY < 0) pullOffsetY.value = deltaY;
};

const onTerminalTouchEnd = () => {
  isPulling.value = false;
  if (pullOffsetY.value < -60) terminalOpen.value = false;
  pullOffsetY.value = 0;
};

const closeTerminal = () => {
  terminalOpen.value = false;
  pullOffsetY.value = 0;
};

const disconnectSocket = (allowReconnect = true) => {
  socketGeneration += 1;
  clearTimers();
  wsConnected.value = false;
  socketConnecting = false;
  const oldSocket = socketTask;
  socketTask = null;
  if (oldSocket) {
    try {
      oldSocket.close();
    } catch (e) {}
  }
  if (!allowReconnect) {
    crawlerActionText.value = '已手动断开连接';
  }
};

const scheduleReconnect = (delayMs = 5000) => {
  if (!serverIP.value || !authToken.value || reconnectTimer) return;
  const nextDelay = Math.max(300, Number(delayMs) || 1000);
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connectWebSocket();
  }, nextDelay);
};

const forceSocketReconnect = (reason = 'connection_lost', delayMs = 800) => {
  if (!serverIP.value || !authToken.value) return;
  if (pingInterval) clearInterval(pingInterval);
  if (pongTimeout) clearTimeout(pongTimeout);
  pingInterval = null;
  pongTimeout = null;
  wsConnected.value = false;
  socketConnecting = false;
  socketGeneration += 1;
  const oldSocket = socketTask;
  socketTask = null;
  if (oldSocket) {
    try { oldSocket.close(); } catch (e) {}
  }
  crawlerActionText.value = '重连中';
  addConnectionWarning(reason === 'heartbeat_timeout' ? '心跳超时，正在快速重连' : '连接中断，正在快速重连');
  scheduleReconnect(delayMs);
};

const connectWebSocket = () => {
  if (wsConnected.value || socketTask || !serverIP.value || !authToken.value) {
    if (serverIP.value && !authToken.value) crawlerActionText.value = '等待配对';
    return;
  }

  socketConnecting = true;
  socketConnectStartedAt = Date.now();
  lastSocketActivityAt = Date.now();
  const generation = socketGeneration + 1;
  socketGeneration = generation;
  const currentSocket = uni.connectSocket({ url: getWsUrl(), complete: () => {} });
  socketTask = currentSocket;

  currentSocket.onOpen(() => {
    if (!isCurrentSocket(currentSocket, generation)) return;
    socketConnecting = false;
    wsConnected.value = true;
    reconnectAttempts = 0;
    lastSocketActivityAt = Date.now();
    crawlerActionText.value = '已连接节点';
    addSystemLog('节点连接成功');
    rememberConnectedAddress();
    
    // 心跳间隔短于 Uvicorn 默认超时窗口。
    pingInterval = setInterval(() => {
      if (!isCurrentSocket(currentSocket, generation)) return;
      try {
        currentSocket.send({ data: 'ping' });
      } catch (e) {
        forceSocketReconnect('send_failed', 500);
        return;
      }
      
      if (pongTimeout) clearTimeout(pongTimeout);
      pongTimeout = setTimeout(() => {
        if (isCurrentSocket(currentSocket, generation)) {
          forceSocketReconnect('heartbeat_timeout', 500);
        }
      }, PONG_TIMEOUT_MS);
    }, PING_INTERVAL_MS);
  });

  currentSocket.onMessage((res) => {
    if (!isCurrentSocket(currentSocket, generation)) return;
    if (res.data === 'pong') {
      lastSocketActivityAt = Date.now();
      if (pongTimeout) clearTimeout(pongTimeout);
      return;
    }

    try {
      lastSocketActivityAt = Date.now();
      const payload = JSON.parse(res.data);

      if (payload.action === 'captcha_required') {
        const base64 = payload.image_base64 || '';
        captchaImage.value = base64.startsWith('data:image') ? base64 : `data:image/png;base64,${base64}`;
        showCaptchaModal.value = true;
        // #ifdef APP-PLUS
        uni.vibrateLong();
        // #endif
        addSystemLog('收到验证码处理请求', 'warning');
        return;
      }

      if (payload.action === 'crawler_sync') {
        applyCrawlerSync(payload);
        return;
      }

      if (payload.action === 'crawler_status') {
        applyProfileStatus(payload);
        crawlerEnabled.value = !!payload.enabled;
        if (!payload.enabled) {
          applyCrawlerSync({ state: 'stopped', message: payload.message || '爬虫已停止，等待启动指令', time_left: 0 });
        } else if (payload.message) {
          crawlerActionText.value = payload.message;
        }
        addSystemLog(payload.enabled ? '爬虫已启动' : '爬虫已停止');
        return;
      }

      if (payload.action === 'profile_status') {
        applyProfileStatus(payload);
        return;
      }

      if (payload.action === 'rules_updated') {
        loadRules();
        return;
      }

      if (payload.action === 'new_item') {
        const item = payload.data;
        const result = upsertHitItem(item);
        let shouldAck = !!result;
        if (result && !result.isDuplicate) {
          sendNativeNotification('发现新商品', `¥${result.item.price} - ${result.item.title}`, result.item.jump_url_buy);
        }
        if (shouldAck && isCurrentSocket(currentSocket, generation)) {
          currentSocket.send({
            data: JSON.stringify({
              action: 'notification_ack',
              notification_id: payload.notification_id || null,
              item_id: item?.item_id || '',
            }),
          });
        }
        return;
      }

      if (payload.action === 'admin_log') {
        terminalLogs.value = [
          {
            time: payload.time || new Date().toLocaleTimeString('zh-CN', { hour12: false }),
            level: payload.level,
            reason: payload.reason,
            title: payload.title,
            price: payload.price,
          },
          ...terminalLogs.value,
        ].slice(0, MAX_LOGS);
        setTimeout(() => {
          terminalScrollTop.value = terminalScrollTop.value === 0 ? 0.1 : 0;
        }, 50);
        return;
      }

      if (payload.action === 'fuse_alert') {
        addSystemLog(`风控告警：${payload.msg}`, 'warning');
      }
    } catch (error) {
      console.error('[ws-message-error]', error);
    }
  });

  currentSocket.onError((error) => {
    if (!isCurrentSocket(currentSocket, generation)) return;
    console.error('[ws-error]', error);
    reconnectAttempts += 1;
    forceSocketReconnect('socket_error', Math.min(1000 + reconnectAttempts * 500, 5000));
  });

  currentSocket.onClose((event = {}) => {
    if (!isCurrentSocket(currentSocket, generation)) return;
    const unauthorized = Number(event?.code || 0) === 1008 || String(event?.reason || '').toLowerCase().includes('unauthorized');
    const shouldReconnect = !!serverIP.value && !!authToken.value && !unauthorized;
    socketConnecting = false;
    wsConnected.value = false;
    clearTimers();
    socketTask = null;
    if (unauthorized) {
      invalidateAuthToken();
      return;
    }
    crawlerActionText.value = '连接已关闭';
    addConnectionWarning('连接已关闭');
    if (shouldReconnect) {
      reconnectAttempts += 1;
      scheduleReconnect(Math.min(1000 + reconnectAttempts * 500, 5000));
    }
  });
};

const loadRules = async (options = {}) => {
  const silent = options.silent === true;
  const retries = Number(options.retries ?? 3);

  if (rulesLoadingPromise) {
    try {
      await rulesLoadingPromise;
    } catch (error) {
      if (!silent) handleRequestError(error, '加载规则失败');
    }
    return;
  }

  rulesLoadingPromise = (async () => {
    let lastError = null;
    for (let attempt = 1; attempt <= retries; attempt += 1) {
      try {
        const res = await safeReq('/api/rules', 'GET', null, 'array');
        rules.value = res.data;
        return;
      } catch (error) {
        lastError = error;
        if (Number(error?.statusCode || 0) === 401) break;
        if (attempt < retries) {
          await sleep(300 * attempt);
        }
      }
    }
    throw lastError || new Error('加载规则失败');
  })();

  try {
    await rulesLoadingPromise;
  } catch (error) {
    if (rules.value.length === 0) rules.value = [];
    if (!silent) handleRequestError(error, '加载规则失败');
  } finally {
    rulesLoadingPromise = null;
  }
};

const loadSettings = async () => {
  try {
    const res = await safeReq('/api/settings', 'GET', null, 'object');
    sysConfig.value = { ...DEFAULT_SETTINGS, ...res.data };
  } catch (error) {
    sysConfig.value = { ...DEFAULT_SETTINGS };
    handleRequestError(error, '加载设置失败');
  }
};

const toggleCrawler = async () => {
  const action = crawlerEnabled.value ? 'stop' : 'start';
  uni.showLoading({ title: '发送中...' });
  try {
    const res = await safeReq('/api/crawler_control', 'POST', { auth_token: authToken.value, action }, 'object');
    const control = res.data || res;
    crawlerEnabled.value = !!control.enabled;
    if (control.runtime) applySystemStatus(control.runtime);
    else crawlerActionText.value = control.msg || (crawlerEnabled.value ? '爬虫已启动' : '爬虫已停止');
    addSystemLog(control.msg || (crawlerEnabled.value ? '爬虫已启动' : '爬虫已停止'));
    uni.showToast({ title: control.msg || '操作成功', icon: 'none' });
  } catch (error) {
    handleRequestError(error, '发送指令失败');
  } finally {
    uni.hideLoading();
  }
};

const clearTerminalCache = async () => {
  try {
    await safeReq('/api/clear_cache', 'POST', null, 'object');
    terminalLogs.value = [];
    addSystemLog('缓存已清理');
    uni.showToast({ title: '缓存已清理', icon: 'none' });
  } catch (error) {
    handleRequestError(error, '清理缓存失败');
  }
};

const pingTerminal = () => {
  if (!socketTask) {
    addSystemLog('节点未连接', 'warning');
    return;
  }
  socketTask.send({ data: 'ping' });
  addSystemLog('已发送心跳检测');
};

const saveRule = async () => {
  if (!ruleForm.value.keyword) return;
  uni.showLoading({ title: '保存中...' });
  try {
    await safeReq('/api/rules', 'POST', ruleForm.value);
    uni.showToast({ title: '规则已保存', icon: 'none' });
    await loadRules();
  } catch (error) {
    handleRequestError(error, '保存规则失败');
  } finally {
    uni.hideLoading();
  }
};

const deleteRule = async (keyword) => {
  try {
    // encodeURIComponent 处理空格和特殊符号。
    await safeReq(`/api/rules/${encodeURIComponent(keyword)}`, 'DELETE');
    await loadRules();
  } catch (error) {
    handleRequestError(error, '删除规则失败');
  }
};

const saveSettings = async () => {
  uni.showLoading({ title: '保存中...' });
  try {
    await safeReq('/api/settings', 'POST', sysConfig.value);
    uni.showToast({ title: '设置已更新', icon: 'none' });
    addSystemLog('设置已更新');
  } catch (error) {
    handleRequestError(error, '保存设置失败');
  } finally {
    uni.hideLoading();
  }
};

const initializeRuntime = async (options = {}) => {
  if (!serverIP.value) return;

  if (!authToken.value) {
    showPairingInput.value = true;
    crawlerActionText.value = '等待配对';
    return;
  }

  if (statsTimer) clearInterval(statsTimer);
  statsTimer = setInterval(() => loadRuntimeStatus({ silent: true, applyCrawler: false }), 30000);

  connectWebSocket();
  loadRules({ silent: options.silentRules === true, retries: Number(options.retries ?? 2) });
  if (options.loadSettings === true) loadSettings();

  if (!keepAliveStarted) {
    enableAndroidKeepAlive();
    keepAliveStarted = true;
  }
  startWatchdog();

  try {
    await loadRuntimeStatus({ silent: false, applyCrawler: true });
  } catch (error) {
    handleRequestError(error, '加载系统状态失败');
  }

  if (!visibilityResumeBound && typeof document !== 'undefined') {
    visibilityResumeBound = true;
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === 'visible') {
         if (!wsConnected.value || !socketTask) {
             addSystemLog('检测到应用唤醒，恢复网络中...', 'warning');
             disconnectSocket(true);
             connectWebSocket();
         }
      }
    });
  }
};

const updateServerIP = async () => {
  if (pairingBusy.value) return;
  const input = String(serverIP.value || '').trim();
  if (!input) {
    uni.showToast({ title: '请输入服务器地址', icon: 'none' });
    return;
  }
  serverIP.value = input;
  const storedToken = uni.getStorageSync(`auth_token:${input}`) || '';
  if (!authToken.value && storedToken) authToken.value = storedToken;
  const code = String(pairingCode.value || '').trim();
  const shouldPair = showPairingInput.value || !authToken.value;
  let pairedNow = false;
  if (shouldPair) {
    if (!/^\d{6}$/.test(code)) {
      uni.showToast({ title: '请输入 6 位配对码', icon: 'none' });
      return;
    }
    pairingBusy.value = true;
    try {
      const paired = await request('/api/auth/pair', 'POST', { code, label: 'Xianyu Hunter App' });
      const token = String(paired?.data?.access_token || '').trim();
      if (!token) throw new Error('配对响应缺少令牌');
      authToken.value = token;
      uni.setStorageSync(`auth_token:${input}`, token);
      pairingCode.value = '';
      showPairingInput.value = false;
      pairedNow = true;
    } catch (error) {
      const statusCode = Number(error?.statusCode || 0);
      const message = statusCode === 429
        ? '尝试过多，请稍后再试'
        : statusCode === 401
          ? '配对码无效或已过期'
          : '无法完成配对，请检查地址';
      uni.showToast({ title: message, icon: 'none' });
      addSystemLog(`App 配对失败：${error?.message || message}`, 'warning');
      return;
    } finally {
      pairingBusy.value = false;
    }
  }
  uni.setStorageSync('server_ip', input);
  uni.showToast({ title: pairedNow ? '配对成功，正在连接' : '正在重连...', icon: 'none' });
  disconnectSocket(false);
  setTimeout(() => {
    initializeRuntime({ retries: 4, loadSettings: true });
  }, 500);
};

const switchTab = (tab) => {
  currentTab.value = tab;
  if (!serverIP.value) {
    uni.showToast({ title: '请先设置服务器地址', icon: 'none' });
    return;
  }
  if (tab === 'rules') loadRules({ retries: 4 });
  if (tab === 'config') loadSettings();
};

const handleCaptchaTap = (e) => {
  const query = uni.createSelectorQuery();
  query
    .select('#captcha-img')
    .boundingClientRect((data) => {
      if (!data || !socketTask) return;
      socketTask.send({
        data: JSON.stringify({
          action: 'captcha_solve',
          x: ((e.detail.x - data.left) / data.width) * 100,
          y: ((e.detail.y - data.top) / data.height) * 100,
        }),
      });
      uni.showToast({ title: '坐标已发送', icon: 'none' });
      showCaptchaModal.value = false;
    })
    .exec();
};

const cancelCaptcha = async () => {
  showCaptchaModal.value = false;
  let sent = false;
  if (socketTask) {
    try {
      socketTask.send({ data: JSON.stringify({ action: 'captcha_cancel' }) });
      sent = true;
    } catch (e) {
      sent = false;
    }
  }
  try {
    await safeReq('/api/captcha/cancel', 'POST', { auth_token: authToken.value }, 'object');
  } catch (e) {
    if (!sent) {
      addSystemLog('验证码取消指令发送失败', 'warning');
    }
  }
  uni.showToast({ title: '已忽略验证码', icon: 'none' });
};

const sendNativeNotification = (title, content, jumpUrl) => {
  // #ifdef APP-PLUS
  try {
    plus.push.createMessage(content, jumpUrl, { title });
    uni.vibrateLong();
    return true;
  } catch (error) {}
  // #endif
  // #ifndef APP-PLUS
  return true;
  // #endif
  return false;
};

const jump = (url) => {
  // #ifdef APP-PLUS
  if (plus.os.name === 'Android') {
    try {
      const Intent = plus.android.importClass('android.content.Intent');
      const Uri = plus.android.importClass('android.net.Uri');
      const main = plus.android.runtimeMainActivity();
      const intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
      intent.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
      main.startActivity(intent);
    } catch (error) {
      plus.runtime.openURL(url);
    }
  } else {
    plus.runtime.openURL(url);
  }
  // #endif
};

onMounted(async () => {
  await initializeRuntime({ silentRules: true, retries: 2 });
});

onUnmounted(() => {
  disconnectSocket(false);
  if (watchdogTimer) clearInterval(watchdogTimer);
  if (statsTimer) clearInterval(statsTimer);
  // #ifdef APP-PLUS
  // 退出 App 时释放唤醒锁和通知。
  if (plus.os.name === 'Android') {
    try {
      if (globalWakeLock) globalWakeLock.release();
      const main = plus.android.runtimeMainActivity();
      const Context = plus.android.importClass('android.content.Context');
      const nm = main.getSystemService(Context.NOTIFICATION_SERVICE);
      nm.cancel(NOTIFY_ID);
    } catch (e) {}
  }
  // #endif
});

</script>

<style scoped>
.account-bar {
  display: flex; align-items: center; margin-top: 6px;
  box-sizing: border-box;
  max-width: calc(100% - 22px);
  min-width: 0;
  padding: 4px 12px; border-radius: 16px;
  background: rgba(59, 130, 246, 0.1);
  font-size: 12px; color: #2563EB;
  line-height: 18px;
  white-space: nowrap;
}
.account-bar-icon {
  flex: 0 0 auto;
  margin-right: 6px;
}
.account-bar-text {
  display: block;
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}
.account-bar-separator {
  flex: 0 0 auto;
  margin: 0 6px;
  color: rgba(37, 99, 235, 0.45);
}
.account-bar-current {
  display: block;
  flex: 0 1 auto;
  max-width: 108px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}
.account-bar-current-empty {
  color: #64748B;
}
.app-container { height: 100vh; background: #F4F6F9; display: flex; flex-direction: column; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; overflow: hidden; }

/* 顶部感应与状态区 */
.header-glass { 
  box-sizing: border-box;
  padding-top: calc(10px + var(--status-bar-height)); 
  height: calc(90px + var(--status-bar-height)); 
  background: rgba(255, 255, 255, 0.75); 
  backdrop-filter: saturate(180%) blur(20px); 
  display: flex; flex-direction: column; justify-content: center; align-items: center; 
  position: relative; z-index: 998; 
  box-shadow: 0 4px 30px rgba(0, 0, 0, 0.04); 
}

.pull-down-hint {
  position: absolute; top: calc(5px + var(--status-bar-height));
  font-size: 11px; color: #9CA3AF; font-weight: bold; pointer-events: none;
}

.status-indicator { display: flex; align-items: center; padding: 6px 16px; border-radius: 30px; font-size: 13px; font-weight: 600; transition: opacity 0.2s; margin-top: 8px;}
.status-online { background: #E8F5E9; color: #10B981; }
.status-offline { background: #FEE2E2; color: #EF4444; }
.dot { width: 8px; height: 8px; border-radius: 50%; margin-right: 8px; background: currentColor; }
.pulse-animation { animation: pulse 2s infinite; }

.main-content { 
  position: absolute;
  top: calc(100px + var(--status-bar-height)); 
  bottom: 85px; 
  width: 100%;
  padding: 5px 15px 15px 15px; 
  box-sizing: border-box; 
}
.view-layer { width: 100%; }

@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }
@keyframes slideUp { from { opacity: 0; transform: translateY(20px); } to { opacity: 1; transform: translateY(0); } }
@keyframes pulse { 0% { transform: scale(0.95); box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.7); } 70% { transform: scale(1); box-shadow: 0 0 0 6px rgba(16, 185, 129, 0); } 100% { transform: scale(0.95); box-shadow: 0 0 0 0 rgba(16, 185, 129, 0); } }
.fade-in { animation: fadeIn 0.4s ease-out; }
.slide-up { animation: slideUp 0.5s cubic-bezier(0.16, 1, 0.3, 1) both; }

.shadow { box-shadow: 0 8px 24px rgba(149, 157, 165, 0.1); }
.panel-card { background: #FFFFFF; border-radius: 20px; padding: 24px; margin-bottom: 20px; }
.panel-title { font-size: 18px; font-weight: bold; color: #1F2937; margin-bottom: 16px; display: block; }
.section-title { font-size: 14px; font-weight: bold; color: #6B7280; margin: 24px 0 12px 8px; }

.input-group { margin-bottom: 12px; }
.input-row { display: flex; gap: 12px; }
.half { flex: 1; }
.neo-input { background: #F3F4F6; height: 48px; border-radius: 12px; padding: 0 16px; font-size: 15px; color: #1F2937; transition: all 0.2s; }
.neo-input:focus { background: #FFFFFF; border: 1px solid #3B82F6; box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.1); }
.ph-color { color: #9CA3AF; }
.visual-upload-panel { display: flex; align-items: center; justify-content: space-between; gap: 12px; background: #EFF6FF; border: 1px solid rgba(59, 130, 246, 0.12); border-radius: 14px; padding: 13px 14px; margin: 2px 0 16px 0; }
.visual-upload-copy { display: flex; flex-direction: column; min-width: 0; }
.visual-upload-btn { flex-shrink: 0; background: #1F2937; color: #FFF; font-size: 13px; font-weight: 700; padding: 8px 14px; border-radius: 14px; box-shadow: 0 4px 12px rgba(31, 41, 55, 0.16); transition: transform 0.1s; }
.visual-upload-btn:active { transform: scale(0.96); }
.address-input-wrap { position: relative; width: 100%; }
.address-history-pop { position: absolute; top: 56px; left: 0; right: 0; z-index: 30; background: rgba(255, 255, 255, 0.96); border: 1px solid rgba(59, 130, 246, 0.14); border-radius: 16px; padding: 6px; box-shadow: 0 18px 36px rgba(15, 23, 42, 0.14); backdrop-filter: blur(16px); animation: historyPop 0.18s cubic-bezier(0.16, 1, 0.3, 1); }
.address-history-item { padding: 10px 12px; border-radius: 12px; transition: all 0.16s ease; }
.address-history-item:active { background: #EFF6FF; transform: scale(0.985); }
.address-history-main { display: block; font-size: 14px; font-weight: 700; color: #1F2937; line-height: 1.35; }
.address-history-sub { display: block; margin-top: 2px; font-size: 11px; color: #6B7280; line-height: 1.25; }
@keyframes historyPop { from { opacity: 0; transform: translateY(-6px) scale(0.98); } to { opacity: 1; transform: translateY(0) scale(1); } }
.pairing-status-row { width: 100%; display: flex; align-items: center; justify-content: space-between; margin-top: 14px; }
.pairing-status { display: inline-flex; align-items: center; gap: 7px; min-height: 30px; padding: 5px 10px; border-radius: 15px; font-size: 12px; font-weight: 700; }
.pairing-status-ok { color: #138A4D; background: #E8F8EF; }
.pairing-status-waiting { color: #B45309; background: #FFF4DF; }
.pairing-status-busy { color: #2563EB; background: #EFF6FF; }
.pairing-status-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.pairing-status-busy .pairing-status-dot { animation: pulse 1.2s infinite; }
.pairing-toggle { padding: 7px 2px 7px 12px; color: #2563EB; font-size: 12px; font-weight: 700; }
.pairing-form { width: 100%; margin-top: 12px; }
.pairing-input-label { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; margin-bottom: 8px; }
.pairing-input-label .set-name { margin-bottom: 0; }
.pairing-code-input { width: 100%; box-sizing: border-box; text-align: center; font-size: 20px; font-weight: 800; letter-spacing: 0; }
.connection-submit { margin-top: 12px; background: #3B82F6; box-shadow: 0 4px 14px rgba(59, 130, 246, 0.3); }
.connection-submit-disabled { opacity: 0.58; pointer-events: none; box-shadow: none; }

.btn-primary { background: linear-gradient(135deg, #F59E0B 0%, #EA580C 100%); color: white; height: 50px; border-radius: 14px; display: flex; justify-content: center; align-items: center; font-size: 16px; font-weight: bold; box-shadow: 0 4px 14px rgba(234, 88, 12, 0.3); transition: transform 0.1s; }
.btn-primary:active { transform: scale(0.97); }

.item-card { background: #FFFFFF; border-radius: 20px; padding: 16px; margin-bottom: 16px; display: flex; transition: all 0.2s; box-shadow: 0 4px 16px rgba(0,0,0,0.04); }
.card-active { transform: scale(0.98); background: #F9FAFB; }
.item-img { width: 100px; height: 100px; border-radius: 14px; background: #F3F4F6; flex-shrink: 0; }
.item-info { flex: 1; margin-left: 16px; display: flex; flex-direction: column; justify-content: space-between; }
.item-title { font-size: 15px; font-weight: 600; color: #1F2937; line-height: 1.4; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; overflow: hidden; }
.item-bottom { display: flex; justify-content: space-between; align-items: flex-end; }
.item-price { font-size: 22px; color: #FF3B30; font-weight: 800; font-family: 'Avenir Next', sans-serif;}
.rmb { font-size: 14px; margin-right: 2px; }
.item-want { font-size: 11px; color: #EF4444; margin-left: 8px; font-weight: bold; background: rgba(239,68,68,0.1); padding: 2px 6px; border-radius: 6px;}
.action-btn { background: #1F2937; color: #FFF; font-size: 13px; font-weight: 600; padding: 6px 14px; border-radius: 20px; }

.empty-state { display: flex; flex-direction: column; align-items: center; padding-top: 120px; }
.radar-loader { width: 60px; height: 60px; border-radius: 50%; border: 3px solid rgba(59, 130, 246, 0.2); border-top-color: #3B82F6; animation: spin 1s linear infinite; margin-bottom: 24px; }
@keyframes spin { to { transform: rotate(360deg); } }
.empty-text { font-size: 18px; font-weight: bold; color: #4B5563; margin-bottom: 8px; }
.empty-sub { font-size: 13px; color: #9CA3AF; }

.rule-card { background: #FFFFFF; padding: 18px; border-radius: 16px; margin-bottom: 12px; display: flex; justify-content: space-between; align-items: center; gap: 12px; }
.rule-left { flex: 1; min-width: 0; }
.rule-kw { font-size: 16px; font-weight: bold; color: #1F2937; margin-bottom: 4px; display: block;}
.badge { background: #E2E8F0; color: #475569; font-size: 10px; padding: 2px 6px; border-radius: 6px; margin-left: 6px; vertical-align: middle; font-weight: normal;}
.rule-price { font-size: 13px; color: #FF3B30; font-weight: 600; background: #FEF2F2; padding: 2px 8px; border-radius: 8px; }
.rule-visual-meta { margin-top: 10px; display: flex; align-items: center; gap: 8px; min-width: 0; max-width: 100%; }
.rule-visual-scroll { width: 218px; max-width: 100%; height: 40px; white-space: nowrap; flex-shrink: 1; overflow: hidden; }
.rule-visual-strip { display: flex; align-items: center; gap: 6px; width: max-content; min-width: 0; }
.rule-visual-thumb { width: 38px; height: 38px; border-radius: 10px; background: #F3F4F6; flex-shrink: 0; }
.rule-visual-status { min-width: 0; max-width: 180px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; font-weight: 700; padding: 4px 8px; border-radius: 9px; }
.rule-visual-ok { color: #2563EB; background: #EFF6FF; }
.rule-visual-warn { color: #F59E0B; background: #FFFBEB; }
.rule-actions { flex-shrink: 0; display: flex; flex-direction: column; gap: 8px; align-items: stretch; }
.rule-upload { background: #DBEAFE; color: #2563EB; font-size: 13px; font-weight: bold; padding: 6px 16px; border-radius: 12px; text-align: center; transition: transform 0.1s; }
.rule-upload-full { background: #F3F4F6; color: #9CA3AF; opacity: 0.75; pointer-events: none; }
.rule-del { background: #FEE2E2; color: #EF4444; font-size: 13px; font-weight: bold; padding: 6px 16px; border-radius: 12px; transition: transform 0.1s;}
.del-active { transform: scale(0.92); }
.upload-active { transform: scale(0.92); }

.setting-item { display: flex; justify-content: space-between; align-items: center; padding: 16px 0; border-bottom: 1px solid #F3F4F6; }
.border-none { border-bottom: none; }
.set-name { font-size: 15px; font-weight: 600; color: #1F2937; display: block; margin-bottom: 4px; }
.set-desc { font-size: 12px; color: #9CA3AF; }
.set-input { width: 60px; height: 36px; background: #F3F4F6; border-radius: 8px; text-align: center; font-size: 15px; font-weight: bold; color: #3B82F6; margin-left: auto; margin-right: 8px; }
.unit { font-size: 14px; color: #6B7280; font-weight: 500;}

.bottom-nav { position: fixed; bottom: 0; width: 100%; height: 85px; background: rgba(255, 255, 255, 0.9); backdrop-filter: blur(20px); display: flex; justify-content: space-around; align-items: center; padding-bottom: 20px; box-shadow: 0 -4px 20px rgba(0,0,0,0.03); z-index: 100;}
.nav-item { display: flex; flex-direction: column; align-items: center; width: 60px; padding: 6px; border-radius: 16px; transition: all 0.3s cubic-bezier(0.16, 1, 0.3, 1); filter: grayscale(1); opacity: 0.6; }
.nav-active { filter: grayscale(0); opacity: 1; transform: translateY(-4px); }
.nav-icon { font-size: 24px; margin-bottom: 4px; }
.nav-label { font-size: 11px; font-weight: bold; color: #1F2937; }

/* 验证码弹窗 */
.captcha-modal { position: fixed; top: 0; left: 0; width: 100%; height: 100%; z-index: 9999999; display: flex; justify-content: center; align-items: center; }
.captcha-mask { position: absolute; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0, 0, 0, 0.85); backdrop-filter: blur(5px); }
.captcha-content { position: relative; width: 90%; max-width: 400px; background: #1F2937; border-radius: 24px; padding: 24px; box-shadow: 0 10px 40px rgba(0,0,0,0.8); border: 2px solid #EF4444; display: flex; flex-direction: column; align-items: center;}
.captcha-header { text-align: center; margin-bottom: 20px; }
.captcha-title { font-size: 20px; font-weight: 900; color: #EF4444; display: block; margin-bottom: 8px; text-shadow: 0 2px 10px rgba(239, 68, 68, 0.4);}
.captcha-subtitle { font-size: 13px; color: #9CA3AF; line-height: 1.5; }
.captcha-image-wrapper { width: 100%; overflow: hidden; border-radius: 12px; border: 2px dashed #4B5563; display: flex; justify-content: center; align-items: center; background: #000; margin-bottom: 20px; padding: 4px;}
.captcha-img { width: 100%; height: auto; display: block; border-radius: 8px;}
.btn-cancel { background: #374151; color: #D1D5DB; padding: 12px 30px; border-radius: 12px; font-weight: bold; font-size: 14px; transition: background 0.2s;}
.btn-cancel:active { background: #4B5563; }

/* =========================================
   全屏控制台抽屉
   ========================================= */
.terminal-drawer { 
  position: fixed; top: 0; left: 0; width: 100%; height: 100vh; 
  z-index: 999999; 
  display: flex; flex-direction: column;
  background: rgba(15, 23, 42, 0.95); 
  backdrop-filter: blur(15px);
  transition: transform 0.45s cubic-bezier(0.25, 1, 0.3, 1.1); 
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.8);
}
.terminal-drawer.is-pulling { transition: none; }

.terminal-content { width: 100%; height: 100%; display: flex; flex-direction: column; padding-top: var(--status-bar-height); }
.terminal-header { display: flex; justify-content: space-between; align-items: center; padding: 16px 20px; background: rgba(30, 41, 59, 0.8); border-bottom: 1px solid rgba(59, 130, 246, 0.2); }
.terminal-title { font-family: 'Courier New', monospace; font-size: 18px; font-weight: bold; color: #10B981; text-shadow: 0 0 10px rgba(16, 185, 129, 0.5); }
.terminal-controls { display: flex; gap: 10px; }
.terminal-btn { padding: 8px 14px; border-radius: 10px; font-size: 13px; font-family: 'Courier New', monospace; font-weight: bold; transition: all 0.2s; border: 1px solid transparent; }
.terminal-btn:active { transform: scale(0.95); }
.terminal-btn-start { background: rgba(16, 185, 129, 0.2); color: #6EE7B7; border-color: rgba(16, 185, 129, 0.4); }
.terminal-btn-stop { background: rgba(239, 68, 68, 0.2); color: #FCA5A5; border-color: rgba(239, 68, 68, 0.4); }
.terminal-btn-clear { background: rgba(239, 68, 68, 0.2); color: #FCA5A5; border-color: rgba(239, 68, 68, 0.4); }
.terminal-btn-ping { background: rgba(59, 130, 246, 0.2); color: #93C5FD; border-color: rgba(59, 130, 246, 0.4); }

.terminal-status-bar { display: flex; align-items: center; padding: 12px 20px; background: rgba(30, 41, 59, 0.5); border-bottom: 1px solid rgba(59, 130, 246, 0.1); }
.status-label { font-family: 'Courier New', monospace; font-size: 13px; color: #9CA3AF; margin-right: 10px; }
.status-value { font-family: 'Courier New', monospace; font-size: 13px; font-weight: bold; }
.status-running { color: #10B981; text-shadow: 0 0 8px rgba(16, 185, 129, 0.5); }
.status-stopped { color: #EF4444; text-shadow: 0 0 8px rgba(239, 68, 68, 0.5); }

/* 移动端日志布局，价格固定在右侧，标题在窄屏下换行。 */
.terminal-logs { flex: 1; padding: 12px 20px; overflow-y: auto; box-sizing: border-box; }
.log-entry { display: flex; flex-direction: column; min-width: 0; padding: 10px 0; border-bottom: 1px solid rgba(55, 65, 81, 0.5); font-family: 'Courier New', monospace; font-size: 13px; line-height: 1.5; box-sizing: border-box;}
.log-header-info { display: grid; grid-template-columns: auto auto minmax(0, 1fr) auto; column-gap: 6px; align-items: center; margin-bottom: 6px; width: 100%; min-width: 0; box-sizing: border-box; }
.log-time { color: #6B7280; flex-shrink: 0; white-space: nowrap; }
.log-status { flex-shrink: 0; white-space: nowrap; }
.log-reason { color: #9CA3AF; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: bold;}
.log-price { color: #F97316; font-weight: bold; flex-shrink: 0; white-space: nowrap; text-align: right; }
.log-title { color: #E5E7EB; width: 100%; min-width: 0; overflow: hidden; padding-left: 2px; box-sizing: border-box; word-break: break-word; overflow-wrap: anywhere; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; white-space: normal; }
.log-success .log-status { color: #10B981; }
.log-warning .log-status { color: #F59E0B; }
.log-empty { text-align: center; color: #6B7280; font-family: 'Courier New', monospace; padding: 60px; font-size: 14px;}

@media screen and (max-width: 360px) {
  .terminal-logs { padding: 10px 14px; }
  .log-entry { font-size: 12px; }
  .log-header-info { column-gap: 4px; }
  .log-title { -webkit-line-clamp: 2; line-clamp: 2; }
}

@media screen and (orientation: landscape) {
  .terminal-logs { padding: 8px 18px; }
  .log-entry { padding: 8px 0; }
  .log-title { -webkit-line-clamp: 1; line-clamp: 1; }
}

/* 控制台上拉把手 */
.terminal-footer-handle { 
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  padding: 15px 0 35px 0; background: rgba(30, 41, 59, 0.9); border-top: 1px solid rgba(59, 130, 246, 0.3);
}
.handle-bar { width: 60px; height: 5px; background: #64748B; border-radius: 10px; margin-bottom: 12px; }
.handle-text { color: #9CA3AF; font-size: 12px; font-family: 'Courier New', monospace; font-weight: bold;}
</style>
