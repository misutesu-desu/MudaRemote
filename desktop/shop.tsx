import React from 'react'

export type Shop = {name:string; stock:number|null; order:number[]; perks:Record<string,{level:number;next:number;left:number;unread:boolean}>}

const all=[1,2,3,4,5,6,7,8,9,10]
const say=(n:number)=>n.toLocaleString('en')

const numbers=(value:any):number[]=>(Array.isArray(value)?value:[]).map(Number).filter((n,i,list)=>all.includes(n)&&list.indexOf(n)===i)
/** All ten as the bot takes them: the player's first, then the automatic order. */
const inLine=(picked:number[],order:number[])=>[...picked,...[...order,...all].filter((n,i,list)=>!picked.includes(n)&&list.indexOf(n)===i)]

/** What the shop saves for next on one account, by the settings in sight (saved or not). */
function next({perks,order,stock}:Shop,get:(key:string)=>any){
 const picked=numbers(get('shop_perks')), auto=!!get('shop_auto_pick')
 if(!auto&&!picked.length)return 'No perk is chosen, so nothing is saved.'
 if(!Object.keys(perks).length)return get('auto_shop')?'The bot reads the shop first; then the amount shows here.':'Turn the shop upgrade on and save: the bot reads the shop and the amount shows here.'
 // The bot leaves out a perk it could not read; one you chose yourself is waited for.
 const line=auto?inLine(picked,order).filter(n=>perks[n]&&!perks[n].unread):picked
 const goal=line.find(n=>!perks[n]||perks[n].left>0)
 if(goal===undefined){
  const hidden=auto?all.filter(n=>!perks[n]||(perks[n].unread&&perks[n].left>0)):[]
  return hidden.length?`Shop perk ${hidden.join(', ')} could not be read; all others are at their maximum.`:
   auto?'Every perk is at its maximum, so nothing is saved.':'The perks you chose are at their maximum, so nothing is saved.'
 }
 if(!perks[goal])return `Shop perk ${goal} could not be read, so the shop waits for it.`
 const {level,left}=perks[goal], whole=!!get('shop_save_up'), cost=whole?left:perks[goal].next
 const text=`Next: shop perk ${goal}, level ${level} → ${whole?10:level+1}. `
 if(stock===null)return text+`It costs ${say(cost)} spheres.`
 const have=Math.max(0,stock-(Number(get('shop_keep_spheres'))||0))
 return text+(have<cost?`${say(have)} of ${say(cost)} spheres, ${say(cost-have)} to go.`:`All ${say(cost)} spheres are there.`)
}

/** One line for each account of the preset; names only where there are several. */
const shopLines=(shops:Shop[],get:(key:string)=>any)=>
 shops.map((shop,i)=>(shops.length>1?(shop.name||'Account '+(i+1))+': ':'')+next(shop,get))

const names=[
 "Perk 1's spawn bonus for the character itself (+10% a level)",
 "Rewards in a megasphere (+3 a level)",
 "Perk 3's extra kakera button is never blue (+10% a level)",
 "Omega key with a key from perk 4 (+5% a level)",
 "+1 $ot from perk 5's spheres (+0.014% a level)",
 "Free claim and omega key for perk 6's wishes (+1% and +50% a level)",
 "Perk 7's chaos kakera count double (+2% a level)",
 "More kakera from perk 8 (+5% a level)",
 "More sphere buttons a day (+1 a level)",
 "+1 $ot on the first $oh of the day (+0.25% a level)",
]

/** What the perk list needs besides its own value. */
const ShopView=React.createContext<{auto:boolean;shops:Shop[]}>({auto:true,shops:[]})

/** The ten perks with arrows, the top one is bought first. The player switches them on himself when the bot does not choose. */
export function ShopPerks({value,label,update}:{value:any;label:string;update:(v:number[])=>void}){
 const {auto,shops}=React.useContext(ShopView), {perks,order}=shops[0]||{perks:{},order:all}
 const picked=numbers(value), known=Object.keys(perks).length>0
 const skipped=(n:number)=>auto&&known&&(!perks[n]||perks[n].unread||!perks[n].left)
 const line=auto?inLine(picked,order).filter(n=>!skipped(n)):picked
 const rest=auto?inLine(picked,order).filter(skipped):all.filter(n=>!picked.includes(n))
 const move=(i:number,to:number)=>{
  const moved=line.slice();moved.splice(to,0,...moved.splice(i,1))
  // A skipped perk keeps its place among the chosen ones: another account may still need it.
  update(auto?[...moved,...rest.filter(n=>picked.includes(n))]:moved)
 }
 const level=(n:number)=>!known?'':!perks[n]||perks[n].unread?'Level not read':perks[n].left?`Level ${perks[n].level} · ${say(perks[n].left)} to max`:'MAX'
 const row=(n:number,i:number)=><li key={n} className={i<0?'off':''}>
  <small className="place">{i<0?'':i+1}</small>
  <span><b>Perk {n}</b><small>{names[n-1]}</small></span>
  <em>{level(n)}{skipped(n)&&', skipped'}</em>
  {i>=0&&<><button aria-label={'Move perk '+n+' up'} disabled={!i} onClick={()=>move(i,i-1)}>↑</button>
   <button aria-label={'Move perk '+n+' down'} disabled={i===line.length-1} onClick={()=>move(i,i+1)}>↓</button></>}
  {!auto&&<button role="switch" aria-label={'Buy perk '+n} aria-checked={i>=0} className={'switch '+(i>=0?'on':'')}
   onClick={()=>update(i>=0?picked.filter(p=>p!==n):[...picked,n])}><span/></button>}</li>
 return <div className="perks" role="group" aria-label={label}>
  <ol>{line.map(row)}{rest.map(n=>row(n,-1))}</ol>
  {known&&shops.length>1&&<small>The levels are those of {shops[0].name||'the first account'}.</small>}
  {auto&&picked.length>0&&<button className="link" onClick={()=>update([])}>Back to the automatic order (fewest spheres left first)</button>}</div>
}

/** The settings of the shop; while they are open the page asks what the bots last saw there. */
export function ShopSection({preset,get,lines,children}:{preset:string;get:(key:string)=>any;lines:boolean;children:React.ReactNode}){
 const [shops,set]=React.useState<Shop[]>([])
 React.useEffect(()=>{
  let gone=false
  const look=()=>{if(!document.hidden)window.pywebview.api.request('shops',{name:preset}).then((r:any)=>{if(!gone&&r.data?.shops)set(r.data.shops)},()=>{})}
  look()
  const timer=setInterval(look,5000)
  return ()=>{gone=true;clearInterval(timer)}
 },[preset])
 return <ShopView.Provider value={{auto:!!get('shop_auto_pick'),shops}}>{children}
  {lines&&shopLines(shops,get).map((line,i)=><div className="row" key={i}><p className="flex-1" aria-live="polite">{line}</p></div>)}</ShopView.Provider>
}
