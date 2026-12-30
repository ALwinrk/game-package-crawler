<template>
  <div class="app-root" :class="{ 'dark-mode': store.darkMode }">


    <!-- v3.0: 后端就绪检查 + 加载屏幕 -->
    <div v-if="!backendReady" class="loading-screen">
      <div class="loading-content">
        <span class="loading-logo">◫</span>
        <h2>游戏包名爬虫系统 v4.5.3</h2>
        <p class="loading-text">正在连接本地服务…</p>
        <el-progress :percentage="loadingDots" :indeterminate="true" :stroke-width="4" color="var(--color-primary)" class="loading-bar" />
        <p class="loading-sub">首次启动需初始化浏览器引擎 (约 3-5 秒)</p>
      </div>
    </div>

    <el-container v-else class="app-shell">
      <!-- 顶部导航栏 -->
      <el-header class="app-header glass-header">
        <div class="header-left">
          <span class="header-logo"><svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true"><rect width="28" height="28" rx="6" fill="#127667"/><path d="M6 10l8-4 8 4-8 4zM6 14l8 4 8-4M6 18l8 4 8-4" stroke="white" stroke-width="1.6" fill="none" stroke-linejoin="round"/></svg></span>
          <h1 class="header-title">游戏包名排查 <span class="version-tag">v4.5.3</span></h1>
        </div>
        <div class="header-right">
          <el-tooltip :content="store.darkMode ? '切换浅色模式' : '切换深色模式'" placement="bottom">
            <el-button class="theme-btn" circle @click="store.toggleDark()">
              <el-icon :size="18"><Moon v-if="!store.darkMode" /><Sunny v-else /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tag :type="apiOnline ? 'success' : 'danger'" size="small" effect="light">
            {{ apiOnline ? '服务在线' : '服务离线' }}
          </el-tag>
        </div>
      </el-header>

      <!-- 主体 -->
      <el-main class="app-main" :class="{ 'full-width': store.activeTab === 'daily' }">
        <!-- v3.7: 系统公告栏 (动态加载) -->
        <div v-if="noticeEnabled && noticeText" class="notice-bar">
          <div class="notice-inner">
            <span class="notice-icon">公告</span>
            <span class="notice-text" v-html="noticeText"></span>
          </div>
        </div>

        <el-tabs v-model="store.activeTab" type="border-card" class="main-tabs">
          <el-tab-pane name="daily">
            <template #label>
              <span class="tab-label"><el-icon><List/></el-icon>实时更新</span>
            </template>
            <div class="tab-content animate-fade-in-scale">
              <DailyUpdates :full-width="store.activeTab === 'daily'" />
            </div>
          </el-tab-pane>

          <el-tab-pane name="search">
            <template #label>
              <span class="tab-label"><el-icon><Search/></el-icon>包名排查</span>
            </template>
            <div class="tab-content animate-fade-in-scale">
              <PackageInput />
              <ResultTable v-if="store.results.length" />
              <!-- 空状态 -->
              <div v-else class="empty-state">
                <div class="empty-icon"></div>
                <p class="empty-text">输入游戏包名开始排查</p>
                <p class="empty-sub">支持 Google Play / APKPure / APKCombo / APKMirror / APKVision 五大源</p>
              </div>
            </div>
          </el-tab-pane>

          <el-tab-pane name="hot">
            <template #label><span class="tab-label"><el-icon><TrendCharts/></el-icon>热游更新 <b v-if="pendingHot" style="color:#e45140">{{pendingHot}}</b></span></template>
            <HotPanel @count="pendingHot=$event" />
          </el-tab-pane>
          <el-tab-pane name="news" lazy><template #label><span class="tab-label"><el-icon><Reading/></el-icon>手游资讯</span></template><NewsPanel /></el-tab-pane>
          <el-tab-pane name="batch">
            <template #label>
              <span class="tab-label"><el-icon><Files/></el-icon>批量处理</span>
            </template>
            <div class="tab-content animate-fade-in-scale">
              <BatchPanel />
            </div>
          </el-tab-pane>

          <el-tab-pane name="download">
            <template #label>
              <span class="tab-label"><el-icon><Download/></el-icon>下载管理</span>
            </template>
            <div class="tab-content animate-fade-in-scale">
              <DownloadQueue />
            </div>
          </el-tab-pane>

          <el-tab-pane name="settings">
            <template #label>
              <span class="tab-label"><el-icon><Setting/></el-icon>设置</span>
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
