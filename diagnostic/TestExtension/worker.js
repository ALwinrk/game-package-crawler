const targets = [
  "https://apkcombo.com/zh/category/game/latest-updates/",
  "https://apkpure.net/cn/ranking/latest-updated-android-games",
  "https://apkcombo.com/zh/category/game/",
  "https://apkpure.net/ranking/latest-updated-android-games",
  "https://apkcombo.com/zh/search/com.garena.ffvn",
  "https://apkcombo.com/zh/free-fire-vn/com.garena.ffvn/",
  "https://apkpure.net/cn/search?q=com.garena.ffvn",
  "https://apkpure.net/cn/free-fire-vn/com.garena.ffvn",
  "https://apkpure.net/search?q=com.garena.ffvn",
  "https://apkpure.net/free-fire-vn/com.garena.ffvn"
];
async function send(data) {
  const r = await fetch("http://127.0.0.1:17862/round2", {
    method:"POST", headers:{"Content-Type":"application/json","X-Diagnostic":"2"},
    credentials:"omit", redirect:"error", signal:AbortSignal.timeout(12000),
    body:JSON.stringify(data)
  });
  if (!r.ok) throw Error("EXE");
  return r.json();
}

async function diagnose(request=fetch, delay=2000) {
  let task=await send({begin:2});
  const limited=new Set();
  for(let i=0;i<targets.length;i++) {
    if(task.i!==i) throw Error("index");
    const url=targets[i], host=new URL(url).host, start=Date.now();
    let result={status:0,html:"",final:url,limited:limited.has(host)};
    if(!result.limited) {
      try {
        const r=await request(url,{credentials:"omit",cache:"no-store",signal:AbortSignal.timeout(18000)});
        if(r.status===429) limited.add(host);
        result.status=r.status;
        result.final=r.url;
        if(r.status===200 && new URL(r.url).host===host) {
          const raw=await r.text();
          if(raw.length<8*1024*1024) result.html=raw;
        }
      } catch {result.status=0;}
    }
    task=await send({...result,key:task.key,i,ms:Date.now()-start});
    if(delay && i+1<targets.length) await new Promise(r=>setTimeout(r,delay));
  }
}
let busy=false;
chrome.action.onClicked.addListener(async()=>{
  if(busy) return;
  busy=true;
  try {
    await chrome.action.setBadgeText({text:"RUN"});
    await diagnose();
    await chrome.action.setBadgeText({text:"OK"});
  } catch {
    await chrome.action.setBadgeText({text:"ERR"});
  } finally {busy=false;}
});
