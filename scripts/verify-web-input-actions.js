"use strict";
// Exercise selection editing and the desktop bridge without reading the user's clipboard.
const assert=require("node:assert/strict"),fs=require("node:fs"),path=require("node:path");
const {chromium}=require("../.build-tools/ui-test/playwright-core/package");
const root=path.resolve(__dirname,".."),web=path.join(root,"app/livewatch/web");
const rooms=[{id:"alpha",nickname:"Alpha主播",room_input:"12345",platform:"douyin",monitor_enabled:true,room_status:"waiting",live_status:"waiting",record_status:"idle"},{id:"beta",nickname:"Beta主播",room_input:"67890",platform:"douyin",monitor_enabled:true,room_status:"waiting",live_status:"waiting",record_status:"idle"}];
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",args:["--disable-background-networking"]});
 const errors=[];
 try{
  const page=await browser.newPage({viewport:{width:1000,height:720}});
  page.on("pageerror",error=>errors.push(error.message));
  await page.addInitScript(()=>{
   window.__copied=[];window.__clipboardText="";
   Object.defineProperty(navigator,"clipboard",{value:{writeText:async value=>window.__copied.push(value),readText:async()=>{if(window.__readReject)throw new Error("Permission denied");return window.__clipboardText;}}});
  });
  async function routePage(target){
   await target.route("**/*",route=>{
    const url=new URL(route.request().url());
    if(url.pathname.startsWith("/api/"))return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify({rooms,settings:{sound_enabled:false},events:[],auth:{douyin_authorized:true},monitor:{},maintenance:{},ffmpeg_available:true})});
    const file=url.pathname==="/"?"index.html":url.pathname.slice(1);
    if(["index.html","style.css","app.js","input-actions.js","input-actions.css"].includes(file))return route.fulfill({status:200,contentType:file.endsWith(".js")?"text/javascript":file.endsWith(".css")?"text/css":"text/html",body:fs.readFileSync(path.join(web,file),"utf8").replace("__API_TOKEN__","fixture")});
    return route.abort();
   });
   await target.goto("http://127.0.0.1:58125/");
   await target.waitForFunction(()=>document.getElementById("inputContextMenu"));
   await target.evaluate(()=>{S.stopped=true;});
  }
  await routePage(page);
  async function menuFor(id,start,end){
   const input=page.locator("#"+id);
   await input.focus();
   await input.evaluate((node,range)=>node.setSelectionRange(...range),[start,end]);
   await page.keyboard.press("Shift+F10");
   assert.equal(await page.locator("#inputContextMenu").isVisible(),true);
  }
  const action=name=>page.locator(`[data-input-action="${name}"]`).click();
  for(const id of ["quickRoomInput","searchInput","roomInput"]){
   if(id==="roomInput")await page.locator("#addBtn").click();
   const input=page.locator("#"+id);
   await input.fill("AA选中内容ZZ");
   await input.focus();await input.evaluate(node=>node.setSelectionRange(2,6));
   const position=await input.evaluate(node=>{
    const style=getComputedStyle(node),canvas=document.createElement("canvas"),ctx=canvas.getContext("2d");
    ctx.font=style.font;
    return {x:parseFloat(style.paddingLeft)+ctx.measureText("AA选中").width,y:parseFloat(style.paddingTop)+parseFloat(style.fontSize)/2+2};
   });
   await input.click({button:"right",position});await action("copy");
   assert.equal((await page.evaluate(()=>window.__copied)).at(-1),"选中内容",id+" copies selection");
   await page.evaluate(()=>{window.__clipboardText="粘贴文字";});
   await menuFor(id,2,6);await action("paste");
   await page.waitForFunction(id=>document.getElementById(id).value==="AA粘贴文字ZZ",id);
   await menuFor(id,2,6);await action("delete");
   assert.equal(await input.inputValue(),"AAZZ",id+" deletes selection only");
   await menuFor(id,2,2);await action("delete");
   assert.equal(await input.inputValue(),"",id+" deletes all without selection");
   await input.fill("待清空");await page.locator(`[data-clear-input="${id}"]`).click();
   assert.equal(await input.inputValue(),"",id+" clear button");
   assert.equal(await input.evaluate(node=>document.activeElement===node),true,id+" focus after clear");
   await input.fill("保留选区");await menuFor(id,1,3);await page.keyboard.press("Escape");
   assert.equal(await page.locator("#inputContextMenu").isVisible(),false);
   assert.deepEqual(await input.evaluate(node=>[node.selectionStart,node.selectionEnd,document.activeElement===node]),[1,3,true]);
   if(id==="roomInput"){
    await input.fill("AAZZ");await page.evaluate(()=>{window.__clipboardText="新".repeat(2045);});
    await menuFor(id,2,2);await action("paste");
    assert.equal(await input.inputValue(),"AAZZ","oversized paste preserves existing text");
    await page.evaluate(()=>{window.__clipboardText="新".repeat(2044);});
    await menuFor(id,2,2);await action("paste");
    await page.waitForFunction(()=>document.getElementById("roomInput").value.length===2048);
    assert.ok((await input.inputValue()).startsWith("AA")&&(await input.inputValue()).endsWith("ZZ"),"paste preserves text outside selection");
    await input.click({button:"right"});
    assert.equal(await page.locator("#inputContextMenu").evaluate(node=>node.closest("dialog").id),"roomDialog","menu lives in open modal");
    await page.keyboard.press("Escape");await page.locator('#roomDialog [data-close="roomDialog"]').first().click();
   }
  }
  await page.locator("#searchInput").fill("Alpha");assert.equal(await page.locator("tr[data-room-id]").count(),1);
  await page.locator('[data-clear-input="searchInput"]').click();assert.equal(await page.locator("tr[data-room-id]").count(),2);
  await page.evaluate(()=>{window.__clipboardText="Beta";});await menuFor("searchInput",0,0);await action("paste");
  await page.waitForFunction(()=>document.querySelectorAll("tr[data-room-id]").length===1);
  assert.equal(await page.locator("tr[data-room-id]").getAttribute("data-room-id"),"beta","paste triggers filtering");
  await menuFor("searchInput",0,4);await action("delete");assert.equal(await page.locator("tr[data-room-id]").count(),2,"delete triggers filtering");
  await page.locator("#quickRoomInput").fill("不应改变");await page.evaluate(()=>{window.__readReject=true;});
  await menuFor("quickRoomInput",0,4);await action("paste");assert.equal(await page.locator("#quickRoomInput").inputValue(),"不应改变");
  await page.getByText("无法读取剪贴板，请按 Ctrl+V 粘贴。",{exact:true}).waitFor();
  await page.setViewportSize({width:640,height:480});await page.locator("#quickRoomInput").click({button:"right"});
  const bounds=await page.locator("#inputContextMenu").boundingBox();assert.ok(bounds.x>=0&&bounds.y>=0&&bounds.x+bounds.width<=640&&bounds.y+bounds.height<=480,"menu stays in viewport");

  const nativePage=await browser.newPage({viewport:{width:1000,height:720}});
  nativePage.on("pageerror",error=>errors.push(error.message));
  await nativePage.addInitScript(()=>{
   window.__messages=[];const listeners=[];
   window.chrome=window.chrome||{};
   window.chrome.webview={addEventListener:(type,handler)=>listeners.push(handler),postMessage:message=>{
    window.__messages.push(message);
    if(message.action==="clipboard-read")setTimeout(()=>listeners.forEach(handler=>handler({data:{event:"clipboard-read-result",request_id:message.request_id,text:"原生剪贴板文字"}})),0);
   }};
  });
  await routePage(nativePage);await nativePage.locator("#quickRoomInput").fill("AAZZ");
  await nativePage.locator("#quickRoomInput").evaluate(node=>node.setSelectionRange(2,2));await nativePage.keyboard.press("Shift+F10");
  await nativePage.locator('[data-input-action="paste"]').click();await nativePage.waitForFunction(()=>document.getElementById("quickRoomInput").value==="AA原生剪贴板文字ZZ");
  assert.equal((await nativePage.evaluate(()=>window.__messages.filter(message=>message.action==="clipboard-read"))).length,1);
  await nativePage.locator("#quickRoomInput").fill("长".repeat(65536));
  await nativePage.keyboard.press("Shift+F10");await nativePage.locator('[data-input-action="copy"]').click();
  await nativePage.getByText("选中内容过长，请分批复制（每次少于 65,536 字符）。",{exact:true}).waitFor();
  assert.equal((await nativePage.evaluate(()=>window.__messages.filter(message=>message.action==="copy"))).length,0,"oversized native copy must not silently fail");
  assert.deepEqual(errors,[]);console.log("PASS: text selection copy/paste/delete, all clear buttons, live search, modal and keyboard menus, clipboard failure and desktop bridge.");
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
