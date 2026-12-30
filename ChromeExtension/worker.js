let socket,ready=false
const hosts=['https://apkpure.net','https://apkcombo.com']
async function connect(){
 const {key}=await chrome.storage.local.get('key')
 if(!key || (socket && socket.readyState<2))return
 const ws=socket=new WebSocket('ws://127.0.0.1:8000/api/chrome/socket')
 ws.onopen=()=>ws.send(key)
 const timer=setInterval(()=>{if(ws.readyState===1)ws.send('{"ping":true}')},18000)
 ws.onclose=()=>{clearInterval(timer);if(socket===ws)ready=false}
 ws.onmessage=async e=>{
  const msg=JSON.parse(e.data)
  if(msg.ready){ready=true;return}
  if(msg.hot){await hotNotice(msg);return}
  if(!msg.id || !hosts.includes(new URL(msg.url).origin))return
  const reply=await collect(msg)
  if(ws.readyState===1)ws.send(JSON.stringify({...reply,id:msg.id}))
 }
}
chrome.runtime.onMessage.addListener((m,s,send)=>{
 if(m==='connect'){ready=false;socket?.close();socket=null;connect()}
 send(ready)
})
chrome.alarms.onAlarm.addListener(connect)
chrome.alarms.create('connect',{periodInMinutes:0.5})
connect()

// Runs in Chrome's isolated world. Only return public catalog fragments.
function readPage(kind,origin,withIcons=false){
 let budget=1800000
 if(location.origin!==origin)return {error:'redirect'}
 if(/just a moment|attention required|403 forbidden|429 too many requests|security verification|access denied|请稍候|访问被拒绝/i.test(document.title) ||
 document.querySelector('#challenge-running,#challenge-form'))return {error:'blocked'}
 const selectors={
  search:'.search-result-container,.akx-results,.search-no-result,.akx-empty',
  list:'.ranking-apk-list,.dt-latest-updated-android-games,main section.ak-sec,main a.nu-category-app',
  detail:'.ak-id__meta,.ak-app-name,h1,link[rel=canonical],script[type="application/ld+json"],.whats-new-date,.details-lite-download-date,.app-version-name,.whats-new-content,.details-lite-version-tag,[itemprop=softwareVersion],[data-dt-package-name][data-dt-version_code]'
 }
 if(document.readyState==='loading')return null
 if(kind==='search' && !location.pathname.includes('/search'))kind='detail'
 const nodes=[...document.querySelectorAll(selectors[kind])]
 if(!nodes.length)return null
 if(kind==='search'&&!document.querySelector('.apk-list a.apk-item,.akx-results .akx-row,.search-no-result,.akx-empty'))return null
 const parts=[]
 for(const node of nodes){
  if(kind==="list" && origin==="https://apkcombo.com" && node.matches("section.ak-sec") && !/^(最新发布|New Releases)/.test(node.querySelector("h2,h3")?.textContent.trim()||""))continue
  const copy=node.cloneNode(true)
  const originals=node.querySelectorAll('img')
  copy.querySelectorAll('img').forEach((img,i)=>{
   const src=originals[i].currentSrc
   if(!img.hasAttribute('data-src') && src?.startsWith('https://'))img.setAttribute('data-src',src)
  })
  copy.querySelectorAll('script,style,form,iframe,input,textarea,svg').forEach(el=>el.remove())
  for(const el of [copy,...copy.querySelectorAll('*')]){
   for(const attr of [...el.attributes]){
    if(!/^(class|title|href|datetime|src|srcset|alt|rel|type|content|itemprop|data-(src|original|lazy-src|dt-app|dt-pkg|dt-package-name|dt-version_code|dt-version))$/.test(attr.name))el.removeAttribute(attr.name)
   }
  }
  if(withIcons && kind==='list' && origin==='https://apkcombo.com'){
   copy.querySelectorAll('img').forEach((img,i)=>{
    const original=originals[i]
    if(!original?.complete || original.naturalWidth<40 || original.naturalHeight<40 || budget<1000)return
    if(!original.closest('a.ak-tile,a.nu-category-app') || !original.currentSrc.startsWith(origin+'/'))return
    if(original.naturalWidth!==original.naturalHeight || /placeholder|blank\.|loading\.|spacer\./i.test(original.currentSrc))return
    try{
     const canvas=document.createElement('canvas')
     canvas.width=canvas.height=Math.min(96,original.naturalWidth)
     canvas.getContext('2d').drawImage(original,0,0,canvas.width,canvas.height)
     const data=canvas.toDataURL('image/webp',0.82)
     if(data.startsWith('data:image/webp;base64,') && data.length<=Math.min(32768,budget)){
      img.setAttribute('data-local-thumb',data.slice(23))
      budget-=data.length
     }
    }catch{}
   })
  }
  parts.push(copy.outerHTML)
 }
 return {url:location.href,html:'<main>'+parts.join('')+'</main>'}
}
const denied=new Set()
const owned=new Set()
chrome.webRequest.onCompleted.addListener(e=>{
 if(owned.has(e.tabId) && [403,429].includes(e.statusCode))denied.add(e.tabId)
},{urls:hosts.map(s=>s+'/*'),types:['main_frame']})
async function newTaskTab(){
 const tab=await chrome.tabs.create({url:'about:blank',active:false})
 owned.add(tab.id)
 return tab
}
async function closeTaskTab(tab){
 if(!tab || !owned.delete(tab.id))return
 denied.delete(tab.id)
 await chrome.tabs.remove(tab.id).catch(()=>{})
}
async function collect({url,kind}){
 let tab
 try{
  tab=await newTaskTab()
  await chrome.tabs.update(tab.id,{url})
  return await readTaskTab(tab,url,kind)
 }catch(e){return {error:'tab',reason:e.message}}
 finally{await closeTaskTab(tab)}
}
async function readTaskTab(tab,url,kind){
  if(!owned.has(tab.id))throw Error('Unexpected tab')
  const until=Date.now()+30000
  let previous=''
  while(Date.now()<until){
   await new Promise(r=>setTimeout(r,650))
   if(denied.has(tab.id))return {error:"blocked"}
   const res=await chrome.scripting.executeScript({target:{tabId:tab.id},func:readPage,args:[kind,new URL(url).origin]}).catch(()=>[])
   const page=res[0]?.result
   if(page?.error)return page
   if(page?.html && previous===page.html){
    const origin=new URL(url).origin
    if(kind==='list' && origin==='https://apkcombo.com'){
     const snap=await chrome.scripting.executeScript({target:{tabId:tab.id},func:readPage,args:[kind,origin,true]}).catch(()=>[])
     if(snap[0]?.result)return snap[0].result
    }
    return page
   }
   previous=page?.html||''
  }
  return {error:previous?'parse':'timeout'}
}

async function hotNotice({seq,pending}){
 await chrome.action.setBadgeBackgroundColor({color:'#c43c36'})
 await chrome.action.setBadgeText({text:pending?String(pending):''})
 const {lastAlert}=await chrome.storage.local.get('lastAlert')
 if(!pending || lastAlert===seq)return
 await chrome.notifications.create('hot',{
  type:'basic',title:'热游更新 · 预约监控',
  message:'有 '+pending+' 款游戏待处理，点击查看版本和上线状态。',
  iconUrl:'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAABAUlEQVR4nO3ZMQ7CQBADQEIFn4UaHkDPa2kpaJCicLe79pno7AfsehJxScRyul0Oe85RXaAaA9QxQB0D1DGgldfjSZ3PBXzaUw1EwHdvnoEFWDcmGSiAra4Mg0+hVX5fZvhNAAN6+mENSEB/M6ABBoh2QhkwgFwbiAEAqPSoG6qAeoPihLmfA6gfYmVOHoA9ztPTkgDGW01uZgbAezdOTA4D2F9Y0fkxALt9YksAMKZ9dNc0z4GRlz+0sQswvn3/3jZA1b5zewOgbd/TYUH9xZSgnu/X+t5pTqG/jQHqGKCOAeoYoI4B6higjgHqGKCOAerAPupV2f0dMEAdA9QxQJ038IRiwVBYm5EAAAAASUVORK5CYII='
 })
 await chrome.storage.local.set({lastAlert:seq})
}
chrome.notifications.onClicked.addListener(id=>{
 if(id==='hot')chrome.tabs.create({url:'http://127.0.0.1:8000/#hot'})
})
