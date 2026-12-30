<template>
  <section class="catalog">
    <header class="toolbar">
      <div><h2>实时更新</h2><span class="stamp">{{lastFetchedAt ? '上次检查 '+lastFetchedAt : '等待首次检查'}}</span></div>
      <div class="actions">
        <el-popover placement="bottom" :width="215" trigger="click">
          <template #reference><el-button>采集源 {{selectedSources.length}} / 7</el-button></template>
          <el-button text @click="selectAllSources">全选</el-button>
          <el-button text @click="clearSources">清空</el-button>
          <el-checkbox-group v-model="selectedSources" @change="persistSources">
            <el-checkbox v-for="s in allSources" :key="s.value" :value="s.value">{{s.label}}</el-checkbox>
          </el-checkbox-group>
        </el-popover>
        <el-button @click="openIcons">图标统计与补全</el-button>
        <el-button @click="refreshPanel" :loading="loadingPanel">刷新面板</el-button>
        <el-button type="primary" :icon="Refresh" @click="refreshIncremental" :loading="loadingIncr" :disabled="!selectedSources.length">手动排查（增量）</el-button>
        <el-button @click="refreshFull" :loading="loadingFull" :disabled="!selectedSources.length">全量刷新</el-button>
      </div>
    </header>
    <el-dialog v-model="showIcons" title="图标统计与补全" width="min(900px,96vw)" append-to-body>
      <p>加载成功率按当前面板实际加载过的图片统计，未滚动到的游戏不计入。缓存覆盖按本机数据库全部记录统计。</p>
      <p v-if="metrics.ready">本地图标库 · {{metrics.keys}} 个标识 / {{metrics.blobs}} 张独立图片 · 已迁移 {{metrics.legacy}} 张 · 图片 {{(metrics.size/1048576).toFixed(2)}} MB · 内存 {{(metrics.memory/1048576).toFixed(2)}} MB</p>
      <p v-if="batchCount">最近一次本地批量读取 {{batchTime}} ms · 本次批量命中 {{batchHits}} / {{batchCount}} · 前端内存复用 {{memoryHits}} 次</p>
      <el-table :data="stats" v-loading="readingIcons" size="small">
        <el-table-column prop="label" label="来源" width="158"/>
        <el-table-column prop="display" label="加载成功率" width="156"/>
        <el-table-column prop="coverage" label="本地缓存" width="150"/>
        <el-table-column prop="reasons" label="未缓存原因"/>
      </el-table>
      <p>仅尝试已保存的图片地址，按包名去重，跳过冷却项。关闭窗口可继续执行。</p>
      <p aria-live="polite">{{fillNote}}</p>
      <template #footer>
        <el-button @click="readIcons" :disabled="fillingIcons||readingIcons">重新统计</el-button>
        <el-button v-if="fillingIcons" @click="stopIcons=true">停止补全</el-button>
        <el-button v-else type="primary" @click="fillMissing" :disabled="readingIcons||!targets.length">一键补全（{{targets.length}}）</el-button>
      </template>
    </el-dialog>
    <FixedSchedule group="lists" />
    <div class="connection">
      <span :class="chrome.connected?'ok':'problem'">● {{chrome.connected?'Chrome 已连接':chrome.paired?'等待重连':'扩展未配对'}}</span>
      <span>任务 {{chrome.pending||0}} · 排队 {{chrome.waiting||0}}</span>
      <span v-if="chrome.paused?.length" class="problem">暂停 {{chrome.paused.map((h:string)=>h+' '+Math.ceil((chrome.remaining?.[h]||0)/60)+' 分钟').join('、')}}</span>
      <span v-if="nextCheck">下次检查 {{nextCheck}}</span>
      <span v-if="activity" role="status">{{activity}}</span>
      <button @click="showStatus=!showStatus" :class="{problem:warnings}">采集状态{{warnings?' · '+warnings+' 项异常':''}} {{showStatus?'▴':'▾'}}</button>
      <button v-if="!chrome.connected" @click="pairChrome">复制配对码</button>
      <button @click="diagnostics=!diagnostics">安装与诊断 {{diagnostics?'▴':'▾'}}</button>
    </div>
    <div v-if="diagnostics" class="diagnostics">
      <p>在 chrome://extensions 开启开发者模式，加载 ChromeExtension 文件夹。复制配对码后粘贴到扩展并保存。请勿分享配对码。</p>
      <el-button v-if="chrome.connected" @click="pairChrome">复制配对码</el-button>
      <label>导入 Pure 中文榜单 <input type="file" accept=".html,.htm" @change="importList($event,true)"></label>
      <label><select v-model="comboTab"><option value="popular">Combo 热门</option><option value="trending">Combo 更新</option></select> <input type="file" accept=".html,.htm" @change="importList($event)"></label>
    </div>
      <div v-if="showStatus" class="collect-status">
        <div v-for="s in allSources" :key="s.value">
          <b>{{ s.label }}</b>
          <template v-if="health[s.value]">
            <strong :class="{problem:health[s.value].warning}">{{ health[s.value].state }}</strong>
            <small>{{health[s.value].method}} · 原始 {{health[s.value].raw ?? "—"}}</small>
            <span>采集 {{ health[s.value].count }} · 新增 {{ health[s.value].new }}</span>
            <span v-if="health[s.value].pending">待确认 {{ health[s.value].pending }}</span>
            <small>上次成功 {{ health[s.value].last || '—' }}</small>
            <small class="problem">{{ health[s.value].warning }}</small>
          </template>
          <span v-else>等待采集</span>
        </div>
      </div>
    <el-select v-model="activeSource" class="compact-nav" aria-label="选择游戏来源"><el-option v-for="tab in tabs" :key="tab.key" :label="tab.label+' · '+tab.items.length" :value="tab.key"/></el-select>
    <nav aria-label="游戏来源">
      <button v-for="tab in tabs" :key="tab.key" :aria-pressed="activeSource===tab.key" @click="activeSource=tab.key">{{tab.label}} <small>{{tab.items.length}}</small></button>
    </nav>
    <div class="filters">
      <el-input v-model="query" :prefix-icon="Search" clearable placeholder="筛选游戏名或包名" />
      <el-select v-model="order" aria-label="游戏排序">
        <el-option label="默认顺序" value="default" />
        <el-option label="更新日期从新到旧" value="updated" />
        <el-option label="首次发现从新到旧" value="seen" />
      </el-select>
      <button v-if="sourceSelected" class="layout archive" @click="archive=!archive">{{archive?'返回概览':'浏览库存'}}</button>
      <span>{{archive?total:visible.length}} 款</span>
      <button class="layout" @click="single=!single">{{single?'自适应布局':'切换单列'}}</button>
    </div>
    <el-pagination v-if="archive" v-model:current-page="page" small :pager-count="5" :page-size="100" :total="total" layout="prev,pager,next" />
    <div ref="viewport" class="viewport" :class="{virtual}" @scroll.passive="trackScroll">
    <div class="games" :class="{single}" :style="spacer" :aria-busy="loading">
      <article v-for="row in rendered" :key="row.package_name||row.detail_url" class="game" :title="[row.app_name,row.package_name,row.version_name,row.sources].filter(Boolean).join(' · ')">
        <div class="icon" :title="iconReasons.get(row.id)||undefined">
          <img v-if="iconFor(row)" :key="iconFor(row)" v-art="{url:iconFor(row),local:row.local_icon}" :alt="row.app_name" width="48" height="48"
            decoding="async" referrerpolicy="no-referrer" @load="displayed.set(row.id,true)" @error="failedIcon($event);displayed.set(row.id,false)">
          <span v-else :title="row.app_name">{{row.app_name?.slice(0,1)}}</span>
        </div>
        <div class="identity" :class="{vision:row.vision}">
          <a v-if="row.detail_url" :href="row.detail_url" target="_blank" rel="noopener noreferrer" class="name">{{row.app_name}}</a>
          <span v-else class="name">{{row.app_name}}</span>
          <button v-if="row.package_name" class="pkg" :title="row.package_name+' · 点击复制包名'" @click="copyPackage(row.package_name)" @contextmenu.prevent="onContextMenu($event,row.package_name)">{{row.package_name}}</button>
          <span v-else-if="row.port" class="pkg port" title="APKVision 详情未提供包名，按规则标记">玩家移植（port）</span>
          <span v-else class="pkg pending-pkg">包名待确认</span>
          <small v-if="row.sources" class="source">{{row.sources}}</small>
        </div>
        <div class="version"><small>版本{{(row.versions||0)>1?' · 共 '+row.versions+' 版':''}}</small>{{row.version_name||'待补全'}}</div>
        <div class="dates">
          <small>{{row.date?'更新日期':row.seen?'首次发现':'更新日期'}}</small>
          <time v-if="row.date||row.seen" :datetime="row.date||row.seen" :title="row.date?'站点更新日期':'站点未提供更新日，显示本地首次发现日'">{{row.date||row.seen}}</time>
          <span v-else>未提供</span>
        </div>
      </article>
    </div>
    </div>
    <p v-if="!visible.length" class="empty">{{loading?'正在读取面板…':query?'没有符合条件的游戏':'本栏目暂无数据'}}</p>
    <Teleport to="body"><div v-if="ctxMenu.show" class="ctx-menu" :style="{left:ctxMenu.x+'px',top:ctxMenu.y+'px'}" @mouseleave="hideMenu"><button @click="copyPkg">复制包名</button></div></Teleport>
  </section>
</template>

<script setup lang="ts">
import FixedSchedule from "./FixedSchedule.vue"
import { shallowRef,computed, watch, ref, reactive, onMounted, onUnmounted } from 'vue'
import { Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { useAppStore } from '../stores/app'

interface GameItem {
  id?: number
  sources?: string
  first_seen?: string
  versions?: number
  app_name: string
  local_icon?: boolean
  vision_no_pkg?: boolean | number
  icon_url: string
  detail_url: string
  package_name: string
  download_count: string
  version_code?: string
  version_name: string
  updated_at: string
}

interface DailyData {
  apkpure_intl: GameItem[]
  apkcombo_new: GameItem[]
  apkpure: GameItem[]
  apkcombo: GameItem[]
  apkcombo_trending: GameItem[]
  apkvision_updated: GameItem[]
  apkvision_new: GameItem[]
  poll_interval: number
  last_fetched_at?: string
}

const props = defineProps<{ fullWidth?: boolean }>()
const store = useAppStore()

// v3.6: 数据源选择
const allSources = [
  { value: 'apkpure', label: 'APKPure 中文' },
  { value: 'apkpure_intl', label: 'APKPure 国际' },
  { value: 'apkcombo_new', label: 'APKCombo 最新发布' },
  { value: 'apkcombo', label: 'APKCombo 热门' },
  { value: 'apkcombo_trending', label: 'APKCombo 最新更新' },
  { value: 'apkvision_updated', label: 'APKVision 最近更新' },
  { value: 'apkvision_new', label: 'APKVision 新游戏' },
]
const STORAGE_KEY = 'daily_sources_410'
const savedSources = localStorage.getItem(STORAGE_KEY)
const selectedSources = ref<string[]>(
  savedSources ? JSON.parse(savedSources) : allSources.map(s => s.value)
)

function persistSources() {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(selectedSources.value))
}

function selectAllSources() {
  selectedSources.value = allSources.map(s => s.value)
  persistSources()
}

function clearSources() {
  selectedSources.value = []
  persistSources()
}
const data = shallowRef<DailyData>({
  apkpure_intl: [], apkcombo_new: [], apkpure: [], apkcombo: [], apkcombo_trending: [],
  apkvision_updated: [], apkvision_new: [],
  poll_interval: 300
})
const loading = ref(false)
const chrome = ref<any>({})
async function pairChrome() {
  try {
    const r = await fetch(store.apiBase+'/api/chrome/pair',{method:'POST',headers:{'X-Local-Pair':'1'}})
    if(!r.ok) throw Error()
    await navigator.clipboard.writeText((await r.json()).key)
    ElMessage.success('已复制，请粘贴到扩展并保存')
  } catch { ElMessage.error('请使用 127.0.0.1:8000 打开，并允许写入剪贴板') }
}
const activeSource=ref('apkpure')
const query=ref('')
const term=ref('')
let debounce:number
watch(query,v=>{clearTimeout(debounce);debounce=window.setTimeout(()=>term.value=v.trim().toLowerCase(),300)})
const notice=ref(false), useVirtual=ref(true), activity=ref(''), nextCheck=ref('')
const archive=ref(false),page=ref(1),total=ref(0),stored=shallowRef<GameItem[]>([])
const sourceSelected=computed(()=>allSources.some(s=>s.value===activeSource.value))
let archivedRequest:AbortController|undefined
async function loadArchive(){
  archivedRequest?.abort()
  if(!archive.value||!sourceSelected.value)return
  const controller=archivedRequest=new AbortController()
  try{
    const params=new URLSearchParams({source:activeSource.value,q:term.value,page:String(page.value),order:order.value})
    const r=await fetch(store.apiBase+'/api/panel-page?'+params,{signal:controller.signal})
    if(!r.ok)throw Error()
    const j=await r.json()
    if(!controller.signal.aborted){total.value=j.total;stored.value=j.items}
  }catch{if(!controller.signal.aborted)activity.value='读取库存失败'}
}

const order=ref('default')
const single=ref(localStorage.getItem('catalog_layout')==='single')
watch(single,value=>localStorage.setItem('catalog_layout',value?'single':'auto'))
const showStatus=ref(false)
const diagnostics=ref(false)
const warnings=computed(()=>Object.values(health.value).filter(s=>s.warning).length)
const clock=ref(Date.now())
function siteDate(value:string){
  const day=/^(\d{4}-\d{2}-\d{2})(?:[T ]|$)/.exec(value||'')?.[1]
  if(!day||day<'2008-01-01')return ''
  const ts=Date.parse(day+'T00:00:00Z')
  return Number.isFinite(ts)&&ts<=clock.value+86400000&&new Date(ts).toISOString().slice(0,10)===day?day:''
}
function normalize(row:GameItem,source:string){
  const raw=row.first_seen?.trim()||''
  const parsed=Date.parse(raw.replace(' ','T')+(/(Z|[+-]\d\d:\d\d)$/.test(raw)?'':'Z'))
  const stamp=Number.isFinite(parsed)&&parsed<=clock.value&&parsed>=Date.UTC(2008,0,1)?parsed:0
  const d=new Date(stamp)
  const seen=stamp?[d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-'):''
  return {...row,vision:source.startsWith("apkvision_"),port:!row.package_name && !!row.vision_no_pkg && source.startsWith("apkvision_"),date:siteDate(row.updated_at),seen,stamp}
}
type Entry=ReturnType<typeof normalize>
type Detail={id:number,source:string,key:string,reason:string,fillable:boolean}
const metrics=ref<any>({}),batchCount=ref(0),batchHits=ref(0),batchTime=ref(0),memoryHits=ref(0)
const details=shallowRef<Detail[]>([]),showIcons=ref(false),readingIcons=ref(false)
const fillingIcons=ref(false),fillNote=ref(''),stopIcons=ref(false)
const displayed=reactive(new Map<number|undefined,boolean>())
const iconReasons=computed(()=>new Map(details.value.map(r=>[r.id,r.reason])))
const targets=computed(()=>Array.from(new Map(details.value.filter(r=>r.fillable).map(r=>[r.key,r])).values()))
function rate(n:number,total:number){
  return total?((100*n/total).toFixed(1)+'% ('+n+'/'+total+')'):'未加载'
}
const stats=computed(()=>allSources.map(src=>{
  const records=details.value.filter(r=>r.source===src.value)
  const tested=records.filter(r=>displayed.has(r.id))
  const reasons=new Map<string,number>()
  for(const r of records)if(r.reason)reasons.set(r.reason,(reasons.get(r.reason)||0)+1)
  return {label:src.label,display:rate(tested.filter(r=>displayed.get(r.id)).length,tested.length),
    coverage:rate(records.filter(r=>!r.reason).length,records.length),
    reasons:Array.from(reasons,([k,n])=>k+' '+n).join('，')||'—'}
}))
async function readIcons(){
  readingIcons.value=true
  try{
    const r=await fetch(store.apiBase+'/api/icon-cache/status',{headers:{'X-Hot':'1'},cache:'no-store'})
    if(!r.ok)throw Error()
    details.value=await r.json()
    void fetch(store.apiBase+'/api/icon-cache/metrics',{headers:{'X-Hot':'1'},cache:'no-store'}).then(r=>r.json()).then(m=>metrics.value=m).catch(()=>{})
  }catch{details.value=[];ElMessage.error('图标统计读取失败')}
  finally{readingIcons.value=false}
}
function openIcons(){showIcons.value=true;if(!fillingIcons.value)void readIcons()}
async function fillMissing(){
  if(fillingIcons.value)return
  fillingIcons.value=true
  stopIcons.value=false
  const list=targets.value
  let done=0,saved=0
  try{
    for(const item of list){
      if(stopIcons.value||disposed)break
      fillNote.value='已处理 '+done+' / '+list.length+'，成功 '+saved
      const r=await fetch(store.apiBase+'/api/icon-cache/fill/'+item.id,{method:'POST',headers:{'X-Hot':'1'}})
      if(!r.ok)throw Error()
      if((await r.json()).ok){
        saved++
        for(const url of failedIcons){
          const path=new URL(url).pathname.toLowerCase()
          if(path==='/api/artwork/'+item.key||path==='/api/artwork/pending/'+item.id)failedIcons.delete(url)
        }
      }
      done++
      if(done<list.length)await new Promise(resolve=>setTimeout(resolve,1500))
    }
    fillNote.value=(stopIcons.value?'已停止':'已完成')+' · 处理 '+done+'，缓存成功 '+saved
  }catch{fillNote.value='已中止，请检查服务连接、缓存设置或其他补全任务'}
  finally{await readIcons();fillingIcons.value=false}
}
// Let cached rows bypass slow image hosts. Queue only icons near the viewport.
const waiting=new Set<HTMLImageElement>()
const activeImages=new Set<HTMLImageElement>()
function drain(){
  for(const img of waiting){
    if(activeImages.size>=2)break
    waiting.delete(img)
    if(!img.isConnected)continue
    activeImages.add(img)
    img.src=img.dataset.art!
  }
}
const cacheQueue=new Set<HTMLImageElement>()
const recentArt=new Map<string,string>()
let fetching=false
async function flushLocal(){
  if(fetching)return
  fetching=true
  try{
    while(cacheQueue.size && !disposed){
      const group=Array.from(cacheQueue).slice(0,32)
      const keys=new Map<HTMLImageElement,string>()
      for(const img of group){
        cacheQueue.delete(img)
        if(!img.isConnected)continue
        const key=decodeURIComponent(new URL(img.dataset.art!).pathname.slice('/api/artwork/'.length))
        const hit=recentArt.get(key)
        if(hit){memoryHits.value++;img.src=hit}
        else keys.set(img,key)
      }
      if(!keys.size)continue
      const started=performance.now()
      let data:Record<string,string>={}
      try{
        const r=await fetch(store.apiBase+'/api/icon-cache/batch',{method:'POST',
          headers:{'X-Hot':'1','Content-Type':'application/json'},
          body:JSON.stringify(Array.from(new Set(keys.values()))),signal:AbortSignal.timeout(3000)})
        if(r.ok)data=await r.json()
      }catch{}
      batchTime.value=Math.round(performance.now()-started)
      batchCount.value+=new Set(keys.values()).size
      batchHits.value+=Object.keys(data||{}).length
      for(const [img,key] of keys){
        if(!img.isConnected)continue
        const url=data?.[key]
        if(typeof url==='string' && url.startsWith('data:image/')){
          if(url.length<64000)recentArt.set(key,url)
          while(recentArt.size>192)recentArt.delete(recentArt.keys().next().value!)
          img.src=url
        }else if(img.dataset.local==='yes')img.src=img.dataset.art!
        else waiting.add(img)
      }
      drain()
    }
  }finally{fetching=false}
}
const near=new IntersectionObserver(entries=>{
  for(const entry of entries){
    const img=entry.target as HTMLImageElement
    if(!img.isConnected||img.hasAttribute('src'))continue
    if(entry.isIntersecting){
      if(img.dataset.art?.startsWith(location.origin+'/api/artwork/'))cacheQueue.add(img)
      else waiting.add(img)
    }else{waiting.delete(img);cacheQueue.delete(img)}
  }
  void flushLocal()
  drain()
},{rootMargin:'100px'})
function releaseImage(e:Event){
  const img=e.target as HTMLImageElement
  near.unobserve(img)
  activeImages.delete(img)
  drain()
}
const vArt={
  mounted(img:HTMLImageElement,{value}:{value:{url:string,local?:boolean}}){
    img.addEventListener('load',releaseImage)
    img.addEventListener('error',releaseImage)
    img.dataset.art=value.url
    img.dataset.local=value.local?'yes':'no'
    if(value.local)img.fetchPriority='high'
    near.observe(img)
  },
  beforeUnmount(img:HTMLImageElement){
    near.unobserve(img)
    cacheQueue.delete(img)
    waiting.delete(img)
    activeImages.delete(img)
    img.removeEventListener('load',releaseImage)
    img.removeEventListener('error',releaseImage)
    queueMicrotask(drain)
  }
}
onUnmounted(()=>{near.disconnect();cacheQueue.clear();recentArt.clear();waiting.clear();activeImages.clear()})
const failedIcons=reactive(new Set<string>())
const icons=computed(()=>{
  const lookup=new Map<string,Set<string>>()
  for(const src of allSources){
    for(const r of (data.value[src.value as keyof DailyData] as GameItem[])||[]){
      const key=r.package_name?.trim().toLowerCase()||r.detail_url
      if(!key||!r.icon_url)continue
      if(!lookup.has(key))lookup.set(key,new Set())
      lookup.get(key)!.add(r.icon_url)
    }
  }
  return lookup
})
function failedIcon(e:Event){
  const img=e.target as HTMLImageElement
  const url=img.dataset.art||img.src
  failedIcons.add(url)
  navigator.serviceWorker?.controller?.postMessage({evict:url})
}
function iconFor(row:Entry){
  const pkg=row.package_name?.trim()
  if(row.vision && !pkg && row.id){
    const pending=new URL('/api/artwork/pending/'+row.id,location.origin).href
    return failedIcons.has(pending)?'':pending
  }
  if(pkg){
    // The server also knows about cached artwork and older records outside this tab.
    const local=new URL('/api/artwork/'+encodeURIComponent(pkg),location.origin).href
    if(!failedIcons.has(local))return local
  }
  for(const raw of [row.icon_url,...(icons.value.get(pkg?.toLowerCase()||row.detail_url)||[])]){
    if(!raw)continue
    try{
      const url=new URL(raw,row.detail_url||undefined)
      if(url.protocol!=='https:')continue
      // Never retry a protected image host directly after backend cooldown.
      if(pkg && /(^|\.)(apkcombo\.com|apkvision\.org|winudf\.com|apkpure\.net|apkpure\.com|googleusercontent\.com|ggpht\.com)$/i.test(url.hostname))continue
      if(!failedIcons.has(url.href))return url.href
    }catch{continue}
  }
  return ''
}
const tabs=computed(()=>{
  const merged=new Map<string,Entry>()
  const groups=allSources.map(src=>{
    const items=((data.value[src.value as keyof DailyData] as GameItem[])||[]).map(row=>normalize(row,src.value))
    for(const row of items){
      const id=row.package_name||row.detail_url
      const prev=merged.get(id)
      // Keep a date with its own version and link. Do not combine different builds.
      const newer=!prev||row.date>prev.date||(row.date===prev.date&&!prev.version_name&&row.version_name)
      const best=newer?row:prev!
      merged.set(id,{...best,sources:prev?prev.sources+' · '+src.label:src.label})
    }
    return {key:src.value,label:src.label.replace('APKPure','Pure').replace('APKCombo','Combo').replace('APKVision','Vision').replace('最近更新','更新').replace('最新更新','更新').replace('最新发布','新发布'),items}
  })
  const all=Array.from(merged.values()).sort((a,b)=>b.stamp-a.stamp)
  return [{key:'all',label:'全部游戏',items:all},{key:'fresh',label:'首次发现 · 24h',items:all.filter(x=>x.stamp&&clock.value-x.stamp<86400000)},...groups]
})
const visible=computed(()=>{
  if(archive.value)return stored.value.map(row=>normalize(row,activeSource.value))
  const q=term.value
  const items=(tabs.value.find(t=>t.key===activeSource.value)?.items||[]).filter(r=>
    !q||[r.app_name,r.package_name].some(v=>v?.toLowerCase().includes(q)))
  if(order.value==='updated')items.sort((a,b)=>b.date.localeCompare(a.date))
  if(order.value==='seen')items.sort((a,b)=>b.stamp-a.stamp)
  return items
})
const viewport=ref<HTMLElement>(),width=ref(1200),scrollTop=ref(0),height=ref(720)
const columns=computed(()=>single.value||width.value<=1150?1:2)
const rowHeight=computed(()=>width.value<=515?172:116)
const virtual=computed(()=>useVirtual.value&&visible.value.length>60)
const first=computed(()=>virtual.value?Math.min(Math.max(0,Math.ceil(visible.value.length/columns.value)-1),Math.max(0,Math.floor(scrollTop.value/rowHeight.value)-5)):0)
const last=computed(()=>Math.min(Math.ceil(visible.value.length/columns.value),first.value+Math.ceil(height.value/rowHeight.value)+12))
const spacer=computed(()=>virtual.value?{paddingTop:first.value*rowHeight.value+'px',paddingBottom:(Math.ceil(visible.value.length/columns.value)-last.value)*rowHeight.value+'px',gridAutoRows:rowHeight.value+'px',gridTemplateColumns:'repeat('+columns.value+',minmax(0,1fr))'}:{})
const rendered=computed(()=>virtual.value?visible.value.slice(first.value*columns.value,last.value*columns.value):visible.value)
function trackScroll(){scrollTop.value=viewport.value?.scrollTop||0}
let observer:ResizeObserver
watch(activeSource,()=>{archive.value=false})
watch([term,activeSource,order,archive],()=>{page.value=1;stored.value=[]})
watch([term,activeSource,order,archive,page],loadArchive,{flush:'post'})
watch([term,activeSource,order,archive,page,columns,virtual],()=>{scrollTop.value=0;if(viewport.value)viewport.value.scrollTop=0})
function copyPackage(pkg:string){ctxMenu.pkg=pkg;copyPkg()}
const comboTab = ref('popular')
async function importList(event: Event, pure = false) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  input.value = ''
  const body = new FormData()
  body.append('file', file)
  const source = pure ? 'apkpure' : comboTab.value === 'popular' ? 'apkcombo' : 'apkcombo_trending'
  try {
    const res = await fetch(`${store.apiBase}/api/daily-updates/import-html?source=${source}`, {method:'POST',body})
    const json = await res.json()
    if (!res.ok) throw new Error(json.detail || '导入失败')
    ElMessage.success(`解析到 ${json.count} 款游戏，已按包名合并`)
    await fetchUpdates(true)
  } catch (err) { ElMessage.error(String(err)) }
}
const lastFetchedAt = ref('')
let pollTimer: number | null = null
let lastModified: string | null = null

// 右键复制菜单
const ctxMenu = reactive({ show: false, x: 0, y: 0, pkg: '' })
function onContextMenu(e: MouseEvent, pkg: string) {
  if (!pkg) return
  ctxMenu.show = true
  let mx = e.clientX + 4
  let my = e.clientY + 4
  // 防止溢出屏幕 (菜单 min-width: 140px + padding)
  if (mx + 160 > window.innerWidth) mx = e.clientX - 160
  if (my + 40 > window.innerHeight) my = e.clientY - 40
  ctxMenu.x = mx
  ctxMenu.y = my
  ctxMenu.pkg = pkg
}
function copyPkg() {
  navigator.clipboard.writeText(ctxMenu.pkg).then(() => {
    ElMessage.success({ message: `已复制 ${ctxMenu.pkg}`, duration: 1500 })
  }).catch(() => {
    ElMessage.error('复制失败')
  })
  ctxMenu.show = false
}
function hideMenu() { ctxMenu.show = false }

async function fetchUpdates(force: boolean = false): Promise<boolean> {
  loading.value = true
  try {
    const headers: Record<string, string> = {}
    if (!force && lastModified) headers['If-Modified-Since'] = lastModified
    const resp = await fetch(`${store.apiBase}/api/daily-updates?limit=60`, { headers })
    if (resp.status === 304) return true
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    const json = await resp.json()
    if(force || failedIcons.size>2000) failedIcons.clear()
    if(force)recentArt.clear()
    if(failedIcons.size){
      for(const source of allSources){
        for(const row of json[source.value]||[]){
          if(row.local_icon && !row.package_name && row.id)failedIcons.delete(new URL("/api/artwork/pending/"+row.id,location.origin).href)
          if(row.local_icon && row.package_name)
            failedIcons.delete(new URL('/api/artwork/'+encodeURIComponent(row.package_name.trim()),location.origin).href)
        }
      }
    }
    if(archive.value)void loadArchive()
    clock.value=Date.now()
    data.value = json
    lastFetchedAt.value = json.last_fetched_at || ''
    const lm = resp.headers.get('Last-Modified')
    if (lm) lastModified = lm
    if (json.poll_interval) resetPollTimer(json.poll_interval * 1000)
    return true
  } catch (e) {
    console.error('Daily updates fetch failed', e)
    ElMessage.error('面板数据加载失败，请检查网络连接')
    return false
  } finally {
    loading.value = false
  }
}

function resetPollTimer(ms: number): void {
  if (pollTimer) clearInterval(pollTimer)
  pollTimer = window.setInterval(() => {if(active()&&!loading.value)void fetchUpdates()}, Math.max(30000,ms))
}

const loadingIncr = ref(false)
const loadingFull = ref(false)
const loadingPanel = ref(false)

/** 刷新面板 — 仅从数据库拉取最新数据, 不触发爬取 */
async function refreshPanel(): Promise<void> {
  loadingPanel.value = true
  try {
    if(await fetchUpdates(true)) ElMessage.success('面板已刷新')
  } catch {
    ElMessage.warning('面板数据加载失败')
  } finally {
    loadingPanel.value = false
  }
}

const refreshPolling = ref(false)  // v3.5: 后台刷新轮询中

/** v3.5: 后台刷新完成后轮询拉取数据 */
function startRefreshPolling(label: string): void {
  if (refreshPolling.value) return
  refreshPolling.value = true
  activity.value=label+'进行中'
  refreshTimer=window.setInterval(()=>{if(active())void updateHealth()},5000)
}

/** v3.6 fire-and-forget: 增量刷新 — 立即返回, 后台执行, 支持选择源 */
async function refreshIncremental(): Promise<void> {
  if (!selectedSources.value.length) {
    ElMessage.warning('请先选择数据源')
    return
  }
  loadingIncr.value = true
  persistSources()
  try {
    const resp = await fetch(`${store.apiBase}/api/daily-updates/refresh-incremental`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sources: selectedSources.value }),
    })
    const result = await resp.json()
    if (result.status === 'started') {
      
      startRefreshPolling('增量刷新')
    } else if (result.status === 'busy') {
      ElMessage.warning('刷新已在后台运行中')
    } else {
      ElMessage.warning(result.message || '未知状态')
    }
  } catch {
    ElMessage.error('增量刷新请求失败')
  } finally {
    loadingIncr.value = false
  }
}

/** v3.6 fire-and-forget: 全量刷新 — 立即返回, 后台执行, 支持选择源 */
async function refreshFull(): Promise<void> {
  if (!selectedSources.value.length) {
    ElMessage.warning('请先选择数据源')
    return
  }
  loadingFull.value = true
  persistSources()
  try {
    const resp = await fetch(`${store.apiBase}/api/daily-updates/refresh`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sources: selectedSources.value }),
    })
    const result = await resp.json()
    if (result.status === 'started') {
      
      startRefreshPolling('全量刷新')
    } else if (result.status === 'busy') {
      ElMessage.warning('刷新已在后台运行中')
    } else {
      ElMessage.warning(result.message || '未知状态')
    }
  } catch {
    ElMessage.error('全量刷新请求失败')
  } finally {
    loadingFull.value = false
  }
}

// 兼容旧调用
async function refresh(): Promise<void> {
  await refreshFull()
}

let refreshTimer: number | undefined
const health = ref<Record<string, any>>({})
let healthTimer: number | undefined
let checking=false, disposed=false
const active=()=>!disposed && props.fullWidth!==false && !document.hidden
async function updateHealth(){
  if(checking||!active())return
  checking=true
  try{
    const resp=await fetch(store.apiBase+'/api/daily-updates/refresh-status')
    if(!resp.ok)return
    const s=await resp.json()
    chrome.value=s.chrome||{}
    nextCheck.value=s.next_check?new Date(s.next_check*1000).toLocaleTimeString():''
    const current=s.details||{}
    const changed=Object.keys(current).some(k=>current[k].last!==health.value[k]?.last)
    health.value=current
    const done=refreshPolling.value&&!s.running
    if(s.running)activity.value='采集中 · '+(s.sources?.length||0)+' 个栏目'
    else if(done||activity.value.startsWith('采集中')){
      clearInterval(refreshTimer)
      refreshPolling.value=false
      activity.value=warnings.value?'已结束，部分来源异常':'采集完成'
      if(done&&notice.value)ElMessage.info(activity.value)
    }
    if((changed||done)&&!loading.value)await fetchUpdates(done)
  }catch(e){console.warn(e)}finally{checking=false}
}
async function configure(c:any){
  useVirtual.value=c.virtual_list!==false
  notice.value=!!c.completion_notice
  if('serviceWorker' in navigator && typeof c.icon_cache_mb==='number'){
    try{
      await navigator.serviceWorker.register('/icons.js')
      const sw=await navigator.serviceWorker.ready
      sw.active?.postMessage({mb:c.icon_cache_mb})
    }catch(e){console.warn(e)}
  }
}
function settingsChanged(e:Event){void configure((e as CustomEvent).detail);void updateHealth()}
function resume(){if(active()){void updateHealth();if(!loading.value)void fetchUpdates()}}
watch(()=>props.fullWidth,resume)
onMounted(async () => {
  observer=new ResizeObserver(()=>{if(viewport.value?.clientWidth){width.value=viewport.value.clientWidth;height.value=viewport.value.clientHeight;trackScroll()}})
  if(viewport.value)observer.observe(viewport.value)
  document.addEventListener('visibilitychange',resume)
  window.addEventListener('panel-settings',settingsChanged)
  void fetch(store.apiBase+'/api/config').then(r=>r.json()).then(configure).catch(()=>{})
  await fetchUpdates()
  if(disposed)return
  const intervalMs = (data.value.poll_interval || 300) * 1000
  resetPollTimer(intervalMs)
  await updateHealth()
  if(disposed)return
  healthTimer = window.setInterval(()=>{if(!refreshPolling.value)void updateHealth()}, 10000)
  document.addEventListener('click', hideMenu)
})

onUnmounted(() => {
  disposed=true
  observer?.disconnect()
  archivedRequest?.abort()
  clearTimeout(debounce)
  document.removeEventListener('visibilitychange',resume)
  window.removeEventListener('panel-settings',settingsChanged)
  window.clearInterval(refreshTimer)
  window.clearInterval(healthTimer)
  if (pollTimer) clearInterval(pollTimer)
  document.removeEventListener('click', hideMenu)
})
</script>

<style scoped>
.catalog{container-type:inline-size;color:var(--text-primary);font-size:14px;--line:var(--el-border-color-lighter);--accent:var(--color-primary);padding:2px 6px}
.toolbar,.actions,.connection,.filters,nav,.diagnostics{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
.toolbar{justify-content:space-between;gap:14px}
h2{font-size:21px;letter-spacing:.02em;margin-bottom:4px}
.stamp,.filters>span,.connection,.diagnostics{font-size:13px;color:var(--text-secondary)}
.actions :deep(.el-button){margin:0;border-radius:8px}
button:where(:not(.el-button)){font-family:inherit;font-size:inherit;color:inherit;border:0;background:none;cursor:pointer;text-align:left}
button:not(.el-button):hover,.name:hover{color:var(--accent)}
.connection{margin:15px 0;gap:10px 20px;background:var(--el-fill-color-light);padding:11px 14px;border-radius:9px}
.connection button,.layout{color:var(--accent)}
.ok,.collect-status strong{color:#068362}
.problem,.collect-status strong.problem{color:#b45309}
:global(html.dark .connection .ok){color:#54d7a7}
:global(html.dark .connection .problem){color:#fdba74}
.diagnostics{line-height:1.8;padding:6px 0 14px}
.collect-status{display:grid;grid-template-columns:repeat(auto-fit,minmax(183px,1fr));gap:10px;margin-bottom:14px}
.collect-status>div{display:grid;gap:6px;padding:12px;border:1px solid var(--line);border-radius:8px;font-size:13px;overflow-wrap:anywhere}
.collect-status small{font-size:12px}
.collect-status small:empty{display:none}
nav{gap:6px 3px;border-bottom:1px solid var(--line);padding-bottom:12px}
nav button{padding:8px 9px;border-radius:8px;color:var(--text-secondary);font-weight:500}
nav small{font-variant-numeric:tabular-nums;opacity:.85;margin-left:3px}
nav button[aria-pressed=true]{background:var(--el-color-primary-light-9);color:var(--accent);font-weight:650}
.filters{padding:16px 0}
.filters .el-input{width:min(290px,100%)}
.filters .el-select{width:180px}
.layout{margin-left:auto;font-size:13px}
.games{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 28px}
.games.single{grid-template-columns:1fr}
.game{display:grid;grid-template-columns:48px minmax(0,1fr) minmax(90px,16%) 106px;align-items:center;gap:14px;padding:15px 10px;border-top:1px solid var(--line)}
.game:hover{background:var(--el-fill-color-lighter)}
.identity.vision .pkg{font-size:16px;font-weight:700;line-height:1.35;color:var(--color-primary);padding:2px 7px;border-radius:4px;background:var(--el-color-primary-light-9);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.identity.vision button.pkg:hover{text-decoration:underline}
.identity.vision .pkg.port{background:var(--el-color-warning-light-9);color:var(--el-color-warning-dark-2)}
.identity.vision .pending-pkg{background:var(--el-fill-color);color:var(--text-secondary)}
.identity.vision .name,.identity.vision .source{overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.game:has(.identity.vision){padding-block:6px}
:global(html.dark .identity.vision .pkg.port){color:#fdba74}
.icon img{width:100%;height:100%;object-fit:contain}
.icon{width:48px;height:48px;display:grid;place-items:center;overflow:hidden;background:var(--el-color-primary-light-9);color:var(--accent);font-weight:bold;border-radius:10px}
.identity,.version,.dates{display:grid;gap:5px;min-width:0;overflow-wrap:anywhere;line-height:1.45}
.name{font-size:15px;font-weight:600;text-decoration:none;color:inherit}
.pkg,.source,.game small,.empty{color:var(--text-secondary);font-size:12px}
.pkg{font:13px/1.4 Consolas,monospace;overflow-wrap:anywhere;width:fit-content;max-width:100%}
.version,.dates{font-variant-numeric:tabular-nums;font-weight:550}
.version{color:var(--accent)}
.dates{white-space:nowrap;text-align:right;justify-items:end}
.game small{font-weight:400}
.empty{text-align:center;padding:48px;font-size:14px}
.ctx-menu{position:fixed;z-index:5000;background:var(--el-bg-color);color:var(--text-primary);padding:12px 20px;border-radius:8px;box-shadow:var(--shadow-md)}
@container (max-width:1150px){.games{grid-template-columns:1fr}.layout{display:none}}
@container (max-width:700px){
 .game{gap:10px;padding:13px 2px}
 .filters .el-input{flex:1;min-width:155px}
 nav button{font-size:13px;padding:7px}
 .actions{gap:7px}.actions :deep(.el-button){padding:7px 10px}
}
@container (max-width:515px){
 .game{grid-template-columns:48px minmax(0,1fr) 104px;align-items:start}
 .identity{grid-column:2/-1}.icon{grid-row:1/3}
 .version{grid-column:2}.dates{grid-column:3}
 .filters .el-select{width:158px}
 .connection{gap:9px}
}

.compact-nav{display:none}
:global(html.dark .catalog){--accent:#a5b4fc}
@container(max-width:600px){
 .compact-nav{display:block}
 nav{display:none}
 .toolbar>div:first-child{display:flex;align-items:center;flex-wrap:wrap;gap:8px}
 .actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));width:100%}
 .filters>span{display:none}
 .filters .el-input{min-width:125px}
 .filters .el-select{width:150px}
}
 .viewport.virtual{max-height:clamp(330px,65vh,980px);overflow:auto;overflow-anchor:none;scrollbar-gutter:stable}
.virtual .game{min-height:0;overflow:hidden;box-sizing:border-box;padding-block:10px}
.virtual .name,.virtual .pkg,.virtual .source{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:100%}
.virtual .version{overflow:hidden;max-height:88px}
.filters .archive{display:inline-block;color:var(--accent)}
</style>
