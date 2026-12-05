"use strict";
// Exercise every modal with synthetic data and real Chromium layout at 640 × 480.
const assert=require("node:assert/strict"),fs=require("node:fs"),path=require("node:path");
const {chromium}=require("../.build-tools/ui-test/playwright-core/package");
const root=path.resolve(__dirname,".."),web=path.join(root,"app/livewatch/web"),out=path.join(root,"artifacts/ui-dialogs");
fs.mkdirSync(out,{recursive:true});
const errors=[];
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",args:["--disable-background-networking"]});
 try{
  const page=await browser.newPage({viewport:{width:640,height:480},deviceScaleFactor:1});
  page.on("pageerror",e=>errors.push(e.message));
  await page.route("**/*",async route=>{
   const url=new URL(route.request().url());
   if(url.pathname.startsWith("/api/"))return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({rooms:[],settings:{sound_enabled:false},events:[],auth:{douyin_authorized:true},monitor:{},maintenance:{},ffmpeg_available:true})});
   const file=url.pathname==="/"?"index.html":url.pathname.slice(1);
   if(["index.html","style.css","app.js","input-actions.js","input-actions.css"].includes(file))return route.fulfill({status:200,contentType:file.endsWith(".css")?"text/css":file.endsWith(".js")?"text/javascript":"text/html",body:fs.readFileSync(path.join(web,file),"utf8").replace("__API_TOKEN__","fixture")});
   return route.abort();
  });
  await page.goto("http://127.0.0.1:58124/");await page.waitForFunction(()=>typeof settings==="function");
  await page.evaluate(()=>{
   S.stopped=true;
   document.querySelector("#recordOptionsName").textContent="较长的直播间名称，自动录制设置仍应完整可操作。".repeat(3);
   document.querySelector("#sourceName").textContent="中文名称与long-account-name混合的直播间";
   document.querySelector("#sourcePlatform").textContent="微信视频号 · 媒体活跃";
   document.querySelector("#roomStatusName").textContent="直播间状态与媒体连接详情";
   document.querySelector("#roomStatusMessage").textContent="微信页面已关闭；本场音视频仍在传输，继续监控录制。";
   document.querySelector("#roomStatusMeta").textContent=("最近成功检查：2026/11/29 13:35:00\n").repeat(10);
   document.querySelector("#roomStatusRaw").textContent=("连接恢复中，后台继续检查。".repeat(20)+"\n").repeat(10);
   document.querySelector("#confirmTitle").textContent="确认批量操作";
   document.querySelector("#confirmMessage").textContent="本次操作涉及多个直播间。\n".repeat(30);
   document.querySelector("#batchResultList").textContent="批量处理结果与错误说明。\n".repeat(100);
   document.querySelectorAll("dialog details").forEach(n=>n.open=true);
  });
  const ids=await page.locator("dialog").evaluateAll(nodes=>nodes.map(n=>n.id)),results=[];
  assert.equal(ids.length,11,"every existing modal must be included");
  for(const id of ids){
   await page.evaluate(id=>{const d=document.getElementById(id);d.showModal();if(id==="playerDialog")fitPlayer();},id);
   const layout=await page.locator("#"+id).evaluate(dialog=>{
    const rect=n=>{const r=n.getBoundingClientRect();return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height};};
    const bounds=rect(dialog),body=dialog.querySelector(".dialog-body"),foot=dialog.querySelector(".dialog-foot,.player-footer"),head=dialog.querySelector(".dialog-head");
    return {bounds,head:rect(head),foot:rect(foot),clientWidth:dialog.clientWidth,scrollWidth:dialog.scrollWidth,body:body?{height:body.clientHeight,scrollHeight:body.scrollHeight,overflow:getComputedStyle(body).overflowY}:null};
   });
   assert.ok(layout.bounds.left>=0&&layout.bounds.right<=640&&layout.bounds.top>=0&&layout.bounds.bottom<=480,`${id} outside viewport: ${JSON.stringify(layout)}`);
   assert.ok(layout.scrollWidth<=layout.clientWidth+1,`${id} horizontal overflow: ${JSON.stringify(layout)}`);
   assert.ok(layout.head.top>=layout.bounds.top&&layout.foot.bottom<=layout.bounds.bottom,`${id} header/footer clipped: ${JSON.stringify(layout)}`);
   if(layout.body&&layout.body.scrollHeight>layout.body.height+1){
    assert.match(layout.body.overflow,/auto|scroll/,`${id} needs a scrollable body`);
    assert.ok(await page.locator("#"+id+" .dialog-body").evaluate(body=>{body.scrollTop=body.scrollHeight;return body.scrollTop>0&&Math.abs(body.scrollHeight-body.clientHeight-body.scrollTop)<=1;}),`${id} cannot reach content end`);
   }
   // Every content control must be reachable by scrolling, with no horizontal clipping.
   for(const control of await page.locator("#"+id+" button,#"+id+" input,#"+id+" select,#"+id+" textarea").all()){
    if(!await control.isVisible())continue;
    await control.scrollIntoViewIfNeeded();
    const b=await control.boundingBox();
    assert.ok(b.x>=layout.bounds.left&&b.x+b.width<=layout.bounds.right+1&&b.y>=layout.bounds.top&&b.y+b.height<=layout.bounds.bottom+1,`${id} control not fully reachable: ${await control.getAttribute("id")}`);
   }
   await page.locator("#"+id).evaluate(dialog=>{const body=dialog.querySelector(".dialog-body");if(body)body.scrollTop=0;});
   await page.screenshot({path:path.join(out,id+"-640x480.png")});
   results.push({id,...layout});await page.locator("#"+id).evaluate(d=>d.close());
  }
  assert.deepEqual(errors,[]);const report={viewport:{width:640,height:480},dialogs:results,page_errors:errors};
  fs.writeFileSync(path.join(out,"report.json"),JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
