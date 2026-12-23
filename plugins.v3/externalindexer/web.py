"""外站索引扩展：独立中文增强浏览与详情页面（DouBan-Info-for-PT 风格）。"""
from __future__ import annotations

import json
import secrets

from fastapi.responses import HTMLResponse


def browse_page(api_base: str, sites: list[dict[str, str]]) -> HTMLResponse:
    """输出自包含、CSP 保护的中文增强浏览页；所有受保护数据均通过管理员登录后的 Bearer API 获取。"""
    nonce = secrets.token_urlsafe(20)
    payload = json.dumps({"api": api_base, "sites": sites}, ensure_ascii=False)
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    html = TEMPLATE.replace("__NONCE__", nonce).replace("__PAYLOAD__", payload)
    return HTMLResponse(html, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": (
            "default-src 'none'; img-src 'self' https: data:; "
            f"style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; connect-src 'self'; "
            "base-uri 'none'; frame-ancestors 'self'; form-action 'self'"
        ),
    })


TEMPLATE = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>外站中文浏览 · ExternalIndexer</title>
<style nonce="__NONCE__">
:root{color-scheme:light dark;--bg:#f5f6f8;--card:#fff;--border:#e2e5ec;--fg:#17191e;--muted:#646a78;--accent:#002fa7;--accent-fg:#fff;--gold-bg:#fef3c7;--gold-fg:#92400e;--green-bg:#d1fae5;--green-fg:#065f46;--chip:#eef2ff;--chip-fg:#1e3a8a}
@media(prefers-color-scheme:dark){:root{--bg:#0f1117;--card:#181b24;--border:#2a2f3d;--fg:#f1f5f9;--muted:#94a3b8;--accent:#3b82f6;--accent-fg:#fff;--gold-bg:#451a03;--gold-fg:#fcd34d;--green-bg:#064e3b;--green-fg:#6ee7b7;--chip:#1e293b;--chip-fg:#93c5fd}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;font-size:14px;line-height:1.5}
header{background:var(--card);border-bottom:1px solid var(--border);padding:16px 20px;position:sticky;top:0;z-index:10}
.wrap{max-width:1180px;margin:0 auto}
.top-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px}
h1{margin:0;font-size:18px;font-weight:700}.sub{font-size:12px;color:var(--muted)}
.controls{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;align-items:center}
.chip{border:1px solid var(--border);background:var(--bg);color:var(--fg);padding:6px 12px;border-radius:999px;font-size:12px;cursor:pointer;font-weight:500}
.chip.active{background:var(--accent);color:var(--accent-fg);border-color:var(--accent)}
.search-bar{display:flex;gap:8px;flex:1;min-width:240px}
input{flex:1;min-height:36px;padding:6px 12px;border:1px solid var(--border);border-radius:8px;background:var(--bg);color:var(--fg);font:inherit}
button.primary{background:var(--accent);color:var(--accent-fg);border:none;border-radius:8px;padding:8px 16px;font:inherit;font-size:13px;font-weight:600;cursor:pointer;min-height:36px}
button.ghost{background:transparent;color:var(--fg);border:1px solid var(--border);border-radius:8px;padding:7px 14px;font:inherit;font-size:13px;cursor:pointer;min-height:36px}
button:disabled{opacity:.55;cursor:wait}
main{padding:18px 20px 60px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:12px;display:flex;gap:12px;cursor:pointer;transition:border-color .15s}
.card:hover{border-color:var(--accent)}
.poster{width:76px;height:114px;border-radius:8px;object-fit:cover;background:#1e293b;flex-shrink:0;display:flex;flex-direction:column;justify-content:space-between;padding:6px;color:#fff;font-size:11px;font-weight:700;overflow:hidden}
.meta-col{min-width:0;flex:1;display:flex;flex-direction:column;gap:4px}
.title-row{display:flex;align-items:baseline;justify-content:space-between;gap:6px}
.cn-title{font-size:15px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.site-tag{font-size:11px;padding:1px 7px;border-radius:6px;background:var(--chip);color:var(--chip-fg);font-weight:600;flex-shrink:0}
.raw{font-size:12px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.badges{display:flex;flex-wrap:wrap;gap:5px;margin-top:2px}
.pill{font-size:11px;padding:1px 7px;border-radius:999px;background:var(--bg);border:1px solid var(--border);font-variant-numeric:tabular-nums}
.pill.gold{background:var(--gold-bg);color:var(--gold-fg);border-color:transparent;font-weight:600}
.pill.green{background:var(--green-bg);color:var(--green-fg);border-color:transparent;font-weight:600}
.overview{font-size:12px;color:var(--muted);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;margin:2px 0 0}
.status{font-size:13px;color:var(--muted);padding:12px 0;text-align:center}
dialog{border:1px solid var(--border);border-radius:14px;background:var(--card);color:var(--fg);max-width:640px;width:calc(100% - 28px);padding:0;overflow:hidden}
dialog::backdrop{background:rgba(0,0,0,.5)}
.dlg-body{padding:18px;display:flex;flex-direction:column;gap:12px}
.dlg-top{display:flex;gap:14px;align-items:flex-start}
.dlg-poster{width:110px;height:165px;border-radius:10px;object-fit:cover;background:#1e293b;flex-shrink:0;display:flex;align-items:center;justify-content:center;color:#94a3b8;font-size:12px;text-align:center;padding:8px}
.dlg-actions{display:flex;flex-wrap:wrap;gap:8px;padding-top:6px}
.dlg-actions a{display:inline-flex;align-items:center;text-decoration:none}
form.login{padding:20px;display:grid;gap:12px}
label{display:grid;gap:4px;font-size:13px}
@media(max-width:520px){.grid{grid-template-columns:1fr}.dlg-top{flex-direction:column;align-items:center;text-align:center}.dlg-poster{width:130px;height:195px}}
</style>
</head>
<body>
<header>
  <div class="wrap">
    <div class="top-row">
      <div>
        <h1>外站中文浏览</h1>
        <div class="sub">复用 MoviePilot 豆瓣/TMDB 识别 + 30 天本地缓存 · 受安全限频保护</div>
      </div>
      <div style="display:flex;gap:8px">
        <button id="refresh-btn" class="ghost" type="button">读取缓存</button>
        <button id="logout-btn" class="ghost" type="button" hidden>退出登录</button>
      </div>
    </div>
    <div class="controls">
      <div id="site-chips" style="display:flex;flex-wrap:wrap;gap:6px"></div>
      <form id="search-form" class="search-bar">
        <input id="kw" placeholder="输入片名或 IMDb ID（tt...）精准搜索" />
        <button id="search-btn" class="primary" type="submit">搜索</button>
      </form>
    </div>
  </div>
</header>
<main class="wrap">
  <div id="status" class="status"></div>
  <div id="grid" class="grid"></div>
</main>

<dialog id="detail-dlg">
  <div class="dlg-body" id="detail-body"></div>
</dialog>

<dialog id="login-dlg">
  <form id="login-form" class="login">
    <h2 style="margin:0;font-size:18px">MoviePilot 管理员登录</h2>
    <div class="sub">浏览外站资源与下载链接需要管理员权限，令牌仅保存在当前标签页会话。</div>
    <label>账号<input id="u" autocomplete="username" required></label>
    <label>密码<input id="p" type="password" autocomplete="current-password" required></label>
    <label>动态验证码（如已启用）<input id="otp" inputmode="numeric" autocomplete="one-time-code"></label>
    <div id="login-err" style="color:#ef4444;font-size:12px"></div>
    <button id="login-submit" class="primary" type="submit">登录并查看</button>
  </form>
</dialog>

<script nonce="__NONCE__">
const CFG = __PAYLOAD__;
const $ = id => document.getElementById(id);
let access = sessionStorage.getItem('extidx-access') || '';
let currentSite = '';
let currentItems = [];

function fmtSize(b){
  const n = Number(b||0);
  if(!n) return '-';
  if(n>=1024**3) return (n/1024**3).toFixed(2)+' GB';
  if(n>=1024**2) return (n/1024**2).toFixed(1)+' MB';
  return (n/1024).toFixed(0)+' KB';
}
function safeUrl(raw){
  try{const u=new URL(raw);return ['https:','http:'].includes(u.protocol)?u.href:'';}catch{return '';}
}
function el(tag, text, cls){
  const n=document.createElement(tag);
  if(text!==undefined && text!==null) n.textContent=text;
  if(cls) n.className=cls;
  return n;
}
function promoLabel(f){
  const v=Number(f);
  if(v===0) return 'Free';
  if(v>0 && v<1) return Math.round((1-v)*100)+'%';
  return '';
}

function renderChips(){
  const box=$('site-chips');
  box.innerHTML='';
  const allBtn=el('button','全部','chip'+(currentSite===''?' active':''));
  allBtn.type='button';
  allBtn.onclick=()=>{currentSite='';renderChips();renderGrid();};
  box.append(allBtn);
  for(const s of CFG.sites){
    const b=el('button',s.name,'chip'+(currentSite===s.key?' active':''));
    b.type='button';
    b.onclick=()=>{currentSite=s.key;renderChips();renderGrid();};
    box.append(b);
  }
}

function posterEl(item, cls){
  const url=safeUrl(item.meta?.poster||'');
  if(url){
    const img=el('img','',cls);
    img.src=url; img.loading='lazy'; img.referrerPolicy='no-referrer';
    img.onerror=()=>{img.replaceWith(el('div',(item.meta?.cn_title||item.title).slice(0,12),cls));};
    return img;
  }
  return el('div',(item.meta?.cn_title||item.title).slice(0,12),cls);
}

function renderGrid(){
  const grid=$('grid');
  grid.innerHTML='';
  const list=currentSite?currentItems.filter(i=>i.site_key===currentSite):currentItems;
  if(!list.length){
    $('status').textContent=currentItems.length?'当前筛选站点暂无条目，可输入关键词点击「搜索」。':'暂无缓存条目。请选择单个站点并输入关键词搜索，或先在「站点管理」浏览一次站点。';
    return;
  }
  $('status').textContent=`共 ${list.length} 条资源（点击卡片查看中文详情）`;
  for(const item of list){
    const m=item.meta||{};
    const card=el('article','','card');
    card.append(posterEl(item,'poster'));
    const col=el('div','','meta-col');
    const tr=el('div','','title-row');
    const displayTitle=(m.cn_title||item.title)+(m.year&&!String(m.cn_title||item.title).includes(m.year)?` (${m.year})`:'');
    tr.append(el('div',displayTitle,'cn-title'), el('span',item.site_name||item.site_key,'site-tag'));
    col.append(tr);
    if(m.cn_title) col.append(el('div',item.title,'raw'));
    const badges=el('div','','badges');
    if(m.rating) badges.append(el('span',`${m.rating_source==='douban'?'豆瓣':'评分'} ★${Number(m.rating).toFixed(1)}`,'pill gold'));
    const pr=promoLabel(item.downloadvolumefactor);
    if(pr) badges.append(el('span',pr,'pill green'));
    badges.append(el('span',`${fmtSize(item.size)} · ▲${item.seeders||0} · ▼${item.peers||0}`,'pill'));
    col.append(badges);
    if(m.overview) col.append(el('p',m.overview,'overview'));
    card.append(col);
    card.onclick=()=>openDetail(item);
    grid.append(card);
  }
}

function openDetail(item){
  const m=item.meta||{};
  const body=$('detail-body');
  body.innerHTML='';
  const top=el('div','','dlg-top');
  top.append(posterEl(item,'dlg-poster'));
  const info=el('div','','meta-col');
  info.style.gap='6px';
  info.append(el('div',(m.cn_title||item.title)+(m.year?` (${m.year})`:''),'cn-title'));
  info.lastChild.style.whiteSpace='normal';
  info.append(el('div',item.title,'raw'));
  info.lastChild.style.whiteSpace='normal';
  const badges=el('div','','badges');
  badges.append(el('span',item.site_name||item.site_key,'site-tag'));
  if(m.rating) badges.append(el('span',`★${Number(m.rating).toFixed(1)}`,'pill gold'));
  if(item.imdb_id) badges.append(el('span',item.imdb_id,'pill'));
  const pr=promoLabel(item.downloadvolumefactor);
  if(pr) badges.append(el('span',pr,'pill green'));
  for(const t of (item.labels||[])) badges.append(el('span',t,'pill'));
  info.append(badges);
  if(m.directors?.length) info.append(el('div','导演：'+m.directors.join(' / '),'sub'));
  if(m.actors?.length) info.append(el('div','主演：'+m.actors.join(' / '),'sub'));
  info.append(el('div',`规格：${fmtSize(item.size)} · 做种 ${item.seeders||0} · 下载 ${item.peers||0} · 完成 ${item.grabs||0}`,'sub'));
  top.append(info);
  body.append(top);
  if(m.overview){
    const p=el('p',m.overview);
    p.style.cssText='margin:0;font-size:13px;line-height:1.65;padding:10px 12px;border-radius:8px;background:var(--bg);border:1px solid var(--border)';
    body.append(p);
  }
  const acts=el('div','','dlg-actions');
  const dlUrl=safeUrl(item.enclosure);
  if(dlUrl){
    const a=el('a','复制下载链接','primary');
    a.href='#';
    a.onclick=async e=>{e.preventDefault();try{await navigator.clipboard.writeText(dlUrl);a.textContent='已复制';}catch{prompt('复制下载链接',dlUrl);}};
    acts.append(a);
  }
  const pgUrl=safeUrl(item.page_url);
  if(pgUrl){
    const a=el('a',`打开 ${item.site_name||item.site_key} 原站 ↗`,'ghost');
    a.href=pgUrl; a.target='_blank'; a.rel='noopener noreferrer';
    acts.append(a);
  }
  const closeBtn=el('button','关闭','ghost');
  closeBtn.type='button';
  closeBtn.onclick=()=>$('detail-dlg').close();
  acts.append(closeBtn);
  body.append(acts);
  $('detail-dlg').showModal();
}

async function apiFetch(path, opts={}){
  const res=await fetch(CFG.api+path,{
    ...opts,
    headers:{'Authorization':'Bearer '+access,'Content-Type':'application/json',...(opts.headers||{})}
  });
  if(res.status===401){
    access=''; sessionStorage.removeItem('extidx-access');
    $('logout-btn').hidden=true;
    $('login-dlg').showModal();
    throw new Error('请先登录 MoviePilot 管理员账号');
  }
  const data=await res.json();
  if(!res.ok) throw new Error(data.detail||'请求失败');
  return data;
}

async function loadCached(){
  $('status').textContent='正在读取缓存并补齐中文信息…';
  try{
    const data=await apiFetch('/cached');
    currentItems=data.items||[];
    renderGrid();
  }catch(e){$('status').textContent=String(e.message||e);}
}

$('search-form').onsubmit=async e=>{
  e.preventDefault();
  const kw=$('kw').value.trim();
  const site=currentSite;
  if(!kw && !site){$('status').textContent='请先选择一个站点，或输入关键词搜索';return;}
  $('search-btn').disabled=true;
  $('status').textContent='正在安全限频检索并补齐中文信息…';
  try{
    const data=await apiFetch('/search',{method:'POST',body:JSON.stringify({site_key:site,keyword:kw})});
    currentItems=data.items||[];
    renderGrid();
  }catch(err){$('status').textContent=String(err.message||err);}
  finally{$('search-btn').disabled=false;}
};

$('refresh-btn').onclick=loadCached;
$('logout-btn').onclick=()=>{access='';sessionStorage.removeItem('extidx-access');$('logout-btn').hidden=true;$('login-dlg').showModal();};

$('login-form').onsubmit=async e=>{
  e.preventDefault();
  $('login-err').textContent='';
  $('login-submit').disabled=true;
  try{
    const body=new URLSearchParams({username:$('u').value,password:$('p').value});
    if($('otp').value) body.set('otp_password',$('otp').value);
    const res=await fetch(CFG.api.split('/plugin/')[0]+'/login/access-token',{method:'POST',body});
    const login=await res.json();
    if(!res.ok||!login.access_token) throw new Error(login.message||login.detail||'登录失败');
    if(!login.super_user) throw new Error('需要 MoviePilot 管理员账号');
    access=login.access_token;
    sessionStorage.setItem('extidx-access',access);
    $('p').value=''; $('otp').value='';
    $('logout-btn').hidden=false;
    $('login-dlg').close();
    loadCached();
  }catch(err){$('login-err').textContent=String(err.message||err);}
  finally{$('login-submit').disabled=false;}
};

renderChips();
if(!access){$('login-dlg').showModal();}else{$('logout-btn').hidden=false;loadCached();}
</script>
</body>
</html>'''
