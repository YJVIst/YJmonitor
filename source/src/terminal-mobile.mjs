// Choose the workspace on entry. Rotating a phone or opening its IME must not recreate a PTY.
export function prefersMobileTerminal({reportedMobile,agent='',touchPoints=0,coarse=false,shortSide=Infinity}){
 if(reportedMobile||/Android|iPhone|iPad|iPod|Windows Phone/i.test(agent))return true;
 if(touchPoints>1&&/Macintosh/i.test(agent))return true; // iPadOS desktop browsing
 return touchPoints>0&&coarse&&shortSide<=820&&!/Windows NT/i.test(agent);
}
export function mobileTerminalDevice(){
 return prefersMobileTerminal({reportedMobile:navigator.userAgentData?.mobile,agent:navigator.userAgent,
  touchPoints:navigator.maxTouchPoints,coarse:matchMedia('(pointer:coarse)').matches,
  shortSide:Math.min(screen.width,screen.height)});
}

function button(label,text,action){
 const el=document.createElement('button');
 el.type='button';el.setAttribute('aria-label',label);el.textContent=text;
 el.addEventListener('click',action);
 return el;
}

// Keep the shared terminal and command list. The phone does not mount the desktop tools.
export function createMobileTerminal({root,dialog,getTerm,close,loadCommands,fit,resetKeys}){
 const shell=root.querySelector('.terminal-shell');
 const pane=shell.querySelector('#terminal-panel'),commands=shell.querySelector('#terminal-command-pane');
 const state=shell.querySelector('#terminal-state'),hint=shell.querySelector('#terminal-footer-state');
 commands.removeAttribute('aria-labelledby');commands.setAttribute('aria-label','常用命令');
 const header=document.createElement('header');header.className='ssh-mobile-header';
 const title=document.createElement('strong'),status=document.createElement('small');
 status.setAttribute('aria-hidden','true');
 const menu=document.createElement('div');menu.className='ssh-mobile-menu';menu.hidden=true;
 menu.setAttribute('role','group');menu.setAttribute('aria-label','SSH 菜单');
 let name='',lastState='正在连接';
 function sessions(show){
  dialog.classList.toggle('mobile-sessions-open',show);
  connection.setAttribute('aria-expanded',String(show));
  if(!show){
   dialog.querySelector('.ssh-server-picker').hidden=true;
   dialog.querySelector('.ssh-add-session').setAttribute('aria-expanded','false');
  }
 }
 function tools(show){menu.hidden=!show;more.setAttribute('aria-expanded',String(show));}
 function terminal(){
  tools(false);commands.hidden=true;pane.hidden=false;keyboard.hidden=false;more.hidden=false;
  title.textContent=name;status.textContent=lastState;back.setAttribute('aria-label','关闭当前 SSH 会话');
  requestAnimationFrame(fit);
 }
 function showCommands(){
  tools(false);sessions(false);resetKeys();getTerm()?.blur();pane.hidden=true;
  commands.hidden=false;keyboard.hidden=true;more.hidden=true;
  title.textContent='常用命令';status.textContent=name;back.setAttribute('aria-label','返回终端');
  back.focus();loadCommands();
 }
 function goBack(){
  if(!menu.hidden){tools(false);more.focus();return true;}
  if(dialog.classList.contains('mobile-sessions-open')){sessions(false);connection.focus();return true;}
  if(!commands.hidden){terminal();more.focus();return true;}
  return false;
 }
 const back=button('关闭当前 SSH 会话','‹',()=>{if(!goBack())close();});
 back.className='ssh-mobile-back';
 const connection=button('切换 SSH 会话','',()=>{
  getTerm()?.blur();tools(false);sessions(!dialog.classList.contains('mobile-sessions-open'));
 });
 connection.className='ssh-mobile-connection';connection.append(title,status);
 connection.setAttribute('aria-expanded','false');
 const keyboard=button('显示或收起键盘','⌨',()=>{
  const term=getTerm();if(!term||term.options.disableStdin)return;
  if(document.activeElement===term.textarea)term.blur();else term.focus();
 });
 keyboard.className='ssh-mobile-keyboard';keyboard.disabled=true;
 keyboard.addEventListener('pointerdown',e=>e.preventDefault());
 const more=button('SSH 菜单','⋮',()=>{
  getTerm()?.blur();sessions(false);tools(menu.hidden);if(!menu.hidden)menu.firstElementChild.focus();
 });
 more.className='ssh-mobile-more';more.setAttribute('aria-expanded','false');
 menu.append(button('常用命令','常用命令',showCommands));
 root.addEventListener('pointerdown',e=>{
  if(!menu.hidden&&!menu.contains(e.target)&&!more.contains(e.target))tools(false);
  if(dialog.classList.contains('mobile-sessions-open')&&!connection.contains(e.target))sessions(false);
 });
 header.append(back,connection,keyboard,more);
 shell.replaceChildren(header,menu,state,pane,commands,hint);
 return {
  setName(value){name=value;title.textContent=name;connection.setAttribute('aria-label','切换 SSH 会话，'+name);},
  update(connected,value){
   lastState=value;if(commands.hidden)status.textContent=value;
   status.classList.toggle('connected',connected);
   keyboard.disabled=!connected||!!getTerm()?.options.disableStdin;
  },
  terminal,back:goBack,reset(){tools(false);sessions(false);}
 };
}
