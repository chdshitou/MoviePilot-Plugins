/* 隔离 DOM 行为测试：不启动浏览器，不访问网络或用户资料。 */
const fs = require('node:fs');
const assert = require('node:assert/strict');
const { JSDOM, VirtualConsole } = require('jsdom');

async function main() {
  const html = fs.readFileSync(process.argv[2], 'utf8');
  const mode = process.argv[3] || 'list';
  const calls = [], errors = [];
  const console = new VirtualConsole();
  console.on('jsdomError', error => errors.push(error));
  const dom = new JSDOM(html, {
    url: 'http://127.0.0.1:8765/api/v1/plugin/HotResourceDigest/view',
    runScripts: 'dangerously', virtualConsole: console,
    beforeParse(window) {
      window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
      window.HTMLDialogElement.prototype.close = function () { this.open = false; };
      window.fetch = async (url, options) => {
        calls.push({ url, options });
        if (url.endsWith('/login/access-token')) {
          return { ok: true, status: 200, json: async () => ({ access_token: 'isolated-test', super_user: true }) };
        }
        if (url.endsWith('/subscribe')) {
          return { ok: true, status: 200, json: async () => ({ status: 'created', message: '订阅成功' }) };
        }
        if (url.endsWith('/push')) {
          return { ok: true, status: 200, json: async () => ({ status: 'submitted', message: '已提交图文通知' }) };
        }
        throw new Error('不允许非预期请求：' + url);
      };
    },
  });
  const window = dom.window, doc = window.document;
  assert.equal(errors.length, 0, String(errors));
  if (mode === 'list') assert.ok(doc.querySelectorAll('article').length >= 1, '脚本应创建榜单条目');
  if (mode === 'detail') assert.ok(doc.querySelector('.detail'), '脚本应创建作品详情');
  if (mode === 'manage') assert.equal(doc.getElementById('heading').textContent, '预览与立即推送');
  assert.ok(!doc.getElementById('content').textContent.includes('热度'), '作品展示不含热度信息');
  assert.ok(!doc.getElementById('content').textContent.includes('活跃度'), '作品展示不含活跃度信息');
  assert.equal(calls.length, 0, '加载榜单不能执行登录或订阅');
  if (mode === 'list') {
    const detail = doc.querySelector('article a');
    assert.match(detail.href, /work=[a-f0-9]+/, '详情必须绑定稳定作品 ID');
  }
  const target = mode === 'manage' ? [...doc.querySelectorAll('button')].find(b => b.textContent === '立即推送') :
    doc.querySelector(mode === 'detail' ? '.detail button' : 'article button');
  target.click();
  assert.equal(doc.getElementById('subscribe-dialog').open, true);
  assert.equal(calls.length, 0, '打开确认页不能创建订阅');
  doc.getElementById('username').value = 'demo';
  doc.getElementById('password').value = 'demo';
  doc.getElementById('subscribe-form').dispatchEvent(new window.Event('submit', { cancelable: true, bubbles: true }));
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(calls.length, 2);
  assert.equal(calls[0].url, '/api/v1/login/access-token');
  assert.equal(calls[1].url, '/api/v1/plugin/HotResourceDigest/' + (mode === 'manage' ? 'push' : 'subscribe'));
  assert.equal(calls[1].options.method, 'POST');
  assert.equal(calls[1].options.headers.Authorization, 'Bearer isolated-test');
  if (mode !== 'manage') {
    const request = JSON.parse(calls[1].options.body);
    assert.ok(request.work && request.batch && request.token);
  }
  assert.equal(doc.getElementById('password').value, '', '登录完成后清空密码');
  assert.match(doc.getElementById('status').textContent, mode === 'manage' ? /已提交图文通知/ : /订阅成功/);
  assert.equal(errors.length, 0, String(errors));
  dom.window.close();
  process.stdout.write(`DOM 检查通过（${mode}）：页面内容、确认表单、同源登录、鉴权 POST、结果反馈。\n`);
}

main().catch(error => { process.stderr.write(error.stack + '\n'); process.exitCode = 1; });
