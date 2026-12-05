"use strict";
// Real browser checks use synthetic local API responses, never user rooms or WeChat.
const assert=require("node:assert/strict"),fs=require("node:fs"),path=require("node:path");
const {chromium}=require("../.build-tools/ui-test/playwright-core/package");
const root=path.resolve(__dirname,".."),web=path.join(root,"app/livewatch/web"),out=path.join(root,"artifacts/ui-responsive");
fs.mkdirSync(out,{recursive:true});
const now="2026-11-29T13:35:00+08:00";
const rooms=[
 {id:"live",nickname:"allureme秋秋今天穿什么 · 超长中文名称与long-account-name混合直播间完整信息",room_input:"wechat:fixture-account-for-responsive-layout-with-a-long-room-identity",platform:"wechat",room_status:"live",live_status:"live",last_confirmed_status:"live",live_started_at:now,started_at_source:"wechat.joinLive.startTime",monitor_enabled:true,record_enabled:true,record_status:"recording",duration_seconds:305,last_success_at:now,remark:"备注较长时完整内容仍能从详情查看，不能裁掉操作按钮",check_state:"idle"},
 {id:"waiting",nickname:"中文名称与long-account-name混合直播间",room_input:"https://live.douyin.com/123456789",platform:"douyin",room_status:"waiting",live_status:"waiting",last_confirmed_status:"waiting",monitor_enabled:true,record_enabled:false,record_status:"idle",last_success_at:now,platform_ended_at:now,check_state:"checking",checking:true},
 {id:"recovering",nickname:"状态异常恢复示例",room_input:"987654321",platform:"douyin",room_status:"live",live_status:"live",last_confirmed_status:"live",monitor_enabled:true,record_enabled:true,record_status:"recovering",last_success_at:now,check_state:"recovering",timeout_retry_yield_count:4,timeout_retry_remaining:3}
];
let capture={phase:"running",busy:false,stage:"等待直播",progress:100,message:"微信直播已捕获，新的直播场次将在后台自动导入。",error:"",running:true,runtime_running:true,recovery_pending:false,certificate_retained:false,certificate_cleanup_pending:false,auto_import:true,imported_count:3,last_imported:{nickname:rooms[0].nickname,room_id:"live",updated:false,at:now}};
const state=()=>({rooms,settings:{copy_source_quality:"below_origin_1",copy_source_protocol:"flv",monitor_identity_isolation:true,sound_enabled:false,status_only_mode:true,status_poll_interval_seconds:8},monitor:{},maintenance:{},events:[],auth:{douyin_authorized:true},ffmpeg_available:true,wechat_capture:capture});
let streams=[{quality:"origin",protocol:"flv",url:"https://media.example/origin.flv"},{quality:"ultra",protocol:"flv",url:"https://media.example/ultra.flv"},{quality:"high",protocol:"hls",url:"https://media.example/high.m3u8"}];
const requests=[],errors=[];
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",args:["--disable-background-networking"]});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:800},deviceScaleFactor:1});
  page.on("pageerror",e=>errors.push(e.message));
  await page.addInitScript(()=>{window.__copied=[];Object.defineProperty(navigator,"clipboard",{value:{writeText:async value=>{window.__copied.push(value);}}});});
  await page.route("**/*",async route=>{
   const request=route.request(),url=new URL(request.url());requests.push({path:url.pathname,method:request.method(),body:request.postDataJSON?.()});
   const json=data=>route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(data)});
   if(url.pathname==="/api/state")return json(state());
   if(url.pathname==="/api/wechat/capture")return json({...capture,bridge_api:"http://127.0.0.1:2022",candidates:[],runtime:{running:capture.runtime_running,recovery_pending:capture.recovery_pending}});
   if(url.pathname==="/api/wechat/capture/start"){capture={...capture,phase:"starting",busy:true,message:"正在准备本机捕获",progress:35};return json(capture);}
   if(url.pathname==="/api/wechat/capture/remove-certificate"){capture={...capture,phase:"stopping",busy:true,running:false,runtime_running:false,certificate_cleanup_pending:true,message:"正在移除捕获证书",progress:60};return json(capture);}
   if(url.pathname==="/api/room-source/live")return json({room:rooms[0],streams});
   if(url.pathname.startsWith("/api/"))return json({ok:true});
   const file=url.pathname==="/"?"index.html":url.pathname.slice(1);
   if(["index.html","style.css","app.js","input-actions.js","input-actions.css"].includes(file))return route.fulfill({status:200,contentType:file.endsWith(".css")?"text/css":file.endsWith(".js")?"text/javascript":"text/html",body:fs.readFileSync(path.join(web,file),"utf8").replace("__API_TOKEN__","fixture")});
   return route.abort();
  });
  await page.goto("http://127.0.0.1:58123/");await page.locator('tr[data-room-id="live"]').waitFor();
  const results=[];
  for(const width of [1920,1440,1100,900,640])for(const height of [800,500]){
   await page.setViewportSize({width,height});await page.evaluate(()=>window.scrollTo(0,0));
   const layout=await page.evaluate(()=>{
    const table=document.querySelector(".table-scroll"),row=document.querySelector('tr[data-room-id="live"]'),viewport=document.documentElement.clientWidth;
    const outside=[...document.querySelectorAll(".topbar button,.filters button,.quick-add button,.wechat-background button,tr[data-room-id] button")].filter(n=>n.getClientRects().length&&getComputedStyle(n).visibility!=="hidden").map(n=>({label:n.getAttribute("aria-label")||n.textContent,b:n.getBoundingClientRect()})).filter(x=>x.b.left < -1||x.b.right > viewport+1).map(x=>x.label);
    const name=row.querySelector(".room-name"),meta=row.querySelector(".room-meta"),nameStyle=getComputedStyle(name),metaStyle=getComputedStyle(meta);
    return {viewport,documentWidth:document.documentElement.scrollWidth,tableWidth:table.clientWidth,tableScrollWidth:table.scrollWidth,rowDisplay:getComputedStyle(row).display,roomWidth:row.querySelector(".room-cell").getBoundingClientRect().width,rowHeight:row.getBoundingClientRect().height,copyNextToPlay:row.querySelector(".play-button").nextElementSibling.classList.contains("row-copy-source"),inspectCell:row.querySelector(".row-inspect").closest("td").cellIndex,folderCell:row.querySelector(".row-record-folder").closest("td").cellIndex,nameOverflow:nameStyle.textOverflow,nameWhiteSpace:nameStyle.whiteSpace,nameTruncated:name.scrollWidth>name.clientWidth,nameTitle:name.title,metaOverflow:metaStyle.textOverflow,metaTitle:meta.title,outside};
   });
   assert.equal(layout.documentWidth,layout.viewport,`document overflows at ${width}x${height}`);
   assert.ok(layout.tableScrollWidth<=layout.tableWidth+2,`table overflows at ${width}x${height}: ${JSON.stringify(layout)}`);
   assert.deepEqual(layout.outside,[],`controls clipped at ${width}x${height}`);assert.equal(layout.copyNextToPlay,true);assert.equal(layout.inspectCell,1);assert.equal(layout.folderCell,8,"recording folder belongs next to recording status");
   assert.equal(layout.nameOverflow,"ellipsis");assert.equal(layout.nameWhiteSpace,"nowrap");assert.equal(layout.nameTruncated,true,"long names must truncate without widening rows");assert.equal(layout.nameTitle,rooms[0].nickname,"hover exposes the complete nickname");assert.equal(layout.metaOverflow,"ellipsis");assert.ok(layout.metaTitle.includes(rooms[0].room_input),"hover exposes the complete room identity");
   if(width>760)assert.ok(layout.roomWidth<=300,"room column must stay compact at every desktop width");
   assert.equal(layout.rowDisplay,width<=760?"grid":"table-row");assert.ok(layout.roomWidth>=170,"room identity must retain readable width");if(width>760)assert.ok(layout.rowHeight<=85,"table row must stay compact after hiding secondary columns");
   await page.screenshot({path:path.join(out,`${width}x${height}.png`),fullPage:true});results.push({width,height,...layout});
  }
  await page.setViewportSize({width:900,height:800});
  assert.equal(await page.locator(".drag-handle,[aria-label^='拖动排序']").count(),0,"manual ordering entry points must be removed");
  await page.locator('tr[data-room-id="live"] .row-record-folder').click();
  const folder=requests.find(r=>r.path==="/api/open-folder");assert.equal(folder.method,"POST");assert.deepEqual(folder.body,{kind:"video",room_id:"live"});
  await page.setViewportSize({width:1440,height:800});
  const initialQuickWidth=await page.locator(".quick-add").evaluate(n=>n.getBoundingClientRect().width);
  await page.locator("#wechatCaptureManage").click();await page.locator("#wechatCaptureDialog").waitFor({state:"visible"});
  await page.locator("#wechatBackgroundToggle").click();
  assert.equal(await page.locator("#wechatBackground").isVisible(),false);assert.equal(await page.locator("#wechatCaptureDialog").isVisible(),false,"collapsing captures must also hide settings");
  assert.equal(await page.locator("#wechatBackgroundToggle").getAttribute("aria-expanded"),"false");
  await page.evaluate(()=>renderWechatCaptureSummary({phase:"running",message:"隐藏时继续捕获",imported_count:4,runtime_running:true,running:true}));
  assert.equal(await page.locator("#wechatBackground").isVisible(),false,"background polling cannot expand a collapsed panel");
  await page.reload();await page.locator('tr[data-room-id="live"]').waitFor();assert.equal(await page.locator("#wechatBackground").isVisible(),false,"collapse preference survives reload");
  assert.ok(await page.locator(".quick-add").evaluate(n=>n.getBoundingClientRect().width)>initialQuickWidth,"collapse returns the summary width to the input area");
  await page.locator("#wechatCaptureBtn").click();assert.equal(await page.locator("#wechatBackground").isVisible(),true,"opening capture settings expands the summary");assert.equal(await page.locator("#wechatCaptureDialog").isVisible(),true);
  await page.locator("[data-capture-close]").first().click();
  await page.setViewportSize({width:900,height:800});
  await page.locator('tr[data-room-id="live"] .row-more').click();
  assert.ok((await page.locator(".room-detail-row").innerText()).includes(rooms[0].remark));
  await page.evaluate(()=>{S.sourceSelectionExplicit=true;S.streams=[{quality:"low",protocol:"hls",url:"wrong-preview-selection"}];document.getElementById("sourceQuality").value="low";document.getElementById("sourceProtocol").value="hls";});
  await page.locator('tr[data-room-id="live"] .row-copy-source').click();
  await page.waitForFunction(()=>window.__copied.length===1);assert.deepEqual(await page.evaluate(()=>window.__copied),["https://media.example/ultra.flv"]);
  assert.equal(await page.locator("dialog[open]").count(),0,"copy must not open a chooser");
  streams=streams.filter(stream=>stream.protocol==="hls");await page.locator('tr[data-room-id="live"] .row-copy-source').click();
  await page.getByText("平台未提供默认 FLV 格式，未复制其他格式；可在监控设置中更改复制格式。",{exact:true}).waitFor();
  assert.equal((await page.evaluate(()=>window.__copied)).length,1,"missing default FLV must not silently copy HLS");
  await page.locator('tr[data-room-id="live"] .row-inspect').click();assert.ok(requests.some(r=>r.path==="/api/refresh"&&r.body.ids?.[0]==="live"));
  await page.locator("#searchInput").focus();
  capture={...capture,phase:"starting",busy:true,progress:40,message:"正在启动"};await page.evaluate(data=>renderWechatCaptureSummary(data),capture);
  assert.equal(await page.locator("#searchInput").evaluate(n=>n===document.activeElement),true,"background progress must not steal focus");assert.equal(await page.locator("dialog[open]").count(),0);
  capture={...capture,phase:"running",busy:false,imported_count:4,last_imported:{nickname:"新的直播",room_id:"another",updated:false,at:now}};await page.evaluate(data=>renderWechatCaptureSummary(data),capture);
  assert.equal(await page.locator("#searchInput").evaluate(n=>n===document.activeElement),true,"automatic import must not steal focus");assert.match(await page.locator("#wechatLastImported").innerText(),/新的直播/);
  capture={...capture,phase:"idle",busy:false,running:false,runtime_running:false,imported_count:0,last_imported:null};
  await page.evaluate(data=>renderWechatCaptureSummary(data),capture);await page.locator("#wechatCaptureManage").click();
  assert.equal(await page.locator("dialog[open]").count(),0,"capture settings are inline, not modal");assert.equal(await page.locator("#wechatCaptureStart").isDisabled(),true);
  const remove=page.locator("#wechatCertificateRemove");
  assert.equal(await remove.isDisabled(),true,"no saved certificate or cleanup means nothing to remove");
  capture={...capture,certificate_retained:true};await page.evaluate(data=>renderWechatCaptureSummary(data),capture);
  assert.equal(await remove.isDisabled(),false,"saved certificate must be removable without starting capture");assert.match(await page.locator("#wechatCertificateStatus").innerText(),/已保存/);
  await remove.click();await page.waitForFunction(()=>wechatCapture.serverBusy&&!wechatCapture.busy);
  const removals=()=>requests.filter(r=>r.path==="/api/wechat/capture/remove-certificate");
  assert.equal(removals().length,1);assert.equal(removals()[0].method,"POST");assert.deepEqual(removals()[0].body,{});
  assert.equal(await remove.isDisabled(),true,"certificate wait must disable another removal");assert.equal(await page.locator("#wechatCaptureStart").isDisabled(),true);
  await page.evaluate(()=>changeWechatCapture("remove-certificate"));assert.equal(removals().length,1,"busy lifecycle action must not reenter");
  capture={...capture,phase:"error",busy:false,error:"证书移除待确认",certificate_cleanup_pending:true};await page.evaluate(data=>renderWechatCaptureSummary(data),capture);
  assert.equal(await remove.isDisabled(),false,"cancelled Windows confirmation must allow retry");assert.match(await page.locator("#wechatCertificateStatus").innerText(),/仍待移除/);
  capture={...capture,phase:"idle",busy:false,error:"",certificate_retained:false,certificate_cleanup_pending:false};await page.evaluate(data=>renderWechatCaptureSummary(data),capture);
  assert.equal(await remove.isDisabled(),true,"completed removal must clear enabled state");
  capture={...capture,certificate_cleanup_pending:true};await page.evaluate(data=>renderWechatCaptureSummary(data),capture);
  assert.equal(await remove.isDisabled(),false,"pending cleanup must remain retryable even without reusable metadata");
  capture={...capture,certificate_cleanup_pending:false};await page.evaluate(data=>renderWechatCaptureSummary(data),capture);
  await page.locator("#wechatCaptureConsent").check();await page.locator("#wechatCaptureStart").click();
  const start=requests.find(r=>r.path==="/api/wechat/capture/start");assert.equal(start.body.managed,true);assert.equal(start.body.auto_import,true);assert.equal(start.body.consent,true);assert.equal(await page.locator("#wechatCaptureStart").isDisabled(),true,"server busy state must survive the quick API response");
  await page.setViewportSize({width:640,height:500});
  const panelBounds=await page.locator("#wechatCaptureDialog").evaluate(panel=>{const viewport=document.documentElement.clientWidth;return [...panel.querySelectorAll("button,input,progress")].filter(n=>n.getClientRects().length).filter(n=>{const b=n.getBoundingClientRect();return b.left<0||b.right>viewport;}).map(n=>n.id||n.textContent);});assert.deepEqual(panelBounds,[],"expanded capture controls must fit a small window");
  await page.screenshot({path:path.join(out,"capture-settings-640x500.png"),fullPage:true});
  assert.deepEqual(errors,[]);assert.equal(requests.some(r=>r.path==="/api/rooms/order"),false,"front-end interactions must not send manual reordering requests");
  const report={layouts:results,room_identity_ellipsis_and_full_hover:true,recording_folder_request:true,manual_ordering_removed:true,capture_collapse_persisted:true,default_copy_independent_of_preview:true,missing_protocol_never_changes_copy_format:true,inline_capture_without_focus_changes:true,async_capture_controls:true,certificate_removal_controls:true,hidden_details_accessible:true,page_errors:errors};
  fs.writeFileSync(path.join(out,"report.json"),JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
