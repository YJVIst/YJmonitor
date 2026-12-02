export async function domainBindings(panel,{el,field,api,reauth,toast}){
 const box=el('section','glass admin-box settings-box');
 box.append(el('h3','','域名绑定'));
 panel.append(box);
 try{
  const state=await api('/api/admin/domains');
  const form=el('form','settings-form');
  const [mainLabel,main]=field('站点主域名','text','main',state.main||'');
  const [agentLabel,agent]=field('Agent 副域名','text','agent',state.agent||'');
  for(const entry of [main,agent]){
   entry.required=true;entry.maxLength=253;entry.autocapitalize='none';entry.spellcheck=false;
  }
  main.placeholder='monitor.example.com';agent.placeholder='agent.example.com';
  const hint=el('p','form-footnote','副域名用于 Agent 一次性接入、客户端证书签发和 WSS 上报。DNS 记录必须直达主控源站，关闭代理和 CDN；使用 Cloudflare 时选择「仅 DNS」（灰云）。');
  hint.id='agent-domain-hint';agent.setAttribute('aria-describedby',hint.id);
  const status=el('p','form-footnote');status.setAttribute('role','status');
  status.textContent=!state.available?'主控机尚未启用域名绑定服务，请参阅双域名配置说明。':state.pending?'正在应用域名绑定。':state.result?.message||'';
  const save=el('button','primary-button','保存域名绑定');save.type='submit';save.disabled=!state.available||state.pending;
  form.append(mainLabel,el('p','form-footnote','主域名用于访问看板和管理后台，可以使用 CDN。'),agentLabel,hint,status,save);
  async function follow(primary){
   for(let attempt=0;attempt<240 && box.isConnected;attempt++){
    await new Promise(resolve=>setTimeout(resolve,3000));
    if(!box.isConnected)return;
    try{
     const result=await api('/api/admin/domains');
     if(result.pending)continue;
     status.textContent=result.result?.message||'请重新打开设置核对当前绑定。';
     main.value=result.main||'';agent.value=result.agent||'';save.disabled=!result.available;return;
    }catch{
     status.textContent='主控正在重载。可从主域名重新登录并核对绑定结果。';
     if(primary){
      const link=el('a','','打开主域名');link.href='https://'+primary+'/';status.append(' ',link);
     }
     return;
    }
   }
  }
  if(state.pending)follow('');
  form.addEventListener('submit',async e=>{
   e.preventDefault();const primary=main.value.trim().toLowerCase(),secondary=agent.value.trim().toLowerCase();
   if(primary===secondary){toast('主域名与副域名需要不同',true);agent.focus();return;}
   save.disabled=true;
   try{
    await reauth();
    await api('/api/admin/domains','PUT',{main:primary,agent:secondary});
    status.textContent='已提交。绑定成功后请从站点主域名登录；宝塔或手动代理需先为新域名配置虚拟主机和 HTTPS 证书。';
    follow(primary);
   }catch(err){toast(err.message,true);save.disabled=false;}
  });
  box.append(form);
 }catch(err){box.append(el('p','form-footnote',err.message));}
}
