const state=document.querySelector('#state')
document.querySelector('button').onclick=async()=>{
 const key=document.querySelector('input').value.trim()
 if(!/^[a-f0-9]{48}$/.test(key)){state.textContent='配对码格式错误';return}
 await chrome.storage.local.set({key})
 chrome.runtime.sendMessage('connect')
}
async function check(){state.textContent=await chrome.runtime.sendMessage('status')?'已连接本机 EXE':'未连接，请检查 EXE 和配对码'}
check()
setInterval(check,1500)
