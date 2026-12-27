import "./source.css";

export function SeriesSwitch({labels, index, pick}:{labels:string[]; index:number; pick:(n:number)=>void}) {
  return <div className="src-series">
    <button type="button" className="btn btn-sm" disabled={index===0} onClick={()=>pick(index-1)}>上一序列</button>
    <select aria-label="本次检查的影像序列" value={index} onChange={ev=>pick(Number(ev.target.value))}>
      {labels.map((label,i)=><option key={i} value={i}>{i+1} / {labels.length}　{label}</option>)}
    </select>
    <button type="button" className="btn btn-sm" disabled={index===labels.length-1} onClick={()=>pick(index+1)}>下一序列</button>
  </div>;
}
