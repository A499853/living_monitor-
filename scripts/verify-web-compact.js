"use strict";
// A dense room list must remain usable in a narrow desktop window.
const assert=require("node:assert/strict"),fs=require("node:fs"),path=require("node:path");
const {chromium}=require("../.build-tools/ui-test/playwright-core/package");
const root=path.resolve(__dirname,".."),web=path.join(root,"app/livewatch/web"),out=path.join(root,"artifacts/ui-compact");
fs.mkdirSync(out,{recursive:true});
const now="2026-11-29T13:35:00+08:00";
const rooms=Array.from({length:90},(_,index)=>({
 id:"room-"+index,nickname:`主播${String(index+1).padStart(3,"0")} · 超长中文名称与long-account-name完整信息`,
 room_input:index%2?"wechat:fixture-account-with-long-identity-"+index:"https://live.douyin.com/"+(10000000+index),
 platform:index%2?"wechat":"douyin",room_status:index<60?"live":"waiting",live_status:index<60?"live":"waiting",last_confirmed_status:index<60?"live":"waiting",
 live_started_at:now,started_at_source:"fixture",monitor_enabled:true,record_enabled:index%3===0,record_status:index%3===0?"recording":"idle",duration_seconds:index%3===0?305:0,
 last_success_at:now,remark:"完整备注可从详情查看，长文本不能扩大行高或挤掉按钮。".repeat(3),
 check_state:index>=84?"recovering":index%7===0?"checking":"idle",checking:index<84&&index%7===0,timeout_retry_yield_count:index>=84?4:0,timeout_retry_remaining:index>=84?3:0
}));
const capture={phase:"running",busy:false,stage:"等待直播",progress:100,message:"正在后台捕获视频号直播，新场次会自动导入监控列表。",error:"",running:true,runtime_running:true,recovery_pending:false,imported_count:45,last_imported:{nickname:rooms[1].nickname,room_id:"room-1",at:now}};
const requests=[],errors=[],layouts=[],densityIssues=[];
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",args:["--disable-background-networking"]});
 try{
  const page=await browser.newPage({viewport:{width:620,height:900},deviceScaleFactor:1});
  page.on("pageerror",error=>errors.push(error.message));
  await page.addInitScript(()=>{window.__copied=[];window.__clipboardText="";Object.defineProperty(navigator,"clipboard",{value:{writeText:async value=>window.__copied.push(value),readText:async()=>window.__clipboardText}});});
  await page.route("**/*",route=>{
   const request=route.request(),url=new URL(request.url());requests.push({path:url.pathname,method:request.method(),body:request.postDataJSON?.()});
   const json=value=>route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(value)});
   if(url.pathname==="/api/state")return json({rooms,settings:{sound_enabled:false,status_only_mode:true},events:[],auth:{douyin_authorized:true},monitor:{},maintenance:{},ffmpeg_available:true,wechat_capture:capture});
   if(url.pathname==="/api/wechat/capture")return json({...capture,candidates:[],runtime:{running:true,recovery_pending:false}});
   if(url.pathname.startsWith("/api/room-source/"))return json({room:rooms.find(room=>room.id===url.pathname.split("/").at(-1)),streams:[]});
   if(url.pathname.startsWith("/api/"))return json({ok:true});
   const file=url.pathname==="/"?"index.html":url.pathname.slice(1);
   if(["index.html","style.css","app.js","input-actions.js","input-actions.css"].includes(file))return route.fulfill({status:200,contentType:file.endsWith(".js")?"text/javascript":file.endsWith(".css")?"text/css":"text/html",body:fs.readFileSync(path.join(web,file),"utf8").replace("__API_TOKEN__","fixture")});
   return route.abort();
  });
  await page.goto("http://127.0.0.1:58126/");await page.waitForFunction(()=>document.querySelectorAll("tr[data-room-id]").length===90);
  await page.evaluate(()=>{S.stopped=true;});
  for(const [width,height] of [[500,900],[600,1100],[620,900],[640,900],[760,900],[800,900]]){
   await page.setViewportSize({width,height});
   await page.evaluate(()=>{window.scrollTo(0,0);document.querySelector(".table-scroll").scrollTop=0;});
   const layout=await page.evaluate(()=>{
    const table=document.querySelector(".table-scroll"),bounds=table.getBoundingClientRect(),rows=[...document.querySelectorAll("tr[data-room-id]")],viewport=document.documentElement.clientWidth;
    const rowBounds=rows.map(row=>row.getBoundingClientRect());
    const controls=[...document.querySelectorAll(".topbar button,.filters button,.filters input,.filters select,.quick-add button,.quick-add textarea,.wechat-background button,tr[data-room-id] button")].filter(node=>node.getClientRects().length&&getComputedStyle(node).visibility!=="hidden");
    const outside=controls.filter(node=>{const r=node.getBoundingClientRect();return r.left<0||r.right>viewport+1;}).map(node=>node.getAttribute("aria-label")||node.id||node.textContent);
    const dy=rows.find(row=>row.dataset.roomId==="room-0"),wx=rows.find(row=>row.dataset.roomId==="room-1");
    const compactDetails=dy.querySelector(".row-more");
    return {viewport,documentWidth:document.documentElement.scrollWidth,tableWidth:table.clientWidth,tableScrollWidth:table.scrollWidth,tableTop:bounds.top,tableHeight:bounds.height,rowCount:rows.length,maxRowHeight:Math.max(...rowBounds.map(r=>r.height)),firstScreenRows:rowBounds.filter(r=>r.top>=bounds.top&&r.bottom<=Math.min(bounds.bottom,window.innerHeight)).length,outside,douyinBackground:getComputedStyle(dy).backgroundColor,wechatBackground:getComputedStyle(wx).backgroundColor,detailsVisible:Boolean(compactDetails.getClientRects().length)};
   });
   layouts.push({width,height,...layout});
   await page.screenshot({path:path.join(out,`${width}x${height}.png`)});
   fs.writeFileSync(path.join(out,"report.json"),JSON.stringify({layouts,page_errors:errors},null,2));
   assert.equal(layout.documentWidth,width,`page must fit ${width}px`);assert.ok(layout.tableScrollWidth<=layout.tableWidth+2,`table must fit ${width}px`);assert.deepEqual(layout.outside,[],`controls clipped at ${width}px`);
   assert.equal(layout.rowCount,90);assert.equal(layout.detailsVisible,true,"full information remains accessible");
   if(width<=760&&layout.maxRowHeight>100)densityIssues.push(`compact rows exceed 100px at ${width}px: ${layout.maxRowHeight}`);
   if(layout.tableTop>400)densityIssues.push(`top controls consume the monitor window at ${width}px: ${layout.tableTop}`);
   if(layout.firstScreenRows<(height>=1100?5:3))densityIssues.push(`too few complete rooms visible at ${width}x${height}: ${layout.firstScreenRows}`);
   const rgb=value=>(value.match(/[\d.]+/g)||[]).slice(0,3).map(Number),dy=rgb(layout.douyinBackground),wx=rgb(layout.wechatBackground);
   assert.notEqual(layout.douyinBackground,layout.wechatBackground,"live platform colors must differ");assert.ok(wx[1]>wx[0]&&wx[1]>wx[2],"WeChat live rows use a green background");assert.ok(dy[0]>dy[1],"Douyin live rows retain a pink background");
   const last=page.locator('tr[data-room-id="room-89"] .row-record-folder');await last.scrollIntoViewIfNeeded();await last.click();
   assert.ok(requests.some(r=>r.path==="/api/open-folder"&&r.body?.room_id==="room-89"),"last room folder remains reachable");
   await page.locator("#searchInput").fill("主播002");assert.equal(await page.locator("tr[data-room-id]").count(),1);assert.equal(await page.locator("tr[data-room-id]").getAttribute("data-room-id"),"room-1");
   await page.locator('[data-clear-input="searchInput"]').click();assert.equal(await page.locator("tr[data-room-id]").count(),90);
   await page.locator("#platformFilter").selectOption("wechat");assert.equal(await page.locator("tr[data-room-id]").count(),45);await page.locator("#platformFilter").selectOption("");
   if(await page.locator("#entryTools>summary").isVisible()){
    assert.equal(await page.locator("#entryTools").evaluate(node=>node.open),false,"narrow tools start collapsed");
    await page.locator("#entryTools>summary").click();
    const toolBounds=await page.locator(".entry-tools-menu").boundingBox();assert.ok(toolBounds.x>=0&&toolBounds.x+toolBounds.width<=width,"expanded tools fit the window");
    assert.equal(await page.locator(".entry-tools-menu button:visible").count(),4,"all existing file tools remain available");
    await page.locator('.entry-tools-menu [data-folder="video"]').click();
    assert.equal(await page.locator("#entryTools").evaluate(node=>node.open),false,"file tool action closes the popup");
    assert.ok(requests.some(r=>r.path==="/api/open-folder"&&r.body?.kind==="video"&&!r.body?.room_id),"global video directory is still reachable");
   }
  }
  await page.setViewportSize({width:620,height:900});await page.evaluate(()=>{window.scrollTo(0,0);document.querySelector(".table-scroll").scrollTop=0;});
  await page.locator("#quickRoomInput").fill("待清空");await page.locator('[data-clear-input="quickRoomInput"]').click();assert.equal(await page.locator("#quickRoomInput").inputValue(),"");
  await page.evaluate(()=>{window.__clipboardText="主播002";});await page.locator("#searchInput").click({button:"right"});
  const menu=await page.locator("#inputContextMenu").boundingBox();assert.ok(menu.x>=0&&menu.y>=0&&menu.x+menu.width<=620&&menu.y+menu.height<=900,"input menu stays in narrow viewport");
  await page.locator('[data-input-action="paste"]').click();await page.waitForFunction(()=>document.querySelectorAll("tr[data-room-id]").length===1);assert.equal(await page.locator("tr[data-room-id]").getAttribute("data-room-id"),"room-1");
  await page.locator("#searchInput").click({button:"right"});await page.locator('[data-input-action="delete"]').click();assert.equal(await page.locator("tr[data-room-id]").count(),90);
  await page.locator('tr[data-room-id="room-1"] .row-more').click();assert.ok((await page.locator(".room-detail-row").innerText()).includes(rooms[1].remark),"compact row details retain full remarks");
  assert.deepEqual(errors,[]);
  const report={layouts,density_issues:densityIssues,dense_90_room_list:true,platform_colors:true,folder_at_end_reachable:true,filter_and_clear:true,input_context_menu:true,file_tools_reachable:true,full_details_accessible:true,page_errors:errors};
  fs.writeFileSync(path.join(out,"report.json"),JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));
  assert.deepEqual(densityIssues,[],"narrow windows must retain compact rows and useful first-screen capacity");
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
