<template>
  <section class="news">
    <header>
      <div><h2>手游资讯监控</h2>北京时间 09、11、13、15、17 点 · 各站首次成功读取只建立基线</div>
      <input ref="files" type="file" accept=".html,.htm" multiple hidden @change="importPages">
      <el-button :disabled="running||data.busy" @click="files?.click()">导入本地 HTML</el-button>
      <el-button type="primary" :loading="running || data.busy" @click="run()">立即排查</el-button>
    </header>
    <p v-if="importInfo" style="white-space:pre-line">{{importInfo}}</p>
    <details v-if="candidates.length">
      <summary>本次导入 · 平台待核实 {{candidates.length}} 条（未计入安卓 / PC 统计）</summary>
      <ol style="max-height:210px;overflow:auto"><li v-for="[url,title] in candidates" :key="url"><a :href="url" target="_blank" rel="noopener noreferrer">{{title}}</a></li></ol>
    </details>
    <h3>采集范围与完整性</h3>
    <el-table :data="siteRows" size="small" stripe empty-text="等待首次排查">
      <el-table-column label="资讯来源" min-width="135">
        <template #default="{row}"><b>{{row.site}}</b><br>{{row.mode}}</template>
      </el-table-column>
      <el-table-column label="站点控制 · 北京时间" min-width="210">
        <template #default="{row}">
          <div>{{row.paused?'已暂停':row.until?'冷却至 '+row.until:'按计划运行'}} {{row.route}}</div>
          <div>最近取得列表 {{row.last_ok||'暂无'}}</div>
          <el-button size="small" :disabled="running||data.busy" @click="pause(row)">{{row.paused?'恢复':'暂停'}}</el-button>
          <el-button size="small" :disabled="running||data.busy||row.paused||!!row.until" @click="run(row.site)">单站排查</el-button>
        </template>
      </el-table-column>
      <el-table-column label="覆盖情况" min-width="175">
        <template #default="{row}">
          <el-tag :type="row.error?'warning':'info'" size="small">{{row.error?(row.total?'部分读取':'读取失败'):(row.stop||'旧版记录')}}</el-tag>
          <div v-if="row.error" class="fail">{{row.error}}</div>
          <div v-if="row.soft">试运营 {{row.soft}} 条</div><div v-if="row.baseline">建立基线</div>
        </template>
      </el-table-column>
      <el-table-column v-for="col in columns" :key="col[0]" :prop="col[0]" :label="col[1]" align="right" min-width="72"/>
      <el-table-column prop="stamp" label="北京时间" width="140"/>
    </el-table>
    <p>列表按链接去重。增量包含新增和标题变更，详情为本轮请求数，待补为留到下轮的详情，命中与入库按站内游戏去重，仅统计安卓和 PC。</p>
    <el-alert v-if="failure" type="warning" :title="failure" />
    <h3>本地匹配覆盖率 · 当前筛选 {{ rows.length }} 款</h3>
    <p><el-tag v-for="[field,label] in coverage" :key="field" style="margin:0 8px 6px 0" type="info">
      {{ label }} {{ count(field) }} 款 · {{ Math.round(100*count(field)/(rows.length||1)) }}%
    </el-tag></p>
    <p>历史资讯自动关联本地数据。按包名查 Play 仅提供查询入口，未验证上架状态。图标按已匹配的地址统计。</p>
    <el-tabs v-model="mode">
      <el-tab-pane label="最近资讯" name="all"/>
      <el-tab-pane label="提醒记录" name="notice"/>
      <el-tab-pane label="预约匹配" name="matched"/>
      <el-tab-pane label="网站异常" name="errors"/>
    </el-tabs>
    <el-table v-if="mode==='errors'" :data="data.errors" max-height="440">
      <el-table-column prop="stamp" label="时间"/>
      <el-table-column prop="site" label="网站"/>
      <el-table-column prop="error" label="读取异常"/>
    </el-table>
    <template v-else>
      <p>最近 200 款游戏 · 上线报道需核实区服和商店下载状态，不会自动修改热游记录。</p>
      <el-table :data="rows" max-height="440" empty-text="暂无匹配资讯">
        <el-table-column prop="stamp" label="发现时间" width="150"/>
        <el-table-column label="游戏 / 原文" min-width="260">
          <template #default="{row}"><div class="game">
            <el-avatar :key="row.pkg || row.id" shape="square" :size="48" :src="row.pkg && (row.cached||row.icon)?'/api/artwork/'+encodeURIComponent(row.pkg):undefined">{{row.name.slice(0,1)}}</el-avatar>
            <div><b>{{row.name}}　{{row.platform}}</b><br>
            <a :href="row.url" target="_blank" rel="noopener noreferrer">{{row.title}}</a></div></div>
          </template>
        </el-table-column>
        <el-table-column label="商店 / 官网" width="135">
          <template #default="{row}">
            <div v-if="row.play"><a :href="row.play" target="_blank" rel="noopener noreferrer">Google Play ↗</a></div>
            <div v-if="row.official"><a :href="row.official" target="_blank" rel="noopener noreferrer">游戏官网 ↗</a></div>
            <div v-if="row.lookup"><a :href="row.lookup" target="_blank" rel="noopener noreferrer" title="按安卓包名生成，未验证是否上架">按包名查 Play ↗</a></div>
            <span v-if="!row.play&&!row.official&&!row.lookup">—</span>
          </template>
        </el-table-column>
        <el-table-column label="地区" width="118">
          <template #default="{row}">{{row.region || '未知'}}</template>
        </el-table-column>
        <el-table-column prop="state" label="状态" width="108"/>
        <el-table-column prop="notice" label="提醒" width="150"/>
        <el-table-column prop="matched" label="本地预约"/>
        <el-table-column prop="pkg" label="已有包名"/>
        <el-table-column prop="sources" label="来源"/>
      </el-table>
    </template>
  </section>
</template>
<script setup lang="ts">
import {computed,ref,onUnmounted,watch} from 'vue'
import {useAppStore} from '../stores/app'
const store=useAppStore()
const columns=[['pages','页 / 批'],['total','列表'],['mobile','安卓或PC'],['fresh','增量'],['details','详情'],['waiting','待补'],['hits','命中'],['inserted','入库']]
const mode=ref('all'), running=ref(false), failure=ref('')
const data=ref<any>({events:[],errors:[],sites:[]})
const rows=computed(()=>data.value.events.filter((r:any)=>mode.value==='all'||r[mode.value]))
const coverage=[['pkg','包名'],['icon','图标'],['play','Play 原文链接'],['official','官网'],['lookup','按包名查 Play']]
const count=(field:string)=>rows.value.filter((r:any)=>r[field]).length
const candidates=ref<[string,string][]>([])
const files=ref<HTMLInputElement>(),importInfo=ref('')
async function importPages(){
  const selected=Array.from(files.value?.files||[])
  if(!selected.length)return
  running.value=true
  const lines:string[]=[]
  const pending=new Map<string,string>()
  try{
    for(const file of selected){
      try{
        if(file.size>4000000)throw Error('超过 4 MB')
        const r=await fetch(store.apiBase+'/api/news/import',{method:'POST',headers:{'X-Hot':'1','Content-Type':'application/octet-stream'},body:file})
        const v=await r.json()
        if(!r.ok)throw Error(v.detail)
        for(const [url,title] of Object.entries(v.candidates||{}))pending.set(url,String(title))
        lines.push(v.site+' · 列表 '+v.count+' 条 · 安卓/PC 命中 '+v.hits+' 款 · 新入库 '+v.inserted+' 款')
      }catch(e:any){lines.push(file.name+' · '+e.message)}
    }
    candidates.value=Array.from(pending)
    importInfo.value=lines.join('\n')
    await refresh()
  }finally{running.value=false;if(files.value)files.value.value=''}
}
let timer:number|undefined
let loading=false
const siteRows=computed(()=>Object.entries(data.value.controls||{}).map(([site,state])=>({site,mode:'未排查',...data.value.sites.find((r:any)=>r.site===site),...(state as any)})))
async function pause(row:any){
  running.value=true
  try{
    const r=await fetch(store.apiBase+'/api/news/pause?site='+encodeURIComponent(row.site)+'&paused='+!row.paused,{method:'POST',headers:{'X-Hot':'1'}})
    if(!(await r.json()).ok)throw Error()
    await refresh()
  }catch{failure.value='状态修改失败，请在排查结束后重试'}
  finally{running.value=false}
}
async function request(run=false,site=''){
  const r=await fetch(store.apiBase+'/api/news'+(run?'/run?site='+encodeURIComponent(site):''),{method:run?'POST':'GET',headers:{'X-Hot':'1'}})
  if(!r.ok)throw Error(String(r.status))
  return r.json()
}
async function refresh(){
  if(loading)return
  loading=true
  try{data.value=await request();failure.value=''}
  catch{failure.value='暂时无法读取资讯记录'}
  finally{loading=false}
}
async function run(site=''){
  running.value=true
  try{const result=await request(true,site);await refresh();if(!result.started)failure.value='站点处于暂停、冷却或排查中'}
  catch{failure.value='排查请求失败，请检查服务日志'}
  finally{running.value=false}
}
watch(()=>store.activeTab,t=>{
  clearInterval(timer)
  if(t==='news'){refresh();timer=window.setInterval(refresh,15000)}
},{immediate:true})
onUnmounted(()=>clearInterval(timer))
</script>
<style scoped>
.game{display:flex;gap:10px;align-items:center}.game .el-avatar{flex:none;background:#147771}.game div{min-width:0}
.news{padding:18px;overflow:auto;height:100%;font-size:13px}
header{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}
h3{margin:18px 0 8px}
p{margin:8px 0}.fail{color:var(--el-color-danger)}a{color:var(--el-color-primary)}
</style>
