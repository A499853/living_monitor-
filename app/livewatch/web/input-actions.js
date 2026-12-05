"use strict";
// Keep text editing independent from the live-source actions on table rows.
(() => {
 const targets=["quickRoomInput","searchInput","roomInput"].map(id=>document.getElementById(id)).filter(Boolean);
 const menu=document.createElement("div");
 menu.id="inputContextMenu";
 menu.className="context-menu input-context-menu hidden";
 menu.setAttribute("role","menu");
 menu.setAttribute("aria-label","输入框操作");
 menu.setAttribute("popover","manual");
 document.body.append(menu);
 let context=null,requestCounter=0;
 const pendingReads=new Map();
 const native=window.chrome?.webview;

 function closeMenu(restoreFocus=false){
  const previous=context;
  context=null;
  hideOverlay(menu);
  if(restoreFocus&&canEdit(previous))restoreSelection(previous);
 }
 function canEdit(state){
  return Boolean(state?.input.isConnected&&!state.input.disabled&&!state.input.readOnly&&(!state.input.closest("dialog")||state.input.closest("dialog").open));
 }
 function restoreSelection(state){
  state.input.focus({preventScroll:true});
  state.input.setSelectionRange(state.start,state.end,state.direction);
 }
 function selectionOf(input){
  return {input,value:input.value,start:input.selectionStart??0,end:input.selectionEnd??0,direction:input.selectionDirection||"none"};
 }
 function notifyInput(input,type,data=null){
  input.dispatchEvent(new InputEvent("input",{bubbles:true,inputType:type,data}));
 }
 function replaceSelection(state,text,clearIfEmpty=false){
  if(!canEdit(state))return;
  if(state.input.value!==state.value){toast("输入内容已变化，请重新操作。","info");return;}
  const limit=state.input.maxLength;
  if(text&&limit>=0&&state.value.length-(state.end-state.start)+text.length>limit){
   toast(`粘贴内容超过输入框 ${limit} 字符上限，请减少内容后重试。`,"info");
   return;
  }
  restoreSelection(state);
  const clearAll=clearIfEmpty&&state.start===state.end;
  state.input.setRangeText(text,clearAll?0:state.start,clearAll?state.value.length:state.end,"end");
  notifyInput(state.input,text?"insertFromPaste":"deleteContentBackward",text||null);
 }
 function readClipboard(){
  if(!native){
   if(!navigator.clipboard?.readText)return Promise.reject(new Error("当前浏览器不支持读取剪贴板，请按 Ctrl+V 粘贴。"));
   return navigator.clipboard.readText();
  }
  return new Promise((resolve,reject)=>{
   const id="input-paste-"+(++requestCounter),timer=setTimeout(()=>{pendingReads.delete(id);reject(new Error("无法读取剪贴板，请按 Ctrl+V 粘贴；更新桌面版后重启可使用右键粘贴。"));},2500);
   pendingReads.set(id,{resolve,reject,timer});
   native.postMessage({action:"clipboard-read",request_id:id});
  });
 }
 native?.addEventListener("message",event=>{
  const data=event.data;
  if(data?.event!=="clipboard-read-result")return;
  const pending=pendingReads.get(data.request_id);
  if(!pending)return;
  clearTimeout(pending.timer);
  pendingReads.delete(data.request_id);
  if(data.error)pending.reject(new Error(data.error));
  else pending.resolve(typeof data.text==="string"?data.text:"");
 });
 async function act(action){
  const state=context;
  closeMenu();
  if(!canEdit(state))return;
  restoreSelection(state);
  if(action==="copy"){
   const text=state.start===state.end?state.value:state.value.slice(state.start,state.end);
   if(native&&text.length>=65536){toast("选中内容过长，请分批复制（每次少于 65,536 字符）。","info");return;}
   if(text)await copyText(text);
  }else if(action==="delete")replaceSelection(state,"",true);
  else if(action==="paste"){
   try{
    const text=await readClipboard();
    if(text)replaceSelection(state,text);
   }catch(error){toast(error.message?.includes("Ctrl+V")?error.message:"无法读取剪贴板，请按 Ctrl+V 粘贴。","error");}
  }
 }
 for(const [action,label] of [["copy","复制"],["paste","粘贴"],["delete","删除"]]){
  const button=document.createElement("button");
  button.type="button";
  button.dataset.inputAction=action;
  button.setAttribute("role","menuitem");
  button.textContent=label;
  button.addEventListener("click",()=>act(action));
  menu.append(button);
 }
 function openMenu(event,input){
  event.preventDefault();
  event.stopPropagation();
  hideSourceContext();
  closeMenu();
  if(input.disabled||input.readOnly)return;
  context=selectionOf(input);
  for(const button of menu.querySelectorAll("button"))button.disabled=button.dataset.inputAction!=="paste"&&!input.value;
  showOverlay(menu,input.closest("dialog[open]")||document.body);
  const anchor=input.getBoundingClientRect(),bounds=menu.getBoundingClientRect(),x=event.clientX||anchor.left+16,y=event.clientY||anchor.bottom;
  menu.style.left=Math.max(8,Math.min(x,window.innerWidth-bounds.width-8))+"px";
  menu.style.top=Math.max(8,Math.min(y,window.innerHeight-bounds.height-8))+"px";
  menu.querySelector("button:not(:disabled)")?.focus({preventScroll:true});
 }
 for(const input of targets){
  input.addEventListener("contextmenu",event=>openMenu(event,input));
  input.addEventListener("keydown",event=>{
   if(event.key==="ContextMenu"||(event.shiftKey&&event.key==="F10"))openMenu(event,input);
  });
 }
 for(const button of document.querySelectorAll("[data-clear-input]")){
  button.addEventListener("click",()=>{
   const input=document.getElementById(button.dataset.clearInput);
   if(!targets.includes(input)||input.disabled||input.readOnly)return;
   closeMenu();
   input.value="";
   input.focus({preventScroll:true});
   notifyInput(input,"deleteContentBackward");
  });
 }
 menu.addEventListener("keydown",event=>{
  if(event.key==="Escape"||event.key==="Tab"){
   if(event.key==="Escape"){event.preventDefault();event.stopPropagation();}
   closeMenu(true);
   return;
  }
  if(!["ArrowDown","ArrowUp","Home","End"].includes(event.key))return;
  event.preventDefault();
  const items=[...menu.querySelectorAll("button:not(:disabled)")],index=items.indexOf(document.activeElement);
  items[event.key==="Home"?0:event.key==="End"?items.length-1:(index+(event.key==="ArrowUp"?-1:1)+items.length)%items.length]?.focus({preventScroll:true});
 });
 document.addEventListener("pointerdown",event=>{if(!menu.contains(event.target))closeMenu();});
 document.addEventListener("contextmenu",event=>{if(!targets.includes(event.target))closeMenu();});
 document.addEventListener("scroll",event=>{if(!menu.contains(event.target))closeMenu();},true);
 window.addEventListener("resize",()=>closeMenu());
 for(const dialog of document.querySelectorAll("dialog"))dialog.addEventListener("close",()=>closeMenu());
})();
