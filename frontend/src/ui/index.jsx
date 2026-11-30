import { useId, useRef, useEffect, useState } from "react";
import { LoaderCircle, X } from "lucide-react";
import "./primitives.css";

export function Button({ variant="secondary", size="md", loading=false, children, ...props }) {
  return <button type="button" {...props} disabled={props.disabled || loading} aria-busy={loading} className={`ui-button ${variant} ${size} ${props.className || ""}`}><span style={{visibility: loading ? "hidden" : "visible"}}>{children}</span>{loading && <LoaderCircle className="ui-loader" aria-hidden="true" size={18}/>}</button>;
}
export function IconButton({label,children,...props}) { return <Button {...props} aria-label={label} variant="icon">{children}</Button>; }
export function Input(props) { return <input {...props} className="ui-field"/>; }
export function Textarea(props) { return <textarea {...props} className="ui-field"/>; }
export function Select(props) { return <select {...props} className="ui-field"/>; }
export function Switch({checked,onChange,label}) { return <button type="button" role="switch" aria-checked={checked} onClick={()=>onChange(!checked)} className="ui-switch"><i/>{label}</button>; }
export function Tabs({options,value,onChange,label}) {
  const refs=useRef([]);
  return <div className="ui-tabs" role="group" aria-label={label}>{options.map(([key,name],i)=><button type="button" key={key} ref={el=>{refs.current[i]=el;}} data-swatch={["savanna","aurora","dusk"].includes(key)?key:undefined} aria-pressed={key===value} onClick={()=>onChange(key)} onKeyDown={e=>{if(!["ArrowLeft","ArrowRight"].includes(e.key))return;e.preventDefault();const n=(i+(e.key==="ArrowLeft"?-1:1)+options.length)%options.length;refs.current[n].focus();onChange(options[n][0]);}}>{name}</button>)}</div>;
}
export function Card({children,...props}) {return <section {...props} className="ui-card">{children}</section>;}
export function Badge({children}) {return <span className="ui-badge">{children}</span>;}
export function Chip({children,...props}) {return <Button variant="chip" {...props}>{children}</Button>;}
export function Kbd({children}) {return <kbd>{children}</kbd>;}
export function Divider(){return <hr className="ui-divider"/>;}
export function Avatar({name}){return <span className="ui-avatar" aria-label={name}>{name.split(/\s+/).map(s=>s[0]).slice(0,2).join("")}</span>;}
export function Toast({children}){return <div className="ui-toast" role="status">{children}</div>;}
export function Skeleton(){return <span className="ui-skeleton" aria-label="Loading"/>;}
export function Tooltip({label,children}){const id=useId();return <span className="ui-tip" aria-describedby={id}>{children}<span role="tooltip" id={id}>{label}</span></span>;}
export function Modal({open,onClose,title,children,sheet=false}) {
  const ref=useRef(null),id=useId();
  useEffect(()=>{const d=ref.current;if(!open)return;d.showModal();const before=document.body.style.overflow;document.body.style.overflow="hidden";return()=>{d.close();document.body.style.overflow=before;};},[open]);
  return <dialog ref={ref} aria-labelledby={id} className={sheet?"ui-modal sheet":"ui-modal"} onCancel={e=>{e.preventDefault();onClose();}}><header><h2 id={id}>{title}</h2><IconButton label="Close" onClick={onClose}><X size={18}/></IconButton></header>{children}</dialog>;
}
export function Sheet(props){return <Modal {...props} sheet/>;}
export function EmptyState({title,children}){return <div className="ui-empty"><h2>{title}</h2>{children}</div>;}
export function FeedbackDemo(){const [kind,setKind]=useState("");return <><Button onClick={()=>setKind("dialog")}>Open dialog</Button> <Button onClick={()=>setKind("sheet")}>Open sheet</Button><Modal open={kind==="dialog"} onClose={()=>setKind("")} title="Workspace details">Choose the appearance that feels right for this workspace.</Modal><Sheet open={kind==="sheet"} onClose={()=>setKind("")} title="Appearance">Theme preferences are saved on this device.</Sheet></>;}
