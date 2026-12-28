<template>
  <div class="fixed">
    <span>北京时间 {{state.times?.join(' · ')}}　{{state[group]===false?'已暂停':state[group]?'自动排查已开启':'读取设置中'}}</span>
    <el-button size="small" :disabled="state[group]===undefined" @click="toggle">{{state[group]===false?'开启自动排查':'暂停自动排查'}}</el-button>
    <template v-if="group==='hot'">
      <el-button size="small" type="primary" :loading="busy||state.running" @click="check">手动排查</el-button>
      <span>每轮最多 5 个包名 · {{state.message}}</span>
    </template>
  </div>
</template>
<script setup lang="ts">
import {ref,onMounted,onUnmounted} from 'vue'
import {ElMessage} from 'element-plus'
import {useAppStore} from '../stores/app'
const props=defineProps<{group:'hot'|'lists'}>()
const state=ref<any>({}),busy=ref(false),store=useAppStore()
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
async function check(){
  busy.value=true
  try{ElMessage.info((await request('/check')).message)}
  catch{ElMessage.error('排查请求失败')}
  finally{busy.value=false;refresh()}
}
onMounted(()=>{refresh();timer=window.setInterval(refresh,15000)})
onUnmounted(()=>clearInterval(timer))
</script>
<style scoped>
.fixed{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;padding:6px 0;flex-shrink:0}
</style>
