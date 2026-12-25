<template>
  <div class="app-root" :class="{ 'dark-mode': store.darkMode }">
    <!-- 动态背景 -->
    <div class="bg-animated"></div>

    <!-- v3.0: 后端就绪检查 + 加载屏幕 -->
    <div v-if="!backendReady" class="loading-screen">
      <div class="loading-content">
        <span class="loading-logo">🚀</span>
        <h2>游戏包名爬虫系统 v4.4.0</h2>
        <p class="loading-text">正在唤醒后端服务，请稍候...</p>
        <el-progress :percentage="loadingDots" :indeterminate="true" :stroke-width="4" color="var(--color-primary)" class="loading-bar" />
        <p class="loading-sub">首次启动需初始化浏览器引擎 (约 3-5 秒)</p>
      </div>
    </div>

    <el-container v-else class="app-shell">
      <!-- 顶部导航栏 — 毛玻璃 -->
      <el-header class="app-header glass-header">
        <div class="header-left">
          <span class="header-logo">🎮</span>
          <h1 class="header-title">游戏包名爬虫系统 <span class="version-tag">v4.4.0</span></h1>
        </div>
        <div class="header-right">
          <el-tooltip :content="store.darkMode ? '切换浅色模式' : '切换深色模式'" placement="bottom">
            <el-button class="theme-btn" circle @click="store.toggleDark()">
              <el-icon :size="18"><Moon v-if="!store.darkMode" /><Sunny v-else /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tag :type="apiOnline ? 'success' : 'danger'" size="small" effect="dark" round>
            {{ apiOnline ? '⚡ API 在线' : '💀 API 离线' }}
          </el-tag>
        </div>
      </el-header>

      <!-- 主体 -->
      <el-main class="app-main" :class="{ 'full-width': store.activeTab === 'daily' }">
        <!-- v3.7: 系统公告栏 (动态加载) -->
        <div v-if="noticeEnabled && noticeText" class="notice-bar">
          <div class="notice-inner">
            <span class="notice-icon">📢</span>
            <span class="notice-text" v-html="noticeText"></span>
          </div>
        </div>

        <el-tabs v-model="store.activeTab" type="border-card" class="main-tabs">
          <el-tab-pane name="daily">
            <template #label>
              <span class="tab-label">📰 实时更新</span>
            </template>
            <div class="tab-content animate-fade-in-scale">
              <DailyUpdates :full-width="store.activeTab === 'daily'" />
            </div>
          </el-tab-pane>

          <el-tab-pane name="search">
            <template #label>
              <span class="tab-label">🔍 包名排查</span>
            </template>
            <div class="tab-content animate-fade-in-scale">
              <PackageInput />
              <ResultTable v-if="store.results.length" />
              <!-- 空状态 -->
              <div v-else class="empty-state">
                <div class="empty-icon">🕵️</div>
                <p class="empty-text">输入包名，一键捉虫~</p>
                <p class="empty-sub">支持 Google Play / APKPure / APKCombo / APKMirror / APKVision 五大源</p>
              </div>
            </div>
          </el-tab-pane>

          <el-tab-pane name="hot">
            <template #label><span class="tab-label">热游更新 <b v-if="pendingHot" style="color:#e45140">{{pendingHot}}</b></span></template>
            <HotPanel @count="pendingHot=$event" />
          </el-tab-pane>
          <el-tab-pane label="手游资讯" name="news" lazy><NewsPanel /></el-tab-pane>
          <el-tab-pane name="batch">
            <template #label>
              <span class="tab-label">📦 批量处理</span>
            </template>
            <div class="tab-content animate-fade-in-scale">
              <BatchPanel />
            </div>
          </el-tab-pane>

          <el-tab-pane name="download">
            <template #label>
              <span class="tab-label">📥 下载管理</span>
            </template>
            <div class="tab-content animate-fade-in-scale">
              <DownloadQueue />
            </div>
          </el-tab-pane>

          <el-tab-pane name="settings">
            <template #label>
              <span class="tab-label">⚙️ 设置</span>
            </template>
            <div class="tab-content animate-fade-in-scale">
              <SettingsPanel />
            </div>
          </el-tab-pane>
        </el-tabs>
      </el-main>

      <!-- 底部 -->
      <el-footer class="app-footer glass-header">
        <span class="footer-text">API: {{ store.apiBase }}</span>
        <span class="footer-quote">「{{ randomQuote }}」</span>
        <span class="footer-text">模式: {{ modeLabel }}</span>
      </el-footer>
    </el-container>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { Moon, Sunny } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { useAppStore } from './stores/app'
import PackageInput from './components/PackageInput.vue'
import DailyUpdates from './components/DailyUpdates.vue'
import HotPanel from './components/HotPanel.vue'
import NewsPanel from "./components/NewsPanel.vue"
const pendingHot = ref(0)
import ResultTable from './components/ResultTable.vue'
import BatchPanel from './components/BatchPanel.vue'
import DownloadQueue from './components/DownloadQueue.vue'
import SettingsPanel from './components/SettingsPanel.vue'

const store = useAppStore()
if(location.hash==='#hot') store.activeTab='hot'
const apiOnline = ref(false)
const backendReady = ref(false)
const loadingDots = ref(0)

// v3.7: 动态公告栏
const noticeEnabled = ref(false)
const noticeText = ref('')

async function loadNotice() {
  try {
    const resp = await fetch(`${store.apiBase}/api/config`)
    const data = await resp.json()
    noticeEnabled.value = data.notice_enabled ?? false
    noticeText.value = data.notice_text ?? ''
  } catch { /* 加载失败则隐藏公告栏 */ }
}

// v3.7: 弹性轮询后端就绪状态 (指数退避, 最长 60s)
const _readyStartTime = Date.now()
const MAX_READY_WAIT = 60000  // 最长等待 60 秒
let _readyRetryDelay = 500

async function checkReady() {
  try {
    const resp = await fetch(`${store.apiBase}/api/ready`)
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    const data = await resp.json()
    if (data.status === 'ready') {
      backendReady.value = true
      if (data.browser_available === false) {
        setTimeout(() => {
          ElMessage.warning('浏览器引擎不可用，慢速站点(APKMirror/APKVision)可能无法使用，快速排查仍正常')
        }, 500)
      }
      return
    }
  } catch { /* 后端尚未监听端口，继续重试 */ }
  if (Date.now() - _readyStartTime < MAX_READY_WAIT) {
    setTimeout(checkReady, _readyRetryDelay)
    _readyRetryDelay = Math.min(_readyRetryDelay * 1.5, 5000)  // 指数退避, 最大 5s
  } else {
    ElMessage.error('后端启动超时 (60s)，请检查代理配置或重启程序')
  }
}

// 幽默随机语录
const quotes = [
  '正在努力爬取，博主可能在写代码...',
  '扫码即功德，打赏即缘分。施主，随喜赞叹啊！',
  '这个功能还在摸鱼，改天再说吧~',
  'APK 云化缘中，请稍候...',
  '赛博捉虫，功德无量 🙏',
  '今日爬取次数已达标，可以躺平了',
]
const randomQuote = computed(() => quotes[Math.floor(Math.random() * quotes.length)])

const modeLabel = computed(() => {
  const map: Record<string, string> = { fast: '快速排查', slow: '慢速排查', all: '全量排查' }
  return map[store.fetchMode] || '快速排查'
})

async function checkApi() {
  try {
    const resp = await fetch(`${store.apiBase}/api/health`)
    apiOnline.value = resp.ok
  } catch {
    apiOnline.value = false
  }
}

// 初始化
onMounted(() => {
  store.initDarkMode()
  checkReady()
  checkApi()
  loadNotice()
  store.connectGlobalWs()
})

</script>

<style scoped>
/* ── 加载屏幕 (v3.0) ─────────────────────── */
.loading-screen {
  position: fixed;
  inset: 0;
  z-index: 9999;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-page);
}
.loading-content {
  text-align: center;
  animation: fadeInUp 0.6s ease;
}
.loading-logo { font-size: 64px; display: block; margin-bottom: 16px; animation: glowPulse 2s ease-in-out infinite; }
.loading-content h2 {
  font-size: 22px;
  font-weight: 700;
  color: var(--text-primary);
  margin-bottom: 12px;
}
.loading-text {
  font-size: 14px;
  color: var(--text-secondary);
  margin-bottom: 20px;
}
.loading-bar { width: 240px; margin: 0 auto 12px; }
.loading-sub {
  font-size: 11px;
  color: var(--text-muted);
  font-style: italic;
}

/* ── 根部 ────────────────────────────────── */
.app-root {
  min-height: 100vh;
  position: relative;
  overflow-x: hidden;
}

/* 动态渐变背景 */
.bg-animated {
  position: fixed;
  inset: 0;
  z-index: 0;
  background: var(--bg-page);
  transition: background var(--transition-slow);
}
.dark-mode .bg-animated {
  background: linear-gradient(135deg, #0f172a 0%, #1e1b4b 35%, #0f2924 70%, #0f172a 100%);
  background-size: 400% 400%;
  animation: bgShift 20s ease infinite;
}
@keyframes bgShift {
  0%, 100% { background-position: 0% 50%; }
  50%      { background-position: 100% 50%; }
}

/* 应用容器 */
.app-shell {
  position: relative;
  z-index: 1;
  min-height: 100vh;
}

/* ── 头部 — 毛玻璃 ───────────────────────── */
.app-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  height: 64px !important;
  padding: 0 28px;
  position: sticky;
  top: 0;
  z-index: 100;
}
.header-left { display: flex; align-items: center; gap: 12px; }
.header-logo { font-size: 28px; animation: glowPulse 3s ease-in-out infinite; }
.header-title {
  font-size: 19px;
  font-weight: 700;
  color: var(--text-primary);
  letter-spacing: -0.3px;
}
.version-tag {
  font-size: 11px;
  font-weight: 500;
  color: var(--color-primary-light);
  background: rgba(79, 70, 229, 0.12);
  padding: 2px 8px;
  border-radius: 10px;
  margin-left: 4px;
}
.header-right { display: flex; align-items: center; gap: 12px; }

/* 主题切换按钮 */
.theme-btn {
  background: transparent !important;
  border: 1px solid rgba(148, 163, 184, 0.3) !important;
  color: var(--text-secondary) !important;
  transition: all var(--transition-base) !important;
}
.theme-btn:hover {
  border-color: var(--color-primary-light) !important;
  color: var(--color-primary) !important;
  box-shadow: 0 0 12px rgba(79, 70, 229, 0.2) !important;
}

/* ── 公告栏 (v3.7) ────────────────────────── */
.notice-bar {
  margin-bottom: 12px;
  padding: 12px 20px;
  background: linear-gradient(135deg, rgba(79, 70, 229, 0.08) 0%, rgba(139, 92, 246, 0.12) 50%, rgba(59, 130, 246, 0.08) 100%);
  border: 1px solid rgba(79, 70, 229, 0.25);
  border-radius: var(--radius-lg, 12px);
  backdrop-filter: blur(6px);
  box-shadow: 0 2px 16px rgba(79, 70, 229, 0.1), inset 0 1px 0 rgba(255,255,255,0.05);
}
.notice-inner {
  display: flex;
  align-items: center;
  gap: 10px;
}
.notice-icon {
  font-size: 22px;
  flex-shrink: 0;
  animation: noticePulse 2s ease-in-out infinite;
}
@keyframes noticePulse {
  0%, 100% { transform: scale(1); opacity: 1; }
  50% { transform: scale(1.15); opacity: 0.8; }
}
.notice-text {
  font-size: 13px;
  font-weight: 600;
  line-height: 1.7;
  background: linear-gradient(135deg, #6366f1 0%, #8b5cf6 40%, #3b82f6 100%);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
}
.notice-text strong {
  font-weight: 800;
  text-shadow: none;
  background: linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
}
.notice-email {
  font-weight: 700;
  background: linear-gradient(135deg, #f59e0b 0%, #ef4444 100%);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
  text-decoration: none;
  cursor: pointer;
}
.notice-email:hover {
  filter: brightness(1.2);
  text-decoration: underline;
  text-decoration-color: rgba(245, 158, 11, 0.6);
}
/* 暗色模式公告栏适配 */
.dark-mode .notice-bar {
  background: linear-gradient(135deg, rgba(79, 70, 229, 0.15) 0%, rgba(139, 92, 246, 0.2) 50%, rgba(59, 130, 246, 0.15) 100%);
  border-color: rgba(139, 92, 246, 0.35);
  box-shadow: 0 2px 20px rgba(139, 92, 246, 0.15), inset 0 1px 0 rgba(255,255,255,0.03);
}
.dark-mode .notice-text {
  background: linear-gradient(135deg, #818cf8 0%, #a78bfa 40%, #60a5fa 100%);
  -webkit-background-clip: text;
  background-clip: text;
}
.dark-mode .notice-text strong {
  background: linear-gradient(135deg, #a5b4fc 0%, #c4b5fd 100%);
  -webkit-background-clip: text;
  background-clip: text;
}
.dark-mode .notice-email {
  background: linear-gradient(135deg, #fbbf24 0%, #f87171 100%);
  -webkit-background-clip: text;
  background-clip: text;
}

/* ── 主体 ────────────────────────────────── */
.app-main {
  padding: 20px 28px;
  max-width: 1400px;
  margin: 0 auto;
  width: 100%;
}
.app-main.full-width {
  max-width: none;
  padding: 8px;
}

.main-tabs {
  border-radius: var(--radius-xl) !important;
  overflow: hidden;
  box-shadow: var(--shadow-md);
}

.tab-label {
  font-size: 14px;
  font-weight: 500;
}

.tab-content {
  padding: 4px 0;
}

/* ── 空状态 ──────────────────────────────── */
.empty-state {
  text-align: center;
  padding: 60px 20px;
  color: var(--text-muted);
}
.empty-icon { font-size: 56px; margin-bottom: 16px; }
.empty-text {
  font-size: 18px;
  color: var(--text-secondary);
  margin-bottom: 8px;
}
.empty-sub {
  font-size: 13px;
  color: var(--text-muted);
}

/* ── 底部 ────────────────────────────────── */
.app-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  height: 40px !important;
  padding: 0 28px;
}
.footer-text {
  font-size: 12px;
  color: var(--text-muted);
  font-family: 'JetBrains Mono', 'Cascadia Code', monospace;
}
.footer-quote {
  font-size: 12px;
  color: var(--text-secondary);
  font-style: italic;
  opacity: 0.8;
}
</style>

<style scoped>
.app-main.full-width {padding: 14px clamp(10px, 1.8vw, 32px)}
.app-main.full-width :deep(.el-tabs__content){padding:16px;background:var(--bg-card)}
@media(max-width:760px){
  .app-header,.app-footer{padding:0 12px}
  .app-main,.app-main.full-width{padding:6px}
  .app-main.full-width :deep(.el-tabs__content){padding:8px}
  .header-title{font-size:17px}
  .header-left,.header-right{gap:5px}
  .notice-bar{padding:8px 12px;margin-bottom:8px}
}
@media(max-width:520px){
  .header-logo,.header-right .el-tag{display:none}
  .header-title{font-size:15px}
  .version-tag{font-size:11px}
}
</style>
