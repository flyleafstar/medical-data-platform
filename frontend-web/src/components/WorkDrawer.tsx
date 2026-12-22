import { useEffect, useRef, type ReactNode } from "react";

export function WorkDrawer({title, close, busy, children}: {
  title:string; close:()=>void; busy?:boolean; children:ReactNode;
}) {
  const panel = useRef<HTMLElement>(null);
  useEffect(()=>{
    const last = document.activeElement;
    panel.current?.focus();
    return ()=>{if(last instanceof HTMLElement)last.focus();};
  },[]);
  return <div className="overlay-backdrop" role="dialog" aria-modal="true" aria-label={title}
    onClick={e=>{if(!busy && e.target===e.currentTarget)close();}}
    onKeyDown={e=>{
      if(e.key==="Escape" && !busy) close();
      if(e.key!=="Tab") return;
      const nodes = Array.from(e.currentTarget.querySelectorAll<HTMLElement>(
        "button:enabled, input:enabled, select:enabled, textarea:enabled, a[href], summary"
      )).filter(n=>n.getClientRects().length);
      const at = nodes.indexOf(document.activeElement as HTMLElement);
      if(at<0 || (e.shiftKey ? at===0 : at===nodes.length-1)){
        e.preventDefault();
        nodes[e.shiftKey ? nodes.length-1 : 0]?.focus();
      }
    }}>
    <aside className="drawer-panel rb-drawer" tabIndex={-1} ref={panel}>
      <div className="drawer-header"><h2 className="panel-title">{title}</h2>
        <button className="btn btn-sm" disabled={busy} onClick={close}>关闭</button></div>
      <div className="drawer-body">{children}</div>
    </aside>
  </div>;
}
