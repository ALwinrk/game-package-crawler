// Only cache cross-origin game artwork. Never cache API responses or HTML.
const name='game-icons-v1', index=new URL('/__icon_index__',location.origin).href
let mb=500, writes=Promise.resolve()
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()))
function maintain(request,response){
  writes=writes.catch(()=>{}).then(async()=>{
    if(!mb)return caches.delete(name)
    const cache=await caches.open(name)
    const saved=await cache.match(index)
    const items=saved?await saved.json():[]
    const now=Date.now()
    let bytes=0
    if(response){
      // Opaque responses cannot expose their true size. Reserve 8 MiB per entry.
      bytes=response.type==='opaque'?8388608:(await response.clone().blob()).size
      if(!bytes||bytes>mb*1048576)return
      if(items.some(i=>i.url===request.url))return
    }
    let used=bytes+items.reduce((n,i)=>n+i.bytes,0)
    while(items.length && (used>mb*1048576||items.length>=2000||now-items[0].time>86400000)){
      const oldest=items.shift()
      used-=oldest.bytes
      await cache.delete(oldest.url)
    }
    if(response){
      await cache.put(request,response)
      items.push({url:request.url,time:now,bytes})
    }
    await cache.put(index,new Response(JSON.stringify(items)))
  })
  return writes
}
self.addEventListener('message',e=>{
  if(typeof e.data?.evict==='string'&&e.data.evict.startsWith('https://')){
    const url=e.data.evict
    writes=writes.catch(()=>{}).then(async()=>{
      const c=await caches.open(name)
      await c.delete(url)
      const saved=await c.match(index)
      if(saved)await c.put(index,new Response(JSON.stringify((await saved.json()).filter(i=>i.url!==url))))
    })
    e.waitUntil(writes.catch(()=>{}))
  }
  if(Number.isInteger(e.data?.mb)){
    mb=Math.max(0,Math.min(2048,e.data.mb))
    e.waitUntil(maintain().catch(()=>{}))
  }
})
self.addEventListener('fetch',e=>{
  const r=e.request
  if(!mb||r.destination!=='image'||r.referrerPolicy!=='no-referrer'||!r.url.startsWith('https://')||new URL(r.url).origin===location.origin)return
  const job=(async()=>{
    const match=await caches.match(r,{cacheName:name}).catch(()=>null)
    if(match)return {response:match}
    const response=await fetch(r)
    return {response,write:(response.ok||response.type==='opaque')?maintain(r,response.clone()):null}
  })()
  e.respondWith(job.then(x=>x.response))
  e.waitUntil(job.then(x=>x.write).catch(()=>{}))
})
