const endpoint = '/api/admin/notes';
const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
const displayTitle = note => note.title.trim() || '无标题笔记';
const date = new Intl.DateTimeFormat('zh-CN', {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'});

export function createNotebook({el, button, toast}) {
  let view;
  return {
    show(panel, api) { view = mount(panel, api, {el, button, toast}); },
    mounted() { return !!view; },
    leave() {
      if (view && !view.canLeave()) return false;
      this.clear();
      return true;
    },
    clear() { view?.destroy(); view = null; }
  };
}

function mount(panel, api, {el, button, toast}) {
  const events = new AbortController();
  const listen = (target, name, handler) => target.addEventListener(name, handler, {signal:events.signal});
  const notes = new Map();
  let draft = null, trash = false, ready = false, composing = false, conflict = false;
  let timer, pending = null, busy = false, failures = 0;
  const root = el('section', 'glass admin-box notebook');
  root.setAttribute('aria-label', '记事本');
  const listPane = el('div', 'notebook-list'), editPane = el('div', 'notebook-editor');
  const heading = el('div', 'notebook-heading'), headingText = el('h2', '', '记事本');
  const add = button('新建笔记', 'primary-button', () => start(), 'plus');
  const search = el('input', 'notebook-search');
  search.type = 'search'; search.placeholder = '搜索标题或正文'; search.setAttribute('aria-label', search.placeholder);
  const folder = button('回收站', 'table-button', () => {
    if (!canLeave()) return;
    resetEditor(); trash = !trash; search.value = ''; void load();
  });
  const listing = el('div', 'notebook-items'), listStatus = el('p', 'admin-empty');
  const retryList = button('重新加载', 'secondary-button', load);
  heading.append(headingText, add);
  listPane.append(heading, search, folder, listing, listStatus, retryList);
  const toolbar = el('div', 'notebook-tools'), editorTop = el('div', 'notebook-heading');
  const back = button('返回列表', 'table-button', () => {
    if (canLeave()) { resetEditor(); drawList(); drawEditor(); search.focus(); }
  });
  const status = el('span','notebook-status'); status.setAttribute('role','status');
  editorTop.append(back, status);
  const title = el('input', 'notebook-title'); title.placeholder = '标题'; title.setAttribute('aria-label','笔记标题');
  const body = el('textarea','notebook-body'); body.placeholder = '写下笔记…'; body.setAttribute('aria-label','笔记正文');
  const pin = button('置顶', 'table-button', () => {draft.pinned = !draft.pinned; pinLabel(); changed();});
  const save = button('保存', 'secondary-button', () => { void flush(); });
  const remove = button('移入回收站', 'table-button danger-text', () => operate('trash'));
  const restore = button('恢复笔记', 'secondary-button', () => operate('restore'));
  const purge = button('彻底删除', 'table-button danger-text', () => operate('purge'));
  const copy = button('另存为副本', 'primary-button', saveCopy);
  const latest = button('查看服务器版本', 'table-button', seeLatest);
  toolbar.append(pin, save, remove, restore, purge, copy, latest);
  const empty = el('p', 'admin-empty notebook-welcome', '选择一篇笔记，或新建笔记。');
  editPane.append(empty, editorTop, title, body, toolbar); root.append(listPane, editPane); panel.append(root);

  function dirty() {
    if (!draft || draft.deleted) return false;
    const base = notes.get(draft.id);
    return draft.title !== (base?.title ?? '') || draft.body !== (base?.body ?? '') || draft.pinned !== (base?.pinned ?? false);
  }
  function unsaved() { return dirty() || !!pending || conflict; }
  function canLeave() {
    if (busy) {toast('正在保存，请稍候'); return false;}
    return !unsaved() || window.confirm('这篇笔记还有未保存的修改。确定放弃并离开？');
  }
  function resetEditor() {
    clearTimeout(timer); pending = null; draft = null; conflict = false; composing = false; failures = 0;
    title.value = ''; body.value = ''; status.textContent = '';
  }
  function drawList() {
    const query = search.value.trim().toLocaleLowerCase();
    const rows = [...notes.values()].filter(n => !!n.deleted === trash &&
      (!query || n.title.toLocaleLowerCase().includes(query) || n.body.toLocaleLowerCase().includes(query)));
    rows.sort((a,b) => trash ? b.deleted-a.deleted || b.updated-a.updated :
      Number(b.pinned)-Number(a.pinned) || b.updated-a.updated);
    listing.replaceChildren(); folder.textContent = trash ? '返回全部笔记' : '回收站';
    headingText.textContent = trash ? '回收站' : '记事本';
    add.hidden = trash; add.disabled = !ready; folder.disabled = !ready;
    for (const n of rows) {
      const row = el('button','notebook-row'); row.type = 'button'; row.disabled = !ready;
      if (draft?.id === n.id) row.setAttribute('aria-current','true');
      const name = el('strong','',displayTitle(n)), meta = el('small','');
      if (n.pinned && !trash) meta.append(el('span','notebook-pin','已置顶'));
      meta.append(el('time','',date.format(trash ? n.deleted*1000 : n.updated)));
      row.append(name, el('span','notebook-excerpt',n.body.split(/\r?\n/,1)[0].slice(0,120)), meta);
      row.onclick = () => {
        if (draft?.id === n.id || !canLeave()) return;
        resetEditor(); draft = {...n}; drawEditor(); drawList();
        if (matchMedia('(max-width:700px)').matches) back.focus();
      };
      listing.append(row);
    }
    listStatus.hidden = !!rows.length;
    listStatus.textContent = !ready ? '正在加载…' : query ? '没有匹配的笔记' : trash ? '回收站为空' : '暂无笔记';
  }
  function pinLabel() {
    pin.textContent = draft?.pinned ? '取消置顶' : '置顶'; pin.setAttribute('aria-pressed', String(!!draft?.pinned));
  }
  function controls() {
    const deleted = !!draft?.deleted;
    pin.hidden = save.hidden = deleted || conflict; remove.hidden = deleted || conflict || !notes.has(draft?.id);
    restore.hidden = purge.hidden = !deleted;
    latest.hidden = copy.hidden = !conflict;
    save.disabled = composing || busy; remove.disabled = busy || unsaved();
    restore.disabled = purge.disabled = busy; pin.disabled = busy && !pending;
  }
  function drawEditor() {
    const open = !!draft;
    root.classList.toggle('notebook-open', open); empty.hidden = open;
    for (const item of [editorTop,title,body,toolbar]) item.hidden = !open;
    if (!draft) return;
    title.value = draft.title; body.value = draft.body;
    title.readOnly = body.readOnly = !!draft.deleted;
    status.textContent = draft.deleted ? '删除后保留 30 天' : draft.revision ? '已保存' : '新笔记';
    pinLabel(); controls();
  }
  function start() {
    if (!ready || !canLeave()) return;
    resetEditor(); trash = false; search.value = '';
    draft = {id:newId(),revision:null,title:'',body:'',pinned:false,deleted:null};
    drawList(); drawEditor(); title.focus();
  }
  function changed() {
    draft.title = title.value; draft.body = body.value;
    if (!conflict) status.textContent = unsaved() ? '未保存' : draft.revision ? '已保存' : '新笔记';
    clearTimeout(timer); controls();
    if (!composing && !conflict && unsaved()) timer = setTimeout(flush, 1000);
  }
  for (const field of [body,title]) {
    listen(field,'compositionstart',() => {composing = true; clearTimeout(timer); controls();});
    listen(field,'compositionend',() => {composing = false; changed();});
    listen(field,'input',changed);
  }
  async function flush() {
    clearTimeout(timer);
    if (!draft || draft.deleted || busy || composing || conflict || !unsaved()) return;
    const id = draft.id;
    pending ??= {action:'save',mutation:newId(),revision:draft.revision,title:draft.title,body:draft.body,pinned:draft.pinned};
    busy = true; status.textContent = '保存中…'; controls();
    let delay = null;
    try {
      const {note} = await api(endpoint+'/'+id,'POST',pending);
      if (events.signal.aborted) return;
      notes.set(id,note); draft.revision = note.revision; pending = null; failures = 0;
      status.textContent = dirty() ? '未保存' : '已保存'; drawList();
      if (dirty()) delay = 1000;
    } catch (e) {
      if (events.signal.aborted) return;
      if (e.status === 409) {
        pending = null; conflict = true; status.textContent = '这篇笔记已在其他位置修改';
      } else {
        status.textContent = '未保存 · '+e.message;
        if (e.network || e.status === 429 || e.status >= 500 || e.staleSession) {
          failures++; delay = e.retryAfter ? e.retryAfter*1000 : Math.min(30000, 1500*2**Math.min(failures-1,5));
        } else { pending = null; }
      }
    } finally {
      busy = false;
      if (!events.signal.aborted) {
        controls();
        if (delay !== null && !composing) timer = setTimeout(flush,delay);
      }
    }
  }
  function saveCopy() {
    const prefix = '（副本）';
    const original = draft.id;
    draft = {...draft,id:newId(),revision:null,title:Array.from(draft.title).slice(0,116).join('')+prefix};
    conflict = false; pending = null; drawEditor(); void flush();
    void refreshOriginal(original);
  }
  async function refreshOriginal(original) {
    // Only replace the original entry. A late list response must not roll back the new copy.
    try {
      const {notes:rows} = await api(endpoint);
      if (events.signal.aborted) return;
      const found = rows.find(n => n.id === original);
      if (found) notes.set(original,found); else notes.delete(original);
      drawList();
    } catch (e) {if (!events.signal.aborted) toast(e.message,true);}
  }
  async function seeLatest() {
    if (!window.confirm('放弃当前未保存的文字，查看服务器版本？')) return;
    const id = draft.id;
    busy = true; latest.disabled = copy.disabled = true; title.readOnly = body.readOnly = true;
    try {
      const {notes:rows} = await api(endpoint);
      if (events.signal.aborted) return;
      resetEditor(); notes.clear(); rows.forEach(n=>notes.set(n.id,n));
      const note = notes.get(id);
      if (note) { draft = {...note}; trash = !!note.deleted; }
      drawList(); drawEditor();
    } catch(e) {if (!events.signal.aborted) toast(e.message,true);}
    finally {
      busy = false; latest.disabled = copy.disabled = false;
      title.readOnly = body.readOnly = !!draft?.deleted; controls();
    }
  }
  async function operate(action) {
    if (busy || !draft || unsaved()) return;
    if (action === 'purge' && !window.confirm('彻底删除「'+displayTitle(draft)+'」？此操作无法撤销。')) return;
    busy = true; const id = draft.id; controls(); title.readOnly = body.readOnly = true;
    try {
      const {note} = await api(endpoint+'/'+id,'POST',{action,revision:draft.revision,mutation:newId()});
      if (events.signal.aborted) return;
      if (note) notes.set(id,note); else notes.delete(id);
      resetEditor(); drawEditor(); drawList();
    } catch(e) {
      if (!events.signal.aborted) {toast(e.message,true); if (e.status === 409) {resetEditor(); await load();}}
    } finally {
      busy = false; if (draft) title.readOnly = body.readOnly = !!draft.deleted;
      controls();
    }
  }
  async function load() {
    retryList.hidden = true; ready = false; drawList(); drawEditor();
    try {
      const {notes:rows} = await api(endpoint);
      if (events.signal.aborted) return;
      notes.clear(); rows.forEach(n=>notes.set(n.id,n)); ready = true; drawList();
    } catch(e) {
      if (events.signal.aborted) return;
      listStatus.hidden = false; listStatus.textContent = e.message; retryList.hidden = false;
    }
  }
  function fitEditor() {
    if (!matchMedia('(max-width:700px)').matches) return;
    root.style.setProperty('--notebook-height', (window.visualViewport?.height ?? innerHeight)+'px');
    if (document.activeElement === body) editPane.scrollIntoView({block:'nearest'});
  }
  fitEditor();
  if (window.visualViewport) listen(window.visualViewport,'resize',fitEditor);
  listen(search,'input',drawList);
  listen(window,'online',flush);
  listen(window,'beforeunload',e => {if (unsaved() || busy) {e.preventDefault(); e.returnValue = ''; }});
  listen(window,'keydown',e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && draft && !draft.deleted) {
      e.preventDefault(); if (!e.isComposing) void flush();
    }
  });
  void load();
  return {canLeave,destroy() {events.abort(); resetEditor(); notes.clear(); root.remove();}};
}
