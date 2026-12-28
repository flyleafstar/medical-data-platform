// Run via make browser-check. Accounts and data live only in the temporary test server.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync, mkdirSync, writeFileSync } from 'node:fs';
import { chromium } from 'playwright';

const { port, password } = JSON.parse(readFileSync(0, 'utf8'));
const baseURL = 'http://127.0.0.1:' + port;
const output = 'output/verification/browser/';
mkdirSync(output, { recursive: true });
const browser = await chromium.launch({
  channel: process.env.PILOT_BROWSER || 'chrome',
  args: ['--enable-unsafe-swiftshader'],
});
const failures = [], results = [];
const target = name => '/research/' + name + '?tenantId=DOC_LUNG_COHORT';
const btn = (page, name) => page.getByRole('button', { name, exact: true });
const ok = label => { results.push(label); console.log('通过', label); };
let current;
async function capture(page, filename) {
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: output + filename + '.png' });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  assert.ok(overflow <= 1, filename + ' 横向溢出 ' + overflow);
}
async function login(username) {
  const context = await browser.newContext({ baseURL, viewport: { width: 1440, height: 900 } });
  const p = current = await context.newPage();
  p.setDefaultTimeout(10000);
  p.on('pageerror', e => failures.push(e.message));
  let checkingAnonymousSession = true;
  p.on('response', r => {
    if (checkingAnonymousSession && r.status() === 401 && r.url() === baseURL + '/api/pilot/v1/auth/me') return;
    if (r.status() >= 400) failures.push(r.status() + ' ' + r.url());
  });
  await p.goto('/');
  await p.getByLabel('账号', {exact:true}).fill(username);
  await p.getByLabel('密码', {exact:true}).fill(password);
  checkingAnonymousSession = false;
  await btn(p, '登录').click();
  await btn(p, '退出登录').waitFor();
  return p;
}
async function review(p, buttonText, confirmText, endpoint) {
  current = p;
  await p.goto(target('release'));
  await btn(p, buttonText).click();
  await p.locator('textarea:visible').fill('已独立核对合成验收范围和用途');
  await submit(p, confirmText, endpoint);
}
async function submit(p, label, path) {
  const pending = p.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith(path));
  await btn(p, label).click();
  const response = await pending;
  assert.equal(response.status(), 200);
  return (await response.json()).data;
}
try {
  const op = await login('operator');
  await op.getByRole('heading', { name: '数据总览', exact: true }).waitFor();
  await op.getByRole('link', { name: '院内工作台', exact: true }).click();
  await btn(op, '合成验收 visits.csv').click();
  await btn(op, '选择科研库').click();
  await op.getByLabel('目标科研库').selectOption('DOC_LUNG_COHORT');
  const result = await submit(op, '确认转入科研库', '/bridge/import-published');
  assert.equal(result.importedRows, 3);
  await op.getByText('预览本批数据 →').click();
  await op.locator('.dash-records tbody tr').first().waitFor();
  assert.equal(new URL(op.url()).searchParams.get('batchId'), result.targetBatchId);
  assert.equal(await op.locator('.dash-records tbody tr').count(), 3);
  const quality = await op.getByRole('navigation', {name:'工作导航'}).getByRole('link', {name:'质量校验'}).getAttribute('href');
  assert.equal(new URL(quality, baseURL).searchParams.has('batchId'), false, '接入预览的批次不能用作治理批次');
  await op.goBack();
  await btn(op, '合成验收 visits.csv').click();
  await btn(op, '选择科研库').click();
  await op.getByLabel('目标科研库').selectOption('DOC_LUNG_COHORT');
  const again = await submit(op, '确认转入科研库', '/bridge/import-published');
  assert.equal(again.duplicate, true);
  assert.equal(again.targetBatchId, result.targetBatchId);
  await op.getByText('查看融合结果 →').click();
  await op.getByText(/多模态临床事件融合包列表.*3/).waitFor();
  await capture(op, 'fusion');
  ok('院内已发布批次转入科研库并显示 3 条事件');
  await op.goto(target('datasets'));
  await btn(op, '新建并保存数据集').click();
  await op.locator('.modal-body input[type=text]').first().fill('合成科研验收');
  const dataset = await submit(op, '确认保存数据集', '/datasets');
  await op.getByText('合成科研验收', {exact:true}).first().waitFor();
  const viewer = await login('analyst');
  await viewer.goto(target('assets'));
  await viewer.getByRole('heading', {name:'当前科研库尚未发布'}).waitFor();
  const selected = viewer.locator('.sidebar-nav [aria-current=page]');
  assert.deepEqual(await selected.allTextContents(), ['数据检索']);
  await viewer.locator('.sidebar-nav').getByRole('link', {name:'发布与导出'}).click();
  await viewer.getByRole('heading', {name:'发布与导出', exact:true}).waitFor();
  assert.deepEqual(await selected.allTextContents(), ['发布与导出']);
  ok('查询岗位在未发布库只能查看等待提示和发布状态，菜单与当前页面一致');
  const first = await login('reviewer_a');
  await review(first, '审核并发布', '确认审核并发布科研库', '/release/publish');
  ok('操作员保存数据集，审核员独立发布');
  await viewer.goto(target('release'));
  await btn(viewer, '新建导出申请').click();
  await viewer.getByLabel('科研数据集').selectOption(dataset.datasetId);
  await viewer.getByLabel('文件格式').selectOption('zip');
  await viewer.getByLabel('使用目的').fill('仅验证合成数据和授权流程');
  await viewer.getByLabel('最多下载次数').fill('1');
  const request = await submit(viewer, '提交导出申请', '/exports');
  const path = '/exports/' + request.id + '/review';
  await review(first, '第一人审核', '确认批准导出', path);
  const second = await login('reviewer_b');
  await review(second, '第二人审核', '确认批准导出', path);
  current = viewer;
  await viewer.reload();
  const download = viewer.waitForEvent('download');
  await btn(viewer, '下载 ZIP').click();
  const bytes = readFileSync(await (await download).path());
  assert.equal(createHash('sha256').update(bytes).digest('hex'), request.fileHash);
  await viewer.getByText('下载次数已用完').waitFor();
  assert.equal(await btn(viewer, '下载 ZIP').count(), 0);
  await capture(viewer, 'release');
  ok('申请人下载双人审核后的 ZIP，摘要一致且限次生效');
  for (const [page, route] of [[viewer,'release'], [viewer,'search'], [op,'fusion'], [op,'ingestion'], [op,'datasets']]) {
    current = page;
    await page.setViewportSize({width:390, height:844});
    await page.goto(target(route), {waitUntil:'networkidle'});
    await page.locator('.app-main').waitFor();
    assert.equal(new URL(page.url()).pathname, '/research/' + route);
    await capture(page, route + '-mobile');
  }
  ok('390 像素宽度检查发布、检索、融合、上传、数据集');
  const menu = op.getByRole('navigation', {name:'工作导航'});
  const items = await menu.locator('a').elementHandles();
  for (const name of ['数据总览', '数据接入']) {
    await menu.getByRole('link', {name, exact:true}).click();
    await op.locator('main h1, .breadcrumb-current').filter({hasText:name}).first().waitFor({state:'attached'});
    assert.deepEqual(await menu.locator('[aria-current=page]').allTextContents(), [name]);
    assert.ok(await menu.evaluate((el, before) => {
      const links = el.querySelectorAll('a');
      return links.length === before.length && before.every((item, i) => links[i] === item);
    }, items));
  }
  ok('手机端从科研数据集经总览到数据接入，菜单保留原位且仅选中一项');
  for (const [name, sample] of [['one.csv','合成,科室'], ['two.csv','样本"乙"']]) {
    const preview = op.waitForResponse(r => r.url().includes('/ingestion/preview-headers'));
    const csv = 'syxh,dept_name,admit_date\r\nV1,"' + sample.replaceAll('"','""') + '",2026-01-01\r\n';
    await op.locator('input[type=file][accept*=".csv"]').setInputFiles({
      name, mimeType:'text/csv', buffer:Buffer.from(csv),
    });
    const response = await preview;
    assert.equal(response.status(), 200);
    assert.ok(!response.request().postData().includes('2026-01-01'));
    await btn(op,'打开字段映射向导').click();
    const modal = op.getByRole('dialog', {name:'字段映射向导'});
    await modal.waitFor();
    assert.equal(await modal.getByText(sample, {exact:true}).count(), 0);
    await btn(modal,'查看首行样例（仅本机显示）').click();
    await modal.getByText(sample, {exact:true}).waitFor();
    await modal.getByText('2026-01-01', {exact:true}).waitFor();
    assert.equal(await modal.getByRole('combobox', {name:/^映射列 /}).count(), 3);
    assert.equal(await modal.getByLabel('映射列 dept_name').inputValue(), 'dept_name');
    await btn(modal,'隐藏样例').click();
    assert.equal(await modal.getByText(sample, {exact:true}).count(), 0);
    await btn(modal, '关闭').click();
    await btn(op, '清空清单').click();
    await btn(op, '打开字段映射向导').click();
    await op.getByText('请先选择 CSV 或 TSV 文件。', {exact:true}).first().waitFor();
    assert.equal(await modal.count(), 0);
  }
  ok('手机端带逗号和引号的 CSV 预览对齐，清空后无残留');
  for (const [page, query] of [['evidence',''], ['evidence','&batchId='], ['governance','&batchId=%20'],
    ['quality','&batchId='], ['privacy','&batchId='], ['fusion','&batchId=one&batchId=two'],
    ['Fusion','&batchId='], ['%46usion','&batchId=']]) {
    await op.goto(target(page) + query);
    await op.getByRole('alert').filter({hasText:'请重新选择批次'}).waitFor();
    assert.deepEqual(await menu.locator('[aria-disabled=true]:not([href])').allTextContents(),
      ['隐私保护','质量校验','标准映射','数据融合']);
    assert.equal(await op.locator('main button').count(), 0);
    assert.equal(await op.locator('main').getByRole('link', {name:'质量校验'}).count(), 0);
  }
  ok('缺失必填批次、显式空值及重复编号均不进入全库工具');
  const catalog = op.waitForResponse('**/api/research/v1/batches');
  await op.goto(target('batches') + '&step=govern');
  const batch = (await (await catalog).json()).data.items.find(item => item.step === 'govern');
  assert.ok(batch);
  for (const [page, endpoint] of [['evidence','batches/evidence'], ['governance','standards/catalog']]) {
    const hold = Promise.withResolvers();
    await op.route('**/api/research/v1/' + endpoint, async route => {
      await hold.promise;
      await route.fulfill({json:{code:503, message:'批次暂不可用'}});
    }, {times:1});
    await op.goto(target(page) + '&batchId=' + encodeURIComponent(batch.id));
    const blocked = menu.locator('a[aria-disabled=true]:not([href])');
    const quality = op.locator('main').getByRole('link', {name:'质量校验', exact:true});
    await blocked.first().waitFor();
    const tools = ['隐私保护', '质量校验', '数据融合'];
    assert.deepEqual(await blocked.allTextContents(), tools);
    assert.equal(await quality.count(), 0);
    hold.resolve();
    await op.getByRole('alert').filter({hasText:'批次暂不可用'}).waitFor();
    assert.deepEqual(await blocked.allTextContents(), tools);
    assert.equal(await quality.count(), 0);
    if (page === 'governance') {
      await op.route('**/api/research/v1/batches', route =>
        route.fulfill({json:{code:200, data:{items:[{...batch, step:undefined}]}}}), {times:1});
      await btn(op, '重新读取').click();
      await op.getByRole('alert').filter({hasText:'当前项目未找到该批次'}).waitFor();
      assert.deepEqual(await blocked.allTextContents(), tools);
      assert.equal(await quality.count(), 0);
    }
    await btn(op, '重新读取').click();
    await blocked.first().waitFor({state:'detached'});
    const links = [...tools, '标准映射'].map(name => menu.getByRole('link', {name, exact:true}));
    if (page === 'governance') links.push(quality);
    for (const link of links) {
      const href = await link.getAttribute('href');
      assert.equal(new URL(href, baseURL).searchParams.get('batchId'), batch.id);
    }
  }
  ok('批次核验中、请求失败或类型缺失时锁定三个工具，重试成功后恢复原批次');
  const resume = Promise.withResolvers();
  const freeze = route => resume.promise.then(() => route.continue());
  const qc = '**/api/research/v1/qc/catalog*';
  const directory = '**/api/research/v1/catalog';
  for (const path of [qc, directory]) await op.route(path, freeze, {times:1});
  const leaving = op.waitForRequest(qc);
  await menu.getByRole('link', {name:'质量校验', exact:true}).click();
  await leaving;
  const returning = op.waitForRequest(directory);
  await op.goBack();
  await returning;
  assert.equal(await menu.locator('a[aria-disabled=true]:not([href])').count(), 3);
  resume.resolve();
  await op.locator('main').getByRole('link', {name:'质量校验', exact:true}).waitFor();
  ok('工作区加载途中立即后退，需重新核对批次');
  await op.route('**/api/research/v1/bootstrap*', r => r.abort());
  await op.goto(target('fusion'));
  await btn(op,'重新连接').waitFor();
  assert.equal(await op.locator('.app-main').count(), 0);
  ok('服务中断时清除工作区并提示重连');
  assert.deepEqual(failures, []);
  writeFileSync(output + 'report.json', JSON.stringify({results, failures}, null, 2));
} catch (error) {
  if (current) {
    console.error(current.url(), (await current.locator('body').innerText()).slice(-700), failures);
    await current.screenshot({path:output+'failed.png'});
  }
  throw error;
} finally {
  await browser.close();
}
