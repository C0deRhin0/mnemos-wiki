'use strict';
const $=id=>document.getElementById(id);
let current=null, dirty=false, previewing=false, notes=[], spaces=[], initialLinkHandled=false, sourceMode=false, reading=false, saving=false, draftSpace='', recentFiles=[];
let dailyMetadata=[];
const visual=window.createWikiVisualEditor($('visual-content'),()=>{
 if(sourceMode)return;
 const markdown=visual.get();
 $('content').value=dailyMetadata.length?[markdown.trimEnd(),...dailyMetadata].join('\n\n')+'\n':markdown;
 dirty=true;update();scheduleInlineWiki();
});
function visualSafe(markdown){
 dailyMetadata=[];
 let body=markdown;
 if(/^<!-- mnemos-daily-sources$/m.test(body)){
  const blocks=[];
  body=body.replace(/^<!-- (?:mnemos-daily-sources\n[\s\S]*?\n-->|mnemos-contribution [a-f0-9]{64} -->)(?:\n|$)/gm,block=>{
   blocks.push(block.trimEnd());
   return '';
  }).replace(/\n{3,}/g,'\n\n');
  dailyMetadata=blocks;
 }
 if(/<\/?[a-zA-Z]/m.test(body))return false;
 try{return visual.set(body).trim()===body.trim()}catch{return false}
}
function chooseMode(source,unsafe=false){sourceMode=source;document.querySelector('.editor-heading').hidden=!source;$('content').hidden=!source;$('visual-content').hidden=source;$('source-notice').hidden=!unsafe;$('source-toggle').textContent=source?'Visual':'Source';for(const b of document.querySelectorAll('[data-format]'))b.disabled=source||!!current?.read_only;$('attach').disabled=!!current?.read_only;$('link-note').disabled=!!current?.read_only;}

const setError=(message)=>{ $('error').textContent=message||'';$('error').hidden=!message; };
async function api(path,options={}){
 const response=await fetch('/wiki-editor/api/'+path,{...options,headers:{'Accept':'application/json',...(options.body?{'Content-Type':'application/json','X-Mnemos-Editor':'1'}:{}),...options.headers}});
 let data;try{data=await response.json()}catch{throw Error('The editor did not return a valid response.')}
 if(!response.ok){const error=Error(data.error||'The request could not be completed.');error.status=response.status;throw error}return data;
}
const openGroups=new Set();
function groupLabel(key){return ({sessions:'Sessions',documents:'Documents',projects:'Projects',decisions:'Decisions',entities:'People & entities',memory:'Memory',cron:'Scheduled activity'})[key]||key.replace(/[-_]/g,' ').replace(/^./,c=>c.toUpperCase())||'Other';}
let wikiCategories={};
const treeOrder=$('tree-order');
treeOrder.value=localStorage.getItem('mnemos-hierarchy-order')==='category'?'category':'space';
treeOrder.onchange=()=>{localStorage.setItem('mnemos-hierarchy-order',treeOrder.value);drawList()};
function groupFor(note){
 const space=librarySpaces().find(item=>item.id===noteSpaceId(note))?.path||'Personal';
 return [space,wikiCategories[note.category]||groupLabel(note.category||'notes')];
}
function recentEntries(){
 const byNewest=(a,b)=>Date.parse(b.created_at)-Date.parse(a.created_at);
 const recentNotes=notes.filter(note=>note.id.startsWith('owner:')&&Number.isFinite(Date.parse(note.created_at)))
  .map(note=>({kind:'note',id:note.id,name:note.title,created_at:note.created_at,note}))
  .sort(byNewest).slice(0,10);
 return [...recentNotes,...recentFiles].filter(item=>Number.isFinite(Date.parse(item.created_at))).sort(byNewest);
}

function drawRecent(nav,search){
 const items=recentEntries().filter(item=>!search||item.name.toLocaleLowerCase().includes(search));
 if(!items.length)return;
 const group=treeGroup(nav,'Recent','recent',items.length,search,openGroups);
 group.classList.add('recent-group');
 for(const item of items){
  if(item.kind==='note'){
   group.append(sidebarNote(item.note));
   continue;
  }
  const link=document.createElement('a');
  link.className='recent-item';link.href=item.url;link.target='_blank';link.rel='noopener';
  const icon=drawLineIcon('M5 9.5 9.5 5a1.3 1.3 0 0 1 1.8 1.8l-5 5a2.5 2.5 0 0 1-3.5-3.5l5.5-5.5a3.6 3.6 0 0 1 5.1 5.1l-5 5');
  link.append(icon,navigationTitle(item.name));
  group.append(link);
 }
}
function sidebarNote(note){
 const b=document.createElement('button');b.type='button';b.className='note';
 b.append(...noteLabel(note));
 if(!note.lock&&!note.protected&&note.movable!==false)setDraggable(b,'note',note.id);
 b.setAttribute('aria-current',String(current?.id===note.id));b.onclick=()=>openNote(note.id);
 return b;
}
function treeGroup(parent,name,key,count,search,expanded){
 const node=document.createElement('details');node.className=parent.tagName==='DETAILS'?'subgroup':'group';
 const head=document.createElement('summary');head.textContent=name+' · '+count;
 node.append(head);parent.append(node);node.open=!!search||expanded.has(key);
 node.ontoggle=()=>{if(!search&&node.isConnected){if(node.open)expanded.add(key);else expanded.delete(key)}};
 return node;
}
function archiveTimestamp(note){
 const date=note.id.match(/\b\d{4}-\d{2}-\d{2}\b/)?.[0]||note.updated||'';
 const time=note.title.match(/\b\d{2}:\d{2}(?::\d{2})?(?= PHT$)/)?.[0]||'';
 const tie=note.id.match(/(\d{2})-(\d{2})-(\d{2})$/)?.[0]||'';
 return date+' '+time+' '+tie;
}
function newestArchiveFirst(a,b){
 return archiveTimestamp(b).localeCompare(archiveTimestamp(a))||a.title.localeCompare(b.title);
}
function drawSpaceTree(parent,items,search,addNote,expanded,showEmpty=true,prefix=''){
 const byParent=new Map(),bySpace=new Map();
 for(const space of spaces){
  const key=space.parent||'';if(!byParent.has(key))byParent.set(key,[]);byParent.get(key).push(space);
 }
 for(const note of items){
  const key=noteSpaceId(note);if(!bySpace.has(key))bySpace.set(key,[]);bySpace.get(key).push(note);
 }
 function visit(target,space){
  const holder=document.createDocumentFragment();
  const direct=bySpace.get(space.id)||[];
  let count=direct.length;
  for(const child of byParent.get(space.id)||[])count+=visit(holder,child);
  if(!count&&(search||!showEmpty||(space.parent&&!space.show_empty&&!holder.hasChildNodes())))return 0;
  const node=treeGroup(target,space.name,prefix+':'+space.id,count,search,expanded);
  node.className=space.parent?'subgroup':'group';node.dataset.space=space.id;
  const summary=node.firstElementChild;
  const title=document.createElement('span');
  title.className='tree-space-title';title.textContent=space.name;
  const total=document.createElement('small');
  total.textContent=String(count);
  summary.replaceChildren(markIcon(space.icon||'folder'),title,total,spaceMenuButton(space));
  summary.classList.add('tree-space-summary');
  setDropTarget(summary,space.id);
  if(space.id!=='charter')setDraggable(summary,'space',space.id);
  const runs=direct.filter(note=>note.type==='cron-archive').sort(newestArchiveFirst);
  for(const note of runs)addNote(node,note);
  node.append(holder);
  const ordinary=direct.filter(note=>note.type!=='cron-archive');
  if(/^work\/activity\/(daily|biweekly)$/.test(space.id))ordinary.sort((a,b)=>b.title.localeCompare(a.title));
  for(const note of ordinary)addNote(node,note);
  return count;
 }
 for(const root of byParent.get('')||[])visit(parent,root);
}
function drawList(){
 const q=$('search').value.trim().toLocaleLowerCase(),nav=$('note-list'),scroll=nav.scrollTop;
 nav.replaceChildren();
 const filtered=notes.filter(n=>n.title.toLocaleLowerCase().includes(q));
 $('note-count').textContent=String(notes.length);
 drawRecent(nav,q);
 if(treeOrder.value==='space'){
  drawSpaceTree(nav,filtered,q,(container,note)=>container.append(sidebarNote(note)),openGroups);
 }else{
  const byCategory=new Map();for(const n of filtered){const key=wikiCategories[n.category]||'Notes';if(!byCategory.has(key))byCategory.set(key,[]);byCategory.get(key).push(n)}
  for(const [name,items] of [...byCategory].sort(([a],[b])=>a.localeCompare(b))){
   const group=treeGroup(nav,name,'category:'+name,items.length,q,openGroups);
   drawSpaceTree(group,items,q,(container,note)=>container.append(sidebarNote(note)),openGroups,false,name);
  }
 }
 if(q&&!nav.childElementCount){
  const empty=document.createElement('p');
  empty.className='hint group-empty';
  empty.setAttribute('role','status');
  empty.textContent='No sidebar titles match.';
  nav.append(empty);
 }
 nav.scrollTop=scroll;
}
function scrollReaderTables(container){
 for(const table of container.querySelectorAll('table')){
  const scroll=document.createElement('div');
  scroll.className='wiki-table-scroll';
  scroll.tabIndex=0;
  scroll.setAttribute('role','region');
  scroll.setAttribute('aria-label','Scrollable table');
  table.replaceWith(scroll);
  scroll.append(table);
 }
}
function renderPreview(text){
 const container=$('preview-text');
 window.renderWikiReader(container,text);
 scrollReaderTables(container);
}
function update(){const text=$('content').value;const first=text.split('\n').find(line=>line.startsWith('# '));$('heading').textContent=first?.slice(2).trim()||'Untitled';$('crumb').textContent=$('heading').textContent;$('count').textContent=text.length+' characters';$('revision').textContent=current?.id?'EDITING':'NEW DRAFT';$('save').disabled=saving||!!current?.read_only||!dirty||!text.trim();for(const id of ['space-select','reader-space-select'])$(id).disabled=!current||saving;$('save-status').textContent=saving?'WAITING TO SAVE':current?.read_only?'READ ONLY':dirty?'UNSAVED':'SAVED';if(previewing)renderPreview(text);persistDraft();}
function confirmDiscard(){if(saving){setError('A save is in progress.');return false}return !dirty||window.confirm(readDraft(current?.id) ? 'Leave this note? You can resume the unsaved draft on this browser.' : 'Discard unsaved changes?')}
function showReview(review){const visible=review?.state==='review_needed';$('review').hidden=!visible;if(visible){$('base-version').textContent=review.base_text;$('generated-version').textContent=review.generated_text}}
function setReading(value){reading=value;$('reader-status').textContent='';$('reader').hidden=!value;$('editor').hidden=value;$('preview-button').hidden=value;$('save').hidden=value;$('save-status').hidden=value;if(cancelNewNote)cancelNewNote.hidden=value||!!current?.id;if(value){window.renderWikiReader($('reader-body'),current.display_markdown||current.markdown||'');enhanceReader();$('reader-kind').textContent=current.read_only?'SOURCE-MANAGED / READ ONLY':current.kind==='owner'?'YOUR NOTE':'WIKI NOTE';$('read-only-reason').textContent=current.read_only_reason||'';$('read-only-reason').hidden=!current.read_only;$('delete-reader').hidden=current.kind!=='owner'||!!current.lock;$('open-history').hidden=current.kind!=='owner';$('edit-note').disabled=$('edit-note').hidden=!!current.read_only}else if(sourceMode)$('content').focus();else visual.focus()}
function show(note){closeInlineWiki();$('template-controls').hidden=!!note.id||!!note.read_only;$('note-template').value='';current=note;draftBaseline=note.markdown||'';$('delete-editor').hidden=note.kind!=='owner'||!note.id;refreshSpaceSelect();$('empty').hidden=true;$('editor').hidden=false;visual.readonly(!!note.read_only);$('content').value=note.markdown||'';$('content').readOnly=!!note.read_only;const safe=note.read_only?false:visualSafe(note.markdown||'');chooseMode(!safe,!safe&&!note.read_only);$('kind').textContent=note.kind==='generated'?'GENERATED NOTE / YOUR EDIT':'OWNER NOTE';$('revision').textContent=note.id?'EDITING':'NEW DRAFT';$('index-status').textContent=note.index_status||'Changes appear after the Wiki refreshes.';dirty=!note.id;showReview(note.review);setError('');update();drawList();setReading(!!note.id);updateReaderActions();showAvailableDraft();refreshPublication()}
function newNote(space=librarySpaceId()){if(!confirmDiscard())return;++navigationRequest;if(new URLSearchParams(location.search).has('id'))history.pushState(null,'',noteUrl(null));draftSpace=typeof space==='string'?space:librarySpaceId();show({id:null,kind:'owner',markdown:'# Untitled\n\n'});document.querySelector('.sidebar').classList.remove('open');$('menu').setAttribute('aria-expanded','false');}
const cancelNewNote=$('cancel-new-note');
if(cancelNewNote)cancelNewNote.onclick=()=>{
 if(!current||current.id||saving||!window.confirm('Discard this new note?'))return;
 ++navigationRequest;
 clearDraft(null);
 showWorkspace();
};
let navigationRequest = 0;
function noteUrl(id) {
 const url = new URL(location.href);
 if (id) url.searchParams.set('id', id);
 else url.searchParams.delete('id');
 url.hash = '';
 url.searchParams.delete('ref');
 return url;
}
function openRoute(destination) {
 if (location.href === destination.href) return;
 history.replaceState({...history.state, wikiScroll: window.scrollY}, '');
 history.pushState(null, '', destination);
}
function restoreRouteScroll(state) {
 if (Number.isFinite(state?.wikiScroll)) {
  const route=location.href;
  document.fonts.ready.then(() => requestAnimationFrame(() => {
   if (location.href===route) window.scrollTo({top:state.wikiScroll, behavior:'instant'});
  }));
 }
}
function showWorkspace() {
 current = null;
 dirty = false;
 reading = false;
 $('reader').hidden = $('editor').hidden = true;
 $('empty').hidden = false;
 $('preview-button').hidden = $('save').hidden = $('save-status').hidden = true;
 if(cancelNewNote)cancelNewNote.hidden=true;
 $('crumb').textContent = 'Library';
 drawLibrary();
 $('save-status').textContent = 'READY';
 setError('');
 drawList();
 showAvailableDraft();
}
async function openNote(id, {historyMode = 'push', checkDraft = true, ref = '', fragment = ''} = {}) {
 if (checkDraft && !confirmDiscard()) return;
 const request = ++navigationRequest;
 try {
  const note = await api('notes/' + encodeURIComponent(id));
  if (request !== navigationRequest) return;
  if (note.redirect_space) {
   const route=noteUrl(null);
   route.searchParams.set('space',note.redirect_space);
   if (historyMode==='none') history.replaceState(null,'',route);
   else openRoute(route);
   showWorkspace();
   return;
  }
  if (note.id && note.id!==id) { id=note.id; if(historyMode==='none')history.replaceState(null,'',noteUrl(id)); }
  const destination = noteUrl(id);
  if (ref) destination.searchParams.set('ref', ref);
  if (/^#heading-[a-z0-9-]+$/.test(fragment)) destination.hash=fragment;
  if (historyMode === 'push') openRoute(destination);
  show(note);
  if (!$('reader-context').hidden) refreshNoteContext();
  recordOpened(id);
  updatePin();
  followReaderFragment();
  if (historyMode==='push' && !ref && !fragment) $('reader-title').focus({preventScroll:true});
  const entry = notes.find(n => n.id === id);
  if (entry) $('crumb').textContent = [...groupFor(entry), entry.title].join(' / ');
  document.querySelector('.reader-actions').open = false;
  document.querySelector('.sidebar').classList.remove('open');
  $('menu').setAttribute('aria-expanded', 'false');
 } catch (error) {
  if (request === navigationRequest) setError(error.message);
 }
}
window.addEventListener('popstate', async event => {
 const id = new URLSearchParams(location.search).get('id');
 if (!confirmDiscard()) {
  history.pushState(null, '', noteUrl(current?.id));
  return;
 }
 if (id) await openNote(id, {historyMode: 'none', checkDraft: false});
 else { ++navigationRequest; showWorkspace(); }
 restoreRouteScroll(event.state);
});
$('copy-note-link').onclick = async () => {
 if (!current?.id) return;
 try {
  const url=new URL('/',location.origin);
  url.searchParams.set('id',current.id);
  if (/^#heading-[a-z0-9-]+$/.test(location.hash)) url.hash=location.hash;
  await navigator.clipboard.writeText(url.href);
  $('reader-status').textContent = 'Link copied.';
 } catch {
  $('reader-status').textContent = 'Copy the note link from the address bar.';
 }
};
async function save(reviewed=false) {
 if (!current || saving || (!dirty && !reviewed)) return;
 saving = true;
 setError('');
 update();
 try {
  for (;;) {
   const payload = {id:current.id, kind:current.kind, markdown:$('content').value,
    revision:current.revision || null, ...(!current.id && draftSpace ? {space:draftSpace} : {}),
    expected_generated_revision:current.review?.generated_revision || null,
    ...(reviewed ? {reviewed_generated_revision:current.review?.generated_revision} : {})};
   try {
    const saved = await api('notes', {method:'POST', body:JSON.stringify(payload)});
    clearDraft(payload.id, payload.markdown);
    current = {...current,...saved,markdown:payload.markdown,display_markdown:null};
    $('template-controls').hidden=true;
    draftBaseline = payload.markdown;
    if (location.href !== noteUrl(current.id).href) history.replaceState(null,'',noteUrl(current.id));
    draftSpace = '';
    dirty = $('content').value !== payload.markdown;
    refreshSpaceSelect();
    showReview(current.review);
    showAvailableDraft();
    $('index-status').textContent = saved.index_status || 'Saved. Wiki publication status is unavailable.';
    refreshPublication();
    await load();
    break;
   } catch (error) {
    if (error.status === 503) {
     $('index-status').textContent = 'Wiki is refreshing. Your save will retry automatically.';
     await new Promise(resolve => setTimeout(resolve,5000));
     continue;
    }
    if (error.status === 409 && current.id && current.kind === 'owner') await showRevisionConflict();
    else setError(error.message);
    break;
   }
  }
 } finally {
  saving = false;
  update();
 }
}

async function loadNoteCatalog() {
 for (const delay of [250,750,1500]) {
  try { return await api('notes'); }
  catch (error) {
   if (error.status!==503) throw error;
   await new Promise(resolve=>setTimeout(resolve,delay));
  }
 }
 return api('notes');
}
async function load(){try{const data=await loadNoteCatalog();wikiCategories=data.categories||{};notes=Array.isArray(data.notes)?data.notes:[];spaces=Array.isArray(data.spaces)?data.spaces:[];pinnedNotes=new Set(data.pinned||[]);spaceDescriptions=data.descriptions||{};updatePin();drawLibrary();try{const recent=await api('recent');recentFiles=Array.isArray(recent.files)?recent.files:[]}catch{recentFiles=[]}refreshSpaceSelect();drawList();if($('link-dialog').open)drawLinkChoices();if(!initialLinkHandled){initialLinkHandled=true;const id=new URLSearchParams(location.search).get('id');if(id)await openNote(id,{historyMode:'none'});else drawLibrary()}}catch(e){setError(e.message)}}
let pinnedNotes = new Set();
let spaceDescriptions = {};
function readLocal(key, fallback) {
 try { return JSON.parse(localStorage.getItem('mnemos:' + key)) ?? fallback; }
 catch { return fallback; }
}
function writeLocal(key, value) {
 try { localStorage.setItem('mnemos:' + key, JSON.stringify(value)); }
 catch {}
}
function recordOpened(id) {
 const recent = readLocal('recent-opened', []);
 writeLocal('recent-opened', [id, ...(Array.isArray(recent)?recent.filter(item => item !== id):[])].slice(0,24));
}
function noteSpaceId(note) {
 return note.workspace || (note.id.startsWith('owner:') ? 'personal' : 'generated');
}
function inSpace(note,id){
 let space=spaces.find(s=>s.id===noteSpaceId(note));
 while(space){if(space.id===id)return true;space=space.parent&&spaces.find(s=>s.id===space.parent)}
 return false;
}
function librarySpaces() {
 return spaces;
}
function spaceDescription(id) {
 return spaceDescriptions[id] || '';
}
const homelabSections=[
 ['Architecture',['architecture','topology','network map','inventory']],
 ['Services',['services','service']],
 ['Runbooks',['runbook','procedure','maintenance']],
 ['Recovery',['recovery','restore','backup','pbs']],
 ['Decisions',['decision','adr']],
];
function homelabSectionMatches(note, topics) {
 const terms=[note.title,note.type,...(note.tags||[])].filter(Boolean).join(' ').toLocaleLowerCase();
 return topics.some(topic=>new RegExp('(?:^|[^a-z0-9])'+topic+'(?:[^a-z0-9]|$)').test(terms));
}
function librarySpaceId() {
 return new URLSearchParams(location.search).get('space') || '';
}
function openLibrary(space='') {
 if (!confirmDiscard()) return;
 ++navigationRequest;
 $('library-status').hidden=true;
 const url = noteUrl(null);
 if (space) url.searchParams.set('space',space);
 else url.searchParams.delete('space');
 for (const key of ['category','tag','sort','section','conversation','topic','session-status']) url.searchParams.delete(key);
 openRoute(url);
 showWorkspace();
}
function librarySection(parent,title,rows,emptyMessage) {
 const section=document.createElement('section');
 section.className='library-section';
 const heading=document.createElement('h2');
 heading.textContent=title;
 section.append(heading);
 if (rows.length) section.append(...rows);
 else {
  const empty=document.createElement('p');
  empty.className='hint';
  empty.textContent=emptyMessage;
  section.append(empty);
 }
 parent.append(section);
}
function libraryNote(note) {
 const item=document.createElement('a');
 item.className='library-note';
 item.href=noteUrl(note.id).href;
 item.append(...noteLabel(note));
 if(!note.lock&&!note.protected&&note.movable!==false)setDraggable(item,'note',note.id);
 item.onclick=event=>{if (!event.metaKey&&!event.ctrlKey&&!event.shiftKey&&!event.altKey){event.preventDefault();openNote(note.id)}};
 return item;
}
function librarySelect(label,values,selected,key) {
 const wrapper=document.createElement('label');
 wrapper.textContent=label;
 const select=document.createElement('select');
 select.setAttribute('aria-label',label);
 values.forEach(([value,caption])=>select.add(new Option(caption,value)));
 select.value=selected;
 select.onchange=()=>{
  const url=new URL(location.href);
  if (select.value && select.value!==values[0][0]) url.searchParams.set(key,select.value);
  else url.searchParams.delete(key);
  history.replaceState(history.state,'',url);
  drawLibrary();
  [...$('library-content').querySelectorAll('select')].find(input=>input.getAttribute('aria-label')===label)?.focus();
 };
 wrapper.append(select);
 return wrapper;
}
function drawLibrary() {
 const route=new URLSearchParams(location.search);
 const workActivity=/^work\/activity\/(daily|biweekly)$/.test(librarySpaceId());
 const librarySort=route.get('sort')||(workActivity?'newest':'title');
 const libraryCategory=route.get('category')||'';
 const libraryTag=route.get('tag')||'';
 const parent=$('library-content');
 parent.replaceChildren();
 const available=librarySpaces();
 const selected=available.find(space=>space.id===librarySpaceId());
 $('library-title').textContent=selected?.name||'Library';
 $('library-space-actions')?.remove();
 if(selected){
  const menu=spaceMenuButton(selected);
  menu.id='library-space-actions';
  $('edit-space-description').before(menu);
 }
 $('edit-space-description').hidden=!selected;
 const description=$('space-description');
 description.hidden=!selected;
 description.textContent=selected ? spaceDescription(selected.id) : '';
 if (!description.textContent) description.hidden=true;
 const byId=new Map(notes.map(note=>[note.id,note]));
 const scoped=selected?notes.filter(note=>noteSpaceId(note)===selected.id):notes;
 const homelab=selected&&/^home[ -]?lab$/i.test(selected.name.trim());
 const activeSection=homelab?homelabSections.find(([label])=>label===route.get('section')):null;
 const findVisible=ids=>ids.map(id=>byId.get(id)).filter(note=>note&&(!selected||noteSpaceId(note)===selected.id)).map(libraryNote);
 const pinned=findVisible([...pinnedNotes]);
 const recent=readLocal('recent-opened',[]);
 const continuation=findVisible(Array.isArray(recent)?recent.slice(0,8):[]);
 if (pinned.length&&selected?.id!=='charter') librarySection(parent,'Pinned',pinned);
 if (continuation.length&&selected?.id!=='charter') librarySection(parent,'Continue reading',continuation);
 {
  if(selected){
   const back=document.createElement('button');
   const ancestor=available.find(s=>s.id===selected.parent);
   back.textContent='← '+(ancestor?.path||'Library');back.onclick=()=>openLibrary(ancestor?.id||'');parent.append(back);
  }
  const populated=new Set([...notes.map(note=>noteSpaceId(note)),...available.filter(space=>space.show_empty).map(space=>space.id)]);
  for(const space of available.slice().sort((a,b)=>b.path.split(' / ').length-a.path.split(' / ').length)){
   if(space.parent&&populated.has(space.id))populated.add(space.parent);
  }
  const links=available.filter(space=>(space.parent||'')===(selected?.id||'')&&(!space.parent||space.show_empty||populated.has(space.id))).map(space=>{
   const item=document.createElement('a');
   item.className='library-note space-row';
   item.href=noteUrl(null);
   const destination=new URL(item.href);
   destination.searchParams.set('space',space.id);
   item.href=destination.href;
   item.setAttribute('aria-label',space.name);
   const label=document.createElement('strong');
   label.append(markIcon(space.icon||'folder'),document.createTextNode(space.name));
   const arrow=document.createElement('span');
   arrow.className='space-arrow';
   arrow.setAttribute('aria-hidden','true');
   arrow.textContent='→';
   item.append(label,arrow);
   if (spaceDescription(space.id)) {
    const text=document.createElement('span');
    text.className='space-row-description';
    text.textContent=spaceDescription(space.id);
    item.append(text);
   }
   item.onclick=event=>{if (!event.metaKey&&!event.ctrlKey&&!event.shiftKey&&!event.altKey){event.preventDefault();openLibrary(space.id)}};
   setDropTarget(item,space.id);
   if(space.id!=='charter')setDraggable(item,'space',space.id);
   return item;
  });
  if(links.length)librarySection(parent,selected?'Subspaces':'Spaces',links);
 }
 if (homelab) {
  const sections=homelabSections.map(([label,topics])=>{
   const tab=document.createElement('a');
   tab.className='library-note';
   tab.textContent=label;
   const url=new URL(location.href);
   url.searchParams.delete('category');
   url.searchParams.delete('tag');
   if (activeSection?.[0]===label) {
    url.searchParams.delete('section');
    tab.setAttribute('aria-current','true');
   } else url.searchParams.set('section',label);
   const count=scoped.filter(note=>homelabSectionMatches(note,topics)).length;
   const detail=document.createElement('small');
   detail.className='space-row-description';
   detail.textContent=' · '+count+' notes';
   tab.append(detail);
   tab.href=url.href;
   tab.onclick=event=>{
    if (event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
    event.preventDefault();
    openRoute(url);
    drawLibrary();
    $('library-notes-heading')?.focus();
   };
   return tab;
  });
  librarySection(parent,'Browse Homelab',sections);
 }
 const added=scoped.filter(note=>note.created_at).sort((a,b)=>Date.parse(b.created_at)-Date.parse(a.created_at)).slice(0,8).map(libraryNote);
 if (added.length&&!workActivity&&selected?.id!=='charter') librarySection(parent,'Recently added',added);
 if (!selected) {
  const view=document.createElement('div');
  view.className='library-controls';
  const used=Object.entries(wikiCategories).filter(([id])=>notes.some(note=>note.category===id));
  view.append(librarySelect('Browse by category',[['','All categories'],...used],libraryCategory,'category'));
  const conversation=route.get('conversation')||'';
  const sessions=new Map();
  for (const note of notes) for(const [id,provider,title] of note.conversations||[])sessions.set(id,provider+' · '+title);
  if(sessions.size)view.append(librarySelect('Source conversation',[['','All conversations'],...[...sessions].sort((a,b)=>a[1].localeCompare(b[1]))],conversation,'conversation'));
  parent.append(view);
  const checkpoints=notes.filter(n=>n.checkpoint&&(!libraryCategory||n.category===libraryCategory));
  const topic=route.get('topic')||'',status=route.get('session-status')||'';
  if(checkpoints.length){
   const paths=new Set(checkpoints.flatMap(n=>n.checkpoint.topic.map((_,i)=>n.checkpoint.topic.slice(0,i+1).join(' / '))));
   view.append(librarySelect('Topic',[['','All topics'],...[...paths].sort().map(p=>[p,p])],topic,'topic'),
    librarySelect('Session status',[['','All session states'],['ongoing','Ongoing'],['resolved','Resolved'],['reopened','Reopened']],status,'session-status'));
  }
  if(libraryCategory||conversation||topic||status){
   const matches=notes.filter(note=>(!status||note.checkpoint?.status===status)&&(!topic||note.checkpoint?.topic.some((_,i)=>note.checkpoint.topic.slice(0,i+1).join(' / ')===topic))&&(!libraryCategory||note.category===libraryCategory)&&(!conversation||(note.conversations||[]).some(([id])=>id===conversation)));
   librarySection(parent,wikiCategories[libraryCategory]||'Conversation notes',matches.map(libraryNote),'No matching notes.');
  }
  const allTags=[...new Set(notes.flatMap(note=>Array.isArray(note.tags)?note.tags:[]))].sort();
  if(allTags.length){
   const controls=document.createElement('div');
   controls.className='library-controls';
   controls.append(librarySelect('Browse across spaces by tag',[['','Choose a tag'],...allTags.map(value=>[value,value])],libraryTag,'tag'));
   parent.append(controls);
   if(libraryTag)librarySection(parent,'Notes tagged '+libraryTag,notes.filter(note=>note.tags?.includes(libraryTag)).map(libraryNote),'No matching notes.');
  }
  return;
 }
 const controls=document.createElement('div');
 controls.className='library-controls';
 const categories=[...new Set(scoped.map(note=>groupFor(note)[1]))].sort();
 const tags=[...new Set(scoped.flatMap(note=>Array.isArray(note.tags)?note.tags:[]))].sort();
 controls.append(
  librarySelect('Category',[['','All categories'],...categories.map(value=>[value,value])],libraryCategory,'category'),
  librarySelect('Tag',[['','All tags'],...tags.map(value=>[value,value])],libraryTag,'tag'),
  librarySelect('Sort',[...(workActivity?[['newest','Newest first']]:[]),['title','Title'],['recent','Recently updated']],librarySort,'sort')
 );
 parent.append(controls);
 const filtered=scoped.filter(note=>(!activeSection||homelabSectionMatches(note,activeSection[1]))
  &&(!libraryCategory||groupFor(note)[1]===libraryCategory)&&(!libraryTag||note.tags?.includes(libraryTag)));
 filtered.sort((a,b)=>librarySort==='recent'?(String(b.updated||'').localeCompare(String(a.updated||''))||b.title.localeCompare(a.title)):
  librarySort==='newest'?b.title.localeCompare(a.title):a.title.localeCompare(b.title));
 const rows=[];
 const archives=new Map();
 for (const note of filtered) {
  if (note.type==='session'||note.type==='cron-archive') {
   const archiveDate=note.type==='cron-archive'?note.id.match(/\b\d{4}-\d{2}-\d{2}\b/)?.[0]:'';
   const month=String(archiveDate||note.updated||'').match(/^\d{4}-\d{2}/)?.[0]||'Undated';
   const key=groupFor(note)[1]+' · '+month;
   if (!archives.has(key)) archives.set(key,[]);
   archives.get(key).push(note);
  } else rows.push(libraryNote(note));
 }
 const archiveRows=[];
 for (const [label,entries] of [...archives].sort(([a],[b])=>b.localeCompare(a))) {
  const group=document.createElement('details');
  const summary=document.createElement('summary');
  summary.textContent=label+' · '+entries.length;
  group.open=archiveRows.length===0;
  group.append(summary,...entries.sort(newestArchiveFirst).map(libraryNote));
  archiveRows.push(group);
 }
 if (archiveRows.length) librarySection(parent,'Archive',archiveRows);
 if(rows.length||!archiveRows.length)librarySection(parent,activeSection?.[0]||'Notes',rows,'No notes match this view.');
 const listHeading=parent.lastElementChild.querySelector('h2');
 listHeading.id='library-notes-heading';
 listHeading.tabIndex=-1;
}
function updatePin() {
 const button=$('pin-note');
 button.disabled=!current?.id;
 const selected=pinnedNotes.has(current?.id);
 button.setAttribute('aria-pressed',String(selected));
 button.textContent=selected?'Unpin note':'Pin note';
}
$('pin-note').onclick=async()=>{
 const id=current?.id;
 if (!id) return;
 const pinned=!pinnedNotes.has(id);
 try {
  await api('notes/pin',{method:'POST',body:JSON.stringify({id,pinned})});
  if (pinned) pinnedNotes.add(id); else pinnedNotes.delete(id);
  updatePin();drawLibrary();
 } catch (error) { $('reader-status').textContent=error.message; }
};
$('library-link').onclick=event=>{event.preventDefault();openLibrary()};
$('edit-space-description').onclick=()=>{
 $('space-description-input').value=spaceDescriptions[librarySpaceId()]||'';
 $('space-description-error').textContent='';
 $('space-description-dialog').showModal();
};
$('cancel-space-description').onclick=()=>$('space-description-dialog').close();
$('space-description-form').onsubmit=async event=>{
 event.preventDefault();
 const id=librarySpaceId();
 const description=$('space-description-input').value.trim();
 try {
  await api('spaces/describe',{method:'POST',body:JSON.stringify({id,description})});
  spaceDescriptions[id]=description;
  $('space-description-dialog').close();
  drawLibrary();
 } catch(error) { $('space-description-error').textContent=error.message; }
};

let draftBaseline = '';
let publicationRequest = 0;
let conflictVersion = null;
const draftKey = id => 'mnemos:owner-draft:' + (id || 'new');
function readDraft(id) {
 try {
  const draft = JSON.parse(localStorage.getItem(draftKey(id)));
  if (draft && typeof draft.markdown === 'string' && draft.markdown.length <= 100000) return draft;
 } catch {}
 return null;
}
function clearDraft(id, matchingMarkdown) {
 try {
  if (matchingMarkdown === undefined || readDraft(id)?.markdown === matchingMarkdown) localStorage.removeItem(draftKey(id));
 } catch {}
}
function persistDraft() {
 if (!current || current.kind !== 'owner' || current.read_only || !dirty || !$('reader').hidden) return;
 const markdown = $('content').value;
 if (markdown === draftBaseline && !draftSpace) return;
 try {
  localStorage.setItem(draftKey(current.id),JSON.stringify({
   markdown, revision:current.revision || null, space:draftSpace, updated:Date.now()
  }));
 } catch {}
}
function showAvailableDraft() {
 const draft = current?.read_only ? null : readDraft(current?.id);
 const available = !!draft && draft.markdown !== (current ? draftBaseline : '');
 $('draft-recovery').hidden = !available;
 if (available) {
  $('draft-recovery-status').textContent = 'An unsaved draft is available on this browser.';
 }
}
function applyDraft(draft) {
 $('content').value = draft.markdown;
 const safe = visualSafe(draft.markdown);
 chooseMode(!safe,!safe);
 if (!current.id && typeof draft.space === 'string') {
  draftSpace = draft.space;
  refreshSpaceSelect();
 }
 dirty = true;
 setReading(false);
 $('draft-recovery').hidden = true;
 update();
}
$('recover-draft').onclick = async () => {
 const draft = readDraft(current?.id);
 if (!draft || current?.read_only) return;
 if (!current) newNote();
 if (!current) return;
 const changed = current.id && draft.revision !== current.revision;
 if (changed) {
  const latest = current;
  current = {...current, revision:draft.revision};
  applyDraft(draft);
  await showRevisionConflict(latest);
 } else applyDraft(draft);
};
$('discard-draft').onclick = () => {
 if (!confirm('Discard this unsaved draft from this browser?')) return;
 clearDraft(current?.id);
 $('draft-recovery').hidden = true;
};
async function showRevisionConflict(latest=null) {
 conflictVersion = null;
 $('conflict-saved').textContent = '';
 $('conflict-draft').textContent = $('content').value;
 $('conflict-use-revision').disabled = true;
 $('revision-conflict-status').textContent = 'Loading the latest saved version…';
 if (!$('revision-conflict').open) $('revision-conflict').showModal();
 try {
  conflictVersion = latest || await api('notes/' + encodeURIComponent(current.id));
  $('conflict-saved').textContent = conflictVersion.markdown;
  $('revision-conflict-status').textContent = 'Compare both versions. Using the latest revision as a base keeps your draft open for review before saving.';
  $('conflict-use-revision').disabled = false;
 } catch {
  $('revision-conflict-status').textContent = 'The saved version is unavailable. Your draft is still available to edit or save as a new note.';
 }
}
$('conflict-close').onclick = () => $('revision-conflict').close();
$('conflict-use-revision').onclick = () => {
 if (!conflictVersion || conflictVersion.id !== current?.id) return;
 current = {...current,revision:conflictVersion.revision,markdown:conflictVersion.markdown};
 draftBaseline = conflictVersion.markdown;
 $('revision-conflict').close();
 persistDraft();
};
$('conflict-copy').onclick = () => {
 if (saving || !current) return;
 const markdown = $('content').value;
 const previousDraft = readDraft(null);
 if (previousDraft && previousDraft.markdown !== markdown && !confirm('Replace the existing unsaved new-note draft on this browser?')) return;
 $('revision-conflict').close();
 history.pushState(null,'',noteUrl(null));
 draftSpace = '';
 show({id:null,kind:'owner',markdown:'# Untitled\n\n'});
 applyDraft({markdown,space:''});
};
document.querySelectorAll('[data-format]').forEach(b=>b.addEventListener('click',()=>visual.run(b.dataset.format)));$('source-toggle').onclick=()=>{if(sourceMode){if(!visualSafe($('content').value)){setError('This note contains formatting the visual editor cannot safely preserve. Continue in source mode.');return}chooseMode(false);setError('');visual.focus()}else{chooseMode(true);$('content').focus()}};
$('content').addEventListener('input',()=>{dirty=true;update();scheduleInlineWiki()});$('search').addEventListener('input',drawList);$('new-note').onclick=newNote;$('empty-new').onclick=newNote;$('save').onclick=()=>save();$('reviewed').onclick=()=>save(true);$('preview-button').onclick=()=>{previewing=!previewing;$('preview').hidden=!previewing;$('preview-button').setAttribute('aria-pressed',String(previewing));update()};window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue=''}});load();

$('attach').onclick=()=>{if(current&&!current.read_only)$('file-input').click()};
let activeUpload;
let lastUpload;
$('file-input').onchange=event=>{
 const file=event.target.files[0];
 event.target.value='';
 if(!file||!current||current.read_only)return;
 lastUpload={file,navigation:navigationRequest};
 uploadAttachment(lastUpload);
};
$('upload-cancel').onclick=()=>activeUpload?.abort();
$('upload-retry').onclick=()=>{if(lastUpload)uploadAttachment(lastUpload)};
function uploadAttachment(task){
 if(activeUpload||task.navigation!==navigationRequest||!current||current.read_only)return;
 if(!task.file.size||task.file.size>1024*1024*1024){setError('Choose a non-empty file of 1 GiB or smaller.');return}
 const xhr=new XMLHttpRequest();
 activeUpload=xhr;
 const status=$('upload-status');
 const meter=$('upload-progress');
 $('upload-panel').hidden=false;
 $('upload-retry').hidden=true;
 $('upload-cancel').hidden=false;
 $('attach').disabled=true;
 meter.hidden=false;
 meter.removeAttribute('value');
 status.textContent='Uploading '+task.file.name+'…';
 function finish(message,retry=false){
  activeUpload=null;
  status.textContent=message;
  meter.hidden=true;
  $('upload-cancel').hidden=true;
  $('upload-retry').hidden=!retry||task.navigation!==navigationRequest;
  $('attach').disabled=!!current?.read_only;
 }
 xhr.open('POST','/wiki-editor/api/upload');
 xhr.timeout=300000;
 xhr.setRequestHeader('Content-Type','application/octet-stream');
 xhr.setRequestHeader('X-Mnemos-Editor','1');
 xhr.setRequestHeader('X-Mnemos-Filename',encodeURIComponent(task.file.name));
 xhr.upload.onprogress=event=>{
  if(event.lengthComputable){meter.max=event.total;meter.value=event.loaded;}
 };
 xhr.onerror=()=>finish('Upload connection failed.',true);
 xhr.ontimeout=()=>finish('Upload timed out.',true);
 xhr.onabort=()=>finish('Upload cancelled.',true);
 xhr.onload=async()=>{
  let saved;
  try{saved=JSON.parse(xhr.responseText)}catch{finish('Upload returned an invalid response.',true);return}
  if(xhr.status<200||xhr.status>=300){finish(saved.error||'Upload failed.',true);return}
  if(task.navigation!==navigationRequest||!current||current.read_only||reading){
   finish('File uploaded. It is available in Manage files.');
   await load();
   return;
  }
  if(sourceMode){
   const area=$('content');
   const name=saved.name.replace(/[\\\[\]]/g,'_');
   const insertion=(saved.mime.startsWith('image/')?'!':'')+'['+name+']('+saved.url+')';
   area.setRangeText(insertion,area.selectionStart,area.selectionEnd,'end');
   dirty=true;update();area.focus();
  }else visual.insertAttachment(saved);
  finish('File uploaded. Save this note to link it.');
  await load();
 };
 xhr.send(task.file);
}

function refreshSpaceSelect(){const id=current?.id,entry=notes.find(n=>n.id===id);for(const select of [$('space-select'),$('reader-space-select')]){select.replaceChildren();for(const [value,label] of [['','Automatic'],...spaces.map(s=>[s.id,s.path])]){const option=document.createElement('option');option.value=value;option.textContent=label;select.append(option)}select.disabled=!current||saving||!!current.lock||entry?.movable===false;select.value=id?(entry?.assigned_workspace||''):draftSpace;}}
async function moveSpace(event){
 if(!current?.id){draftSpace=event.target.value;refreshSpaceSelect();persistDraft();return}
 try{
  await applyMove('note',current.id,event.target.value||null);
  $('reader-status').textContent='Space updated.';
 }catch(error){setError(error.message);refreshSpaceSelect()}
}
$('space-select').onchange=moveSpace;
$('reader-space-select').onchange=moveSpace;
function newSpace(spaceId=librarySpaceId()){$('space-error').hidden=true;$('space-error').textContent='';const parent=$('space-parent');parent.replaceChildren(new Option('Mnemos',''),...spaces.map(s=>new Option(s.path,s.id)));parent.value=spaceId||'';$('space-dialog').showModal();$('space-name').focus()}$('new-space').onclick=()=>newSpace();$('cancel-space').onclick=()=>$('space-dialog').close();$('space-form').onsubmit=async e=>{e.preventDefault();try{const space=await api('spaces',{method:'POST',body:JSON.stringify({name:$('space-name').value,parent:$('space-parent').value||null})});$('space-dialog').close();$('space-name').value='';await load();openLibrary(space.id)}catch(err){$('space-error').textContent=err.message;$('space-error').hidden=false}};

function resultRow(title, path, excerpt='') {
 const button=document.createElement('button');
 button.className='wiki-result';
 button.type='button';
 const label=document.createElement('strong');
 label.textContent=title;
 const where=document.createElement('small');
 where.textContent=path;
 button.append(label,where);
 if (excerpt) {
  const detail=document.createElement('span');
  detail.textContent=excerpt;
  button.append(detail);
 }
 return button;
}
let linkSelected=null, linkSpace='';
const linkOpen=new Set(['recent']);
function drawLinkChoices(){
 const q=$('link-search').value.trim().toLocaleLowerCase(),list=$('link-groups');list.replaceChildren();
 const ranked=rankLinkNotes(q);
 const scopes=librarySpaces().filter(space=>!space.parent&&ranked.some(note=>inSpace(note,space.id)));
 const side=$('link-spaces');
 side.replaceChildren();
 for (const space of [{id:'',name:'All spaces'},...scopes]) {
  const button=document.createElement('button');
  button.type='button';
  button.dataset.space=space.id;
  button.textContent=space.name;
  button.setAttribute('aria-pressed',String(linkSpace===space.id));
  button.onclick=()=>{
   linkSpace=space.id;
   if (linkSpace) linkOpen.add('link:'+space.id);
   drawLinkChoices();
   [...side.children].find(item=>item.dataset.space===space.id)?.focus();
  };
  side.append(button);
 }
 const eligible=ranked.filter(note=>!linkSpace||inSpace(note,linkSpace));
 const byId=new Map(eligible.map(n=>[n.id,n]));
 const addNote=(parent,n)=>{
  const b=resultRow(n.title,groupFor(n).join(' / '),n.preview);
  b.classList.add('link-choice');
  b.setAttribute('aria-label',n.title);
  b.setAttribute('aria-pressed',String(linkSelected===n.id));
  b.onclick=()=>{
   linkSelected=n.id;
   loadPickerHeadings(n.id);
   $('link-selection').textContent='Selected: '+n.title;
   $('insert-link').disabled=false;
   list.querySelectorAll('.link-choice').forEach(x=>x.setAttribute('aria-pressed',String(x.dataset.id===n.id)));
  };
  b.dataset.id=n.id;
  parent.append(b);
 };
 const section=(parent,label,key,count)=>{const d=document.createElement('details');d.className='link-group';d.open=!!q||linkOpen.has(key);const summary=document.createElement('summary');summary.textContent=label+' · '+count;d.append(summary);d.addEventListener('toggle',()=>{if(!q){if(d.open)linkOpen.add(key);else linkOpen.delete(key)}});parent.append(d);return d};
 const recent=recentEntries().filter(x=>x.kind==='note'&&byId.has(x.id));if(recent.length){const d=section(list,'Recent','recent',recent.length);for(const n of recent)addNote(d,byId.get(n.id))}
 drawSpaceTree(list,eligible,q,addNote,linkOpen,false,'link');
 if(!eligible.length){const empty=document.createElement('p');empty.className='hint';empty.textContent=q?'No matching notes.':'No other notes available.';list.append(empty)}
}
$('link-note').onclick=()=>{if(!current||current.read_only)return;linkSelected=null;linkSpace='';$('link-heading-label').hidden=true;$('link-search').value='';$('link-selection').textContent='Select a note to link.';$('insert-link').disabled=true;drawLinkChoices();$('link-dialog').showModal();$('link-search').focus()};$('link-search').oninput=drawLinkChoices;
$('link-dialog').addEventListener('keydown',event=>{
 const query=$('link-search');
 const choices=[...$('link-groups').querySelectorAll('.link-choice')].filter(button=>button.getClientRects().length);
 const index=choices.indexOf(document.activeElement);
 if (!choices.length||(index<0&&document.activeElement!==query)) return;
 if (event.key==='ArrowDown'||event.key==='ArrowUp') {
  event.preventDefault();
  const next=index+(event.key==='ArrowDown'?1:-1);
  (next<0?query:choices[Math.min(next,choices.length-1)]).focus();
 } else if (event.key==='Enter'&&document.activeElement===query) {
  event.preventDefault();
  choices[0].click();
  choices[0].focus();
 }
});
$('cancel-link').onclick=()=>$('link-dialog').close();$('link-form').onsubmit=e=>{e.preventDefault();const note=notes.find(n=>n.id===linkSelected);if(!note)return;const target=wikiTarget(note,$('link-heading').value);$('link-dialog').close();if(sourceMode){const area=$('content');area.setRangeText('[['+target+']]',area.selectionStart,area.selectionEnd,'end');dirty=true;update();area.focus()}else visual.insertWiki(target)};

$('edit-note').onclick=()=>{if(current&&!current.read_only)setReading(false)};
$('reader-body').addEventListener('click',e=>{const a=e.target.closest('[data-wiki-id]');if(!a||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;const id=a.dataset.wikiId;if(notes.some(n=>n.id===id)){e.preventDefault();openNote(id,{fragment:new URL(a.href).hash})}});

function showManageSpaces(){const list=$('manage-list');list.replaceChildren();$('manage-error').hidden=true;for(const space of spaces.filter(s=>s.custom||!s.parent)){if(!space.custom){const button=document.createElement('button');button.textContent=space.path;button.onclick=()=>{$('manage-dialog').close();openLibrary(space.id)};list.append(button);continue}const row=document.createElement('div');row.className='manage-row';const input=document.createElement('input');input.value=space.name;input.maxLength=60;input.setAttribute('aria-label','Space name');const rename=document.createElement('button');rename.textContent='Rename';rename.onclick=async()=>{try{await api('spaces/rename',{method:'POST',body:JSON.stringify({id:space.id,name:input.value})});await load();showManageSpaces()}catch(e){$('manage-error').textContent=e.message;$('manage-error').hidden=false}};const remove=document.createElement('button');remove.textContent='Move to trash';remove.onclick=()=>{$('manage-dialog').close();trashSpace(space)};row.append(input,rename,remove);list.append(row)}}
$('manage-spaces').onclick=()=>{showManageSpaces();$('manage-dialog').showModal()};$('close-manage').onclick=()=>$('manage-dialog').close();

let fileInventory=[];
function drawFileInventory(){
 const list=$('files-list');
 list.replaceChildren();
 const query=$('find-file').value.trim().toLocaleLowerCase();
 const groups=new Map();
 const titles=new Map(notes.map(note=>[note.id,note.title]));
 for(const file of fileInventory){
  const used=(file.notes||[]).map(id=>({id,title:titles.get(id)||id.split('/').at(-1)}));
  if(![file.name,...used.map(note=>note.title)].some(value=>value.toLocaleLowerCase().includes(query)))continue;
  const group=used.length?'Linked to notes':file.referenced?'Retained by history or recovery':'Uploaded, not linked';
  if(!groups.has(group))groups.set(group,[]);
  const row=document.createElement('div');row.className='file-inventory-item';
  const href='/wiki-editor/api/files/'+encodeURIComponent(file.id);
  const link=document.createElement('a');link.href=href;link.textContent=file.name;
  const size=file.size>=1048576?(file.size/1048576).toFixed(1)+' MiB':file.size>=1024?(file.size/1024).toFixed(1)+' KiB':file.size+' B';
  const meta=document.createElement('p');meta.className='hint';
  meta.textContent=size+' · '+(file.published===null?'Graph status unavailable':file.published?'In published graph':'Absent from published graph');
  row.append(link,meta);
  if(file.mime?.startsWith('image/')){
   const image=document.createElement('img');
   image.src=href;image.alt='Preview of '+file.name;image.loading='lazy';
   row.append(image);
  }
  for(const note of used){
   const noteLink=libraryNote(note);
   const open=noteLink.onclick;
   noteLink.onclick=event=>{if(!event.metaKey&&!event.ctrlKey&&!event.shiftKey&&!event.altKey)$('files-dialog').close();open(event)};
   row.append(noteLink);
  }
  if(file.retained){const retention=document.createElement('p');retention.textContent='Also retained by history or recovery.';row.append(retention)}
  if(!file.referenced){
   const remove=document.createElement('button');remove.type='button';remove.textContent='Delete unused file';
   remove.onclick=async()=>{
    if(!confirm('Permanently delete this unused file?'))return;
    try{await api('files/delete',{method:'POST',body:JSON.stringify({id:file.id})});await showFiles();await load()}
    catch(error){$('files-error').textContent=error.message;$('files-error').hidden=false}
   };
   row.append(remove);
  }
  groups.get(group).push(row);
 }
 for(const [title,rows] of groups)librarySection(list,title,rows,'');
 if(!groups.size)list.textContent=query?'No matching files.':'No files uploaded.';
}
async function showFiles(){
 const list=$('files-list');
 list.textContent='Checking files…';
 $('files-error').hidden=true;
 try{
  for(;;){
   try {
    const data=await api('files');
    if(!$('files-dialog').open)return;
    fileInventory=data.files;
    drawFileInventory();
    return;
   } catch(error){
    if(error.status!==409&&error.status!==503)throw error;
    if(!$('files-dialog').open)return;
    list.textContent='Wiki is refreshing. Checking files again shortly…';
    await new Promise(resolve=>setTimeout(resolve,5000));
   }
  }
 }catch(error){list.replaceChildren();$('files-error').textContent=error.message;$('files-error').hidden=false}
}
$('find-file').oninput=drawFileInventory;
$('manage-files').onclick=()=>{$('files-dialog').showModal();showFiles()};$('close-files').onclick=()=>$('files-dialog').close();

function askDelete(){if(!current?.id||current.kind!=='owner'||saving)return;$('delete-confirm').value='';$('delete-status').textContent='';$('delete-dialog').showModal();$('delete-confirm').focus()}
$('delete-reader').onclick=askDelete;$('delete-editor').onclick=askDelete;$('cancel-delete').onclick=()=>$('delete-dialog').close();$('delete-form').onsubmit=async e=>{e.preventDefault();if($('delete-confirm').value!=='DELETE'){$('delete-status').textContent='Type DELETE to confirm.';return}const id=current?.id,revision=current?.revision;if(!id||current.kind!=='owner')return;$('confirm-delete').disabled=true;$('cancel-delete').disabled=true;try{for(;;){try{await api('notes/delete',{method:'POST',body:JSON.stringify({id,revision})});break}catch(err){if(err.status!==503)throw err;$('delete-status').textContent='Wiki is refreshing. Deletion will retry automatically.';await new Promise(resolve=>setTimeout(resolve,5000))}}$('delete-dialog').close();history.replaceState(null,'',noteUrl(null));current=null;dirty=false;reading=false;showWorkspace();$('library-status').hidden=false;$('library-status').textContent='Note moved to Trash.';await load()}catch(err){$('delete-status').textContent=err.message}finally{$('confirm-delete').disabled=false;$('cancel-delete').disabled=false}};

const searchDialog = $('workspace-search-dialog');
const searchQuery = $('workspace-query');
const searchResults = $('workspace-search-results');
const searchStatus = $('workspace-search-status');
const searchFilters = ['space', 'type', 'source'];
let searchTimer;
let searchRequest;
function setSearchOptions(select, values) {
 const value = select.value;
 select.replaceChildren(select.options[0]);
 for (const [id, label] of values) select.append(new Option(label, id));
 select.value = [...select.options].some(option => option.value === value) ? value : '';
}
function scheduleWorkspaceSearch() {
 clearTimeout(searchTimer);
 searchRequest?.abort();
 searchResults.replaceChildren();
 searchStatus.textContent = searchQuery.value.trim() ? 'Searching…' : 'Enter a title or words from a note.';
 searchTimer = setTimeout(runWorkspaceSearch, 200);
}
async function runWorkspaceSearch() {
 const request = new AbortController();
 searchRequest = request;
 const q = searchQuery.value.trim();
 const params = new URLSearchParams({q});
 for (const key of searchFilters) params.set(key, $('workspace-filter-' + key).value);
 try {
  const data = await api('search?' + params, {signal: request.signal});
  if (request.signal.aborted || !searchDialog.open) return;
  setSearchOptions($('workspace-filter-space'), Object.entries(data.spaces));
  setSearchOptions($('workspace-filter-type'), data.types.map(type => [type, groupLabel(type)]));
  searchStatus.textContent = !q ? 'Enter a title or words from a note.' :
   data.results.length ? (data.results.length === 30 ? 'Showing the first 30 matches.' : data.results.length + ' matches.') : 'No matching notes.';
  for (const note of data.results) {
   const item = document.createElement('li');
   const path = [data.spaces[note.space] || note.space, groupLabel(note.type), note.source === 'owner' ? 'Owner note' : 'Generated', note.matched_alias?'Alias: '+note.matched_alias:''].filter(Boolean).join(' / ');
   const button = resultRow(note.title,path,note.snippet);
   button.onclick = () => {
    if (!confirmDiscard()) return;
    searchDialog.close();
    openNote(note.id, {checkDraft:false});
   };
   item.append(button);
   searchResults.append(item);
  }
 } catch (error) {
  if (!request.signal.aborted) searchStatus.textContent = error.message;
 }
}
function openWorkspaceSearch() {
 if (searchDialog.open) return;
 searchDialog.showModal();
 searchQuery.focus();
 scheduleWorkspaceSearch();
}
$('open-search').onclick = openWorkspaceSearch;
$('close-workspace-search').onclick = () => searchDialog.close();
searchDialog.addEventListener('close', () => {
 clearTimeout(searchTimer);
 searchRequest?.abort();
 $('open-search').focus();
});
searchQuery.addEventListener('input', scheduleWorkspaceSearch);
for (const key of searchFilters) $('workspace-filter-' + key).addEventListener('change', scheduleWorkspaceSearch);
searchDialog.addEventListener('keydown', event => {
 const buttons = [...searchResults.querySelectorAll('button')];
 const index = buttons.indexOf(document.activeElement);
 if (!buttons.length || (index < 0 && document.activeElement !== searchQuery)) return;
 if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
  event.preventDefault();
  if (event.key === 'ArrowUp' && index === 0) searchQuery.focus();
  else buttons[Math.max(0, Math.min(buttons.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1)))].focus();
 } else if (event.key === 'Enter' && document.activeElement === searchQuery) {
  event.preventDefault();
  buttons[0].click();
 }
});
document.addEventListener('keydown', event => {
 if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k'
     && !document.querySelector('dialog[open]:not(#workspace-search-dialog)')) {
  event.preventDefault();
  openWorkspaceSearch();
 }
});
const launchUrl = new URL(location.href);
if (launchUrl.searchParams.has('search')) {
 launchUrl.searchParams.delete('search');
 history.replaceState(null, '', launchUrl);
 $('open-search').focus();
 openWorkspaceSearch();
}

showAvailableDraft();

async function refreshPublication() {
 const id = current?.id;
 const revision = current?.revision;
 const readerStatus = $('reader-publication');
 if (!id || current.kind !== 'owner') {
  readerStatus.hidden = true;
  return;
 }
 if (document.hidden) return;
 const request = ++publicationRequest;
 try {
  const data = await api('publication?' + new URLSearchParams({id}));
  if (request !== publicationRequest || current?.id !== id || current.revision !== revision) return;
  const currentIsPublished = data.saved_revision === revision && data.published_revision === revision;
  const label = currentIsPublished ? 'Published' :
   data.saved_revision === revision ? 'Saved to vault · publication pending' : 'A newer saved revision is available.';
  readerStatus.textContent = label;
  readerStatus.hidden = false;
  if (!dirty && !saving) $('index-status').textContent = label;
 } catch {
  if (request !== publicationRequest || current?.id !== id) return;
  readerStatus.textContent = 'Publication status unavailable';
  readerStatus.hidden = false;
 }
}
setInterval(refreshPublication, 10000);
document.addEventListener('visibilitychange', refreshPublication);


function headingSlug(text) {
 return text.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'') || 'section';
}
function conversationPanel(note) {
 const host=$('conversation-sources');
 host.replaceChildren();
 const sources=new Map((note.conversation_sources||[]).filter(ref=>!(note.checkpoint?.content_policy==='reviewed-claims'&&ref.version===note.checkpoint.version)).map(ref=>[ref.version,ref]));
 host.hidden=!sources.size&&!host.children.length;
 for(const ref of sources.values()){
  const details=document.createElement('details'), title=document.createElement('summary');
  title.textContent='Read source conversation · '+ref.provider+' · '+ref.title;
  details.append(title);host.append(details);
  let page=[0,0],busy=false;
  const more=document.createElement('button');more.textContent='Load more';
  async function read(){
   if(busy||!page)return;
   busy=true;more.disabled=true;
   try{
    const params=new URLSearchParams({id:note.id,version:ref.version,start:page[0],offset:page[1]});
    const result=await api('conversation?'+params);
    more.remove();
    for(const turn of result.turns){
     const label=document.createElement('strong'),text=document.createElement('pre');
     label.textContent=turn.role+' · '+turn.id;
     text.style.whiteSpace='pre-wrap';text.style.overflowWrap='anywhere';text.textContent=turn.text;
     details.append(label,text);
     for(const action of turn.actions||[]){
      const row=document.createElement('p');row.textContent=[action.tool,action.event,action.call_id].filter(Boolean).join(' · ');details.append(row);
     }
     for(const file of turn.attachments||[]){
      const row=document.createElement('p');row.textContent='Attachment · '+(file.name||file.type);details.append(row);
     }
    }
    page=result.next;
    if(page)details.append(more);
   }catch{more.textContent='Retry loading conversation';details.append(more)}
   finally{busy=false;more.disabled=false}
  }
  more.onclick=read;
  details.ontoggle=()=>{if(details.open&&details.children.length===1)read()};
 }
}
function enhanceReader() {
 if(current)conversationPanel(current);
 const outline=$('reader-outline');
 const body=$('reader-body');
 scrollReaderTables(body);
 const used=new Set();
 const headings=[...body.querySelectorAll('h1,h2,h3,h4,h5,h6')];
 const metadata=notes.find(note=>note.id===current.id)||{};
 const title=$('reader-title');
 const first=headings[0];
 title.textContent=metadata.title || (first?.matches('h1') ? first.textContent : 'Untitled');
 title.parentElement.querySelector('.reader-title-anchor')?.remove();
 outline.replaceChildren();
 for (let heading of headings) {
  const base='heading-'+headingSlug(heading.textContent);
  let id=base;
  for(let count=2;used.has(id);count++)id=base+'-'+count;
  used.add(id);
  if (heading===first && heading.matches('h1') && heading.textContent.trim()===title.textContent.trim()) {
   title.before(Object.assign(document.createElement('span'),{id,className:'reader-title-anchor'}));
   heading.remove();
   continue;
  }
  if (heading.matches('h1')) {
   const secondary=document.createElement('h2');
   secondary.append(...heading.childNodes);
   heading.replaceWith(secondary);
   heading=secondary;
  }
  heading.id=id;
  const link=document.createElement('a');
  link.href='#'+id;
  link.textContent=heading.textContent;
  outline.append(link);
 }
 const contents=$('reader-contents');
 contents.hidden=outline.childElementCount<2;
 contents.open=wideReader.matches;
 updateReaderMetadata();
 const source=$('reader-source');
 source.hidden=true;
 if (current.source_url) {
  source.href=current.source_url;
  source.title='Open the published note';
  source.hidden=false;
 }
 if(current.lock){
  const lock=markIcon('lock');
  lock.classList.add('note-lock',current.lock);
  title.prepend(lock);
 }
}
function updateReaderMetadata(){
 const metadata=notes.find(note=>note.id===current?.id)||{};
 const model=current.note_model||{};
 const provenance={
  'owner-authored':'Owner-authored note',
  'generated-summary':'Generated summary',
  'source-record':'Generated source record'
 };
 $('reader-metadata').textContent=[
  provenance[model.provenance] || (current.kind==='owner'?'Owner-authored note':'Generated'),
  model.type ? groupLabel(model.type) : '',
  (model.updated||current.updated||metadata.updated)?'Updated '+(model.updated||current.updated||metadata.updated):'',
  current.read_only?'Read-only':'Editable',
  model.space?.space_name||'',
  metadata.tags?.length?'Tags: '+metadata.tags.join(', '):''
 ].filter(Boolean).join(' · ');
}
const wideReader=window.matchMedia('(min-width: 1080px)');
wideReader.addEventListener('change',event=>{$('reader-contents').open=event.matches});
function followReaderFragment() {
 const target=location.hash.slice(1);
 if(target && /^heading-[a-z0-9-]+$/.test(target)) {
  document.getElementById(target)?.scrollIntoView({block:'start'});
  return;
 }
 const ref=new URLSearchParams(location.search).get('ref');
 if(!ref)return;
 const linked=[...$('reader-body').querySelectorAll('a[data-wiki-id]')].find(link=>link.dataset.wikiId===ref);
 if(!linked)return;
 const previous=[...$('reader-body').querySelectorAll('h1,h2,h3,h4,h5,h6')].filter(heading=>
  heading.compareDocumentPosition(linked)&Node.DOCUMENT_POSITION_FOLLOWING).at(-1);
 if(previous){
  const url=new URL(location.href);
  url.hash=previous.id;
  history.replaceState(null,'',url);
 }
 linked.scrollIntoView({block:'center'});
 linked.focus({preventScroll:true});
}
let contextRequest=0;
function contextVisibility(show) {
 $('reader-context').hidden=!show;
 $('reader-context-toggle').setAttribute('aria-expanded',String(show));
 if(show){$('reader-context-close').focus();refreshNoteContext();}
 else {
  ++contextRequest;
  $('reader-context-toggle').focus();
 }
}
$('reader-context-toggle').onclick=()=>contextVisibility($('reader-context').hidden);
$('reader-context-close').onclick=()=>contextVisibility(false);
$('reader-context').addEventListener('keydown',event=>{
 if(event.key==='Escape'){event.stopPropagation();contextVisibility(false)}
});
async function refreshNoteContext() {
 const id=current?.id;
 if(!id)return;
 const request=++contextRequest;
 const content=$('reader-context-content');
 content.textContent='Loading relationships…';
 try {
  const data=await api('context?'+new URLSearchParams({id}));
  if(request!==contextRequest||current?.id!==id)return;
  content.replaceChildren();
  function relationshipSection(label,rows,backlink=false){
   const links=rows.map(row=>{
    const link=document.createElement('a');
    link.className='library-note';
    link.textContent=row.title;
    const destination=noteUrl(row.id);
    if(backlink)destination.searchParams.set('ref',id);
    link.href=destination;
    link.onclick=event=>{
     if(event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
     event.preventDefault();openNote(row.id,{ref:backlink?id:''});
    };
    return link;
   });
   librarySection(content,label,links,'No '+label.toLowerCase()+'.');
  }
  const freshness=document.createElement('p');
  freshness.className='hint';
  freshness.textContent=[data.source_date?'Source updated '+data.source_date:'',data.published_at?'Wiki refreshed '+new Date(data.published_at).toLocaleString():''].filter(Boolean).join(' · ');
  if(freshness.textContent)content.append(freshness);
  relationshipSection('Backlinks',data.backlinks,true);
  relationshipSection('Outgoing links',data.outgoing);
  if(data.same_space?.length)relationshipSection('In this space',data.same_space);
  librarySection(content,'Sources',data.sources.map(source=>{
   const link=document.createElement('a');link.href=source.url;link.textContent=source.label;link.className='library-note';return link;
  }),current.kind==='owner'?'Owner-authored note.':'No published source available.');
  if(data.links.length)renderLocalGraph(content,data);
 } catch(error) {
  if(request===contextRequest)content.textContent=error.message;
 }
}
function renderLocalGraph(parent,data) {
 const section=document.createElement('section');
 section.className='library-section';
 const heading=document.createElement('h2');heading.textContent='Local graph';
 const depth=document.createElement('select');
 depth.setAttribute('aria-label','Local graph distance');
 depth.add(new Option('One hop','1'));depth.add(new Option('Two hops','2'));
 const view=document.createElement('div');
 section.append(heading,depth,view);
 parent.append(section);
 function draw(){
  view.replaceChildren();
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg');
  svg.setAttribute('viewBox','0 0 240 240');svg.setAttribute('role','img');
  svg.setAttribute('aria-label','Connections around this note');
  const points=new Map();
  for(let hop=0;hop<=Number(depth.value);hop++){
   const layer=data.nodes.filter(node=>node.depth===hop);
   layer.forEach((node,index)=>{
    const angle=index/Math.max(layer.length,1)*Math.PI*2;
    const radius=hop*51;
    points.set(node.id,{x:120+Math.cos(angle)*radius,y:120+Math.sin(angle)*radius,node});
   });
  }
  for(const edge of data.links){
   const a=points.get(edge.source),b=points.get(edge.target);
   if(!a||!b)continue;
   const line=document.createElementNS(ns,'line');
   for(const [key,value] of Object.entries({x1:a.x,y1:a.y,x2:b.x,y2:b.y}))line.setAttribute(key,value);
   svg.append(line);
  }
  for(const {x,y,node} of points.values()){
   const circle=document.createElementNS(ns,'circle');
   circle.setAttribute('cx',x);circle.setAttribute('cy',y);circle.setAttribute('r',node.depth?5:8);
   const title=document.createElementNS(ns,'title');title.textContent=node.title;circle.append(title);
   svg.append(circle);
  }
  view.append(svg);
  if(Number(depth.value)===2){
   const linked=[...points.values()].filter(({node})=>node.depth===2).map(({node})=>libraryNote(node));
   librarySection(view,'Two hops away',linked,'No additional notes.');
  }
  if(data.limited){const p=document.createElement('p');p.textContent='Showing a subset of the busiest connections.';view.append(p)}
 }
 depth.onchange=draw;
 draw();
}
const desktopSidebar=$('desktop-sidebar-toggle');
const workspaceShell=document.querySelector('.workspace');
const sidebarResize=$('sidebar-resize');
if(sidebarResize){
 const minimum=220,defaultWidth=248;
 const maximum=()=>Math.min(560,Math.floor(window.innerWidth*.58));
 let preferredWidth=Number(readLocal('sidebar-width',defaultWidth))||defaultWidth;
 let drag=null;
 const resize=(requested,persist=false)=>{
  const width=Math.round(Math.max(minimum,Math.min(requested,maximum())));
  workspaceShell.style.setProperty('--sidebar-width',width+'px');
  sidebarResize.setAttribute('aria-valuemin',String(minimum));
  sidebarResize.setAttribute('aria-valuemax',String(maximum()));
  sidebarResize.setAttribute('aria-valuenow',String(width));
  if(persist){
   preferredWidth=width;
   writeLocal('sidebar-width',width);
  }
 };
 sidebarResize.onpointerdown=event=>{
  if(event.button!==0||!event.isPrimary)return;
  const width=$('wiki-sidebar').getBoundingClientRect().width;
  drag={id:event.pointerId,x:event.clientX,width};
  sidebarResize.setPointerCapture(event.pointerId);
  sidebarResize.dataset.dragging='';
  workspaceShell.dataset.sidebarResizing='';
  event.preventDefault();
 };
 sidebarResize.onpointermove=event=>{
  if(event.pointerId===drag?.id)resize(drag.width+event.clientX-drag.x);
 };
 const finishDrag=event=>{
  if(event.pointerId!==drag?.id)return;
  resize(Number(sidebarResize.getAttribute('aria-valuenow')),true);
  drag=null;
  delete sidebarResize.dataset.dragging;
  delete workspaceShell.dataset.sidebarResizing;
 };
 sidebarResize.onpointerup=finishDrag;
 sidebarResize.onlostpointercapture=finishDrag;
 sidebarResize.onkeydown=event=>{
  const width=Number(sidebarResize.getAttribute('aria-valuenow'));
  const next={ArrowLeft:width-16,ArrowRight:width+16,Home:minimum,End:maximum()}[event.key];
  if(next!==undefined){event.preventDefault();resize(next,true)}
 };
 window.addEventListener('resize',()=>resize(preferredWidth));
 resize(preferredWidth);
}
function setDesktopSidebar(open){
 workspaceShell.classList.toggle('sidebar-collapsed',!open);
 desktopSidebar.setAttribute('aria-expanded',String(open));
 const label=open?'Collapse sidebar':'Expand sidebar';
 desktopSidebar.setAttribute('aria-label',label);
 desktopSidebar.title=label;
 writeLocal('desktop-sidebar',open);
}
desktopSidebar.onclick=()=>setDesktopSidebar(desktopSidebar.getAttribute('aria-expanded')!=='true');
setDesktopSidebar(readLocal('desktop-sidebar',true));
function toggleMobileSidebar(open) {
 $('wiki-sidebar').classList.toggle('open',open);
 $('menu').setAttribute('aria-expanded',String(open));
 $(open?'mobile-sidebar-close':'menu').focus();
}
$('menu').onclick=()=>toggleMobileSidebar($('menu').getAttribute('aria-expanded')!=='true');
$('mobile-sidebar-close').onclick=()=>toggleMobileSidebar(false);
$('wiki-sidebar').addEventListener('keydown',event=>{
 if(event.key==='Escape'&&$('wiki-sidebar').classList.contains('open'))toggleMobileSidebar(false);
});


const noteTemplates={
 decision:['Decision','Status','Context','Options','Decision','Consequences','Review date'],
 runbook:['Runbook','When to use','Prerequisites','Steps','Verification','Rollback'],
 project:['Project','Outcome','Scope','Milestones','Open questions','Next action'],
 research:['Research','Question','Evidence','Findings','Limitations','Sources']
};
$('apply-template').onclick=()=>{
 const template=noteTemplates[$('note-template').value];
 if(!template||current?.id||current?.kind!=='owner')return;
 if($('content').value!==draftBaseline&&!confirm('Replace this draft with the selected template?'))return;
 applyDraft({markdown:['# '+template[0],...template.slice(1).map(label=>'## '+label)].join('\n\n')+'\n',space:draftSpace});
};
$('open-trash').onclick=()=>{
 $('trash-dialog').showModal();
 $('close-trash').focus();
 loadTrash();
};
$('close-trash').onclick=()=>$('trash-dialog').close();
function confirmTrashPurge(keys, label, message){
 const {content,submit}=organizeDialog(label);
 const warning=document.createElement('p');
 warning.textContent=message+' This cannot be undone in the Wiki.';
 content.append(warning);
 submit(label,async()=>{
  await api('trash/purge',{method:'POST',body:JSON.stringify({keys})});
  await loadTrash();
 });
}
async function loadTrash(){
 const list=$('trash-list');
 const status=$('trash-status');
 list.replaceChildren();
 const empty=$('empty-trash');
 empty.hidden=true;
 status.textContent='Loading deleted notes…';
 try {
  const {entries,spaces:removedSpaces=[]}=await api('trash');
  if(!$('trash-dialog').open)return;
  status.textContent=entries.length||removedSpaces.length?'Restore items or permanently delete notes.':'Trash is empty.';
  empty.hidden=!entries.length;
  empty.textContent=removedSpaces.length?'Delete all trashed notes':'Empty Trash';
  empty.onclick=()=>confirmTrashPurge(entries.map(entry=>entry.key),empty.textContent,
   'Permanently delete all '+entries.length+' listed '+(entries.length===1?'note?':'notes?'));
  for(const space of removedSpaces){
   const row=document.createElement('li');
   const title=document.createElement('span');
   title.textContent=space.name+' · Space';
   const restore=document.createElement('button');
   restore.type='button';restore.textContent='Restore';
   restore.setAttribute('aria-label','Restore '+space.name);
   restore.onclick=async()=>{
    restore.disabled=true;
    try{
     await organizeRequest('spaces/restore',{id:space.id});
     await loadTrash();
    }catch(error){status.textContent=error.message;restore.disabled=false}
   };
   row.append(title,restore);
   list.append(row);
  }
  for(const entry of entries){
   const row=document.createElement('li');
   const description=document.createElement('span');
   description.textContent=entry.title+' · '+new Date(entry.deleted_at).toLocaleString();
   const restore=document.createElement('button');
   restore.type='button';restore.textContent='Restore';restore.setAttribute('aria-label','Restore '+entry.title);
   restore.onclick=async()=>{
    if(!confirmDiscard()||!confirm('Restore this note to its original link?'))return;
    restore.disabled=true;
    try {
     const saved=await api('trash/restore',{method:'POST',body:JSON.stringify({key:entry.key})});
     $('trash-dialog').close();
     await load();
     await openNote(saved.id,{checkDraft:false});
    } catch(error){status.textContent=error.message;restore.disabled=false}
   };
   const remove=document.createElement('button');
   remove.type='button';remove.textContent='Delete';
   remove.setAttribute('aria-label','Permanently delete '+entry.title);
   remove.onclick=()=>confirmTrashPurge([entry.key],'Delete permanently','Permanently delete “'+entry.title+'”?');
   const actions=document.createElement('div');
   actions.className='dialog-actions';
   actions.append(restore,remove);
   row.append(description,actions);
   list.append(row);
  }
 } catch(error){status.textContent=error.message}
}
let historySelection;
let historyRequest=0;
$('open-history').onclick=async()=>{
 if(current?.kind!=='owner'||!current.id)return;
 const id=current.id;
 historySelection=null;
 $('history-revision').replaceChildren();
 $('history-comparison').hidden=true;
 $('restore-history').disabled=true;
 $('history-status').textContent='Loading archived revisions…';
 $('history-dialog').showModal();
 $('close-history').focus();
 try {
  const {versions}=await api('history?'+new URLSearchParams({id}));
  if(!$('history-dialog').open||current.id!==id)return;
  if(!versions.length){$('history-status').textContent='No archived revisions yet.';return}
  for(const item of versions){
   $('history-revision').add(new Option(new Date(item.archived_at).toLocaleString()+' · '+item.revision.slice(0,8),item.revision));
  }
  await compareRevision();
 } catch(error){$('history-status').textContent=error.message}
};
$('close-history').onclick=()=>$('history-dialog').close();
$('history-revision').onchange=compareRevision;
async function compareRevision(){
 const id=current?.id;
 const revision=$('history-revision').value;
 const request=++historyRequest;
 $('restore-history').disabled=true;
 $('history-status').textContent='Loading comparison…';
 historySelection=null;
 try {
  const [latest,archived]=await Promise.all([
   api('notes/'+encodeURIComponent(id)),api('history?'+new URLSearchParams({id,revision}))
  ]);
  if(request!==historyRequest||!$('history-dialog').open||id!==current?.id)return;
  historySelection={id,revision,expected_revision:latest.revision};
  $('history-current').textContent=latest.markdown;
  $('history-archived').textContent=archived.markdown;
  $('history-comparison').hidden=false;
  $('history-status').textContent=latest.revision===revision?'This content is already the saved revision.':'Restoring preserves the current saved version in history.';
  $('restore-history').disabled=latest.revision===revision;
 } catch(error){if(request===historyRequest)$('history-status').textContent=error.message}
}
$('restore-history').onclick=async()=>{
 if(!historySelection||!confirm('Restore the selected revision? The current version remains in history.'))return;
 $('restore-history').disabled=true;
 try {
  const saved=await api('history/restore',{method:'POST',body:JSON.stringify(historySelection)});
  $('history-dialog').close();
  await load();
  await openNote(saved.id,{checkDraft:false});
 } catch(error){
  $('history-status').textContent=error.status===409?'The saved note changed. Choose the revision again to refresh the comparison.':error.message;
 }
};

function rankLinkNotes(query) {
 const q=query.trim().toLocaleLowerCase();
 const selected=notes.find(note=>note.id===current?.id);
 const space=selected?noteSpaceId(selected):draftSpace||'personal';
 function rank(note){
  const title=note.title.toLocaleLowerCase();
  const aliases=(note.aliases||[]).map(alias=>alias.toLocaleLowerCase());
  const match=title===q||aliases.includes(q)?0:title.startsWith(q)||aliases.some(alias=>alias.startsWith(q))?2:4;
  return match+(noteSpaceId(note)===space?0:1);
 }
 return notes.filter(note=>note.id!==current?.id&&(note.title.toLocaleLowerCase().includes(q)||(note.aliases||[]).some(alias=>alias.toLocaleLowerCase().includes(q))))
  .sort((a,b)=>rank(a)-rank(b)||a.title.localeCompare(b.title)||a.id.localeCompare(b.id));
}
function wikiTarget(note,heading=''){
 const path=note.id.startsWith('owner:')?'owner/'+note.id.slice(6):note.id.slice(10);
 const label=note.title.replace(/[\]\|\n]/g,'').trim()||'Note';
 return path+(heading?'#'+heading:'')+'|'+label;
}
function headingOptions(markdown){
 const container=document.createElement('div');
 window.renderWikiReader(container,markdown);
 const used=new Set();
 return [...container.querySelectorAll('h1,h2,h3,h4,h5,h6')].map(heading=>{
  const base='heading-'+headingSlug(heading.textContent);
  let id=base;
  for(let count=2;used.has(id);count++)id=base+'-'+count;
  used.add(id);
  return {id,title:heading.textContent};
 });
}
async function loadPickerHeadings(id){
 const select=$('link-heading');
 select.replaceChildren(new Option('Whole note',''));
 $('link-heading-label').hidden=true;
 try{
  const note=await api('notes/'+encodeURIComponent(id));
  if(linkSelected!==id||!$('link-dialog').open)return;
  for(const item of headingOptions(note.markdown))select.add(new Option(item.title,item.id));
  $('link-heading-label').hidden=select.options.length<2;
 }catch{}
}
let inlineWikiRange;
let inlineWikiItems=[];
let inlineWikiIndex=0;
let inlineWikiGeneration=0;
let inlineWikiTimer;
function closeInlineWiki(){
 ++inlineWikiGeneration;
 clearTimeout(inlineWikiTimer);
 inlineWikiRange=null;
 $('inline-wiki').hidden=true;
 const focused=document.querySelector('#visual-content [contenteditable="true"]');
 focused?.removeAttribute('aria-activedescendant');
 $('content').removeAttribute('aria-activedescendant');
}
function wikiRange(){
 if(!current||current.read_only||reading)return null;
 if(!sourceMode)return visual.pendingWiki();
 const field=$('content');
 if(field.selectionStart!==field.selectionEnd)return null;
 const to=field.selectionStart;
 const match=/\[\[([^\[\]\n|]{0,120})$/.exec(field.value.slice(0,to));
 return match?{query:match[1],from:to-match[0].length,to}:null;
}
function scheduleInlineWiki(){
 const range=wikiRange();
 closeInlineWiki();
 if(!range)return;
 inlineWikiRange=range;
 const generation=inlineWikiGeneration;
 inlineWikiTimer=setTimeout(()=>showInlineWiki(range,generation),70);
}
async function showInlineWiki(range,generation){
 const [name,section]=range.query.split('#',2);
 let items=rankLinkNotes(name);
 if(section!==undefined){
  const normalized=name.trim().toLocaleLowerCase();
  const exact=items.filter(note=>note.title.toLocaleLowerCase()===normalized);
  const note=exact[0]||items[0];
  items=[];
  if(note){
   try{
    const target=await api('notes/'+encodeURIComponent(note.id));
    items=headingOptions(target.markdown).filter(heading=>heading.title.toLocaleLowerCase().includes(section.toLocaleLowerCase()))
     .map(heading=>({note,heading,description:heading.title+' · '+note.title+' · '+groupFor(note).join(' / ')}));
   }catch{}
  }
 }else items=items.slice(0,9).map(note=>({note,description:note.title+' · '+groupFor(note).join(' / ')}));
 if(generation!==inlineWikiGeneration)return;
 inlineWikiItems=items.slice(0,9);
 inlineWikiIndex=0;
 const results=$('inline-wiki-results');
 results.replaceChildren();
 inlineWikiItems.forEach((item,index)=>{
  const option=document.createElement('button');
  option.type='button';option.id='inline-wiki-option-'+index;option.tabIndex=-1;
  option.setAttribute('role','option');
  option.textContent=item.description;
  option.addEventListener('pointerdown',event=>event.preventDefault());
  option.onclick=()=>insertInlineWiki(index);
  results.append(option);
 });
 $('inline-wiki-status').textContent=items.length?(section===undefined?'↑ ↓ Select · Enter Insert · # Find a heading':'↑ ↓ Select heading · Enter Insert'):'No matching '+(section===undefined?'notes.':'headings.');
 $('inline-wiki').hidden=false;
 updateInlineWikiFocus();
}
function updateInlineWikiFocus(){
 const options=[...$('inline-wiki-results').children];
 options.forEach((option,index)=>option.setAttribute('aria-selected',String(index===inlineWikiIndex)));
 const field=sourceMode?$('content'):document.querySelector('#visual-content [contenteditable="true"]');
 if(options[inlineWikiIndex])field?.setAttribute('aria-activedescendant',options[inlineWikiIndex].id);
}
function insertInlineWiki(index){
 const range=wikiRange();
 const expected=inlineWikiRange;
 const item=inlineWikiItems[index];
 if(!range||!expected||!item||range.from!==expected.from||range.to!==expected.to||range.query!==expected.query){closeInlineWiki();return}
 const target=wikiTarget(item.note,item.heading?.id);
 if(sourceMode){
  const field=$('content');
  field.setRangeText('[['+target+']]',range.from,range.to,'end');
  dirty=true;update();field.focus();
 }else visual.replaceWiki(range,target);
 closeInlineWiki();
}
$('editor').addEventListener('keydown',event=>{
 if($('inline-wiki').hidden||event.isComposing||!event.target.closest('#content,#visual-content'))return;
 if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeInlineWiki();return}
 if(!inlineWikiItems.length)return;
 if(event.key==='ArrowDown'||event.key==='ArrowUp'){
  event.preventDefault();event.stopPropagation();
  inlineWikiIndex=(inlineWikiIndex+inlineWikiItems.length+(event.key==='ArrowDown'?1:-1))%inlineWikiItems.length;
  updateInlineWikiFocus();
  $('inline-wiki-option-'+inlineWikiIndex)?.scrollIntoView({block:'nearest'});
 }else if(event.key==='Enter'){
  event.preventDefault();event.stopPropagation();insertInlineWiki(inlineWikiIndex);
 }
},true);

$('open-note-labels').onclick=()=>{
 const note=notes.find(entry=>entry.id===current?.id);
 if(!note)return;
 const categories=$('note-category');categories.replaceChildren(new Option('From note',''));
 for(const [key,label] of Object.entries(wikiCategories))categories.add(new Option(label,key));
 categories.value=note.category_override||'';
 $('note-aliases').value=(note.aliases||[]).join(', ');
 $('note-tags').value=(note.personal_tags||[]).join(', ');
 $('note-labels-error').textContent='';
 $('note-labels-dialog').showModal();
 $('note-aliases').focus();
};
$('cancel-note-labels').onclick=()=>$('note-labels-dialog').close();
$('note-labels-form').onsubmit=async event=>{
 event.preventDefault();
 const id=current?.id;
 if(!id)return;
 const entries=key=>$(key).value.split(',').map(value=>value.trim()).filter(Boolean);
 try {
  await api('notes/labels',{method:'POST',body:JSON.stringify({id,aliases:entries('note-aliases'),tags:entries('note-tags'),category:$('note-category').value})});
  $('note-labels-dialog').close();
  await load();
  if(current?.id===id&&reading)enhanceReader();
 }catch(error){$('note-labels-error').textContent=error.message}
};

const iconPaths={
 document:'M4 2h6l3 3v9H4z M10 2v4h3 M6 8h5 M6 11h5',
 folder:'M2 4h5l2 2h5v7H2z',
 book:'M2 3h4l2 2 2-2h4v10h-4l-2 1-2-1H2z M8 5v9',
 research:'M10.7 7a3.7 3.7 0 1 1-7.4 0 3.7 3.7 0 0 1 7.4 0z M10 10l3.7 3.7',
 clock:'M14 8a6 6 0 1 1-12 0 6 6 0 0 1 12 0z M8 4v4l3 2',
 calendar:'M2 4h12v10H2z M2 7h12 M5 2v4 M11 2v4 M5 10h2 M9 10h2',
 dashboard:'M2 2h12v12H2z M5 11V8 M8 11V5 M11 11V7',
 server:'M2 3h12v4H2z M2 9h12v4H2z M5 5h1 M5 11h1',
 network:'M6 2h4v4H6z M2 10h4v4H2z M10 10h4v4h-4z M8 6v2 M4 10V8h8v2',
 shield:'M8 2l5 2v4c0 3-3 5-5 6-2-1-5-3-5-6V4z M5.5 8l1.5 1.5L10.5 6',
 backup:'M2 4h12v9H2z M3 4l2-2h6l2 2 M5 9h6',
 code:'M5 4 1.5 8 5 12 M11 4l3.5 4-3.5 4 M9 3 7 13',
 image:'M2 3h12v10H2z M2 11l4-4 3 3 2-2 3 3 M10 6h1',
 star:'M8 2l1.8 4 4.3.5-3.2 3 1 4.3L8 11.5l-3.9 2.3 1-4.3-3.2-3 4.3-.5z',
 compass:'M14 8a6 6 0 1 1-12 0 6 6 0 0 1 12 0z M10.5 5.5 9 9l-3.5 1.5L7 7z',
 briefcase:'M2 5h12v8H2z M5 5V3h6v2 M2 8h12 M7 8v2h2V8',
 house:'M1.5 8 8 2l6.5 6 M3 7v7h10V7 M7 14v-4h2v4',
 lock:'M4 7h8v7H4z M5.5 7V5a2.5 2.5 0 0 1 5 0v2 M8 10v1',
};

function drawLineIcon(pathData){
 const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
 svg.setAttribute('viewBox','0 0 16 16');
 svg.setAttribute('aria-hidden','true');
 svg.classList.add('space-icon');
 const path=document.createElementNS(svg.namespaceURI,'path');
 path.setAttribute('d',pathData);
 svg.append(path);
 return svg;
}

function markIcon(name){
 return drawLineIcon(iconPaths[name]||iconPaths.document);
}

const spaceActionPaths={
 addNote:'M3 2h6l3 3v3 M9 2v4h3 M3 2v12h5 M9 11h5 M11.5 8.5v5',
 addSpace:'M2 4h5l2 2h5v2 M2 4v9h5 M9 11h5 M11.5 8.5v5',
 rename:'M3 11.5V14h2.5l8-8-2.5-2.5z M9.5 5l2.5 2.5',
 move:'M2 4h5l2 2h5v7H2z M5 9.5h6 M9 7.5l2 2-2 2',
 changeIcon:'M3 3h10v10H3z M8 5l.8 2.2L11 8l-2.2.8L8 11l-.8-2.2L5 8l2.2-.8z',
 trash:'M2.5 4.5h11 M6 4.5V2.5h4v2 M4 4.5l.7 9h6.6l.7-9 M6.5 7v4 M9.5 7v4',
};

function navigationTitle(text){
 const label=document.createElement('span');
 label.className='navigation-note-title';
 label.textContent=text;
 label.title=text;
 return label;
}

function noteLabel(note){
 const title=note.title;
 const result=[markIcon(note.icon||'document'),navigationTitle((note.review?'●  ':'')+title)];
 const locked=note.lock||(note.protected?'system':'');
 if(locked){
  const icon=markIcon('lock');
  icon.classList.add('note-lock',locked);
  icon.setAttribute('aria-label',locked==='system'?'System lock':'Locked');
  icon.setAttribute('role','img');
  icon.removeAttribute('aria-hidden');
  result.push(icon);
 }
 return result;
}

const outlineMenu=document.createElement('div');
outlineMenu.className='outline-menu';
outlineMenu.setAttribute('popover','auto');
outlineMenu.setAttribute('aria-label','Space actions');
outlineMenu.setAttribute('role','menu');
document.body.append(outlineMenu);
let menuOwner=null;
outlineMenu.addEventListener('toggle',event=>{
 if(event.newState==='closed')menuOwner?.setAttribute('aria-expanded','false');
});
outlineMenu.addEventListener('keydown',event=>{
 const items=[...outlineMenu.querySelectorAll('button:not(:disabled)')];
 const index=items.indexOf(document.activeElement);
 const next={ArrowDown:(index+1)%items.length,ArrowUp:(index+items.length-1)%items.length,Home:0,End:items.length-1}[event.key];
 if(next!==undefined){event.preventDefault();items[next]?.focus();}
});

function spaceMenuButton(space){
 const button=document.createElement('button');
 button.type='button';button.className='outline-more';
 button.setAttribute('aria-label','Actions for '+space.name);
 button.setAttribute('aria-haspopup','menu');
 button.setAttribute('aria-expanded','false');
 button.onclick=event=>{
  event.preventDefault();event.stopPropagation();
  openSpaceMenu(space,button);
 };
 return button;
}

function openSpaceMenu(space,button){
 if(outlineMenu.matches(':popover-open')){
  outlineMenu.hidePopover();
  if(menuOwner===button)return;
 }
 menuOwner=button;
 outlineMenu.replaceChildren();
 const locked=notes.some(note=>(note.lock||note.protected)&&inSpace(note,space.id));
 const projectBucket=!!space.project_bucket;
 const lifecycle=space.project_status;
 const actions=[
  ['Add a note','addNote',()=>newNote(space.id)],
  [space.project_bucket?'Add a project':'Add a space','addSpace',()=>newSpace(space.id)],
  ['Rename','rename',()=>renameSpace(space)],
  ['Move to','move',()=>pickDestination('space',space.id),space.id==='charter'||projectBucket||!!lifecycle],
  ['Change icon','changeIcon',()=>pickIcon('space',space.id,space.icon)],
  ['Move to trash','trash',()=>trashSpace(space),locked||space.id==='charter'||projectBucket],
 ];
 if(lifecycle){
  const action=lifecycle==='idea'?'Open project':lifecycle==='ongoing'?'Move to maintaining':'Reopen project';
  const status=lifecycle==='ongoing'?'maintaining':'ongoing';
  actions.splice(0,0,[action,'move',()=>changeProjectStatus(space,status,action)]);
 }
 for(const [label,icon,action,disabled] of actions){
  const item=document.createElement('button');
  item.type='button';item.setAttribute('role','menuitem');item.disabled=!!disabled;
  item.append(drawLineIcon(spaceActionPaths[icon]),document.createTextNode(label));
  if(icon==='trash'){
   item.classList.add('outline-menu-trash');
   if(disabled)item.title=locked?'This space contains a locked note.':'Charter is a dedicated space.';
  }
  item.onclick=()=>{outlineMenu.hidePopover();action()};
  outlineMenu.append(item);
 }
 const rect=button.getBoundingClientRect();
 outlineMenu.style.left=Math.max(8,Math.min(rect.left,innerWidth-204))+'px';
 outlineMenu.style.top=Math.max(8,Math.min(rect.bottom+5,innerHeight-264))+'px';
 outlineMenu.showPopover();
 button.setAttribute('aria-expanded','true');
 outlineMenu.querySelector('button')?.focus();
}

function organizeDialog(title){
 const dialog=document.createElement('dialog');
 dialog.className='organize-dialog';
 const heading=document.createElement('h2');
 heading.id='organize-dialog-title';heading.textContent=title;
 dialog.setAttribute('aria-labelledby',heading.id);
 const form=document.createElement('form');
 const content=document.createElement('div');
 const status=document.createElement('p');
 status.className='hint';status.setAttribute('role','status');
 const actions=document.createElement('div');
 actions.className='dialog-actions';
 const cancel=document.createElement('button');
 cancel.type='button';cancel.textContent='Cancel';cancel.onclick=()=>dialog.close();
 actions.append(cancel);
 form.append(content,status,actions);
 dialog.append(heading,form);
 document.body.append(dialog);
 dialog.addEventListener('close',()=>dialog.remove(),{once:true});
 dialog.showModal();
 const submit=(label,action)=>{
  const button=document.createElement('button');
  button.className='primary';button.textContent=label;actions.append(button);
  form.onsubmit=async event=>{
   event.preventDefault();button.disabled=true;status.textContent='';
   try{await action();dialog.close()}catch(error){status.textContent=error.message;button.disabled=false}
  };
 };
 return {dialog,content,status,submit};
}

function changeProjectStatus(space,status,action){
 const {content,submit}=organizeDialog(action);
 const message=document.createElement('p');
 message.textContent='Move '+space.name+' and its subspaces to '+(status==='maintaining'?'Maintaining':'Ongoing')+'?';
 content.append(message);
 submit(action,async()=>{
  await organizeRequest('spaces/project-status',{id:space.id,status,expected:space.project_status});
  openLibrary(space.id);
 });
}

function renameSpace(space){
 const {content,submit}=organizeDialog('Rename space');
 const input=document.createElement('input');
 input.type='text';input.required=true;input.maxLength=60;input.value=space.name;
 input.setAttribute('aria-label','Space name');content.append(input);input.select();
 submit('Rename',()=>organizeRequest('spaces/rename',{id:space.id,name:input.value}));
}

function pickDestination(target,id){
 const {content,submit}=organizeDialog('Move to');
 const picker=document.createElement('select');
 picker.setAttribute('aria-label','Destination');
 if(target==='space')picker.append(new Option('Mnemos / top level',''));
 for(const space of spaces){
  if(target==='space'&&(space.id===id||spaceIsWithin(space,id)))continue;
  picker.append(new Option(space.path,space.id));
 }
 content.append(picker);
 submit('Move',()=>applyMove(target,id,picker.value||null));
}

function pickIcon(target,id,selected){
 const {content,status,dialog}=organizeDialog('Change icon');
 const grid=document.createElement('div');
 grid.className='wiki-icon-grid';
 for(const name of ['default',...Object.keys(iconPaths).filter(key=>key!=='lock')]){
  const button=document.createElement('button');
  button.type='button';button.title=name;button.setAttribute('aria-label',name);
  button.setAttribute('aria-pressed',String(selected===name));
  button.append(markIcon(name==='default'?(target==='space'?'folder':'document'):name));
  button.onclick=async()=>{
   button.disabled=true;
   try{
    await organizeRequest('icon',{id,target,icon:name==='default'?null:name});
    dialog.close();
   }catch(error){status.textContent=error.message;button.disabled=false}
  };
  grid.append(button);
 }
 content.append(grid);
}

function trashSpace(space){
 const {content,submit}=organizeDialog('Move space to trash');
 const message=document.createElement('p');
 message.textContent='Move '+space.name+' and its contents to Trash? You can restore the whole space from Trash.';
 content.append(message);
 submit('Move to trash',async()=>{
  await organizeRequest('spaces/trash',{id:space.id});
  if(!spaces.some(item=>item.id===librarySpaceId()))openLibrary(space.parent||'');
 });
}

function spaceIsWithin(space,id){
 while(space?.parent){
  if(space.parent===id)return true;
  space=spaces.find(item=>item.id===space.parent);
 }
 return false;
}

let activeMove=null;
function setDraggable(element,type,id){
 element.draggable=true;
 element.ondragstart=event=>{
  if(event.target.closest('button.outline-more')){event.preventDefault();return}
  activeMove={type,id};
  event.dataTransfer.effectAllowed='move';
  event.dataTransfer.setData('application/x-mnemos-wiki-item',JSON.stringify(activeMove));
  event.dataTransfer.setData('text/plain',element.textContent.trim());
 };
 element.ondragend=()=>{
  activeMove=null;
  document.querySelectorAll('.wiki-drop-target').forEach(target=>target.classList.remove('wiki-drop-target'));
 };
}

function setDropTarget(element,spaceId){
 const accepts=()=>activeMove&&(activeMove.type==='note'||(activeMove.id!==spaceId&&
  !spaceIsWithin(spaces.find(space=>space.id===spaceId),activeMove.id)));
 element.ondragover=event=>{
  if(!accepts())return;
  event.preventDefault();event.stopPropagation();
  event.dataTransfer.dropEffect='move';
  element.classList.add('wiki-drop-target');
 };
 element.ondragleave=event=>{if(!element.contains(event.relatedTarget))element.classList.remove('wiki-drop-target')};
 element.ondrop=async event=>{
  if(!accepts())return;
  event.preventDefault();event.stopPropagation();
  element.classList.remove('wiki-drop-target');
  const item=activeMove;activeMove=null;
  try{await applyMove(item.type,item.id,spaceId)}catch(error){setError(error.message)}
 };
}

async function organizeRequest(path,body){
 for(const delay of [400,1000,2500,0]){
  try{await api(path,{method:'POST',body:JSON.stringify(body)});break}
  catch(error){
   if(error.status!==503||!delay)throw error;
   await new Promise(resolve=>setTimeout(resolve,delay));
  }
 }
 await load();
}

async function applyMove(type,id,destination){
 const payload=type==='space'?{id,parent:destination}:{id,space:destination};
 await organizeRequest(type==='space'?'spaces/move':'assign',payload);
 const entry=notes.find(note=>note.id===id);
 if(type==='note'&&current?.id===id&&entry&&current.note_model){
  current.note_model.space=entry.placement||current.note_model.space;
  updateReaderMetadata();
 }
}

function updateReaderActions(){
 const menu=document.querySelector('.reader-actions-menu');
 if(!menu)return;
 for(const button of menu.querySelectorAll('[data-dynamic-action]'))button.remove();
 const note=notes.find(item=>item.id===current?.id);
 if(!note)return;
 const add=(label,action,disabled=false)=>{
  const button=document.createElement('button');
  button.type='button';button.textContent=label;button.disabled=disabled;
  button.dataset.dynamicAction='true';button.onclick=action;menu.append(button);
 };
 const locked=current.lock||note.lock;
 if(locked==='system')add('System locked',null,true);
 else add(locked==='owner'?'Unlock note':'Lock note',async()=>{
  const id=current.id;
  try{
   await organizeRequest('notes/lock',{id,locked:locked!=='owner'});
   await openNote(id,{checkDraft:false,historyMode:'none'});
  }catch(error){setError(error.message)}
 });
 add('Change icon',()=>{
  menu.parentElement.open=false;
  pickIcon('note',note.id,note.icon);
 });
 $('reader-space-select').disabled=!!locked||note.movable===false;
}

if ($('open-proposals')) {
 const dialog = $('proposal-dialog');
 const filter = $('proposal-filter');
 const list = $('proposal-list');
 const panel = $('proposal-detail');
 const status = $('proposal-status');
 const more = $('proposal-more');
 const apply = $('proposal-apply');
 const cancel = $('proposal-cancel');
 let cursor = null;
 let selected = null;
 let listRequest = 0;
 let detailRequest = 0;

 async function loadProposals(append = false) {
  const request = ++listRequest;
  const params = new URLSearchParams({state: filter.value});
  if (append && cursor !== null) params.set('before', cursor);
  if (!append) {
   list.replaceChildren();
   more.hidden = true;
  }
  more.disabled = true;
  try {
   const data = await api('proposals?' + params);
   if (request !== listRequest) return;
   for (const item of data.results) {
    const row = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = item.title;
    button.onclick = () => showProposal(item.proposal_id);
    row.append(button, document.createTextNode(' ' + item.breadcrumb + ' · ' + item.state));
    list.append(row);
   }
   status.textContent = list.children.length ? '' : 'No updates in this view.';
   cursor = data.next_before;
   more.hidden = cursor === null;
  } catch (error) {
   if (request === listRequest) status.textContent = error.message;
  } finally {
   if (request === listRequest) more.disabled = false;
  }
 }

 function renderChanges(data) {
  const container = $('proposal-changes');
  container.replaceChildren();
  for (const change of data.changes || []) {
   const item = document.createElement('section');
   const label = document.createElement('label');
   const box = document.createElement('input');
   box.type = 'checkbox';
   box.value = change.key;
   box.disabled = data.state !== 'pending';
   box.checked = Boolean(data.approved_keys?.includes(change.key));
   label.append(box, document.createTextNode(' ' + change.target_title + ' · ' + change.action));
   const location = document.createElement('p');
   location.textContent = change.breadcrumb + ' · ' + change.state;
   if (change.depends_on.length) location.textContent += ' · Requires ' + change.depends_on.join(', ');
   if (change.error) location.textContent += ' · ' + change.error;
   if (change.receipt) location.textContent += ' · Saved revision ' + change.receipt.published_revision +
    (change.publication_status ? ' · ' + change.publication_status : '');
   const diff = document.createElement('pre');
   diff.textContent = change.diff;
   item.append(label, location, diff);
   container.append(item);
  }
 }

 async function showProposal(id) {
  const request = ++detailRequest;
  status.textContent = 'Loading update…';
  apply.disabled = cancel.disabled = true;
  try {
   const data = await api('proposals?id=' + encodeURIComponent(id));
   if (request !== detailRequest || !dialog.open) return;
   selected = data;
   $('proposal-detail-title').textContent = data.target_title || data.title;
   $('proposal-detail-path').textContent = data.breadcrumb + ' · ' + data.state;
   $('proposal-diff').textContent = data.diff || data.review || (data.claims || []).map(claim =>
    claim.status + ' — ' + claim.statement + ' [' + claim.turn + ']').join('\n');
   renderChanges(data);
   panel.hidden = false;
   $('proposal-detail-title').focus();
   status.textContent = data.review_error || (data.receipt ? 'Saved revision ' + data.receipt.published_revision + (data.publication_status ? ' · ' + data.publication_status : '') : '');
   apply.textContent = data.state === 'applying' ? 'Resume approved changes' : 'Approve and apply';
   apply.disabled = !['pending', 'applying'].includes(data.state) || Boolean(data.review_error);
   cancel.disabled = data.state !== 'pending';
  } catch (error) {
   if (request === detailRequest) status.textContent = error.message;
  }
 }

 async function act(action) {
  const id = selected?.proposal_id;
  if (!id) return;
  apply.disabled = cancel.disabled = true;
  try {
   const body = {action, proposal_id: id};
   if (action === 'commit' && selected.changes) {
    body.approved_keys = [...$('proposal-changes').querySelectorAll('input:checked')].map(box => box.value);
    if (!body.approved_keys.length) throw Error('Select at least one change to apply.');
   }
   await api('proposals', {method: 'POST', body: JSON.stringify(body)});
   await loadProposals();
   await showProposal(id);
  } catch (error) {
   await showProposal(id);
   status.textContent = error.message;
  }
 }

 $('open-proposals').onclick = () => {
  ++detailRequest;
  selected = null;
  panel.hidden = true;
  filter.value = 'pending';
  dialog.showModal();
  loadProposals();
 };
 $('close-proposals').onclick = () => dialog.close();
 filter.onchange = () => {
  ++detailRequest;
  selected = null;
  panel.hidden = true;
  loadProposals();
 };
 more.onclick = () => loadProposals(true);
 apply.onclick = () => act('commit');
 cancel.onclick = () => act('cancel');
}
