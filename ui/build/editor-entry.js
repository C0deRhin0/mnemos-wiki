import { Editor, Node } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import { Markdown } from '@tiptap/markdown';
import Placeholder from '@tiptap/extension-placeholder';
import Image from '@tiptap/extension-image';
import { TableKit } from '@tiptap/extension-table';

const WikiLink=Node.create({
 name:'wikiLink',group:'inline',inline:true,atom:true,
 addAttributes(){return {target:{default:''}}},
 parseHTML(){return [{tag:'span[data-wiki-link]',getAttrs:node=>({target:node.getAttribute('data-wiki-link')})}]},
 renderHTML({node}){const target=node.attrs.target||'';return ['span',{'data-wiki-link':target,class:'wiki-link'},target.split('|').pop()]},
 markdownTokenizer:{name:'wikiLink',level:'inline',start:src=>src.indexOf('[['),tokenize:src=>{const m=/^\[\[([^\]\n]+)\]\]/.exec(src);return m?{type:'wikiLink',raw:m[0],target:m[1]}:undefined}},
 parseMarkdown:token=>({type:'wikiLink',attrs:{target:token.target}}),
 renderMarkdown:node=>'[['+node.attrs.target+']]'
});

window.createWikiVisualEditor = function(element, changed) {
 const editor = new Editor({element, extensions:[StarterKit,Markdown,Image,WikiLink,TableKit,Placeholder.configure({placeholder:'Start writing…'})], content:'', contentType:'markdown', onUpdate:()=>changed()});
 return {
  set(markdown) { editor.commands.setContent(markdown,{contentType:'markdown',emitUpdate:false}); return editor.getMarkdown(); },
  get() { return editor.getMarkdown(); },
  focus() { editor.commands.focus(); },
  run(action) { const c=editor.chain().focus(); if(action==='bold')c.toggleBold().run();else if(action==='italic')c.toggleItalic().run();else if(action==='title')c.toggleHeading({level:1}).run();else if(action==='heading')c.toggleHeading({level:2}).run();else if(action==='subheading')c.toggleHeading({level:3}).run();else if(action==='bullet')c.toggleBulletList().run();else if(action==='ordered')c.toggleOrderedList().run();else if(action==='quote')c.toggleBlockquote().run();else if(action==='code')c.toggleCodeBlock().run();else if(action==='table')c.insertTable({rows:3,cols:3,withHeaderRow:true}).run();else if(action==='row')c.addRowAfter().run();else if(action==='column')c.addColumnAfter().run();else if(action==='undo')c.undo().run();else if(action==='redo')c.redo().run(); },
  pendingWiki(){
   const {selection}=editor.state;
   const {$from,empty}=selection;
   if(!empty||!$from.parent.isTextblock||$from.parent.type.name==='codeBlock')return null;
   const text=$from.parent.textBetween(0,$from.parentOffset,'\n','\ufffc');
   const match=/\[\[([^\[\]\n|\ufffc]{0,120})$/.exec(text);
   return match?{query:match[1],from:$from.pos-match[0].length,to:$from.pos}:null;
  },
  replaceWiki(range,target){
   const current=this.pendingWiki();
   if(!current||current.from!==range.from||current.to!==range.to||current.query!==range.query)return false;
   return editor.chain().focus().insertContentAt({from:range.from,to:range.to},{type:'wikiLink',attrs:{target}}).run();
  },
  insertWiki(target){editor.chain().focus().insertContent({type:'wikiLink',attrs:{target}}).run();},
  insertAttachment(file){if(file.mime.startsWith('image/'))editor.chain().focus().setImage({src:file.url,alt:file.name}).run();else editor.chain().focus().insertContent({type:'text',text:file.name,marks:[{type:'link',attrs:{href:file.url}}]}).run();},
  readonly(readOnly){editor.setEditable(!readOnly,false);}
 };
};
