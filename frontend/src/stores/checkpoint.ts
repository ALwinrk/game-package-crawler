// One unfinished package list per local app origin. Write one record at a time.
let db:Promise<IDBDatabase>|undefined
function open(){
  return db??=new Promise((resolve,reject)=>{
    const r=indexedDB.open('game-package-batch',1)
    r.onupgradeneeded=()=>r.result.createObjectStore('items')
    r.onerror=()=>reject(r.error)
    r.onsuccess=()=>resolve(r.result)
  })
}
export async function checkpoint(op:'start'|'append'|'load'|'clear',value?:any,key?:number):Promise<any>{
  const d=await open()
  return new Promise((resolve,reject)=>{
    const t=d.transaction('items',op==='load'?'readonly':'readwrite')
    const store=t.objectStore('items')
    let result:IDBRequest|undefined
    if(op==='clear'||op==='start')store.clear()
    if(op==='start')store.put(value,0)
    if(op==='append')store.put(value,key!)
    if(op==='load')result=store.getAll()
    t.oncomplete=()=>resolve(result?.result)
    t.onabort=()=>reject(t.error)
  })
}
