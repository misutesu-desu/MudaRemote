import React from 'react'

type Update = (value:any)=>void
type Props = {value:any; label:string; update:Update}

const number = (text:string) => text === '' ? 0 : Number(text)

function Num({label,value,update}:{label:string;value:number|undefined;update:(v:number|undefined)=>void}){
 return <label className="mini"><small>{label}</small><input type="number" step="any" min="0" value={value??''} onChange={e=>update(e.target.value===''?undefined:Number(e.target.value))}/></label>
}

/** Two numbers: the shortest and the longest wait. */
function Range({value,label,update}:Props){
 const [low,high]=Array.isArray(value)?value:[0,0]
 return <div className="inline" role="group" aria-label={label}>
  <Num label="From (s)" value={low} update={v=>update([v??0,high])}/><Num label="To (s)" value={high} update={v=>update([low,v??0])}/></div>
}

/** Daily breaks, kept as [["01:00","08:00"], …]. */
function Hours({value,label,update}:Props){
 const rows:string[][]=(Array.isArray(value)?value:[]).map((v:any)=>Array.isArray(v)?v:String(v).split('-').map(s=>s.trim()))
 const set=(i:number,side:number,text:string)=>update(rows.map((r,j)=>i===j?(side?[r[0],text]:[text,r[1]]):r))
 return <div className="stack" role="group" aria-label={label}>{rows.map((r,i)=><div className="inline" key={i}>
   <input type="time" aria-label={'Break '+(i+1)+' starts'} value={r[0]} onChange={e=>set(i,0,e.target.value)}/>
   <input type="time" aria-label={'Break '+(i+1)+' ends'} value={r[1]} onChange={e=>set(i,1,e.target.value)}/>
   <button aria-label={'Remove break '+(i+1)} onClick={()=>update(rows.filter((_,j)=>j!==i))}>×</button></div>)}
  <button onClick={()=>update([...rows,['01:00','08:00']])}>Add a break</button></div>
}

/** Crystal name and the power it needs, kept as {"kakeraY": 80}. */
function Powers({value,label,update}:Props){
 const [name,type]=React.useState('')
 const rows=Object.entries((value||{}) as Record<string,number>)
 const add=()=>{const key=name.trim();if(key){update({...value,[key]:value?.[key]??50});type('')}}
 return <div className="stack" role="group" aria-label={label}>{rows.map(([key,power])=><div className="inline" key={key}>
   <span className="flex-1">{key}</span><input type="number" min="0" aria-label={'Power for '+key} value={power} onChange={e=>update({...value,[key]:number(e.target.value)})}/>
   <button aria-label={'Remove '+key} onClick={()=>update(Object.fromEntries(rows.filter(([k])=>k!==key)))}>×</button></div>)}
  <div className="inline"><input className="flex-1" aria-label="Crystal name" placeholder="kakeraY" value={name} onChange={e=>type(e.target.value)} onKeyDown={e=>{if(e.key==='Enter')add()}}/><button onClick={add}>Add</button></div></div>
}

const limits=[['min_kakera','Min. value'],['max_claim_rank','Claim rank'],['max_like_rank','Like rank']]
/** Other limits for one roll round, kept as [{"round": 1, "min_kakera": 300}]. */
function Rounds({value,label,update}:Props){
 const rows:any[]=Array.isArray(value)?value:[]
 const set=(i:number,key:string,v:number|undefined)=>update(rows.map((r,j)=>{
  if(i!==j)return r
  const next={...r,[key]:v};if(v===undefined)delete next[key];return next
 }))
 const next=Math.max(0,...rows.map(r=>Number(r.round)||0))+1
 return <div className="stack" role="group" aria-label={label}>{rows.map((r,i)=><div className="inline" key={r.round??i}>
   <span className="round">Round {r.round}</span>{limits.map(([key,text])=><Num key={key} label={text} value={r[key]} update={v=>set(i,key,v)}/>)}
   <button aria-label={'Remove round '+r.round} onClick={()=>update(rows.filter((_,j)=>j!==i))}>×</button></div>)}
  <button onClick={()=>update([...rows,{round:next}])}>Add round {next}</button></div>
}

function Choices({value,label,update,options}:Props&{options:string[]}){
 const chosen:string[]=(Array.isArray(value)?value:[]).map(String)
 const has=(o:string)=>chosen.some(c=>c.toLowerCase()===o.toLowerCase())
 return <div className="choices" role="group" aria-label={label}>{options.map(o=><button key={o} aria-pressed={has(o)} className={has(o)?'active':''}
  onClick={()=>update(has(o)?chosen.filter(c=>c.toLowerCase()!==o.toLowerCase()):[...chosen,o])}>{o}</button>)}</div>
}

/** Kakera and sphere pictures by lower-case name. */
export const Icons=React.createContext<Record<string,string>>({})
function Crystal({name}:{name:string}){
 const icons=React.useContext(Icons), src=icons[name.toLowerCase()]||icons[name.toLowerCase().replace(/2$/,'')]
 return <>{src&&<img src={src} alt="" width="22" height="22"/>}<span>{name}</span></>
}

/** Crystals to switch on and off. With `ordered` the chosen ones also have a place in line. */
function Crystals({value,label,update,options,ordered}:Props&{options:string[];ordered?:boolean}){
 const [name,type]=React.useState('')
 const chosen:string[]=Array.isArray(value)?value:[]
 const remove=(i:number)=>update(chosen.filter((_,j)=>j!==i))
 const move=(i:number,to:number)=>{const next=chosen.slice();next.splice(to,0,...next.splice(i,1));update(next)}
 const toggle=(o:string)=>update(chosen.includes(o)?chosen.filter(c=>c!==o):[...chosen,o])
 const add=()=>{const key=name.trim();if(key&&!chosen.includes(key))update([...chosen,key]);type('')}
 const rest=options.filter(o=>!chosen.includes(o))
 const shown=ordered?rest:[...options,...chosen.filter(c=>!options.includes(c))]
 return <div className="crystals" role="group" aria-label={label}>
  {ordered&&chosen.length>0&&<ol>{chosen.map((c,i)=><li key={c+i}><small>{i+1}</small><Crystal name={c}/>
   <button aria-label={'Move '+c+' earlier'} disabled={!i} onClick={()=>move(i,i-1)}>←</button>
   <button aria-label={'Move '+c+' later'} disabled={i===chosen.length-1} onClick={()=>move(i,i+1)}>→</button>
   <button aria-label={'Remove '+c} onClick={()=>remove(i)}>×</button></li>)}</ol>}
  {ordered&&rest.length>0&&<small>Not in the order yet. Click one to add it at the end.</small>}
  <div className="choices">{shown.map(o=><button key={o} aria-pressed={ordered?undefined:chosen.includes(o)} className={!ordered&&chosen.includes(o)?'active':''} onClick={()=>toggle(o)}><Crystal name={o}/></button>)}</div>
  <div className="inline"><input aria-label={'Another emoji for '+label} placeholder="Emoji name" value={name} onChange={e=>type(e.target.value)} onKeyDown={e=>{if(e.key==='Enter')add()}}/><button onClick={add}>Add</button></div></div>
}
const kakera=['kakeraP','kakeraD','kakeraC','kakeraL','kakeraW','kakeraR','kakeraO','kakeraY','kakeraG','kakeraT','kakera']
const spheres=['spP','spB','spT','spG','spY','spO','spR','spW','spL','spD','spM','spU']
const pick=(options:string[],ordered=false)=>(p:Props)=><Crystals {...p} options={options} ordered={ordered}/>

const rolls=['wa','ha','ma','wg','hg','mg','wx','hx','mx','wb','hb','mb']
function RollType({value,label,update}:Props){
 return <select aria-label={label} value={value} onChange={e=>update(e.target.value)}>{(rolls.includes(value)?rolls:[value,...rolls]).map(r=><option key={r}>{r}</option>)}</select>
}

/** Settings whose saved shape needs more than one plain field. */
const maxPerkLists:Record<string,string>={'mmz=':'Upgraded, not maxed yet ($mmz%-z=)','mmz-':'Not upgraded at all ($mmz-)',
 hybrid:'Hybrid: upgraded first, then not upgraded','mmz-10':'Without perk 10 ($mmz-10)'}
/** One of the lists above, or a $mm command of the player's own. */
function MaxPerksList({value,label,update}:Props){
 const text=String(value??''), own=!(text in maxPerkLists)
 return <div className="stack"><select aria-label={label} value={own?'own':text} onChange={e=>update(e.target.value==='own'?'$mmz-':e.target.value)}>
   {Object.entries(maxPerkLists).map(([k,v])=><option key={k} value={k}>{v}</option>)}<option value="own">Your own list</option></select>
  {own&&<input aria-label="Your own list" placeholder="$mmz-20" value={text} onChange={e=>update(e.target.value)}/>}</div>
}

export const special:Record<string,(props:Props)=>React.ReactElement>={
 roll_command:RollType, reactive_kakera_delay_range:Range, inactive_hours:Hours, kakera_power_thresholds:Powers, claim_rounds_thresholds:Rounds,
 kakera_emojis:pick(kakera), chaos_emojis:pick(kakera), sphere_perk_emojis:pick(kakera), op5_kakera_emojis:pick(kakera), mk_kakera_emojis:pick(kakera),
 kakera_priority_order:pick(kakera,true), sphere_click_targets:pick(spheres), oh_priority_order:pick(spheres,true), oc_reward_priority_order:pick(spheres,true),
 max_perks_list:MaxPerksList,
 webhook_log_types:p=><Choices {...p} options={['ERROR','WARN','CLAIM','KAKERA','INFO','CHECK','RESET','DEBUG','ALL']}/>,
 debug_log_categories:p=><Choices {...p} options={['all','claim','kakera','roll','status','sphere','coordination','other']}/>,
}
export const wide=['kakera_power_thresholds','claim_rounds_thresholds','webhook_log_types','debug_log_categories','inactive_hours','reactive_kakera_delay_range']
