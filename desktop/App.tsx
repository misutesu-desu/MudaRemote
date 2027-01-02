import React, { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { categories, internal, listPages, needs, splitLabel, type Category } from './settings'
import {ShopSection} from './shop'
import { Icons, special, wide } from './controls'
import { SortMenu, readSort, sorted, type Order } from './sort'
function Service({panel,disabled,invoke}:{panel:Panel,disabled:boolean,invoke:(p:Values)=>Promise<boolean>}){
 const [form,set]=useState<Values>({})
 // The question box goes last, right above the buttons that send it.
 const inputs=Object.entries(panel.inputs||{}).sort((a,b)=>Number(a[1]==='textarea')-Number(b[1]==='textarea'))
 const actions=Object.entries(panel.actions||{})
 const message=(panel.message||'').trim()
 const shown=useRef<HTMLParagraphElement>(null)
 useEffect(()=>{shown.current?.scrollTo(0,shown.current.scrollHeight)},[message])
 const send=async(command:string)=>{if(await invoke({command,form:{...defaults,...form}}))set({})}
 const defaults=Object.fromEntries(inputs.map(([key,v])=>[key,Array.isArray(v)?v[0]: '']))
 return <form className="mb-4" onSubmit={e=>{e.preventDefault();if(actions.length&&!disabled)send(actions[0][0])}}>
  {message&&<p className="message" ref={shown} role="status">{message}</p>}
  <div className="flex gap-3 flex-wrap">{inputs.map(([key,v])=>{
   const props={'aria-label':key,value:form[key]??defaults[key],onChange:(e:any)=>set({...form,[key]:e.target.value})}
   return <label key={key} className={v==='textarea'?'w-full':''}><small>{key}</small>{Array.isArray(v)?<select {...props}>{v.map(item=><option key={item} value={item}>{item||'None'}</option>)}</select>:
    v==='textarea'?<textarea className="w-full" rows={3} {...props} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();e.currentTarget.form?.requestSubmit()}}}/>:<input autoComplete="off" type={v} {...props}/>}</label>
  })}</div>
  <div className="flex gap-2 flex-wrap mt-3">{actions.map(([command,label],i)=>
   <button type="button" key={command} className={panel.danger?.includes(command)?'danger':i?'':'primary'} disabled={disabled} onClick={()=>send(command)}>{label}</button>)}</div>
 </form>
}
type Saved={key:string;name:string}
// The page only holds a saved token while its owner is looking at it.
function Token({saved,first,title,run,ask,disabled}:{saved:Saved;first:boolean;title:string;run:(p:Values)=>Promise<boolean>;ask:(a:string,p:Values)=>Promise<any>;disabled:boolean}){
 const [text,type]=useState<string>(),[shown,show]=useState(false),[token,keep]=useState('')
 const value=text??(shown?token:''), changed=!!text?.trim()&&text.trim()!==token
 async function toggle(){
  if(shown){show(false);keep('');if(!changed)type(undefined);return}
  if(!changed){const data=await ask('reveal',{key:saved.key});if(!data)return;keep(data.token);type(undefined)}
  show(true)
 }
 return <li>
  <span><b>{saved.name||title}</b><small>{first?'Main account':'Additional account'}{!saved.name&&' · name shows after its first start'}</small></span>
  <input type={shown?'text':'password'} autoComplete="new-password" spellCheck={false} aria-label={'Token of '+(saved.name||title)} placeholder="••••••••••••••••••••••••" value={value} onChange={e=>type(e.target.value)}/>
  {changed&&<button className="primary" disabled={disabled} onClick={()=>run({key:saved.key,value:text})}>Save</button>}
  <button onClick={toggle} aria-label={(shown?'Hide':'Show')+' token of '+(saved.name||title)}>{shown?'Hide':'Show'}</button>
  <button className="danger" disabled={disabled} aria-label={'Remove '+(saved.name||title)} onClick={()=>confirm('Remove '+(saved.name||title)+' from this preset? You need its token to add it again.')&&run({key:saved.key,value:''})}>Remove</button>
 </li>
}
function Tokens({profile,run,disabled,warn}:{profile:Profile;run:(a:string,p:Values)=>Promise<boolean>;disabled:boolean;warn:(text:string)=>void}){
 const [list,set]=useState<Saved[]>(),[text,type]=useState(''),[revision,bump]=useState(0)
 async function ask(action:string,payload:Values={}){
  try{
   const {data,error}=await window.pywebview.api.request(action,{name:profile.name,...payload})
   if(error)throw Error(error)
   return data as any
  }catch(e){warn(String(e))}
 }
 // A bot tells its account name once it is online, so look again when that changes.
 const online=Object.keys(profile.stats.live).length
 useEffect(()=>{
  let gone=false
  ask('accounts').then(data=>{if(data&&!gone)set(data.accounts)})
  return ()=>{gone=true}
 },[revision,online])
 async function save(payload:Values){
  const done=await run('credentials',{field:'token',...payload})
  if(done)bump(n=>n+1)
  return done
 }
 if(!list)return <p>Loading accounts…</p>
 return <div className="tokens">
  {!!list.length&&<ul>{list.map((saved,i)=><Token key={saved.key} saved={saved} first={!i} title={'Account '+(i+1)} run={save} ask={ask} disabled={disabled}/>)}</ul>}
  <form onSubmit={async e=>{e.preventDefault();if(text.trim()&&await save({value:text}))type('')}}>
   <input type="password" autoComplete="new-password" aria-label="New token" placeholder={list.length?'Token of another account':'Discord token'} value={text} onChange={e=>type(e.target.value)}/>
   <button disabled={disabled||!text.trim()}>Add account</button>
  </form>
 </div>
}
function Secret({field,run,disabled,webhook}:{field:string;run:(a:string,p:Values)=>Promise<boolean>;disabled:boolean;webhook:boolean}){
 const [value,set]=useState('')
 const label='Webhook'+(webhook?' · saved':'')
 async function save(next:string){
   if(await run('credentials',{field,value:next}))set('')
 }
 return <div className="flex flex-wrap items-center mt-2 gap-2">
  <input className="flex-1" type="password" autoComplete="new-password" aria-label={label} placeholder={label} value={value} onChange={e=>set(e.target.value)}/>
  <button disabled={disabled||!value.trim()} onClick={()=>save(value)}>Replace</button>
  <button disabled={disabled} className="danger" onClick={()=>confirm('Clear '+label+'?')&&save('')}>Clear</button>
 </div>
}
function Earnings({profile}:{profile:Profile}){
 const [all,toggle]=useState(false)
 const {live,today,totals}=profile.stats
 const counts=all?totals:today
 const rolls=Object.entries(live)
 return <><div className="heading"><h2>{profile.name} · Local play</h2>
 <button onClick={()=>toggle(!all)}>{all?'All time':'Today'} ⇄</button></div>
 <section className="earnings">
 <div><small>Rolls left · live</small>{rolls.length?rolls.map(([account,v])=><b key={account}>{rolls.length>1?account+' · ':''}{v??'—'}</b>):<b>—</b>}</div>
 <div><small>Rolls sent</small><b>{counts.sent||0}</b></div>
 <div><small>Claims</small><b>{counts.claims||0}</b></div>
 <div><small>Kakera earned</small><b>{((counts.kakera||0)+(counts.divorce||0)).toLocaleString()}</b><small>{counts.divorce||0} from divorce</small></div>
 <div><small>Spheres earned</small><b>{(counts.spheres||0).toLocaleString()}</b><small>from sphere games</small></div>
 </section></>
}
const Images=React.createContext<Values>({})
function Portraits({name,keys,revision,children}:{name:string;keys:string[];revision:number;children:React.ReactNode}){
 const [images,set]=useState<Values>({})
 useEffect(()=>{
  let cancelled=false
  set({})
  async function load(){
   for(let i=0;i<keys.length&&!cancelled;i+=60){
    const {data}=await window.pywebview.api.request('pictures',{name,keys:keys.slice(i,i+60)})
    if(data&&!cancelled)set(old=>({...old,...(data as any).pictures}))
   }
  }
  load().catch(()=>{})
  return ()=>{cancelled=true}
 },[name,JSON.stringify(keys),revision])
 return <Images.Provider value={images}>{children}</Images.Provider>
}
function Portrait({character,save}:{character:string;save:(src:string)=>Promise<void>}){
 const src=React.useContext(Images)[character.trim().toLowerCase()]
 const [failed,fail]=useState('')
 async function upload(file:File){
  try{
   const image=await createImageBitmap(file)
   const canvas=document.createElement('canvas'), scale=Math.min(1,320/image.width,420/image.height)
   canvas.width=Math.max(1,image.width*scale);canvas.height=Math.max(1,image.height*scale)
   canvas.getContext('2d')!.drawImage(image,0,0,canvas.width,canvas.height)
   image.close()
   await save(canvas.toDataURL('image/jpeg',.83))
  }catch{alert('Choose a readable image.')}
 }
 return <div><label className="portrait" title="Choose character picture">
  {src&&src!==failed?<img loading="lazy" src={src} referrerPolicy="no-referrer" alt={character} onError={()=>fail(src)}/>:<span>{character.slice(0,2)}</span>}
  <input type="file" accept="image/*" aria-label={'Change picture for '+character} onChange={e=>{const file=e.target.files?.[0];if(file)upload(file);e.target.value=''}}/>
  <small>Change</small></label>
  {src&&<button className="link" onClick={()=>save('')}>Clear</button>}
 </div>
}
type Values = Record<string, any>
type Field = { label:string; section:string; description:string; type:string; default:any; choices?:Record<string,string> }
type Profile = { name:string; running:boolean; folder:string; archived:boolean; together:string[]; used:number|null; edited:number|null; values:Values; webhook:boolean; stats:{live:Values;today:Values;totals:Values} }
type Panel = {actions?:Record<string,string>; inputs?:Record<string,string|string[]>; message?:string; notice:string; busy?:boolean; hint?:string; danger?:string[]; rows:{title:string;detail:string;tag:string;key?:string|number}[]}
type Data = { updates:Values; icons:Record<string,string>; profiles:Profile[]; folders:{name:string;closed:boolean}[]; sort:string; history:{name:string;title:string;time:string}[]; views:string[]; fields:Record<string,Field>; private:string[]; optional:string[]; panels:Record<string,Panel>; pro?:boolean }
declare global {interface Window { pywebview:{api:{request:(action:string,payload:Values)=>Promise<{data:Data,error?:string}>}} }}

const paths:Record<string,string> = {
 Overview:'M3 3h7v9H3z M14 3h7v5h-7z M3 16h7v5H3z M14 12h7v9h-7z',
 Accounts:'M8 21H3v-2a6 6 0 0112 0v2H8 M9 3a4 4 0 100 8 4 4 0 000-8 M16 4a4 4 0 010 7 M18 14q4 1 4 7',
 Wishlist:'M12 2l3 6.5 7 .9-5 5 1.2 7-6.2-3.3-6.2 3.3L7 14.4l-5-5 7-.9z',
 Settings:'M4 6h5m4 0h7M4 12h10m4 0h2M4 18h2m4 0h10M9 4h4v4H9zM14 10h4v4h-4zM6 16h4v4H6z',
 Activity:'M2 12h5l3-8 4 16 3-8h5',
 Cloud:'M7 18a5 5 0 01-1-10 7 7 0 0113 2 4 4 0 010 8z',
 'AI Assistant':'M4 5h16v11H11l-5 4v-4H4z M8 9h8M8 12h5',
 Account:'M12 3a4 4 0 100 8 4 4 0 000-8 M4 21v-1a6 6 0 016-6h4a6 6 0 016 6v1',
 Versions:'M12 3v11m-4-4 4 4 4-4M4 17v4h16v-4',
 Play:'M6 4l13 8-13 8z', Restart:'M20 12a8 8 0 11-2.5-5.8M20 3v5h-5', Stop:'M5 5h14v14H5z', Arrow:'M5 12h14m-6-6 6 6-6 6',
 More:'M4 6h16M4 12h16M4 18h16'
}
function Icon({name}:{name:string}) {
 return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" strokeLinecap="round" aria-hidden><path d={paths[name] || paths.More}/></svg>
}
const byName=(a:Profile,b:Profile)=>a.name.localeCompare(b.name,undefined,{numeric:true,sensitivity:'base'})
const wishes=(p:Profile)=>p.values.wishlist?.length||0, pool=(p:Profile)=>String(p.values.roll_command||'')
// A preset without a date counts as the oldest; equal ones follow the alphabet.
const byDate=(key:'used'|'edited')=>(a:Profile,b:Profile)=>(a[key]||0)-(b[key]||0)||byName(a,b)
const orders:Record<string,Order<Profile>&{date?:'used'|'edited'}>={
 '':{label:'My order'}, name:{label:'ABC',compare:byName},
 wishlist:{label:'Wishlist amount',down:true,compare:(a,b)=>wishes(a)-wishes(b)||byName(a,b)},
 roll:{label:'Roll pool',compare:(a,b)=>pool(a).localeCompare(pool(b))||byName(a,b)},
 used:{label:'Date used',date:'used',down:true,compare:byDate('used')},
 edited:{label:'Date edited',date:'edited',down:true,compare:byDate('edited')}
}
const day=(seconds:number)=>{
 const d=new Date(seconds*1000), days=Math.round((new Date().setHours(0,0,0,0)-new Date(d).setHours(0,0,0,0))/864e5)
 const time=d.toLocaleTimeString(undefined,{hour:'2-digit',minute:'2-digit'})
 return days===0?'today '+time:days===1?'yesterday '+time:d.toLocaleDateString(undefined,{day:'numeric',month:'short',year:'numeric'})
}
const lists:Record<string,string>={wishlist:'Characters',series_wishlist:'Series',avoid_list:'Never claim'}
const strategies:Record<string,Values>={
 Recommended:{rolling:true,reactive_snipe_on_own_rolls:true,use_slash_rolls:true,kakera_reaction_snipe_mode:false,snipe_mode:false,roll_command:'wa',min_kakera:100},
 'Wishlist Hunter':{rolling:true,reactive_snipe_on_own_rolls:true,series_snipe_mode:true,series_snipe_only_self_rolls:true},
 'Kakera Farmer':{rolling:true,kakera_reaction_snipe_mode:true,dk_power_management:true},
 'Key Farmer':{rolling:true,key_mode:true,pause_on_key_limit:true},
 Balanced:{rolling:true,reactive_snipe_on_own_rolls:true,snipe_mode:false,kakera_reaction_snipe_mode:false,key_mode:false}
}
const quick=['roll_command','rolling','use_slash_rolls','min_kakera','reactive_snipe_on_own_rolls','snipe_mode','kakera_reaction_snipe_mode','key_mode']
const menu:Category[]=[{title:'Basics',hint:'Pick a play style, then adjust the settings most people change.',groups:[{title:'Essentials',keys:quick}]},...categories]
// Notes written for the old window's own controls are left out or reworded.
const note=(f:Field)=>/^(This setting is also|Keep this secret)/.test(f.description||'')?'':(f.description||'').replace('Drag cards from highest to lowest priority.','Highest priority first. Use the arrows to change the order.')
const format=(v:any)=>typeof v==='boolean'?(v?'On':'Off'):String(v??'—')
function App(){
 const [data,setData]=useState<Data>(),[page,setPage]=useState('Overview'),[selected,select]=useState('')
 const [draft,edit]=useState<Values>({}),[base,setBase]=useState<Values>({})
 const [query,search]=useState(''),[section,filter]=useState('Basics'),[list,pick]=useState('wishlist')
 const [entry,type]=useState(''),[error,warn]=useState(''),[busy,lock]=useState(false)
 const [strategy,preview]=useState(''),[shownNames,showNames]=useState(120)
 const [creating,mode]=useState(''),[target,rename]=useState(''),[revision,bump]=useState(0)
 const [picked,pickAccounts]=useState<string[]>([]),[anchor,setAnchor]=useState('')
 const [folderName,nameFolder]=useState<{was?:string;move?:string;text:string}>(),[shelf,showShelf]=useState(false)
 const dirty=Object.keys(draft).length>0
 const invalidKeys=Object.keys(draft).filter(k=>draft[k]===undefined)
 async function request(action:string,payload:Values={},silent=false){
   if(!silent){lock(true);warn('')}
   try{
     const response=await window.pywebview.api.request(action,payload)
     if(response.error)throw Error(response.error)
     setData(old=>({...old,...response.data}))
     return true
   }catch(e){warn(String(e));return false}finally{if(!silent)lock(false)}
 }
 useEffect(()=>{
   const init=()=>request('init')
   if(window.pywebview) init()
   else window.addEventListener('pywebviewready',init,{once:true})
   return ()=>window.removeEventListener('pywebviewready',init)
 },[])
 // A service that is still working is asked more often, so a reply shows up as it is written.
 const working=!!data?.panels[page.slice(1)]?.busy&&page.startsWith('@')
 useEffect(()=>{
   if(!data||busy)return
   const service=page.startsWith('@')
   const timer=setInterval(()=>{if(!document.hidden)request(['@Cloud','@Activity'].includes(page)&&!working?'refresh':'state',{title:page.slice(1)},true)},working?700:service?5000:2000)
   return ()=>clearInterval(timer)
 },[!!data,busy,page,working])
 useEffect(()=>{
   const guard=(e:BeforeUnloadEvent)=>{if(dirty){e.preventDefault();e.returnValue=''}}
   window.addEventListener('beforeunload',guard)
   return ()=>window.removeEventListener('beforeunload',guard)
 },[dirty])
 if(!data)return <main>{error||'Opening your presets...'}</main>
 const {profiles,folders,fields,views,history}=data
 const {by,down}=readSort(data.sort,orders), shown=sorted(profiles,orders[by],down)
 const dated=orders[by].date
 const current=profiles.find(p=>p.name===selected) || (!dirty?profiles.find(p=>!p.archived)||profiles[0]:undefined)
 const values={...(dirty?base:current?.values),...draft}
 const get=(key:string)=>values[key]??fields[key]?.default
 const run=(action:string,payload:Values={})=>request(action,{name:current?.name,...payload})
 const startCreate=(action:string)=>{mode(action);rename('')}
 function change(changes:Values){
   if(!current)return
   if(!dirty){select(current.name);setBase(current.values)}
   const next={...draft,...changes}
   for(const key in next)if(JSON.stringify(next[key])===JSON.stringify((dirty?base:current.values)[key]))delete next[key]
   edit(next)
 }
 function go(next:string,name?:string){
   if(name && name!==current?.name){
     if(dirty&&!window.confirm('Discard your unsaved settings?'))return
     edit({});select(name)
   }
   setPage(next);showNames(120);mode('');search('');type('');warn('');preview('')
   document.querySelector('main')?.scrollTo(0,0)
 }
 const running=profiles.filter(p=>p.running).length
 const navigation=['Overview','Accounts','Wishlist','Settings','Activity']
 const match=(s:string)=>s.toLowerCase().includes(query.trim().toLowerCase())
 // Archived accounts keep working; they are only left out of the main list.
 const archived=shown.filter(p=>p.archived), listed=shown.filter(p=>p.archived===(shelf&&page==='Accounts'))
 const archive=(p:Profile)=>(p.archived||!p.values.autostart||confirm('Archiving only hides '+p.name+'. It will still start with Windows. Archive anyway?'))&&request('archive',{name:p.name,archived:!p.archived})
 // Searching looks inside closed folders too; empty folders are left out of the results.
 const groups=[...folders,{name:'',closed:false}].map(f=>({...f,closed:f.closed&&!query.trim(),list:listed.filter(p=>p.folder===f.name&&match(p.name))}))
   .filter(g=>g.list.length||(g.name&&!shelf&&!query.trim()))
 async function saveFolder(){
   const {was,move,text}=folderName!
   if(await request('folder',{command:was?'rename':'create',name:was,target:text})){nameFolder(undefined);if(move)await request('move',{name:move,folder:text.trim()})}
 }
 const visible=listed.filter(p=>match(p.name)), chosen=listed.filter(p=>picked.includes(p.name)), names=(list:Profile[])=>list.map(p=>p.name)
 // Ctrl adds or removes one account; Shift takes everything between the last one and this one.
 function choose(name:string,range:boolean){
   const order=names(groups.flatMap(g=>g.closed?[]:g.list)), from=order.indexOf(anchor), to=order.indexOf(name)
   if(range&&from>=0&&to>=0)pickAccounts(Array.from(new Set([...picked,...order.slice(Math.min(from,to),Math.max(from,to)+1)])))
   else{pickAccounts(picked.includes(name)?picked.filter(n=>n!==name):[...picked,name]);setAnchor(name)}
 }
 async function onChosen(command:string,list=chosen){
   if(await request('selected',{command,names:names(list)})&&command==='duplicate')pickAccounts([])
 }
 function stopChosen(){
   const list=chosen.filter(p=>p.running), others=Array.from(new Set(list.flatMap(p=>p.together))).filter(n=>!names(list).includes(n))
   if(!others.length||confirm('These run in the same process and will stop too: '+others.join(', ')+'. Continue?'))onChosen('stop',list)
 }
 function deleteChosen(){
   const list=chosen.filter(p=>!p.running), kept=chosen.filter(p=>p.running)
   if(confirm('Delete '+list.length+(list.length===1?' preset':' presets')+' including history and pictures? This cannot be undone.\n\n'+names(list).join('\n')+
     (kept.length?'\n\nStill running, so not deleted: '+names(kept).join(', '):'')))onChosen('delete',list)
 }
 const restart=(names:string[])=>request('restart',{names})
 async function save(){
   if(!await request('save',{name:selected,before:base,changes:draft}))return false
   edit({});preview('');return true
 }
 const items:string[]=Array.isArray(get(list))?get(list):[]
 // All tokens of a preset are edited in one place, under the first of their two settings.
 const single=(key:string)=>key!=='tokens'
 const usable=(key:string)=>single(key)&&(!needs[key]||!!get(needs[key]))
 const name=(key:string)=>splitLabel(fields[key].label)[0]
 const open=menu.find(c=>c.title===section)||menu[0]
 // While searching, every category is looked through and hidden settings show up too.
 const sections=query.trim()?categories.map(c=>({...c,groups:c.groups.map(g=>({...g,title:c.title+' · '+g.title,
   keys:g.keys.filter(k=>single(k)&&match((k==='token'?'additional tokens accounts ':'')+k+' '+fields[k].label+' '+note(fields[k])+' '+c.title+' '+g.title))})).filter(g=>g.keys.length)})).flatMap(c=>c.groups)
  :open.groups.map(g=>({...g,keys:g.keys.filter(usable)}))
 const pending=(c:Category)=>c.groups.flatMap(g=>g.keys).filter(k=>k in draft).length
 const openSection=(title:string)=>{filter(title);search('');preview('');document.querySelector('main')?.scrollTo(0,0)}
 function setting(key:string){
  const override=data!.optional.includes(key), own=!override||values[key]!=null||invalidKeys.includes(key)
  if(key==='token')return <div className="row field tall" key={current!.name+':'+key}>
   <div className="about"><b>Discord accounts</b><small>Every account here runs with the settings of this preset.</small></div>
   <Tokens profile={current!} disabled={busy||dirty} run={run} warn={warn}/></div>
  const f=fields[key], [label,extra]=splitLabel(f.label.replace(/unchecked (inherits|follows)/,'until you choose your own, it $1')), text=[extra,key==='kakera_emojis'&&!own?'Every color counts until you choose your own.':note(f)].filter(Boolean).join('. ').replace(/([.!?])\. /g,'$1 ')
  const list=listPages.includes(key), secret=data!.private.includes(key)
  const names=f.type==='json'&&Array.isArray(get(key))&&get(key).every((v:any)=>typeof v==='string')
  return <div className={'row field'+(needs[key]&&!query?' child':'')+(secret||wide.includes(key)||names||(override&&own)?' tall':'')} key={current!.name+':'+key}>
   <div className="about"><b>{label}{key in draft&&<span className="changed"> · changed</span>}</b>{text&&<small>{text}</small>}
    {!!query&&!usable(key)&&<small>Works once {name(needs[key])} is on.</small>}</div>
   {list?<button onClick={()=>{pick(key);go('Wishlist')}}>{(get(key)?.length||0)+' names'} <Icon name="Arrow"/></button>:
    secret?<Secret field={key} disabled={busy||dirty} webhook={current!.webhook} run={run}/>:
    key==='server_reset_minute'?<input aria-label={label} type="number" min="0" max="59" placeholder="Auto-detect" value={get(key)??''} onChange={e=>change({[key]:e.target.value===''?null:Number(e.target.value)})}/>:
    <div className="control">{own&&<Control setting={key} field={f} value={draft[key]===undefined&&key in draft?undefined:get(key)} update={v=>change({[key]:v})}/>}
     {override&&<button className="link" onClick={()=>change({[key]:values[key]!=null?null:get(key)})}>{values[key]!=null?'Use the default':'Choose my own'}</button>}</div>}
  </div>
 }
 // One line of the accounts list, on the overview and on the accounts page.
 const account=(p:Profile,i:number)=>
     <div className={'row'+(hero?'':' account')+(!hero&&picked.includes(p.name)?' picked':'')} key={p.name}>
     {!hero&&<input type="checkbox" aria-label={'Select '+p.name} checked={picked.includes(p.name)} onChange={()=>{}} onClick={e=>choose(p.name,e.shiftKey)}/>}
     <button className="identity" title={hero?undefined:'Ctrl+click or Shift+click to select'} onClick={e=>!hero&&(e.ctrlKey||e.metaKey||e.shiftKey)?choose(p.name,e.shiftKey):go('Settings',p.name)}><span className={'avatar tone'+i%4}>{p.name.slice(0,2).toUpperCase()}</span>
     <span className="truncate">{p.name}<small>{p.values.roll_command||'—'} · {p.values.wishlist?.length||0} wishes{dated&&' · '+(p[dated]?dated+' '+day(p[dated]!):'not '+dated+' yet')}</small></span></button>
     <span className={'status '+(p.running?'live':'')}>● {p.running?'Running':'Stopped'}</span>
     {!hero&&<select className="folder-of" aria-label={'Folder of '+p.name} title="Folder" disabled={busy} value={folders.findIndex(f=>f.name===p.folder)} onChange={e=>{const i=Number(e.target.value);i===-2?nameFolder({move:p.name,text:''}):request('move',{name:p.name,folder:folders[i]?.name})}}>
      <option value={-1}>No folder</option>{folders.map((f,i)=><option key={f.name} value={i}>{f.name}</option>)}<option value={-2}>New folder…</option></select>}
     <button onClick={()=>go('Wishlist',p.name)} title="Wishlist"><Icon name="Wishlist"/></button>
     <button onClick={()=>go('Settings',p.name)}>Settings</button>
     {!hero&&<button disabled={busy} onClick={()=>archive(p)}>{p.archived?'Restore':'Archive'}</button>}
     {p.running&&<button className="restart" disabled={busy||dirty} onClick={()=>restart([p.name])}><Icon name="Restart"/>Restart</button>}
     <button className={p.running?'danger':'play'} disabled={busy||dirty} onClick={()=>(!p.running||!p.together.length||confirm(p.name+' runs in one process with '+p.together.join(', ')+'. Stop all of them?'))&&request(p.running?'stop':'start',{name:p.name})}><Icon name={p.running?'Stop':'Play'}/>{p.running?'Stop':'Start'}</button>
     </div>
 const activity=history.filter(h=>match(h.name+' '+h.title))
 const found=items.map((item,index)=>({item,index})).filter(x=>match(String(x.item)))
 const add=()=>{const names=entry.split(/[,\n$]/).map(s=>s.trim()).filter(Boolean)
   if(names.length){change({[list]:Array.from(new Set([...items,...names]))});type('')}}
 const hero=page==='Overview'
 const title=page.startsWith('@')?page.slice(1):''
 const panel=data.panels[title]
 return <Icons.Provider value={data.icons}><div className="shell">
 <aside>
  <div className="brand"><strong>Muda<i>Remote</i></strong>{views.length>0&&<small>PRO</small>}</div>
  <h4>Workspace</h4>
  {navigation.map(n=><button key={n} className={page===n?'nav active':'nav'} onClick={()=>go(n)}><Icon name={n}/>{n}</button>)}
  {views.length>0&&<><h4>Connected services</h4>{views.map(v=><button className={title===v?'nav active':'nav'} key={v} onClick={()=>{
    go('@'+v);request('refresh',{title:v})
  }}><Icon name={v}/>{v==='Activity'?'Cloud activity':v}{data.panels[v]?.hint&&<span className="dot" role="img" aria-label={data.panels[v].hint} title={data.panels[v].hint}/>}</button>)}</>}
  <div className="mt-auto pt-6">{!views.length&&<button className="nav" onClick={()=>go('Versions')}><Icon name="More"/>Versions</button>}</div>
 </aside>
 <main>
  <header><div><div className="eyebrow">{panel?'Connected services':'Local workspace'}</div><h1>{title==='Activity'?'Cloud activity':title||page}</h1></div>
  {panel?<button onClick={()=>request('refresh',{title})}>Refresh</button>:
  <div className="flex gap-3 items-center">{current&&<select aria-label="Active preset" value={current.name} onChange={e=>go(page,e.target.value)}>{shown.filter(p=>!p.archived).map(p=><option key={p.name}>{p.name}</option>)}{!!archived.length&&<optgroup label="Archived">{archived.map(p=><option key={p.name}>{p.name}</option>)}</optgroup>}</select>}
  <button className="primary" disabled={busy||dirty} onClick={()=>startCreate('create')}>＋ New preset</button></div>}</header>
  {creating&&<form className="row mb-4" onSubmit={async e=>{
    e.preventDefault()
    if(await run(creating,{target})){if(creating==='create')showShelf(false);mode('');go('Accounts',target.trim())}
  }}><input autoFocus required maxLength={80} placeholder="Preset name" value={target} onChange={e=>rename(e.target.value)}/>
  <button disabled={busy||dirty} className="primary">{creating==='create'?'Create':'Duplicate'}</button>
  <button type="button" onClick={()=>mode('')}>Cancel</button></form>}
  {error&&<div className="error" role="alert">{error}</div>}
  {page==='Versions'?<section className="p-5 flex flex-wrap gap-3">
    {Object.entries(data.updates).map(([key,value])=><button key={key} onClick={()=>run('updates',{command:key,enabled:!value})}>{key==='beta'?'Beta channel':'Check at launch'} · {format(value)}</button>)}
    <button onClick={()=>run('updates',{command:'check'})}>Check for updates</button>
    <button onClick={()=>run('updates',{command:'versions'})}>Choose version</button></section>:
  panel?<><Service key={title+JSON.stringify(panel.inputs)} panel={panel} disabled={busy||dirty} invoke={payload=>run('extension',{title,...payload})}/>{(panel.rows.length>5||query)&&<input className="mb-4 w-full" placeholder={'Search '+title} value={query} onChange={e=>search(e.target.value)}/>}
   <section>{panel.rows.filter(r=>match(r.title+' '+r.detail)).map((r,i)=><div className="row" key={r.key??i}><Icon name={title}/><b>{r.title}</b><p>{r.detail}</p><small className="ml-auto">{r.tag}</small></div>)}
    {!panel.rows.some(r=>match(r.title+' '+r.detail))&&<p className="p-5">{panel.notice||'No matches.'}</p>}</section></>:
  !current?<section className="welcome"><h2>{dirty?'Preset unavailable':'Your first Mudae preset'}</h2><p>{dirty?'Discard the draft to choose another preset.':'Add a Discord account and roll channel to get started.'}</p>
   {!dirty&&<button className="primary" onClick={()=>startCreate('create')}>Create preset</button>}</section>:<>
  {hero&&<div className="stats">{[
    ['Accounts',running+' / '+profiles.length,'Running','Accounts'],['Play',get('rolling')?((get('use_slash_rolls')?'/':'$')+get('roll_command')):'Off','Roll pool','Settings'],
    ['Settings',get('min_kakera'),'Min. Kakera','Settings'],['Wishlist',get('wishlist')?.length??0,'Wishes','Wishlist']
  ].map(([icon,count,label,target])=><button key={label} onClick={()=>go(target)}><span><Icon name={icon}/>{label}</span><b>{count}</b></button>)}</div>}
  {(hero||page==='Activity')&&<Earnings profile={current}/>}
  {hero&&data.pro&&<section className="row mt-4"><Icon name="Cloud"/>
   <p className="flex-1">Keep your bot running while your PC is off. MudaRemote Pro runs it in the cloud, free for 14 days.</p>
   <button disabled={busy} onClick={()=>request('pro',{command:'open'})}>See Pro</button>
   <button className="link" disabled={busy} onClick={()=>request('pro',{command:'hide'})}>Hide</button></section>}
  {page==='Accounts'&&<section className="p-5">
    <h2>{current.name}</h2>
    <Tokens key={current.name} profile={current} run={run} disabled={busy||dirty} warn={warn}/>
    <Secret key={current.name+'webhook'} field="webhook_url" run={run} disabled={busy||dirty} webhook={current.webhook}/>
    <div className="flex flex-wrap gap-2 mt-4">
    <button disabled={busy||dirty} onClick={()=>startCreate('duplicate')}>Duplicate</button>
    <button disabled={busy||dirty} onClick={()=>run('export')}>Copy without secrets</button>
    <button disabled={busy||dirty||profiles.length<2} onClick={()=>confirm('Replace play settings and lists in every other preset?')&&run('applyAll')}>Apply to all</button>
    <button disabled={busy||dirty||profiles.length<2} onClick={()=>confirm('Also replace channels, prefixes, main account and autostart on every other preset? Tokens and webhooks are kept.')&&run('applyAll',{includeIdentity:true})}>Apply including channels</button>
    <button className="danger" disabled={busy||dirty||current.running} onClick={()=>confirm('Delete '+current.name+' including its history and pictures?')&&run('delete')}>Delete</button>
    </div></section>}
  {(hero||page==='Accounts')&&<>
    <div className="heading"><h2>Your accounts</h2><div className="flex gap-3 items-center">
     {running>0&&<button disabled={busy||dirty} title="Close every running preset and start it again" onClick={()=>restart(profiles.filter(p=>p.running).map(p=>p.name))}><Icon name="Restart"/>Restart all</button>}
     <SortMenu orders={orders} by={by} down={down} choose={by=>request('sort',{by})}/>
     {hero?<button className="link" onClick={()=>go('Accounts')}>View all <Icon name="Arrow"/></button>:<><input placeholder="Find a preset" value={query} onChange={e=>search(e.target.value)}/><button disabled={busy} onClick={()=>nameFolder({text:''})}>＋ New folder</button></>}</div></div>
    {!hero&&(shelf||!!archived.length)&&<div className="tabs">{[false,true].map(side=><button key={String(side)} className={shelf===side?'active':''} onClick={()=>showShelf(side)}>
     {side?'Archived · '+archived.length+(archived.some(p=>p.running)?' ('+archived.filter(p=>p.running).length+' running)':''):'Main list · '+(profiles.length-archived.length)}</button>)}</div>}
    {!hero&&folderName&&<form className="flex gap-2 mb-4" onSubmit={e=>{e.preventDefault();saveFolder()}}>
     <input autoFocus required maxLength={80} aria-label="Folder name" placeholder="Folder name" value={folderName.text} onChange={e=>nameFolder({...folderName,text:e.target.value})}/>
     <button className="primary" disabled={busy}>{folderName.was?'Rename':folderName.move?'Create and move '+folderName.move:'Create'}</button><button type="button" onClick={()=>nameFolder(undefined)}>Cancel</button></form>}
    {!hero&&<div className="flex flex-wrap gap-2 mb-4 items-center">
     <label className="pick"><input type="checkbox" checked={!!visible.length&&visible.every(p=>picked.includes(p.name))} onChange={e=>pickAccounts(e.target.checked?names(visible):[])}/>{chosen.length?chosen.length+' selected':'Select all'}</label>
     <button disabled={busy||dirty||!chosen.length} onClick={()=>onChosen('export')}>Copy without secrets</button>
     <button disabled={busy||dirty||!chosen.length} onClick={()=>onChosen('duplicate')}>Duplicate</button>
     <button disabled={busy||dirty||!chosen.some(p=>!p.running)} onClick={()=>onChosen('start',chosen.filter(p=>!p.running))}>Start</button>
     <button disabled={busy||dirty||!chosen.some(p=>p.running)} onClick={stopChosen}>Stop</button>
     <button className="danger" disabled={busy||dirty||!chosen.some(p=>!p.running)} onClick={deleteChosen}>Delete</button>
    </div>}
    {hero?<section>{listed.slice(0,4).map(account)}{!listed.length&&<p className="p-5">Every preset is archived.</p>}</section>:<>
     {groups.map(g=><section className="mb-4" key={g.name}>
      {(g.name||groups.length>1)&&<div className="row folder">
       {g.name?<button className="identity" aria-expanded={!g.closed} onClick={()=>request('folder',{command:'fold',name:g.name,closed:!g.closed},true)}><span className={'chevron'+(g.closed?'':' open')}><Icon name="Play"/></span>{g.name}</button>:<b className="identity">No folder</b>}
       <span className="status">{g.list.length+(g.list.length===1?' preset':' presets')+(g.list.some(p=>p.running)?' · '+g.list.filter(p=>p.running).length+' running':'')}</span>
       {g.name&&<><button disabled={busy} onClick={()=>nameFolder({was:g.name,text:g.name})}>Rename</button>
       <button className="danger" disabled={busy} onClick={()=>confirm('Delete the folder '+g.name+'? Its presets are kept and go back to the list.')&&request('folder',{command:'delete',name:g.name})}>Delete folder</button></>}</div>}
      {!g.closed&&g.list.map(account)}
      {!g.closed&&!g.list.length&&<p className="p-5">Empty. Pick this folder on a preset to move it here.</p>}</section>)}
     {!groups.length&&<section><p className="p-5">{listed.length?'No matching presets.':shelf?'Nothing is archived.':'Every preset is archived.'}</p></section>}
    </>}
  </>}
  {(hero||page==='Activity')&&<><div className="heading"><h2>Session activity</h2>{hero?<button className="link" onClick={()=>go('Activity')}>See history <Icon name="Arrow"/></button>:<input placeholder="Search activity" value={query} onChange={e=>search(e.target.value)}/>}</div>
    <section>{activity.slice(0,hero?5:undefined).map((a,i)=><div key={i} className="row"><Icon name="Activity"/><b>{a.name}</b><p>{a.title}</p><small className="ml-auto">{a.time}</small></div>)}
    {!activity.length&&<div className="empty"><Icon name="Activity"/>{query?'No matches.':'Starts, stops and saved changes from this session appear here.'}</div>}</section></>}
  {page==='Wishlist'&&<>
    <div className="tabs">{Object.entries(lists).map(([key,name])=><button key={key} className={list===key?'active':''} onClick={()=>{pick(key);showNames(120);search('');type('')}}>{name} · {get(key)?.length||0}</button>)}</div>
    <section className="p-5"><h2>Add to {lists[list]}</h2><p className="mt-1">Paste multiple names separated by commas, $ or line breaks.</p>
    <div className="flex gap-3 mt-4"><textarea className="flex-1" rows={2} value={entry} placeholder="Enter names" onChange={e=>type(e.target.value)}/><button className="primary" onClick={add}>＋ Add</button></div></section>
    <div className="heading"><h2>{lists[list]}</h2>{list!=='series_wishlist'&&<button onClick={()=>bump(v=>v+1)}>Refresh pictures</button>}<input placeholder="Find a name" value={query} onChange={e=>search(e.target.value)}/></div>
    <Portraits name={current.name} keys={list==="series_wishlist"?[]:found.slice(0,shownNames).map(x=>String(x.item))} revision={revision}><div className="targets">{found.slice(0,shownNames).map(({item,index})=><section key={index} className="p-4"><div className="flex items-center gap-3">{list!=='series_wishlist'&&<Portrait character={String(item)} save={async src=>{if(await run('picture',{character:item,src}))bump(v=>v+1)}}/>}<b>{String(item)}</b></div>
    <div className="flex justify-between mt-4">
    {list!=='series_wishlist'&&<button className="link" onClick={()=>{
      const dest=list==='wishlist'?'avoid_list':'wishlist'
      change({[list]:items.filter((_,i)=>i!==index),[dest]:Array.from(new Set([...(get(dest)||[]),item]))})
    }}>{list==='wishlist'?'Move to never claim':'Move to wishlist'}</button>}
    <button className="danger" onClick={()=>change({[list]:items.filter((_,i)=>i!==index)})}>Remove</button></div>
    {index>0&&<button className="link" onClick={()=>change({[list]:[item,...items.filter((_,i)=>i!==index)]})}>↑ Move to top</button>}</section>)}</div></Portraits>
    {found.length>shownNames&&<button className="mt-4 w-full" onClick={()=>showNames(n=>n+240)}>Show more · {found.length-shownNames} left</button>}
    {!found.length&&<p>{query?'No matches.':'No names in this list yet.'}</p>}
  </>}
  {page==='Settings'&&<div className="settings">
   <nav className="categories" aria-label="Setting categories">
    <input type="search" aria-label="Search all settings" placeholder="Search settings" value={query} onChange={e=>search(e.target.value)}/>
    {menu.map(c=><button key={c.title} aria-current={!query&&c===open?'page':undefined} className={!query&&c===open?'active':''} onClick={()=>openSection(c.title)}>
     {c.title}{c!==menu[0]&&pending(c)>0&&<span className="count" aria-label={pending(c)+' unsaved'}>{pending(c)}</span>}</button>)}
   </nav>
   <div className="min-w-0">
    <div className="category"><h2>{query?'Results for “'+query.trim()+'”':open.title}</h2>{!query&&<p>{open.hint}</p>}</div>
    {!query&&open===menu[0]&&<section className="p-5"><h3>Play style</h3><p className="mt-1 mb-4">See what a style changes before you use it.</p>
     <div className="flex flex-wrap gap-2">{Object.keys(strategies).map(key=><button className={strategy===key?'active':''} aria-pressed={strategy===key} key={key} onClick={()=>preview(strategy===key?'':key)}>{key}</button>)}</div>
     {strategy&&<div className="mt-4">{Object.entries(strategies[strategy]).filter(([key,val])=>get(key)!==val).map(([key,val])=><p key={key}>{name(key)}: {format(get(key))} → {format(val)}</p>)}
      {Object.entries(strategies[strategy]).every(([key,val])=>get(key)===val)?<p>Your settings already match this style.</p>:
      <button className="primary mt-3" onClick={()=>{change(strategies[strategy]);preview('')}}>Use this style</button>}</div>}</section>}
    {sections.filter(g=>g.keys.length).map(g=><React.Fragment key={g.title}>
     <h3 className="group">{g.title}</h3>{g.hint&&<p className="group-hint">{g.hint}</p>}
     <section>{g.keys.includes('shop_perks')?<ShopSection key={current.name} preset={current.name} get={get} lines={!query}>{g.keys.map(setting)}</ShopSection>:g.keys.map(setting)}
      {!query&&g.title==='Startup'&&<div className="row"><p className="flex-1">Send the fast setup message one more time.</p><button disabled={dirty||busy||!get('fast_setup')} onClick={()=>run('rearm')}>Send again</button></div>}
      {!query&&g.title==='Perk 10'&&<div className="row"><p className="flex-1">Run one upgrade now, even with the switch off.</p><button disabled={dirty||busy} onClick={()=>run('perk')}>Upgrade now</button></div>}
      {!query&&g.title==='Shop ($shop)'&&<div className="row"><p className="flex-1">Open the shop once and buy what these settings allow, even with the switch off.</p><button disabled={dirty||busy} onClick={()=>run('shop')}>Upgrade now</button></div>}
     </section></React.Fragment>)}
    {!!query&&!sections.length&&<section><p className="p-5">Nothing found. Try a command such as $dk, or a shorter word.</p></section>}
   </div></div>}
  </>}
  {dirty&&<footer><b>{invalidKeys.length?'Check '+invalidKeys.map(name).join(', '):Object.keys(draft).length+' pending · '+selected}</b><button className="ml-auto" onClick={()=>{edit({});warn('')}}>Discard</button>
   {current?.running&&<button disabled={busy||invalidKeys.length>0} onClick={async()=>{if(await save())restart([selected])}}>Apply and Restart</button>}
   <button disabled={!current||busy||invalidKeys.length>0} className="primary" onClick={save}>Save changes</button></footer>}
 </main></div></Icons.Provider>
}
function Control({field:f,value,update,setting}:{setting:string,field:Field,value:any,update:(v:any)=>void}){
 const Special=special[setting]
 if(Special)return <Special value={value} label={f.label} update={update}/>
 if(f.choices)return <select aria-label={f.label} value={value} onChange={e=>update(e.target.value)}>{Object.entries(f.choices).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>
 if(f.type==='boolean')return <button aria-label={f.label} role="switch" aria-checked={!!value} className={'switch '+(value?'on':'')} onClick={()=>update(!value)}><span/></button>
 if(Array.isArray(value)&&value.every(v=>typeof v==='string'))
  return <ListControl value={value} label={f.label} update={update}/>
 if(f.type==='json'||typeof f.default==='object'||typeof value==='object')return <JsonControl value={value} update={update} label={f.label} array={Array.isArray(f.default)}/>
 return <input aria-label={f.label} type={f.type==='number'?'number':'text'} step="any" value={value??''} onChange={e=>update(f.type==='number'&&e.target.value!==''?Number(e.target.value):e.target.value)}/>
}
function ListControl({value,label,update}:{value:string[];label:string;update:(v:string[])=>void}){
 const [item,set]=useState('')
 const add=()=>{if(item.trim()){update([...value,item.trim()]);set('')}}
 return <div className="list-control">
 {value.map((s,i)=><div className="flex items-center gap-1" key={i}>
  <input aria-label={label+' '+(i+1)} value={s} onChange={e=>update(value.map((v,j)=>i===j?e.target.value:v))}/>
  <button aria-label="Move up" disabled={!i} onClick={()=>{const copy=value.slice();copy.splice(i,1);copy.splice(i-1,0,s);update(copy)}}>↑</button>
  <button aria-label="Remove item" onClick={()=>update(value.filter((_,j)=>j!==i))}>×</button></div>)}
 <div className="flex gap-1"><input aria-label={label} value={item} placeholder="New item" onChange={e=>set(e.target.value)} onKeyDown={e=>{if(e.key==='Enter')add()}}/><button onClick={add}>Add</button></div>
 </div>
}
function JsonControl({value,update,label,array}:{array:boolean,value:any,update:(v:any)=>void,label:string}){
 const [raw,set]=useState<string>(),[invalid,flag]=useState(false)
 useEffect(()=>{if(value!==undefined&&invalid){flag(false);set(undefined)}},[JSON.stringify(value)])
 return <div><textarea aria-label={label} rows={3} value={raw??JSON.stringify(value)} onChange={e=>{
  set(e.target.value)
  try{const parsed=JSON.parse(e.target.value);if(array!==Array.isArray(parsed)||!parsed||typeof parsed!=='object')throw Error()
    update(parsed);flag(false)}catch{flag(true);update(undefined)}
 }} onBlur={()=>{if(!invalid)set(undefined)}}/>{invalid&&<small role="alert">Invalid JSON. Only valid edits are saved.</small>}</div>
}
createRoot(document.getElementById('root')!).render(<App/>)
