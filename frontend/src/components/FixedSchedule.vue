<template>
  <div class="fixed">
    <span>北京时间 <template v-if="group==='hot'">· 已上架 </template>{{state.times?.join(' · ')}}<template v-if="group==='hot'"><br>预约游戏　{{state.reserve_times?.join(' · ')}}</template>　{{state[group]===false?'已暂停':state[group]?'自动排查已开启':'读取设置中'}}</span>
    <el-button size="small" :disabled="state[group]===undefined" @click="toggle">{{state[group]===false?'开启自动排查':'暂停自动排查'}}</el-button>
    <template v-if="group==='hot'">
      <el-button size="small" type="primary" :disabled="busy||state.running||(openJob&&job.state!=='waiting')" @click="action('all')">全量排查</el-button>
      <el-button v-if="state.running && job.state==='running'" size="small" :disabled="busy" @click="action('pause')">暂停任务</el-button>
      <el-button v-if="openJob && !state.running" size="small" :disabled="busy" @click="action('resume')">继续</el-button>
      <el-button v-if="openJob" size="small" type="danger" plain :disabled="busy" @click="action('stop')">停止</el-button>
      <small>自动按时段分组全量 · 单款请在游戏行点击「单款排查」 · 同包名合并 · 商店请求间隔至少 30 秒</small>
      <div v-if="job.mode" style="flex-basis:100%;line-height:1.8">
        <b>{{job.mode==='auto'?'自动全量':job.mode==='single'?'单款':job.mode==='page'?'当前页':'全量'}}排查</b>
        · 已处理 {{job.total-job.remaining}} / {{job.total}} · 剩余 {{job.remaining}}
        · 复用本地 {{job.cached}} · 未确认 {{job.unknown}} · 跳过 {{job.skipped}}
        <el-progress :percentage="job.total?Math.floor(100*(job.total-job.remaining)/job.total):0" :stroke-width="6"/>
        {{state.running?state.message:job.note}}
      </div>
      <span v-else>{{state.message}}</span>
    </template>
  </div>
</template>
<script setup lang="ts">
import {ref,onMounted,onUnmounted,computed} from 'vue'
import {ElMessage} from 'element-plus'
import {useAppStore} from '../stores/app'
const props=defineProps<{group:'hot'|'lists'}>()
const state=ref<any>({}),busy=ref(false),store=useAppStore()
const job=computed(()=>state.value.job||{})
const openJob=computed(()=>['running','paused','waiting','interrupted','blocked'].includes(job.value.state))
let timer:number
async function request(path=''){
  const r=await fetch(store.apiBase+'/api/hot/schedule'+path,{method:path?'POST':'GET',headers:{'X-Hot':'1'}})
  if(!r.ok)throw Error()
  return r.json()
}
async function refresh(){try{state.value=await request()}catch{}}
async function toggle(){
  try{state.value=await request('/control?group='+props.group+'&enabled='+!state.value[props.group])}
  catch{ElMessage.error('排查设置保存失败')}
}
async function action(op:string,ids:number[]=[]){
  if(busy.value)return
  busy.value=true
  try{
    const r=await fetch(store.apiBase+'/api/hot/schedule/job?action='+op,{method:'POST',headers:{'X-Hot':'1','Content-Type':'application/json'},body:JSON.stringify(ids)})
    if(!r.ok)throw Error()
    ElMessage.info((await r.json()).message)
    await refresh()
  }catch{ElMessage.error('任务操作失败')}
  finally{busy.value=false}
}
defineExpose({single:(id:number)=>action('single',[id])})
onMounted(()=>{refresh();timer=window.setInterval(refresh,props.group==="hot"?5000:15000)})
onUnmounted(()=>clearInterval(timer))
</script>
<style scoped>
.fixed{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;padding:6px 0;flex-shrink:0}
</style>
