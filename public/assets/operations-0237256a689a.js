import {updateNotice} from "/assets/version-status-005a4f2e5674.js";
import {createAgentMaintenance} from "/assets/agent-maintenance-27c1a102acdd.js";
import {renderOffsite} from "/assets/offsite-a40ce560bd22.js";

export function createOperations({el,api,toast,field,button,heading,getRecords,getAuth,refresh}){
 const apiRoot='/api/admin/ops/';
 const bytes=n=>{n=Number(n)||0;for(const u of ['B','KiB','MiB','GiB','TiB','PiB']){if(n<1024||u==='PiB')return n.toFixed(n<10?2:1)+' '+u;n/=1024;}};
 const date=n=>n?new Date(n*1000).toLocaleString('zh-CN',{hour12:false}):'—';
 const section=(panel,title,note='')=>{const box=el('section','glass admin-box');box.append(heading(title,note));panel.append(box);return box;};
 const saveFile=(name,data,type='application/json')=>{const url=URL.createObjectURL(new Blob([typeof data==='string'?data:JSON.stringify(data,null,2)],{type})),a=el('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
 const run=(b,fn)=>async()=>{b.disabled=true;try{await fn();}catch(e){toast(e.message,true);}finally{b.disabled=false;}};
 const action=(label,fn,cls='secondary-button')=>{const b=button(label,cls,()=>{});b.onclick=run(b,fn);return b;};
 function select(label,name,values,current){const wrap=el('label','form-field',label),input=el('select');input.name=name;for(const [value,text]of values)input.append(new Option(text,value));input.value=String(current??values[0]?.[0]??"");wrap.append(input);return [wrap,input];}
 let authenticating=null;
 function reauth(){
  if(authenticating)return authenticating;
  authenticating=new Promise((resolve,reject)=>{
   const d=el('dialog','node-dialog ops-dialog'),body=el('div','dialog-inner'),form=el('form','settings-form');
   const [pw,p]=field('当前管理员密码','password','reauthPassword','');p.required=true;p.autocomplete='current-password';
   const [code,c]=field('动态码或未使用的恢复码','text','reauthCode','');c.pattern='[0-9]{6}|[a-fA-F0-9-]{32,35}';c.maxLength=35;c.inputMode='text';c.required=!!getAuth().mfaEnabled;code.hidden=!c.required;
   const err=el('p','form-error'),save=el('button','primary-button','验证身份');save.type='submit';
   let accepted=false;
   form.append(pw,code,err,save,button('取消','secondary-button',()=>d.close()));
   body.append(el('h2','','验证管理身份'),el('p','form-subtitle','验证后 5 分钟内可执行敏感操作。'),form);d.append(body);document.body.append(d);
   d.addEventListener('close',()=>{p.value='';c.value='';d.remove();authenticating=null;if(!accepted)reject(Error('已取消身份验证'));});
   form.addEventListener('submit',async e=>{e.preventDefault();save.disabled=true;try{await api('/api/admin/reauth','POST',{password:p.value,code:c.value});accepted=true;d.close();resolve();}catch(e){err.textContent=e.message;p.value='';}finally{save.disabled=false;}});
   d.showModal();p.focus();
  });return authenticating;
 }
 function showRecovery(codes){
  if(!codes?.length)return;
  const d=el('dialog','node-dialog ops-dialog'),body=el('div','dialog-inner'),list=el('pre','recovery-codes',codes.join('\n'));
  body.append(el('h2','','保存备用恢复码'),el('p','form-subtitle','每条只能使用一次。重新生成后，旧恢复码立即失效。'),list,
   action('下载恢复码',()=>saveFile('yuji-recovery-codes.txt',codes.join('\n')+'\n','text/plain')),
   button('已妥善保存','primary-button',()=>d.close()));
  d.append(body);document.body.append(d);d.addEventListener('close',()=>{list.textContent='';codes.length=0;d.remove();});d.showModal();
 }
 async function sessions(panel){
  const box=section(panel,'登录设备','可撤销设备会话，并关闭其终端与文件连接。');
  const list=el('div','audit-list');box.append(list);
  const draw=async()=>{const data=await api(apiRoot+'sessions');if(!box.isConnected)return;list.replaceChildren();
   for(const s of data.sessions){const row=el('div','ops-session'),info=el('div');info.append(el('strong','',s.current?'当前设备':s.source||'来源未记录'),el('p','',s.source||'—'),el('small','',s.device||'设备未记录'),el('p','form-footnote','登录 '+date(s.created)+' · 最近活动 '+date(s.seen)+' · 终端 '+s.terminals));row.append(info,action('退出此设备',async()=>{await api(apiRoot+'sessions/revoke','POST',{id:s.id});if(s.current)location.reload();else await draw();}));list.append(row);}
  };
  box.append(action('退出其他设备',async()=>{await api(apiRoot+'sessions/revoke','POST',{id:'others'});await draw();}));
  try{await draw();}catch(e){list.textContent=e.message;}
  if(getAuth().mfaEnabled){const recovery=section(panel,'备用恢复码','重新生成需要再次验证身份，新代码仅显示一次。');recovery.append(action('重新生成恢复码',async()=>{await reauth();const r=await api(apiRoot+'recovery','POST',{});showRecovery(r.codes);}));}
 }
 async function backups(panel){
  const box=section(panel,'加密备份','备份包含管理员、节点连接信息与面板设置。请将备份和口令分开保存。');
  const form=el('form','settings-form'),[pass,p]=field('备份口令','password','backupPassphrase','');p.minLength=12;p.maxLength=128;p.required=true;p.autocomplete='new-password';
  const exportButton=el('button','primary-button','加密并下载');exportButton.type='submit';form.append(pass,exportButton);
  form.addEventListener('submit',async e=>{e.preventDefault();exportButton.disabled=true;try{const r=await api(apiRoot+'backup/create','POST',{passphrase:p.value});saveFile(r.name,r.backup);toast('加密备份已生成');}catch(e){toast(e.message,true);}finally{p.value='';exportButton.disabled=false;}});box.append(form);
  const scheduled=section(panel,'自动备份','保存于站点私有目录，按保留数量自动轮换；建议定期下载到其他设备。'),status=el('p','form-footnote');scheduled.append(status);
  try{
   const saved=await api(apiRoot+'backup');if(!scheduled.isConnected)return;
   const f=el('form','settings-form'),[period,periodInput]=select('备份周期','everyHours',[[0,'关闭'],[6,'每 6 小时'],[12,'每 12 小时'],[24,'每天'],[168,'每周']],saved.everyHours);
   const [retention,keep]=field('保留份数','number','keep',saved.keep||7);keep.min=1;keep.max=30;keep.required=true;
   const [pw,pwi]=field('自动备份口令','password','schedulePassphrase','');pwi.placeholder=saved.hasPassphrase?'留空保留已有口令':'至少 12 字节';pwi.autocomplete='new-password';
   const save=el('button','primary-button','保存自动备份');save.type='submit';f.append(period,retention,pw,save);f.addEventListener('submit',async e=>{e.preventDefault();save.disabled=true;try{await api(apiRoot+'backup/schedule','POST',{everyHours:Number(periodInput.value),keep:Number(keep.value),passphrase:pwi.value});toast('自动备份已保存');}catch(e){toast(e.message,true);}finally{pwi.value='';save.disabled=false;}});scheduled.append(f);
   status.textContent='最近备份：'+date(saved.last)+(saved.error?' · '+saved.error:'');
   for(const file of saved.files.sort((a,b)=>b.name.localeCompare(a.name))){const row=el('div','ops-session');row.append(el('span','',file.name+' · '+bytes(file.size)),action('下载',async()=>{const r=await api(apiRoot+'backup/download','POST',{name:file.name});saveFile(r.name,r.backup);}));scheduled.append(row);}
  }catch(e){status.textContent=e.message;}
  await renderOffsite(panel,{el,api,toast,field,section,select,action,saveFile,bytes,date});
  const restore=section(panel,'恢复与迁移','保留当前站点域名。域名变化时，新主控会通过专用 SSH 恢复密钥修正 Agent 地址，并轮换节点凭据。');
  const rf=el('form','settings-form'),[upload,u]=field('选择加密备份','file','restoreFile','');u.accept='.backup,application/json';u.required=true;
  const [pw,pwi]=field('备份口令','password','restorePassphrase','');pwi.required=true;pwi.autocomplete='off';
  const confirm=el('label','check-field'),check=el('input');check.type='checkbox';check.required=true;confirm.append(check,document.createTextNode('确认替换当前管理员、节点与设置，并使用备份账户重新登录。含记事本的备份也将替换笔记与回收站；旧备份未包含记事本时保留本站笔记。'));
  const submit=el('button','primary-button','验证并恢复');submit.type='submit';
  rf.append(upload,pw,confirm,el('p','form-footnote','迁移前应已升级旧节点以安装恢复密钥，并允许新主控访问节点 SSH 端口。'),submit);restore.append(rf);
  rf.addEventListener('submit',async e=>{e.preventDefault();submit.disabled=true;try{if(!u.files[0]||u.files[0].size>24*1024*1024)throw Error('备份文件须小于 24 MiB');const backup=JSON.parse(await u.files[0].text());const r=await api(apiRoot+'restore','POST',{backup,passphrase:pwi.value,confirm:check.checked});toast(r.message);location.reload();}catch(e){toast(e.message,true);}finally{pwi.value='';submit.disabled=false;}});
 }
 const agentMaintenance=createAgentMaintenance({el,api,toast,button,getRecords,refresh});
 let release=null,nextPoll=0,polling=null,versionView=null,epoch=0;
 function showNotice(){
  for(const b of document.querySelectorAll('[data-version-notice]')){
   const message=getAuth().authenticated?updateNotice(release,getRecords()):'';
   b.hidden=!message;b.textContent=message;
  }
 }
 async function pollVersions(manual=false,immediate=false){
  if(!getAuth().authenticated)return;
  if(polling)return polling;
  if(!manual&&!immediate&&Date.now()<nextPoll)return;
  const started=epoch;nextPoll=Date.now()+60000;
  polling=(async()=>{
   try{
    const data=await api(apiRoot+(manual?'update-check':'status'));
    if(started!==epoch||!getAuth().authenticated)return;
    release=data.updates||data;
    if(release.checking)nextPoll=Date.now()+5000;
    agentMaintenance.setRelease(release);versionView?.();showNotice();
   }catch(e){
    if(started!==epoch||e.staleSession)return;
    if(manual)toast(e.message,true);
   }finally{if(started===epoch)polling=null;}
  })();
  return polling;
 }
 async function versions(panel){
  const box=section(panel,'版本管理','每小时自动检查新版，升级由管理员确认。'),summary=el('p','form-footnote');box.append(summary);
  const panelBox=section(panel,'主控更新','更新前保留程序与私有状态快照，失败时恢复原版本。');
  const status=el('p','form-footnote version-check-status'),feedback=el('p','form-footnote'),updateSlot=el('div','version-update-actions'),actions=el('div','version-update-actions');
  const check=action('检查新版',()=>pollVersions(true,true));
  actions.append(check,action('回退上次主控版本',async()=>{await api(apiRoot+'panel-rollback','POST',{});feedback.textContent='回退请求已提交，请稍后刷新。';}),
   action('查看更新结果',async()=>{const r=await api(apiRoot+'update-status');feedback.textContent=r.message||r.state;}));
  panelBox.append(status,actions,updateSlot,feedback);
  let rendered=false;
  versionView=()=>{
   if(!box.isConnected||!release)return;
   summary.textContent='主控 '+release.current+' · 配套 Agent '+release.agentCurrent+(release.agentLatest?' · 最新 Agent '+release.agentLatest:'');
   if(!rendered){agentMaintenance.render(box,release.agentCurrent);rendered=true;}
   agentMaintenance.setRelease(release);
   status.textContent=release.checking?'正在检查主控与 Agent 新版…':release.error?'检测失败：'+release.error+(release.checkedAt?' · 上次成功 '+date(release.checkedAt):''):release.checkedAt?'最近检查 '+date(release.checkedAt)+' · 主控发布版 '+release.latest+(release.available?' · 有新版可用':' · 无需升级'):'正在等待版本检查…';
   if(release.agentRequiresPanelUpdate)summary.textContent+=' · 请先更新主控，再升级 Agent';
   updateSlot.replaceChildren();
   if(release.available&&!release.stale)updateSlot.append(action('更新到 '+release.latest,async()=>{
    await api(apiRoot+'panel-update','POST',{version:release.latest});feedback.textContent='更新请求已提交，服务重启后请刷新页面。';
   },'primary-button'));
  };
  versionView();await pollVersions(false,true);
 }
 function clear(){epoch++;release=null;nextPoll=0;polling=null;versionView=null;agentMaintenance.clear();for(const d of document.querySelectorAll('.ops-dialog'))d.close();}
 return {reauth,showRecovery,sessions,backups,versions,clear,pollVersions,showNotice,update:()=>{agentMaintenance.update();showNotice();}};
}
