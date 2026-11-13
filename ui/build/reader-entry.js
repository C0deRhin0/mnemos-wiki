import { marked } from 'marked';
import DOMPurify from 'dompurify';
const esc=s=>s.replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
marked.use({extensions:[{name:'wikilink',level:'inline',start:src=>src.indexOf('[['),tokenizer(src){const m=/^\[\[([^\]\n|]+)(?:\|([^\]\n]+))?\]\]/.exec(src);if(m)return {type:'wikilink',raw:m[0],target:m[1],label:m[2]||m[1]}},renderer(token){const [path,fragment]=token.target.split('#',2);const id=path.startsWith('owner/')?'owner:'+path.slice(6).replace(/\.md$/,''):'generated:'+path.replace(/\.md$/,'');const hash=fragment&&/^heading-[a-z0-9-]+$/.test(fragment)?'#'+fragment:'';return '<a href="/wiki-editor/?id='+encodeURIComponent(id)+hash+'" data-wiki-id="'+esc(id)+'">'+esc(token.label)+'</a>'}}]});
window.renderWikiReader=(element,markdown)=>{element.innerHTML=DOMPurify.sanitize(marked.parse(markdown),{USE_PROFILES:{html:true}})};
