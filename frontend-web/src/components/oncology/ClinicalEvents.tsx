import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { Patient, Source, Value } from "../../types/oncology";
import { display, eventTitle, fieldLabel, phaseName, termName } from "./terms";
export { descriptions, display, eventTitle, fieldLabel, phaseName, termName } from "./terms";

export const number = (n?: number) => n === undefined ? "—" : n.toLocaleString("zh-CN");

export interface PatientProps {
  source: Source; patient: Patient; busy: boolean;
}

export function PatientProfile({ patient: p, source }: {patient: Patient; source: Source}) {
  const a = p.profile;
  const breast = source.study === "ispy";
  const data = breast
    ? [["受体分型", display(a.receptor, "receptor")], [fieldLabel("PCR"), display(a.pcr, "PCR")],
       ["无复发生存时间", a.rfsDays == null ? "未提供" : a.rfsDays + " 天"], [fieldLabel("RFS_EVENT"), display(a.rfsEvent, "RFS_EVENT")]]
    : [["最高登记分期", termName(p.stage)], ["吸烟史推断 · NLP", termName(a.smoking)],
       ["PD-L1 阳性史", display(a.pdL1)], ["总生存随访", a.osMonths == null ? "未提供" : Number(a.osMonths).toLocaleString("zh-CN",{maximumFractionDigits:1}) + " 个月"]];
  return <>
    <div className="onc-person-head"><strong>{p.ref}</strong><span title={display(p.sex)}>{termName(p.sex)} · {p.ageBand === "未提供" ? "年龄未提供" : p.ageBand + " 岁"}</span>
      <span title={display(p.outcome)}>{termName(p.outcome)}</span><span>{number(p.eventCount)} 条事件</span></div>
    <dl className="onc-facts">{data.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    {!breast&&<details className="onc-caption"><summary>基本资料依据</summary>
      原始分期 {display(p.stage)}　吸烟史 {display(a.smoking)}　生存状态 {display(p.outcome)}　随访月数 {display(a.osMonths)}
    </details>}
    {breast && !p.issues.includes("NO_CLINICAL") && <p className="onc-caption">
      {["er", "pr", "her2"].map(k => <span key={k}>{fieldLabel(k)} {display(a[k], k)}　</span>)}
      {fieldLabel("rcb")} {display(a.rcb, "rcb")}
    </p>}
    {p.issues.length > 0 && <div className="onc-flags">{p.issues.map(k => <span key={k} title={k}>{source.issues[k] || k}</span>)}</div>}
    {p.issues.includes("MULTIPLE_PRIMARIES") && <p className="onc-warning">此人有多个癌种的标本。个别检查与治疗缺少癌种归属，以下按患者汇总。</p>}
    {p.issues.includes("NO_CLINICAL") && <p className="onc-warning">该影像患者没有对应临床与结局记录，不计入疗效队列。</p>}
  </>;
}

type Sample = Patient["samples"][number];

function sampleMatches(s: Sample, term: string) {
  const profile = [s.id, s.panel, s.oncotree, display(s.cohort, "cohort"), display(s.subtype, "subtype"),
    display(s.type, "type"), display(s.primarySite, "primarySite"), display(s.msi, "msi"), s.tmb, s.purity, s.pdL1];
  if (profile.join(" ").toLowerCase().includes(term)) return true;
  return s.mutations.some(([gene, v, kind]) => (gene+" "+v+" "+display(kind, "mutations")).toLowerCase().includes(term)) ||
    s.structural.some(([a, b, kind]) => (a+" "+b+" "+display(kind, "structural")).toLowerCase().includes(term)) ||
    s.copyNumber?.changes.some(([gene, code]) => (gene+" "+display(code, "copyNumber")).toLowerCase().includes(term));
}

function Molecular({samples, source}: {samples:Sample[];source:Source}) {
  return <>{samples.map(s => <details key={s.id} className="onc-molecular">
    <summary>样本 {s.id} · {source.cohorts[s.cohort]} · {display(s.subtype, "subtype")}　<span>测序面板 {s.panel} · {s.mutations.length} 条变异</span></summary>
    <p>样本类型 {display(s.type, "type")}　原发部位 {display(s.primarySite, "primarySite")}　肿瘤分类代码（OncoTree）{s.oncotree}</p>
    <p>{fieldLabel("tmb")} {display(s.tmb, "tmb")}　{fieldLabel("msi")} {display(s.msi, "msi")}
      PD-L1 是否阳性 {display(s.pdL1)}　肿瘤纯度 {display(s.purity, "purity")}</p>
    <div className="onc-variants">{s.mutations.map(([gene, variant, kind], i) =>
      <span key={i}>{gene} {variant} · {display(kind, "mutations")}</span>)}</div>
    <p>结构变异 {s.structural.length} 条</p>
    <div className="onc-variants">{s.structural.map(([first, second, kind], i) =>
      <span key={i}>{first} / {second} · {display(kind, "structural")}</span>)}</div>
    <p>基因区间 {number(s.segments)} 条。{s.copyNumber ?
      <>拷贝数改变 {s.copyNumber.changes.length} 项，中性 {s.copyNumber.neutral} 项，未提供 {s.copyNumber.unavailable} 项。</> : "无拷贝数矩阵记录。"}</p>
    {s.copyNumber?.changes.length ? <div className="onc-variants">{s.copyNumber.changes.map(([gene, code], i) =>
      <span key={i}>{gene} · {display(code, "copyNumber")}</span>)}</div> : null}
  </details>)}</>;
}

type Row = {target: string; group: string; vals: Value[]; at: number; title: string};
const groups = {
  diagnosis: "诊断", treatment: "药物", surgery: "手术", radiation: "放疗",
  progression: "评估", performance_status: "ECOG", pdl1: "PD-L1", specimen: "测序",
  mr: "MRI", diameter: "长径", pathology: "病理", followup: "随访",
};
const colors: Record<string, string> = {diagnosis:"#1a6387", surgery:"#257971", treatment:"#765498",
  radiation:"#ae6211", progression:"#2c6880", specimen:"#3a829a", mr:"#246d7d"};
const compactDay = (n: number) => n === 0 ? "基准日" : (n > 0 ? "+" : "") + n + " 天";
const mainKinds = ["diagnosis", "specimen", "surgery", "treatment", "radiation", "progression"];

function Milestones({course:c, change}:{course:NonNullable<Patient["course"]>;change:(group:string)=>void}) {
  const steps: [string, number | null, string][] = [
    ["最早诊断登记", c.diagnosisDay, "diagnosis"], ["诊断后首次用药", c.drugDay, "treatment"],
    ["用药后首次明确评估", c.firstDefiniteDay, "progression"], ["末次明确评估", c.lastDefiniteDay, "progression"],
  ];
  return <section className="onc-milestones" aria-label="病程关键节点">
    <div>{steps.map(([label,day,key])=><button type="button" key={label} onClick={()=>change(key)} disabled={day===null}>
      <span>{label}</span><strong>{day===null ? "无匹配记录" : compactDay(day)}</strong></button>)}</div>
    <p>以首份样本测序为第 0 天，负数表示更早。{c.drugsOnDay.length>0 && "首次记录用药 " + c.drugsOnDay.map(v => display(v, "AGENT")).join("、") + "。"}
      用药后共 {c.definiteDays} 个日期有明确评估。
      {c.firstProgressionDay!==null && "首次自动提示进展为 " + compactDay(c.firstProgressionDay) + "。"}</p>
  </section>;
}

function EventStrip({rows, filter, change}: {rows:Row[];filter:string;change:(group:string)=>void}) {
  const list = rows.filter(r => mainKinds.includes(r.group));
  if (list.length < 2) return null;
  const start = Math.min(0, list[0].at);
  const end = Math.max(0, ...list.map(r => r.group==="treatment" ? Number(r.vals[1] ?? r.at) : r.at));
  const pct = (n: number) => (n-start)*100/Math.max(1, end-start) + "%";
  return <details className="onc-strip" open>
    <summary>病程分布 <span>按相对日排列，点击行可筛选</span></summary>
    <div className="onc-strip-axis"><span>{compactDay(start)}</span><span>{compactDay(end)}</span></div>
    {mainKinds.map(kind => {
      const active = list.filter(r => r.group === kind);
      if (!active.length) return null;
      return <button key={kind} type="button" aria-pressed={filter === kind}
        onClick={() => change(filter === kind ? "" : kind)}><span>{groups[kind as keyof typeof groups]}</span>
        <span className="onc-track"><i className="onc-baseline" style={{left:pct(0)}}/>
          {active.map(r => <i key={r.target} style={{left:pct(r.at),background:colors[kind],
            width:kind === "treatment" ? (Number(r.vals[1] ?? r.at)-r.at)*100/Math.max(1,end-start)+"%" : 3}}
            title={compactDay(r.at) + " · " + r.title}/>)}</span><span>{active.length}</span>
      </button>;
    })}
  </details>;
}

export function ClinicalEvents(props: PatientProps & {children?: ReactNode;focus?:string|null}) {
  const {patient, source} = props;
  const [filter, setFilter] = useState("");
  const [query,search] = useState("");
  const anchor = useRef<HTMLElement>(null);
  const msk = source.study === "msk";
  const rows = useMemo(() => {
    const phases = Object.keys(phaseName);
    const items = Object.entries(patient.events).flatMap(([group, vals]) => vals.map((v, idx) => ({
      group, vals:v, target:group+"."+idx, title:eventTitle(group, source.schema[group].title),
      at: msk ? Number(v[0]) : phases.indexOf(String(v[0])),
    })));
    return items.sort((a,b) => a.at-b.at);
  }, [patient, source, msk]);
  const targetLimit = Math.max(25, rows.findIndex(r => r.target === props.focus) + 1);
  const [limit, setLimit] = useState(targetLimit);
  useLayoutEffect(() => {
    setFilter("");
    search("");
    setLimit(targetLimit);
    if (!props.focus) return;
    const frame = requestAnimationFrame(() => anchor.current?.scrollIntoView({block:"center"}));
    return () => cancelAnimationFrame(frame);
  }, [patient.ref, props.focus, targetLimit]);
  const change = (value: string) => { setFilter(value); setLimit(25); };
  const term=query.trim().toLowerCase();
  const searchSamples = msk && !!term && !filter;
  const matched = searchSamples ? patient.samples.filter(s => sampleMatches(s, term)) : [];
  const filtered = rows.filter(r => {
    if (filter && filter !== r.group) return false;
    if (!term) return true;
    const { fields, title } = source.schema[r.group];
    return [r.title, title, r.target, ...r.vals.map((v, i) =>
      [fields[i], fieldLabel(fields[i]), display(v, fields[i]), v].join(" "))].join(" ").toLowerCase().includes(term);
  });
  return <>
    <div className="onc-row onc-360"><h2>患者 360° · 全病程</h2>
      <small>{msk&&rows.length?compactDay(rows[0].at)+" 至 "+compactDay(rows[rows.length-1].at):source.clock}</small>
    </div>
    <PatientProfile patient={patient} source={source} />
    {props.children}
    {msk && <>{patient.course && <Milestones course={patient.course} change={change}/>}
      {!searchSamples && <Molecular samples={patient.samples} source={source} />}<EventStrip rows={rows} filter={filter} change={change}/></>}
    <div className="onc-events">
      <div className="onc-row"><h3>病程事件 <span>{number(filtered.length)}</span></h3>
        <input type="search" aria-label="筛选本患者病程" placeholder={msk ? "中文、原文、基因或编码" : "中文、原文或编码"} maxLength={128} value={query} onChange={e=>{search(e.target.value);setLimit(25);}}/>
        <select aria-label="事件类别" value={filter} onChange={e => change(e.target.value)}>
          <option value="">全部事件</option>
          {Object.keys(patient.events).map(k => <option key={k} value={k}>{eventTitle(k, source.schema[k].title)} ({patient.events[k].length})</option>)}
        </select>
      </div>
      {matched.length > 0 && <>
        <p className="onc-caption">另有 {matched.length} 份样本符合检索条件，展开可核对变异和原始标识。</p>
        <Molecular samples={matched} source={source}/>
      </>}
      <p className="onc-caption">{source.clock} {msk ? "自然语言处理（NLP）标签由原研究从报告中提取。" : "长径按试验阶段展示。术后与随访为研究分组，未提供实际日期。"}</p>
      {filtered.slice(0,limit).map(r => {
        const keys = source.schema[r.group].fields;
        return <article key={r.target} data-target={r.target} className="onc-event" ref={r.target===props.focus?anchor:null} aria-current={r.target===props.focus?true:undefined}>
          <div className="onc-date" style={{borderColor:colors[r.group]}}>{msk ? compactDay(r.at) : display(r.vals[0], "PHASE")}</div>
          <div className="onc-event-data"><strong title={r.target}>{r.title}</strong>
            <div>{r.vals.slice(1).map((value, i) => <span key={i}>
              <small title={keys[i+1]}>{fieldLabel(keys[i+1])}</small> {display(value,keys[i+1])}</span>)}</div>
          </div>
        </article>;
      })}
      {!filtered.length && !matched.length && <p className="onc-caption">当前筛选下没有事件。</p>}
      {filtered.length > limit && <button type="button" className="btn btn-sm" onClick={() => setLimit(limit+50)}>继续查看剩余 {filtered.length-limit} 条</button>}
    </div>
  </>;
}
