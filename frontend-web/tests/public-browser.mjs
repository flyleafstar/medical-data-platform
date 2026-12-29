// Launched via scripts/public-check.py with an isolated server and ephemeral credentials.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { chromium } from "playwright";

const {port, password, cases, uploadWorkspace, mimicWorkspace, scanWorkspace} = JSON.parse(readFileSync(0, "utf8"));
const output = "output/playwright/public-data/";
mkdirSync(output, {recursive:true});
const baseURL = "http://127.0.0.1:" + port;
const browser = await chromium.launch({channel: process.env.PILOT_BROWSER || "chrome",
  args:["--enable-unsafe-swiftshader"]});
const page = await browser.newPage({baseURL, viewport:{width:1440, height:1024}});
const button = label => page.getByRole("button", {name:label, exact:true});
const target = (name, id) => "/research/" + name + "?tenantId=" + encodeURIComponent(id);
const pathOf = response => new URL(response.url()).pathname;
const errors = [], results = [], mobile = [];
let source = "login", anonymous = true, requests = [];
page.setDefaultTimeout(15000);
page.on("pageerror", e => errors.push([source, e.message.slice(0, 180)]));
page.on("console", msg => {
  if (msg.type() === "error" && !(anonymous && msg.text().includes("401"))) {
    errors.push([source, msg.text().slice(0, 180)]);
  }
});
page.on("response", response => {
  const url = pathOf(response);
  if (anonymous && response.status() === 401 && url.endsWith("/auth/me")) return;
  if (response.status() >= 400) errors.push([source, url, response.status()]);
  if (/\/(?:tiles\/|preview$|image$|pages\/)/.test(url)) requests.push(response.url());
});
page.on("request", r => {
  if (/\/pacs\/series\/[^/]+\/dicom$/.test(pathOf(r))) errors.push([source, "浏览器请求了原始 DICOM"]);
  if (r.url().startsWith("http") && !r.url().startsWith(baseURL + "/")) errors.push([source, "外部请求", new URL(r.url()).host]);
});

async function submit(action, path) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.request().method() === "POST" && pathOf(r).endsWith(path),
      {timeout: path === "/ingestion/upload" ? 45000 : 15000}),
    action(),
  ]);
  assert.equal(response.status(), 200);
  return (await response.json()).data;
}

async function center(locator) {
  await locator.evaluate(el => el.scrollIntoView({block:"center", behavior:"instant"}));
}

async function layout(locator, filename) {
  for (const [kind,width,height] of [["desktop",1440,1024],["mobile",390,844]]) {
    await page.setViewportSize({width,height});
    await center(locator);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const box = await locator.boundingBox();
    assert.ok(box && box.x >= -1 && box.x + box.width <= width + 1, filename+" "+kind+" 位置异常");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), filename+" 横向溢出");
    await page.screenshot({path:output + filename + "-" + kind + ".png"});
  }
  mobile.push(filename);
  await page.setViewportSize({width:1440, height:1024});
}

// Inspect the rendered canvas screenshot (including WebGL). A visible but blank viewport fails.
async function pixels(locator, required = true) {
  await center(locator);
  const data = await locator.screenshot();
  const distinct = await page.evaluate(async encoded => {
    const img = new Image();
    img.src = "data:image/png;base64," + encoded;
    await img.decode();
    const canvas = document.createElement("canvas");
    canvas.width = 100;
    canvas.height = 100;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(img, 0, 0, 100, 100);
    const counts = new Set(new Uint32Array(ctx.getImageData(0, 0, 100, 100).data.buffer));
    return counts.size;
  }, data.toString("base64"));
  if (required) assert.ok(distinct >= 4, source + " 缺少实际图像像素");
  return distinct;
}

async function checkMimic() {
  source = "mimic-hosp.zip";
  await page.goto(target("ingestion", mimicWorkspace));
  await page.locator('input[type=file][accept*=".zip"]').setInputFiles("output/public-data/packages/" + source);
  const batch = await submit(() => button("提交上传").click(), "/ingestion/upload");
  assert.equal(batch.fileCount, 7);
  assert.equal(batch.ingestedCounts.visits, 275);
  assert.equal(batch.ingestedCounts.labs, 79307);
  assert.deepEqual(batch.mimic, {admissions:275, labRows:107727, linkedLabs:79307, noAdmissionId:28420, unmatchedVisit:0});
  const receipt = page.locator(".inline-banner.info").filter({hasText:"最近入库批次"});
  await receipt.getByText(/107727 条检验，已关联 79307 条。.*缺少住院号 28420 条/).waitFor({timeout:45000});
  await layout(receipt, "mimic");
  await page.reload();
  await page.getByRole("button", {name:/导入批次台账/}).click({timeout:45000});
  const row = page.getByRole("row").filter({hasText:batch.batchId});
  await row.getByRole("button", {name:"查看清单"}).click({timeout:45000});
  const drawer = page.locator(".drawer-panel").filter({hasText:batch.batchId});
  await drawer.getByText(/labevents .*107727 行，已关联 79307 行，缺少住院号 28420 行/).waitFor();
  assert.equal(await drawer.locator("tbody tr").count(), 7);
  results.push({name:source, files:batch.fileCount, ...batch.mimic, ledger:true});
  console.log("页面通过", source, "原表上传与刷新后批次台账");
}

async function checkUpload() {
  source = "tables.xlsx";
  await page.goto(target("ingestion", uploadWorkspace));
  const chooser = page.locator('input[type=file][accept*=".xlsx"]');
  await chooser.setInputFiles("output/public-data/packages/tables.xlsx", {timeout:45000});
  const batch = await submit(() => button("提交上传").click(), "/ingestion/upload");
  assert.equal(batch.ingestedCounts.visits, 275);
  assert.equal(batch.ingestedCounts.labs, 1000);
  await button("查看批次清单").waitFor();
  await layout(button("查看批次清单"), "workbook");
  await button("查看批次清单").click();
  await page.getByText(/【HIS】.*【LIS】/).first().waitFor();
  results.push({name:source, sheets:batch.manifest[0].sheets.length});
}

async function checkScan() {
  source = "扫描件质量核对";
  await page.goto(target("quality", scanWorkspace));
  await page.getByRole("button", {name:/异常拦截与修复队列/}).click();
  await button("核对扫描原页").click();
  const dialog = page.getByRole("dialog", {name:"扫描件质量核对"});
  const text = dialog.getByRole("textbox");
  await dialog.locator("img").evaluate(el=>el.decode());
  const current = await text.inputValue();
  assert.ok(current.includes("[NAME_REDACTED]"));
  const confirm = button("确认核对并重新质控");
  assert.ok(await confirm.isDisabled());
  await dialog.getByRole("checkbox").check();
  const revised = current.includes("MeanCellVolume") ? current.replace("MeanCellVolume", "Mean Cell Volume") : current.replace("176", " 176");
  assert.notEqual(current, revised);
  await text.fill(revised);
  assert.ok(await confirm.isDisabled());
  await dialog.getByRole("checkbox").check();
  await layout(dialog,"ocr");
  const result = await submit(()=>confirm.click(),"/qc/verify-ocr");
  assert.ok(result.verified && result.revision === 1);
  await button("核对扫描原页").waitFor({state:"detached"});
  await page.reload();
  await page.getByRole("button",{name:/异常拦截与修复队列/}).click();
  assert.equal(await button("核对扫描原页").count(),0);
}

async function displayed(scope, total, current=1) {
  await scope.locator(".src-info").getByText(current+" / "+total+" 帧",{exact:true}).waitFor();
  const slider = scope.getByLabel("影像帧号");
  if (total===1) {
    assert.equal(await slider.count(),0);
    assert.equal(await scope.getByRole("button",{name:"播放",exact:true}).count(),0);
  } else {
    assert.equal(Number(await slider.getAttribute("max")),total);
    assert.equal(Number(await slider.inputValue()),current);
  }
}

async function checkLocalFiles() {
  const files = cases.filter(c=>/\.(dcm|ima|dicom)$/i.test(c.name));
  assert.equal(files.length,21);
  assert.equal(files.reduce((sum,item)=>sum+item.frames,0),101);
  await page.goto(target("ingestion",scanWorkspace), {waitUntil:"networkidle"});
  await button("本地 DICOM 预览").click();
  const modal = page.getByRole("dialog",{name:"本地 DICOM 预览"});
  await modal.waitFor();
  const select = modal.getByLabel("选择本地影像");
  const path = name => "output/public-data/" + (["mr.dicom","mr.ima"].includes(name) ? "packages/" : "sources/dicom/") + name;
  const api = [];
  const record = request => {
    if (request.url().includes("/api/") || request.method()!=="GET") api.push(new URL(request.url()).pathname);
  };
  page.on("request",record);
  try {
    const slider = modal.getByLabel("影像帧号");
    const view = modal.getByLabel("DICOM 原片");
    await select.setInputFiles([path("siemens-mr.IMA"),path("CT_small.dcm")]);
    const studies = modal.getByLabel("选择本地检查");
    await studies.waitFor();
    assert.equal(await studies.locator("option").count(),2);
    await displayed(modal,1);
    await actualPixels(view);
    await studies.selectOption("1");
    await modal.getByText(/本地 · CT/).waitFor();
    await displayed(modal,1);
    await actualPixels(view);
    await select.setInputFiles([path("CT_small.dcm"),path("CT_small.dcm")]);
    await modal.getByText(/重复 DICOM 实例/).waitFor();
    assert.equal(await view.count(),0);
    for (const item of files) {
      source = "本地 " + item.name;
      const old = await view.elementHandles();
      await select.setInputFiles(path(item.name));
      if(old.length) await old[0].waitForElementState("hidden");
      await displayed(modal,item.frames);
      await actualPixels(view);
      if (item.frames>1) {
        await slider.press("End");
        await displayed(modal,item.frames,item.frames);
        await actualPixels(view);
      }
      assert.equal(await modal.getByRole("button",{name:/提交|保存|上传|MPR/}).count(),0);
      if(item.name==="siemens-mr.IMA") await layout(modal,"local");
      console.log("只读预览", item.name, item.frames);
    }
    await button("关闭预览").click();
    await modal.waitFor({state:"detached"});
    assert.deepEqual(api, [], "本地预览不应请求业务接口或上传文件");
  } finally {
    page.off("request",record);
  }
  return {files:files.length,frames:files.reduce((sum,item)=>sum+item.frames,0),apiRequests:api.length};
}

const panel = page.locator(".drawer-panel");
async function load(item) {
  const targetUrl = target("fusion", item.workspace);
  if (!page.url().endsWith(targetUrl)) await page.goto(targetUrl);
  else if (await panel.isVisible()) await button("关闭抽屉").click();
  requests = [];
  const row = page.getByRole("row").filter({hasText:item.episode});
  await row.getByRole("button",{name:"360° 档案"}).click();
  await panel.waitFor();
  assert.equal(await panel.getByText(/标注|仲裁|定稿|ROI/).count(), 0);
  if (item.frames || item.slide || item.pages) await button("原件核对").click();
}

async function actualPixels(locator) {
  // Tile and stack render events precede presentation to the GPU surface.
  for (let attempt=0; attempt<10; attempt++) {
    const colors = await pixels(locator, false);
    if (colors >= 4) return colors;
    await page.waitForTimeout(100);
  }
  return pixels(locator);
}

async function dicom(item) {
  const frame = panel.getByLabel("影像帧号");
  await displayed(panel,item.frames);
  const view = panel.getByLabel("DICOM 原片");
  const colors = await actualPixels(view);
  const select = panel.getByLabel("影像浏览方式");
  for (const name of ["PAN","ZOOM","WL"]) await select.selectOption(name);
  if (item.frames>1) {
    await button("下一帧").click();
    await displayed(panel,item.frames,2);
    await frame.press("End");
    await displayed(panel,item.frames,item.frames);
    await actualPixels(view);
    await frame.press("Home");
    await displayed(panel,item.frames);
  }
  if(item.name==="siemens-mr.IMA") {
    const level = panel.getByLabel("窗位",{exact:true});
    const width = panel.getByLabel("窗宽",{exact:true});
    const initial = [await level.inputValue(),await width.inputValue()];
    await level.press("ArrowRight");
    await width.press("ArrowLeft");
    assert.equal(Number(await level.inputValue()),Number(initial[0])+1);
    assert.equal(Number(await width.inputValue()),Number(initial[1])-1);
    await button("重置视图").click();
    assert.deepEqual([await level.inputValue(),await width.inputValue()],initial);
    await layout(view,"mosaic");
  }
  if(item.volume) {
    await button("3D 正交 MPR").click();
    const planes = panel.locator(".src-planes");
    await panel.locator(".src-mpr [role=status]").waitFor({state:"detached",timeout:90000});
    assert.equal(await panel.locator(".src-mpr [role=alert]").count(),0);
    for(const plane of ["冠状位","轴位"]) await actualPixels(planes.getByLabel(plane,{exact:true}));
    await layout(planes,"volume");
    await button("关闭 3D MPR").click();
    await planes.waitFor({state:"detached"});
    await actualPixels(view);
  } else {
    assert.equal(await button("3D 正交 MPR").count(),0);
  }
  if(item.name==="emri_small_RLE.dcm") await layout(view,"mr");
  assert.ok(requests.some(s=>s.includes("/preview?slice=")));
  return {frames:item.frames, colors};
}

async function slide(item) {
  const view = panel.getByLabel("图像原件");
  const select = panel.locator(".src-preview select");
  assert.equal(await select.locator("option").count(),item.slidePages);
  let colors;
  for(let n=0;n<item.slidePages;n++) {
    if(n) await select.selectOption(String(n));
    await view.locator("canvas").first().waitFor();
    await panel.locator(".src-preview [role=status]").waitFor({state:"detached"});
    colors = await actualPixels(view);
  }
  await button("放大").click();
  await button("缩小").click();
  await button("适应窗口").click();
  if(item.name==="Small.ndpi") await layout(view,"ndpi");
  assert.ok(requests.some(s=>s.includes(item.tiled?"/tiles/":"/image?")));
  return {pages:item.slidePages,tiled:item.tiled,colors};
}

async function documentSource(item) {
  if (item.pages) {
    const img=panel.getByAltText("文书原页 1");
    await img.evaluate(el=>el.decode());
    assert.ok(await img.evaluate(el=>el.naturalWidth>1000));
  }
  await panel.getByRole("button", {name:/^文书 /}).click();
  const body=panel.getByText("脱敏病历正文",{exact:true}).locator("..");
  assert.ok((await body.innerText()).length>100);
  if (item.name==="report.txt") await layout(panel,"emr");
  return {pages:item.pages,text:true};
}

try {
  await page.goto("/");
  await page.getByLabel("账号", {exact:true}).fill("operator");
  await page.getByLabel("密码", {exact:true}).fill(password);
  await button("登录").click();
  await button("退出登录").waitFor();
  anonymous = false;
  await checkMimic();
  await checkUpload();
  await checkScan();
  const local = await checkLocalFiles();
  console.log("页面通过 表格上传、扫描件核对和刷新复查");
  for (const item of cases) {
    source = item.name;
    try {
      await load(item);
      const metrics = item.frames ? await dicom(item) : item.slide ? await slide(item) : await documentSource(item);
      results.push({name:item.name, ...metrics});
      console.log("页面通过", item.name);
    } catch (err) {
      errors.push([source, err.message.slice(0, 250)]);
      console.error("页面失败", source, err.message.slice(0, 250));
      await page.screenshot({path:output+"failed-"+item.name+".png"});
      if(errors.length >= 5) throw err;
    }
  }
  assert.deepEqual(errors, []);
  assert.equal(mobile.length, 9);
  writeFileSync(output+"report.json", JSON.stringify({results, local, qcVerified:true, mobile, errors}, null, 2));
} catch (e) {
  await page.screenshot({path:output+"failed-page.png"});
  console.error("失败环节",source,"错误摘要",errors.slice(0,4));
  throw e;
} finally {
  await browser.close();
}
