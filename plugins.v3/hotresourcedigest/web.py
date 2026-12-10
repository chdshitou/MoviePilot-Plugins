"""移动端榜单与详情页面；只读链接与登录后的订阅操作分开。"""
from __future__ import annotations

import html
import json
import secrets

from fastapi.responses import HTMLResponse


def page(batch: dict, work: str, token: str, api: str, details: dict, focus: bool = False, management: bool = False) -> HTMLResponse:
    """输出可独立浏览的手机页面，禁止在 GET 或加载时创建订阅。"""
    nonce = secrets.token_urlsafe(20)
    payload = json.dumps(dict(batch=batch, work=work, token=token, api=api, details=details, focus=focus, management=management),
                         ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    document = TEMPLATE.replace("__NONCE__", nonce).replace("__PAYLOAD__", payload)
    return HTMLResponse(document, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; img-src 'self' https: data:; "
        f"style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; connect-src 'self'; "
        "base-uri 'none'; frame-ancestors 'self'; form-action 'self'"})


def management_page(api: str) -> HTMLResponse:
    """返回不包含榜单数据的操作页，所有业务请求均需登录。"""
    return page(dict(id="", created=0, window_hours=0, boards=[]), "", "", api, {}, management=True)


def error_page(message: str, code: int = 410) -> HTMLResponse:
    """返回不反射原始 URL 的错误页。"""
    return HTMLResponse(f"<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'><title>资源榜单</title>"
        f"<h1>无法打开榜单</h1><p>{html.escape(message)}</p></html>", status_code=code,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


TEMPLATE = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>资源榜单</title><style nonce="__NONCE__">
:root{font-family:"Helvetica Neue",Helvetica,Arial,sans-serif;color:#17191e;background:#f7f7f8;line-height:1.6;font-synthesis:none}
*{box-sizing:border-box}body{margin:0}button,input{font:inherit}button,a{-webkit-tap-highlight-color:transparent}a{color:#002fa7;text-underline-offset:3px}
header{border-bottom:1px solid #d9dbe1;background:#fff;padding:22px max(20px,calc((100vw - 960px)/2))}
header p{margin:0;color:#5d616c;font-size:13px}header a{font-size:14px}h1{font-size:clamp(27px,6vw,42px);line-height:1.2;letter-spacing:-1px;margin:10px 0 12px}
main{max-width:1000px;padding:28px 20px 64px;margin:auto}.section{margin-bottom:40px}.section h2{font-size:23px;border-bottom:1px solid #d9dbe1;padding-bottom:12px}
.row{display:grid;grid-template-columns:46px 84px 1fr;gap:14px;padding:18px;margin-bottom:14px;background:#fff;border:1px solid #e4e6ec;border-radius:12px;align-items:start;box-shadow:0 1px 3px rgb(15 23 42 / .04)}
.rank{font-size:28px;font-weight:700;line-height:1.2;font-variant-numeric:tabular-nums;color:#002fa7}.poster{width:100%;aspect-ratio:2/3;object-fit:cover;background:#e6e7eb;display:block;border-radius:8px}
.placeholder{display:grid;place-items:center;color:#5d616c;font-size:12px;text-align:center;padding:8px}.row h3{font-size:17px;line-height:1.4;margin:0 0 6px}.badges{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px}.pill{font-size:12px;font-weight:600;padding:2px 8px;border-radius:999px;background:#eef2ff;color:#1e3a8a}.pill.gold{background:#fef3c7;color:#92400e}.labels{font-size:13px;color:#5d616c;overflow-wrap:anywhere;margin:0 0 12px}
.actions{display:flex;flex-wrap:wrap;gap:10px}.button,button{cursor:pointer;background:#002fa7;color:#fff;border:1px solid #002fa7;border-radius:8px;padding:8px 15px;line-height:1.4;min-height:40px;text-decoration:none;display:inline-flex;align-items:center;justify-content:center}
.secondary{background:transparent;color:#002fa7}.button:focus-visible,button:focus-visible,input:focus-visible{outline:3px solid #849cda;outline-offset:3px}button:disabled{opacity:.55;cursor:wait}
.detail{display:grid;grid-template-columns:220px 1fr;gap:32px;background:white;padding:24px;border:1px solid #d9dbe1}.detail h2{font-size:28px;line-height:1.35;margin:0 0 16px}.detail p{margin:0 0 16px}.overview{white-space:pre-line;overflow-wrap:anywhere}
.muted{color:#5d616c;font-size:13px}.notice{padding:14px 0;border-top:1px solid #d9dbe1;border-bottom:1px solid #d9dbe1}.empty{padding:40px 0;color:#5d616c}.version{padding:18px 0;border-bottom:1px solid #d9dbe1}.version p{margin:4px 0}
dialog{border:1px solid #d9dbe1;max-width:440px;width:calc(100% - 32px);padding:24px;background:#fff;color:#17191e}dialog::backdrop{background:rgb(0 0 0 / .35)}dialog h2{margin:0 0 12px;font-size:22px}form{display:grid;gap:14px}label{display:grid;gap:5px;font-size:14px}input{width:100%;min-height:44px;border:1px solid #b7bac3;background:#fff;color:#17191e;padding:9px 12px}#status{min-height:26px}#status[data-error=true]{color:#a40020}
@media(max-width:600px){main{padding-top:18px}.row{grid-template-columns:30px 64px 1fr;gap:12px}.rank{font-size:25px}.row h3{font-size:16px}.detail{grid-template-columns:96px 1fr;gap:18px;padding:16px}.detail h2{font-size:21px}.detail .description{grid-column:1/-1}.actions .button{font-size:13px;padding:8px 12px}}
</style></head><body><header><p>MoviePilot · 资源榜单</p><h1 id="heading">本期榜单</h1><p id="period"></p></header><main><div id="content"></div><p role="status" aria-live="polite" id="status"></p></main>
<dialog id="subscribe-dialog" aria-labelledby="dialog-title"><form id="subscribe-form"><h2 id="dialog-title">确认订阅</h2><p id="subscribe-title"></p><p class="muted">使用 MoviePilot 系统订阅规则，创建后可能触发搜索和下载。</p>
<div id="login-fields"><label>MoviePilot 管理员账号<input id="username" autocomplete="username"></label><label>密码<input id="password" type="password" autocomplete="current-password"></label><label>动态验证码（如已启用）<input id="otp" inputmode="numeric" autocomplete="one-time-code"></label></div>
<p id="dialog-status" role="status" aria-live="polite"></p><div class="actions"><button id="confirm" type="submit">确认订阅</button><button id="cancel" type="button" class="secondary">取消</button></div></form></dialog>
<script nonce="__NONCE__">const state=__PAYLOAD__;
const $=id=>document.getElementById(id);let selected=null;let access=sessionStorage.getItem('hotrank-access')||'';
function node(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e}
function safe(raw){try{const u=new URL(raw);return ['https:','http:'].includes(u.protocol)&&!u.username&&!u.password?u.href:''}catch{return ''}}
function link(work='',action=''){const u=new URL(state.api+'/view',location.origin);u.search=new URLSearchParams({batch:state.batch.id,token:state.token,work,action});return u.pathname+u.search}
function cover(r){const url=safe(r.poster);if(!url)return node('div','暂无海报','poster placeholder');const image=node('img');image.className='poster';image.src=url;image.alt=r.title;image.loading='lazy';image.referrerPolicy='no-referrer';image.addEventListener('error',()=>image.replaceWith(node('div','暂无海报','poster placeholder')));return image}
function button(label,handler,secondary=false){const b=node('button',label,secondary?'secondary':'');b.type='button';b.addEventListener('click',handler);return b}
function subscribe(entry){selected=entry;$('dialog-title').textContent='确认订阅';$('subscribe-title').textContent=entry.selected.display_title;$('dialog-status').textContent='';$('login-fields').hidden=!!access;$('subscribe-dialog').showModal()}
function manage(operation){selected={operation};$('dialog-title').textContent=operation==='preview'?'登录并预览':'登录并推送';$('subscribe-title').textContent=operation==='preview'?'仅生成榜单，不发送通知、不创建订阅。':'立即发送图文榜单；开启自动订阅时会按配置创建订阅。';$('dialog-status').textContent='';$('login-fields').hidden=!!access;$('subscribe-dialog').showModal()}
function actions(entry,detail=true){const div=node('div',undefined,'actions');if(detail){const a=node('a','查看详情','button secondary');a.href=link(entry.work_id);div.append(a)}const r=entry.selected;const label=r.kind==='tv'&&r.season!==null?`订阅第 ${r.season} 季`:'订阅';div.append(button(label,()=>subscribe(entry)));return div}
$('period').textContent=`统计最近 ${state.batch.window_hours} 小时发布的已缓存资源 · ${new Date(state.batch.created*1000).toLocaleString('zh-CN')}`;
const entries=state.batch.boards.flatMap(b=>b.entries);const entry=entries.find(e=>e.work_id===state.work);
if(state.management){$('heading').textContent='预览与立即推送';$('period').textContent='使用 MoviePilot 管理员账号操作';$('content').append(node('p','先在插件设置中选择站点并启用。预览只计算榜单，立即推送会使用系统通知渠道。','notice'));const a=node('div',undefined,'actions');a.append(button('预览榜单',()=>manage('preview'),true),button('立即推送',()=>manage('push')));$('content').append(a)}else if(entry){const r={...entry.selected,...state.details};$('heading').textContent=r.display_title;const back=node('a','返回完整榜单');back.href=link();$('content').append(back);const div=node('section',undefined,'detail');div.append(cover(r));const summary=node('div');summary.append(node('h2',r.display_title),node('p',r.labels,'labels'));if(r.rating)summary.append(node('p',`${r.rating_source||r.source} 评分 ${r.rating}`));summary.append(actions(entry,false));div.append(summary);const description=node('div',undefined,'description');if(r.directors?.length)description.append(node('p','导演：'+r.directors.join(' / ')));if(r.actors?.length)description.append(node('p','主演：'+r.actors.join(' / ')));description.append(node('p',r.overview||'暂无剧情简介','overview'));div.append(description);$('content').append(div,node('h2',`资源版本（${entry.version_count}）`));for(const v of entry.versions){const row=node('div',undefined,'version');row.append(node('p',v.resource_title),node('p',v.labels,'labels'));if(safe(v.page_url)){const a=node('a','打开站点资源详情');a.href=safe(v.page_url);a.target='_blank';a.rel='noopener noreferrer';row.append(a)}$('content').append(row)}}else{for(const board of state.batch.boards){const section=node('section',undefined,'section');section.append(node('h2',board.title));if(!board.entries.length)section.append(node('p','统计窗口内暂无符合条件的作品。','empty'));for(const e of board.entries){const row=node('article',undefined,'row');row.append(node('div',String(e.rank).padStart(2,'0'),'rank'),cover(e.selected));const text=node('div');text.append(node('h3',e.selected.display_title));const badges=node('div',undefined,'badges');if(e.selected.rating)badges.append(node('span',`★ ${Number(e.selected.rating).toFixed(1)}`,'pill gold'));if((e.site_count||1)>=2)badges.append(node('span',`${e.site_count} 站热种`,'pill'));if(e.badge)badges.append(node('span',e.badge,'pill gold'));if(badges.childElementCount)text.append(badges);text.append(node('p',e.selected.labels||'资源参数暂未识别','labels'),actions(e));row.append(text);section.append(row)}$('content').append(section)}}
$('cancel').onclick=()=>$('subscribe-dialog').close();
$('subscribe-form').onsubmit=async event=>{event.preventDefault();if(!selected)return;const confirm=$('confirm');confirm.disabled=true;$('dialog-status').textContent='正在处理…';try{if(!access){const body=new URLSearchParams({username:$('username').value,password:$('password').value});if($('otp').value)body.set('otp_password',$('otp').value);const response=await fetch(state.api.split('/plugin/')[0]+'/login/access-token',{method:'POST',body});const login=await response.json();if(!response.ok||!login.access_token)throw Error(login.message||login.detail||'登录失败，请检查账号、密码和动态验证码');if(!login.super_user)throw Error('需要 MoviePilot 管理员账号');access=login.access_token;sessionStorage.setItem('hotrank-access',access);$('password').value='';$('otp').value='';}
const operation=selected.operation||'subscribe';const response=await fetch(state.api+'/'+operation,{method:'POST',headers:{'Content-Type':'application/json','Authorization':'Bearer '+access},body:operation==='subscribe'?JSON.stringify({batch:state.batch.id,work:selected.work_id,token:state.token}):undefined});if(response.status===401){access='';sessionStorage.removeItem('hotrank-access');$('login-fields').hidden=false;throw Error('登录已过期，请重新登录');}const result=await response.json();if(!response.ok)throw Error(result.detail||'操作失败');if(operation==='preview'){location.href=result.url;return}$('dialog-status').textContent=result.message||'操作完成';$('status').textContent=(selected.selected?.display_title||'')+' '+(result.message||'操作完成');
}catch(error){$('dialog-status').textContent=String(error.message||error)}finally{confirm.disabled=false}};
if(state.focus&&entry)subscribe(entry);
</script></body></html>'''
