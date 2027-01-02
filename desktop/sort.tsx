import React, { useEffect, useRef, useState } from 'react'

/** `compare` goes upwards; `down` is the direction an order starts in, such as the newest date first. */
export type Order<T> = { label:string; down?:boolean; compare?:(a:T,b:T)=>number }

/** The saved choice is the order and its direction, such as "name desc". */
export function readSort<T>(saved:string,orders:Record<string,Order<T>>){
 const [key,way]=saved.split(' '), by=key in orders?key:''
 return {by,down:way?way==='desc':!!orders[by].down}
}

/** Descending is always the exact opposite of ascending. */
export function sorted<T>(items:T[],order:Order<T>,down:boolean){
 const list=order.compare?[...items].sort(order.compare):[...items]
 return down?list.reverse():list
}

/** One menu for the order and its direction, as in the Windows file explorer. */
export function SortMenu<T>({orders,by,down,choose}:{orders:Record<string,Order<T>>;by:string;down:boolean;choose:(saved:string)=>void}){
 const [open,show]=useState(false), box=useRef<HTMLDivElement>(null)
 useEffect(()=>{
  if(!open)return
  const outside=(e:Event)=>{if(!box.current?.contains(e.target as Node))show(false)}
  const escape=(e:KeyboardEvent)=>{if(e.key==='Escape'){show(false);box.current?.querySelector('button')?.focus()}}
  document.addEventListener('pointerdown',outside);document.addEventListener('keydown',escape)
  return ()=>{document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',escape)}
 },[open])
 const item=(label:string,checked:boolean,key:string,way:boolean)=>
  <button key={label} role="menuitemradio" aria-checked={checked} onClick={()=>{show(false);if(!checked)choose(key+(way?' desc':' asc'))}}>{label}</button>
 return <div className="sort" ref={box}>Sort by
  <button aria-haspopup="menu" aria-expanded={open} aria-label={'Sort by '+orders[by].label+', '+(down?'descending':'ascending')} onClick={()=>show(!open)}>{orders[by].label} <span aria-hidden>{down?'↓':'↑'}</span></button>
  {open&&<div className="sort-menu" role="menu">
   {Object.entries(orders).map(([key,o])=>item(o.label,key===by,key,!!o.down))}<hr/>
   {item('Ascending',!down,by,false)}{item('Descending',down,by,true)}</div>}</div>
}
