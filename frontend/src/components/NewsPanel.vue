<template>
  <section class="news">
    <header>
      <div><h2>手游资讯监控</h2>北京时间 09、11、13、15、17 点 · 各站首次成功读取只建立基线</div>
      <el-button type="primary" :loading="running || data.busy" @click="run">立即排查</el-button>
    </header>
    <div class="sites">
      <div v-for="s in data.sites" :key="s.site">
        <strong>{{s.site}}</strong>
        <p :class="{fail:s.error}">{{s.error || s.mode+' · '+s.total+' 条标题'}}</p>
        {{s.stamp}}
      </div>
    </div>
    <el-alert v-if="failure" type="warning" :title="failure" />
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
      <p>最近 200 条线索 · 上线报道需核实区服和商店下载状态，不会自动修改热游记录。</p>
      <el-table :data="rows" max-height="440" empty-text="暂无匹配资讯">
        <el-table-column prop="stamp" label="发现时间" width="150"/>
        <el-table-column label="游戏 / 原文" min-width="260">
          <template #default="{row}"><b>{{row.name}}</b><br>
            <a :href="row.url" target="_blank" rel="noopener noreferrer">{{row.title}}</a>
          </template>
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
const mode=ref('all'), running=ref(false), failure=ref('')
const data=ref<any>({events:[],errors:[],sites:[]})
const rows=computed(()=>data.value.events.filter((r:any)=>mode.value==='all'||r[mode.value]))
let timer:number|undefined
let loading=false
async function request(run=false){
  const r=await fetch(store.apiBase+'/api/news'+(run?'/run':''),{method:run?'POST':'GET',headers:{'X-Hot':'1'}})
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
async function run(){
  running.value=true
  try{await request(true);await refresh()}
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
.news{padding:18px;overflow:auto;height:100%;font-size:13px}
header,.sites{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.sites{margin:16px 0}
.sites div{flex:1;min-width:135px;border:1px solid var(--el-border-color);border-radius:9px;padding:12px}
p{margin:8px 0}.fail{color:var(--el-color-danger)}a{color:var(--el-color-primary)}
</style>
