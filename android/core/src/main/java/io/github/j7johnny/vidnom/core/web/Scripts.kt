package io.github.j7johnny.vidnom.core.web

/** 注入網頁的腳本。只觀察網頁自己載入的媒體，不改動網站的驗證或保護機制。 */
object Scripts {
    const val PORT = "VnPort"

    /** 每個框架一開始就執行：回報媒體清單、授權續約回應、播放中的影片資訊。 */
    val WATCH = """(function(){ if(window.__vn)return; window.__vn=1;
const post=o=>{try{o.page=location.href;$PORT.postMessage(JSON.stringify(o))}catch(e){}};
const abs=u=>{try{return new URL(u,location.href).href}catch(e){return ''}};
const LIST=/mpegurl|dash\+xml/i, TOK=/\/token\/generate/;
const look=(u,ct,text)=>{ u=abs(u); if(!u.startsWith('http'))return;
  if(LIST.test(ct)||/\.(m3u8|mpd)([?#]|$)/i.test(u)) post({t:'res',url:u,ct:ct});
  else if(/text\/vtt/i.test(ct)) post({t:'res',url:u,ct:ct});
  else if(TOK.test(u)) text().then(b=>post({t:'token',url:u,body:b}),()=>{});
  else if(/text\/plain|octet-stream/i.test(ct)) text().then(b=>{ if(b&&b.slice(0,20).trim().startsWith('#EXTM3U')) post({t:'res',url:u,ct:'application/x-mpegurl'}) },()=>{}); };
const of=window.fetch;
if(of) window.fetch=function(){ const p=of.apply(this,arguments);
  p.then(r=>{ try{ const n=+(r.headers.get('content-length')||0); look(r.url,r.headers.get('content-type')||'',()=>n<3e5?r.clone().text():Promise.reject()) }catch(e){} },()=>{}); return p; };
const os=XMLHttpRequest.prototype.send;
XMLHttpRequest.prototype.send=function(){ this.addEventListener('load',function(){ try{
  const x=this, s=x.responseType===''||x.responseType==='text'; look(x.responseURL,x.getResponseHeader('content-type')||'',()=>s?Promise.resolve(x.responseText):x.responseType==='json'?Promise.resolve(JSON.stringify(x.response)):Promise.reject()) }catch(e){} }); return os.apply(this,arguments); };
const media=e=>{ const v=e.target; if(!(v instanceof HTMLMediaElement))return; const u=v.currentSrc||v.src;
  post({t:'media',url:u,w:v.videoWidth||0,h:v.videoHeight||0,d:isFinite(v.duration)?v.duration:0});
  v.querySelectorAll('track').forEach(k=>{ if(k.src) post({t:'sub',url:k.src,lang:k.srclang||'und'}) }); };
if(window!==window.top) setTimeout(()=>{ const s=(document.body&&document.body.innerText||'').trim();
  if(s&&s.length<200&&!document.querySelector('video,iframe')) post({t:'say',url:location.href,why:s}) },4000);
document.addEventListener('loadedmetadata',media,true); document.addEventListener('playing',media,true);
})();"""

    /** 背景解析用：保持靜音播放，讓播放器持續取得串流與授權。驗證頁一律不動。 */
    val KEEP = """(function(){ if(window.__vnk||/challenges\.cloudflare\.com|\/cdn-cgi\/challenge/i.test(location.href))return; window.__vnk=1;
const pause=HTMLMediaElement.prototype.pause;
HTMLMediaElement.prototype.pause=function(){ if(!this.ended&&this.readyState>=2)return; return pause.call(this) };
document.addEventListener('visibilitychange',e=>e.stopImmediatePropagation(),true); window.addEventListener('blur',e=>e.stopImmediatePropagation(),true);
setInterval(()=>{ if(/請稍候|just a moment|attention required|cloudflare/i.test(document.title))return;
  document.querySelectorAll('video').forEach(v=>{ v.muted=true; v.volume=0; if(v.paused&&!v.ended&&(v.currentSrc||v.src)){ const p=v.play(); if(p&&p.catch)p.catch(()=>{}) } }); },1000);
})();"""

    /** 頁面上看得到的播放器框架與影片，用來判斷播放器是否正在載入。 */
    const val PLAYERS = """(()=>[...document.querySelectorAll('iframe,video')].map(e=>{const r=e.getBoundingClientRect(),u=e.currentSrc||e.src||'';return r.width>150&&r.height>80&&u&&u!='about:blank'?e.tagName+' '+u.split('?')[0].slice(0,90)+(e.tagName=='VIDEO'?' '+e.readyState+(e.error?' 錯誤'+e.error.code:''):''):''}).filter(Boolean).join('；'))()"""

    const val TITLE = """(()=>{const m=document.querySelector('meta[property="og:title"],meta[name="twitter:title"]');return (m&&m.content)||document.title||''})()"""

    /** 找播放鍵的位置；找不到就點最大的影片或框架。press：同時用網頁自己的 click()，給被其他東西蓋住的播放鍵用。 */
    fun findPlay(selectors: List<String>, press: Boolean) = """((s,press)=>{const vis=e=>{const r=e.getBoundingClientRect();return r.width>20&&r.height>20?r:null};
const at=(r,h,e)=>{const x=r.x+r.width/2,y=r.y+r.height/2,t=document.elementFromPoint(x,y);if(press&&h!='IFRAME'&&h!='VIDEO')e.click();return {x:x,y:y,how:h,cover:t&&t!==e&&!e.contains(t)&&!t.contains(e)?t.tagName+'.'+String(t.className).slice(0,40):''}};
for(const q of s)for(const e of document.querySelectorAll(q)){e.scrollIntoView({block:'center'});const r=vis(e);if(r)return at(r,q,e)}
let b=null,a=0;for(const e of document.querySelectorAll('video,iframe')){const r=vis(e);if(r&&r.width*r.height>a){a=r.width*r.height;e.scrollIntoView({block:'center'});b=e}}return b&&at(vis(b)||b.getBoundingClientRect(),b.tagName,b)})(${org.json.JSONArray(selectors)},$press)"""
}
