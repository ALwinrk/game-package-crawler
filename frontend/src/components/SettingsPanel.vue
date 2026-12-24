<template>
  <div class="settings-panel animate-fade-in-up">
    <!-- 主题切换 -->
    <el-card shadow="never" class="settings-card">
      <template #header>
        <div class="card-header">
          <span>🎨 界面主题</span>
          <el-switch
            :model-value="store.darkMode"
            :active-icon="Moon"
            :inactive-icon="Sunny"
            inline-prompt
            @change="store.toggleDark()"
          />
        </div>
      </template>
    </el-card>

    <!-- 系统设置 -->
    <el-card shadow="never" class="settings-card">
      <template #header>
        <span class="card-title">⚙️ 系统设置</span>
      </template>

      <el-form :model="config" label-width="150px" label-position="left">
        <!-- 代理 + 下载路径 -->
        <div class="setting-group">
          <div class="group-title">🌐 网络</div>
          <el-form-item label="代理地址">
            <el-input v-model="config.proxy" placeholder="留空自动读取 Windows 系统代理" class="glow-input">
              <template #append>
                <el-button :icon="Link" @click="testProxy" :loading="testingProxy">测试各站</el-button>
              </template>
            </el-input>
          </el-form-item>
          <el-form-item label="当前网络">
            <div>
              <b>{{ route }}</b>
              <div>留空自动跟随系统，手动地址保存后优先使用。测试使用已保存的设置。</div>
              <div v-for="(value, name) in checks" :key="name">{{ name }} · {{ value }}</div>
            </div>
          </el-form-item>
          <el-form-item label="下载目录">
            <el-input v-model="config.download_path" placeholder="./downloads" class="glow-input" />
          </el-form-item>
        </div>

        <!-- 并发 -->
        <div class="setting-group">
          <div class="group-title">⚡ 并发控制</div>
          <el-row :gutter="16">
            <el-col :span="8">
              <el-form-item label="爬虫并发数">
                <el-input-number v-model="config.scraper_concurrency" :min="1" :max="10" />
              </el-form-item>
            </el-col>
            <el-col :span="8">
              <el-form-item label="下载并发数">
                <el-input-number v-model="config.download_concurrency" :min="1" :max="8" />
              </el-form-item>
            </el-col>
            <el-col :span="8">
              <el-form-item label="批量并发数">
                <el-input-number v-model="config.batch_concurrency" :min="1" :max="10" />
              </el-form-item>
            </el-col>
          </el-row>
        </div>

        <div class="setting-group">
          <div class="group-title">采集与性能</div>
          <el-form-item label="定时采集"><el-switch v-model="config.auto_collect" /></el-form-item>
          <el-form-item label="自动间隔（分钟）"><el-input-number :model-value="config.update_check_interval/60" @change="v=>config.update_check_interval=Math.round((v||30)*60)" :min="1" :max="1440" /></el-form-item>
          <el-form-item label="同站间隔（秒）"><el-input-number v-model="config.page_gap" :min="1" :max="120" /></el-form-item>
          <el-form-item label="补查间隔（秒）"><el-input-number v-model="config.detail_gap" :min="1" :max="180" /></el-form-item>
          <el-form-item label="批量间隔（秒）"><el-input-number v-model="config.batch_gap" :min="1" :max="120" /></el-form-item>
          <el-form-item label="受限暂停（分钟）"><el-input-number v-model="config.cooldown_minutes" :min="1" :max="1440" /></el-form-item>
          <el-form-item label="每源保留条数"><el-input-number v-model="config.panel_max_items" :min="300" :max="100000" :step="100" /></el-form-item>
          <el-form-item label="图标缓存（MB）"><el-input-number v-model="config.icon_cache_mb" :min="0" :max="2048" :step="50" /></el-form-item>
          <el-form-item label="长列表虚拟滚动"><el-switch v-model="config.virtual_list"/></el-form-item>
          <el-form-item label="采集完成提示"><el-switch v-model="config.completion_notice"/></el-form-item>
          <p>Pure 中英文站共享间隔。补查间隔不会短于同站间隔。图标设为 0 时清除额外缓存。调低保留条数会缩减近期列表，版本历史仍保留。</p>
        </div>
        <!-- 重试 + 超时 -->
        <div class="setting-group">
          <div class="group-title">⏱️ 重试 & 超时</div>
          <el-row :gutter="16">
            <el-col :span="8">
              <el-form-item label="重试次数">
                <el-input-number v-model="config.retry_times" :min="0" :max="5" />
              </el-form-item>
            </el-col>
            <el-col :span="8">
              <el-form-item label="重试延迟(s)">
                <el-input-number v-model="config.retry_delay" :min="0.5" :max="10" :step="0.5" />
              </el-form-item>
            </el-col>
            <el-col :span="8">
              <el-form-item label="缓存TTL(s)">
                <el-input-number v-model="config.cache_ttl_seconds" :min="30" :max="3600" :step="30" />
              </el-form-item>
            </el-col>
          </el-row>
          <el-row :gutter="16" class="row-mt">
            <el-col :span="12">
              <el-form-item label="请求超时(s)">
                <el-input-number v-model="config.request_timeout" :min="5" :max="60" />
              </el-form-item>
            </el-col>
            <el-col :span="12">
              <el-form-item label="浏览器超时(s)">
                <el-input-number v-model="config.stealth_timeout" :min="15" :max="120" />
              </el-form-item>
            </el-col>
          </el-row>
        </div>

        <!-- 站点 -->
        <div class="setting-group">
          <div class="group-title">📡 启用站点</div>
          <el-form-item label="">
            <el-checkbox-group v-model="config.enabled_sites">
              <el-checkbox value="google_play" label="Google Play" />
              <el-checkbox value="apkpure" label="APKPure" />
              <el-checkbox value="apkcombo" label="APKCombo" />
              <el-checkbox value="apkmirror" label="APKMirror" />
              <el-checkbox value="apkvision" label="APKVision" />
            </el-checkbox-group>
          </el-form-item>
        </div>

        <!-- GP Cookie -->
        <div class="setting-group">
          <div class="group-title">🍪 Google Play</div>
          <el-form-item label="Cookie 文件">
            <el-input v-model="config.google_play_cookie_path" placeholder="留空则不使用 Cookie" class="glow-input" />
          </el-form-item>
        </div>

        <!-- 操作 -->
        <el-form-item>
          <el-button type="primary" :icon="Check" @click="saveConfig" :loading="saving" round>
            💾 保存设置
          </el-button>
          <el-button :icon="RefreshRight" @click="loadConfig" round>
            重新加载
          </el-button>
          <el-button :icon="Delete" @click="clearCache" type="danger" plain round>
            清除缓存
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- 记忆化管理 -->
    <el-card shadow="never" class="settings-card">
      <template #header>
        <div class="panel-header">
          <span class="card-title">🧠 版本记忆管理</span>
          <el-button :icon="Refresh" size="small" @click="loadMemo" :loading="memoLoading" round>
            刷新
          </el-button>
        </div>
      </template>

      <div v-if="!memoList.length" class="empty-memo">
        <span>🧠</span>
        <p>暂无记忆数据，排查完成后会自动记录 ✨</p>
      </div>

      <el-table v-else :data="memoList" stripe size="small" class="memo-table">
        <el-table-column prop="package_name" label="包名" min-width="240">
          <template #default="{ row }">
            <span class="memo-pkg">{{ row.package_name }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="version_code" label="版本号" width="120" />
        <el-table-column prop="version_name" label="版本名" width="120" />
        <el-table-column prop="updated_at" label="更新时间" width="170" />
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button size="small" type="danger" link :icon="Delete" @click="deleteMemo(row.package_name)">
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- v3.6: 系统公告设置 -->
    <el-card shadow="never" class="settings-card">
      <template #header>
        <span class="card-title">📢 系统公告</span>
      </template>
      <el-form :model="config" label-width="100px" label-position="left">
        <el-form-item label="启用公告">
          <el-switch v-model="config.notice_enabled" />
          <span class="form-hint">关闭后顶部公告栏将隐藏</span>
        </el-form-item>
        <el-form-item v-if="config.notice_enabled" label="公告内容">
          <el-input
            v-model="config.notice_text"
            type="textarea"
            :rows="5"
            placeholder="支持 HTML 标签，例如：&lt;strong&gt;重要通知&lt;/strong&gt; &amp;nbsp;|&amp;nbsp; 内容..."
          />
          <div class="form-hint" style="margin-top: 4px;">
            支持 HTML：&lt;strong&gt;加粗&lt;/strong&gt;、&lt;a href="..."&gt;链接&lt;/a&gt; 等
          </div>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :icon="Check" @click="saveConfig" :loading="saving" round>
            💾 保存设置
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import { Check, RefreshRight, Refresh, Delete, Link, Moon, Sunny } from '@element-plus/icons-vue'
import { useAppStore } from '../stores/app'
import { ElMessage } from 'element-plus'

const store = useAppStore()
const saving = ref(false)
const memoLoading = ref(false)
const testingProxy = ref(false)
const route = ref('检测中…')
const checks = ref<Record<string,string>>({})
async function showRoute() {
  try {
    route.value = (await (await fetch(`${store.apiBase}/api/network-status`)).json()).route
  } catch { route.value = '无法读取网络状态' }
}
const memoList = ref<any[]>([])

const config = reactive({
  auto_collect:true,update_check_interval:1800,page_gap:5,detail_gap:8,batch_gap:5,cooldown_minutes:30,
  icon_cache_mb:500,virtual_list:true,completion_notice:false,panel_max_items:300,
  proxy: '',
  download_path: './downloads',
  scraper_concurrency: 4,
  download_concurrency: 3,
  batch_concurrency: 5,
  cache_ttl_seconds: 1800,
  retry_times: 2,
  retry_delay: 1.0,
  request_timeout: 30.0,
  stealth_timeout: 60.0,
  enabled_sites: ['google_play', 'apkpure', 'apkcombo', 'apkmirror', 'apkvision'],
  google_play_cookie_path: '',
  notice_enabled: false,
  notice_text: '',
})

async function loadConfig() {
  try {
    const resp = await fetch(`${store.apiBase}/api/config`)
    const data = await resp.json()
    Object.assign(config, data)
    await showRoute()
  } catch { }
}

async function saveConfig() {
  saving.value = true
  try {
    const resp = await fetch(`${store.apiBase}/api/config`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    })
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({ detail: `HTTP ${resp.status}` }))
      throw new Error(err.detail || `保存失败 (${resp.status})`)
    }
    window.dispatchEvent(new CustomEvent("panel-settings",{detail:{...config}}))
    checks.value = {}
    await showRoute()
    ElMessage.success({ message: '💾 设置已保存！', customClass: 'cyber-msg' })
  } catch (e: any) {
    ElMessage.error({ message: e?.message || '保存失败，检查下代理或网络吧~', customClass: 'cyber-msg' })
  } finally {
    saving.value = false
  }
}

async function testProxy() {
  testingProxy.value = true
  try {
    const resp = await fetch(`${store.apiBase}/api/test-proxy`, {method:'POST'})
    if (!resp.ok) throw new Error()
    const data = await resp.json()
    route.value=data.route
    checks.value=data.checks
  } catch { ElMessage.error('检测失败，请检查本地服务') }
  testingProxy.value = false
}

async function clearCache() {
  try {
    const resp = await fetch(`${store.apiBase}/api/cache/clear`, { method: 'POST' })
    const data = await resp.json()
    ElMessage.success({ message: `🧹 已清除 ${data.cleared} 条缓存`, customClass: 'cyber-msg' })
  } catch {
    ElMessage.error({ message: '清除缓存失败', customClass: 'cyber-msg' })
  }
}

async function loadMemo() {
  memoLoading.value = true
  try {
    const resp = await fetch(`${store.apiBase}/api/memo`)
    const data = await resp.json()
    memoList.value = data.items || []
  } catch { }
  memoLoading.value = false
}

async function deleteMemo(pkg: string) {
  try {
    await fetch(`${store.apiBase}/api/memo/${pkg}`, { method: 'DELETE' })
    ElMessage.success({ message: `🗑️ 已删除 ${pkg} 的记忆`, customClass: 'cyber-msg' })
    loadMemo()
  } catch { }
}

onMounted(() => {
  loadConfig()
  loadMemo()
})
</script>

<style scoped>
.settings-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 900px;
}

.settings-card {
  border-radius: var(--radius-xl) !important;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-weight: 700;
}

.card-title { font-weight: 700; font-size: 15px; }

/* 设置分组 */
.setting-group {
  margin-bottom: 8px;
  padding-bottom: 12px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.1);
}
.setting-group:last-of-type { border-bottom: none; }
.group-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-primary-light);
  margin-bottom: 12px;
  padding-left: 4px;
}

.row-mt { margin-top: 4px; }

/* 记忆 */
.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.empty-memo {
  text-align: center;
  padding: 36px 20px;
  color: var(--text-muted);
}
.empty-memo span { font-size: 36px; }
.empty-memo p { font-size: 13px; margin-top: 8px; }

.memo-table { border-radius: var(--radius-md); overflow: hidden; }
.memo-pkg {
  font-family: 'JetBrains Mono', monospace;
  font-size: 12px;
  font-weight: 500;
}
</style>
