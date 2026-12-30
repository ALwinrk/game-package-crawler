<template>
  <section class="hot">
    <header>
      <div><h2>热游更新 <small>与预约监控</small></h2>
        <p>已读取 {{meta.sheets||0}} 张日期表 · {{meta.sync?.message}}
          <span v-if="meta.sync?.total">{{meta.sync.completed}} / {{meta.sync.total}}</span>
        </p>
      </div>
      <el-button @click="settings=true">只读同步设置</el-button>
      <el-button :loading="meta.sync?.busy" @click="sync('')">同步已配置表格</el-button>
      <el-button type="primary" :disabled="meta.sync?.busy" @click="pick=true"><el-icon><FolderOpened/></el-icon>　导入 Excel</el-button>
    </header>
    <div v-if="meta.report" class="sync-report">
      <b>{{meta.report.mode}}同步结果 · {{meta.report.stamp}}</b>
      <span v-if="meta.report.scope">{{meta.report.scope}} · {{meta.report.latest}}</span><span>{{meta.report.message}} · 成功读取 {{meta.report.success}} / {{meta.report.total}} 张分表</span>
      <strong v-if="meta.report.success || meta.report.names.length">新增 {{meta.report.names.length}} 款</strong>
      <el-button size="small" @click="showReport=true">查看同步结果</el-button>
    </div>
    <el-dialog v-model="showReport" title="热游同步结果" width="min(560px,92vw)" append-to-body>
      <div v-if="meta.report">
        <p>{{meta.report.stamp}}（北京时间） · {{meta.report.mode}} · {{meta.report.message}}</p>
        <p>成功读取 {{meta.report.success}} / {{meta.report.total}} 张分表</p>
        <p v-if="meta.report.failed.length">读取失败：{{meta.report.failed.join('、')}}</p>
        <template v-if="meta.report.success || meta.report.names.length">
          <b>新增 {{meta.report.names.length}} 款</b>
          <ol style="max-height:45vh;overflow:auto;overflow-wrap:anywhere"><li v-for="(name,i) in meta.report.names" :key="i">{{name}}</li></ol>
          <el-button v-if="meta.report.names.length" @click="copy(meta.report.names.join('\n'))">复制新增名单</el-button>
        </template>
      </div>
    </el-dialog>
    <FixedSchedule group="hot" ref="schedulePanel" />
    <div class="bar" style="flex-wrap:wrap">
      <strong>本页图标</strong>
      <span>已缓存 {{items.filter(r=>r.cached).length}} · 已显示 {{loaded.size}} · 加载失败 {{failed.size}} · 无地址 {{items.filter(r=>!r.cached&&!r.icon&&r.pkg).length}} · 待匹配包名 {{items.filter(r=>!r.pkg).length}}</span>
      <el-button :loading="filling" type="primary" plain @click="fill">一键补全图标</el-button>
      <small>每批最多 5 款，跳过暂停和冷却中的游戏。缓存数量在刷新列表时更新。</small>
    </div>
    <el-alert v-if="meta.sync?.failed?.length" type="warning" :closable="false"
      :title="'读取失败 '+meta.sync.failed.length+' 张 · '+meta.sync.failed.slice(0,6).join('、')" />
    <div class="bar">
      <el-select style="width:175px" v-model="mode" @change="first">
        <el-option v-for="(title,key) in filters" :key="key" :value="key" :label="title"/>
      </el-select>
      <el-input style="width:min(300px,100%)" v-model="q" placeholder="游戏名或包名" clearable @input="delayed"/>
      <span>共 {{total}} 款 · 七天下载量降序</span>
      <el-button @click="load">刷新列表</el-button>
    </div>
    <p>首次查询建立外部版本基准。已处理仅更新本机记录。预约时间为首次检测到可安装的时间。</p>
    <el-table :data="items" row-key="id" max-height="570" stripe>
      <el-table-column type="expand">
        <template #default="{row:r}">
          <div class="extra">
            最近登记 {{r.day}} · 上次检测 {{r.checked?new Date(r.checked*1000).toLocaleString():'尚未检测'}}
            <div v-for="e in r.events" :key="e.seq">{{e.stamp}}　{{e.kind}}　{{e.detail}}　{{e.done?'已处理':'待处理'}}</div>
            <el-button size="small" @click="match(r)">修正包名</el-button>
            <el-button v-if="r.pkg" size="small" @click="copy(r.pkg)">复制包名</el-button>
            <el-button size="small" :disabled="r.low>=3" @click="act(r,'pause')">{{r.paused?'恢复':'暂停'}}</el-button>
            <el-button size="small" v-if="r.res" @click="act(r,'track')">转版本监控</el-button>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="游戏 / 包名" min-width="260">
        <template #default="{row:r}">
          <div class="identity">
            <img v-if="r.pkg && (r.cached||r.icon) && !failed.has(r.id)" :key="r.pkg+epoch" width="48" height="48" style="border-radius:9px;object-fit:cover" loading="lazy" decoding="async" referrerpolicy="no-referrer" :src="'/api/artwork/'+encodeURIComponent(r.pkg.trim())" @load="loaded.add(r.id)" @error="failed.add(r.id)">
            <el-avatar v-else shape="square" :size="48" :title="r.icon_error || (!r.pkg?'待匹配包名':failed.has(r.id)?'图片加载失败':'待补全')">{{r.name.slice(0,1)}}</el-avatar>
            <div><strong>{{r.name}}</strong><br><button v-if="r.pkg" class="pkg-copy" :title="'复制包名 '+r.pkg" @click.stop="copy(r.pkg.trim())"><code>{{r.pkg}}</code><el-icon><CopyDocument/></el-icon>复制</button><small v-else>待匹配</small></div>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="七日下载" width="96"><template #default="{row:r}">{{r.n??'—'}}</template></el-table-column>
      <el-table-column label="来源 · 基准 → 最新" min-width="238">
        <template #default="{row:r}">
          <div v-for="v in r.versions" :key="v.source"><small>{{v.source}}</small> {{v.base}}{{v.bc?' ('+v.bc+')':''}} → <b>{{v.current}}{{v.cc?' ('+v.cc+')':''}}</b></div>
          <span v-if="r.launched">首次可安装 {{r.launched}}</span>
          <small v-else-if="r.problem">{{r.problem}}</small>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="132"><template #default="{row:r}">
        <el-tag :type="r.pending?'danger':r.res?'warning':'info'">{{r.pending?(r.res?'预约可安装':'待更新'):r.low>=3?'低下载暂停':r.paused?'暂停':!r.pkg?'待匹配':r.res?(r.launched?'可安装':'预约监控'):'版本监控'}}</el-tag>
      </template></el-table-column>
      <el-table-column label="操作" min-width="158"><template #default="{row:r}">
        <el-button v-if="!r.pkg" link type="primary" @click="match(r)">绑定包名</el-button>
        <el-button v-else-if="!r.paused&&r.low<3&&(!r.res||!r.launched)" link type="primary" @click="schedulePanel?.single(r.id)">单款排查</el-button>
        <el-button v-if="r.pending" link type="success" @click="act(r,'done')">已处理</el-button>
      </template></el-table-column>
    </el-table>
    <el-pagination v-model:current-page="page" layout="prev,pager,next" :page-size="50" :total="total" @current-change="load"/>
    <el-dialog v-model="pick" title="导入热游工作簿" width="min(490px,94vw)" append-to-body :close-on-click-modal="false" :show-close="!importing" :close-on-press-escape="!importing">
      <label class="xlsx-file"><el-icon><Document/></el-icon> {{excel?.name||'选择本机 .xlsx 文件'}}
        <input type="file" accept=".xlsx" :disabled="importing" @change="chooseExcel">
      </label>
      <p>首次导入范围</p>
      <el-radio-group v-model="scope" :disabled="importing">
        <el-radio value="recent">近 30 天</el-radio>
        <el-radio value="all">全部日期</el-radio>
      </el-radio-group>
      <p>仅读取各日期分表的「国外游戏」。选择全部日期成功建档后，同名文件只读取最新一天，包含当天修订。近 30 天建档后仍可补读一次全部日期。</p>
      <p v-if="importing">正在读取 {{meta.sync?.completed||0}} / {{meta.sync?.total||'…'}} 张分表</p>
      <template #footer><el-button :disabled="importing" @click="pick=false">取消</el-button><el-button type="primary" :disabled="!excel" :loading="importing" @click="importExcel">开始读取</el-button></template>
    </el-dialog>
    <el-dialog v-model="settings" title="金山文档 · 仅读取国外游戏" width="min(520px,94vw)" append-to-body>
      <p>粘贴分享链接，仅保存到本机。在线同步默认扫描近 30 天。原文档不会被修改。</p>
      <el-input v-model="url" placeholder="https://www.kdocs.cn/l/…" type="password" show-password/>
      <p>未设置链接时，定时同步读取 data/hot.xlsx。可先从「导入 Excel」选择该文件建立全日期基准。</p>
      <template #footer><el-button type="primary" @click="sync(url.trim())">保存并同步</el-button></template>
    </el-dialog>
  </section>
</template>
<script setup lang="ts">
import FixedSchedule from "./FixedSchedule.vue"
import {ref,onMounted,onUnmounted,watch} from 'vue'
import {ElMessage,ElMessageBox,ElNotification} from 'element-plus'
import {useAppStore} from '../stores/app'
const store=useAppStore(),emit=defineEmits(['count'])
const filters={'':'全部记录',pending:'待处理',active:'热游监控',reserve:'预约监控',live:'已可安装',match:'待匹配',paused:'已暂停'}
const mode=ref(''),q=ref(''),page=ref(1),total=ref(0),items=ref<any[]>([]),meta=ref<any>({})
const schedulePanel=ref<InstanceType<typeof FixedSchedule>>()
const pick=ref(false),importing=ref(false),scope=ref('recent'),excel=ref<File>()
function chooseExcel(e:Event){
  const input=e.target as HTMLInputElement
  excel.value=input.files?.[0]
  input.value=''
}
async function importExcel(){
  const file=excel.value
  if(!file||importing.value)return
  importing.value=true
  try{
    const query=new URLSearchParams({scope:scope.value})
    const r=await fetch(store.apiBase+'/api/hot/workbooks/import?'+query,{method:'POST',headers:{'X-Hot':'1','X-Workbook':encodeURIComponent(file.name),'Content-Type':'application/octet-stream'},body:file})
    const v=await r.json()
    if(!r.ok)throw Error(v.detail||'读取失败')
    meta.value.report=v
    pick.value=false
    excel.value=undefined
    showReport.value=true
    page.value=1
    await poll()
  }catch(e:any){ElMessage.error(e.message)}
  finally{importing.value=false}
}
const showReport=ref(false)
const settings=ref(false),url=ref('')
const loaded=ref(new Set<number>()),failed=ref(new Set<number>()),filling=ref(false)
let epoch=0
async function fill(){
  if(filling.value)return
  filling.value=true
  try{
    const result=await api('/icons/fill',items.value.filter(r=>r.pkg&&!r.cached&&!loaded.value.has(r.id)).map(r=>r.id))
    ElMessage.info(result.message)
    await load()
  }catch(e:any){ElMessage.warning(e.message)}
  finally{filling.value=false}
}
let polling:number, debounce:number, token=0, last=-1
async function api(path='',data?:any){
  const r=await fetch(store.apiBase+'/api/hot'+path,{headers:{'X-Hot':'1','Content-Type':'application/json'},method:data?'POST':'GET',body:JSON.stringify(data)})
  const v=await r.json()
  if(!r.ok)throw Error(v.detail||'请求失败')
  return v
}
async function load(){
  const id=++token
  try{
    const v=await api('?'+new URLSearchParams({mode:mode.value,q:q.value,page:String(page.value)}))
    if(id===token){epoch++;failed.value.clear();loaded.value.clear();items.value=v.items||[];total.value=v.total||0;meta.value=v}
  }catch{ElMessage.warning('热游列表暂不可用')}
}
function first(){page.value=1;load()}
function delayed(){clearTimeout(debounce);debounce=window.setTimeout(first,300)}
async function poll(){
  try{
    const v=await api('/status')
    if(!v.sync)return
    meta.value=v
    emit('count',v.pending)
    if(v.pending&&v.seq!==last)ElNotification({title:'热游更新与预约监控',message:v.pending+' 款游戏待处理，点击查看',duration:9000,onClick:()=>{store.activeTab='hot';mode.value='pending';first()}})
    last=v.seq
    if(store.activeTab==='hot')await load()
  }catch{}
}
async function sync(link:string){
  try{await api('/sync',{url:link});url.value='';settings.value=false;ElMessage.success('已提交同步');await poll()}
  catch(e:any){ElMessage.error(e.message)}
}
async function act(r:any,op:string,pkg=''){
  try{await api('/'+r.id,{op,pkg,seq:r.events[0]?.seq||0});await poll()}
  catch(e:any){ElMessage.error(e.message)}
}
async function match(r:any){
  try{const {value}=await ElMessageBox.prompt('确认区服和版本。更换包名将重建基准。',r.name,{inputValue:r.pkg});await act(r,'match',value)}catch{}
}
async function copy(s:string){
  try{await navigator.clipboard.writeText(s)}
  catch{
    const node=document.createElement('textarea')
    node.value=s
    document.body.appendChild(node)
    try{node.select();if(!document.execCommand('copy'))throw Error()}
    catch{ElMessage.error('复制失败，请手动选择包名');return}
    finally{node.remove()}
  }
  ElMessage.success('已复制')
}
watch(()=>store.activeTab,x=>{if(x==='hot')load()})
onMounted(()=>{poll();polling=window.setInterval(poll,15000)})
onUnmounted(()=>{clearInterval(polling);clearTimeout(debounce)})
</script>
<style scoped>
.pkg-copy{display:inline-flex;gap:5px;align-items:center;border:0;background:none;color:var(--color-primary);font-size:12px;cursor:pointer;padding:2px 0;max-width:100%;white-space:nowrap}
.pkg-copy code{color:var(--text-secondary);font:12px/1.6 Consolas,monospace;white-space:normal;overflow-wrap:anywhere;text-align:left}
.pkg-copy:hover code{color:inherit;text-decoration:underline}
.xlsx-file{display:flex;align-items:center;gap:10px;position:relative;padding:18px;border:1px dashed var(--color-primary);border-radius:5px;margin:6px 0 18px;color:var(--color-primary);overflow-wrap:anywhere}
.xlsx-file input{position:absolute;inset:0;width:100%;opacity:0;cursor:pointer}
.xlsx-file:focus-within{outline:2px solid var(--color-primary)}
p{line-height:1.7}

.sync-report{display:flex;align-items:center;flex-wrap:wrap;gap:10px;background:var(--el-fill-color-light);padding:10px 14px;margin:10px 0;border-radius:8px;font-size:13px}.sync-report strong{color:var(--el-color-success)}
.hot{padding:16px;min-width:0}
header,.bar,.identity{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header>div{margin-right:auto}
h2{margin:0;font-size:21px}
small,p,.bar span{font-size:13px;color:var(--el-text-color-secondary);font-weight:400}
.bar{margin:18px 0 10px}
.identity{flex-wrap:nowrap;overflow-wrap:anywhere}
.identity .el-avatar{flex:none;background:#147771}
.extra{padding:12px 26px;line-height:2}
.el-pagination{margin-top:15px;justify-content:center}
</style>
