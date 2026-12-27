import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { Patient, Source, Value } from "../../types/oncology";

const fields: Record<string, string> = {
  DX_DESCRIPTION: "诊断", AJCC: "AJCC", CLINICAL_GROUP: "临床分组", PATH_GROUP: "病理分组",
  STAGE_CDM_DERIVED: "登记分期", SUMMARY: "摘要", SAMPLE_ID: "样本", SEQ_DATE: "测序相对日",
  STOP_DATE: "结束日", SUBTYPE: "类型", AGENT: "药物", RX_INVESTIGATIVE: "研究用药",
  FLAG_OROTOPICAL: "口服或外用", PRIOR_MED_TO_MSK: "既往用药", Treatment_TYPE: "治疗类型",
  INFERRED_TX_PROB: "模型概率", ECOG: "ECOG", PDL1_POSITIVE: "阳性", SOURCE: "来源",
  MMR_ABSENT: "MMR 缺失", GLEASON_SCORE: "Gleason", RESULT: "结果", LR_UNIT_MEASURE: "单位",
  HAS_CANCER: "是否提示肿瘤", PROCEDURE_TYPE: "检查", NLP_HAS_CANCER_PROBABILITY: "模型概率",
  TUMOR_SITE: "部位", SOURCE_SPECIFIC: "检查", PROGRESSION: "是否进展", NLP_PROGRESSION_PROBABILITY: "模型概率",
  EXAM: "检查号", SERIES: "序列", INSTANCES: "实例", MM: "长径（mm）", PCR: "病理完全缓解",
  RCB_CLASS: "RCB 等级", RFS_DAYS: "无复发生存天数", RFS_EVENT: "复发、进展或死亡事件",
  SURVIVAL_DAYS: "生存随访天数", STATUS: "随访状态",
};
export const descriptions: Record<string, string> = {
  Female: "女", Male: "男", Unknown: "未知", UNKNOWN: "未知", LIVING: "随访时存活", DECEASED: "死亡", LOST: "失访",
  "Stage 1-3": "I–III 期", "Stage 4": "IV 期", Indeterminate: "无法确定",
  Yes: "是", No: "否", Y: "是", N: "否", SAMPLE: "取样", PROCEDURE: "手术操作",
  Chemo: "化疗", Targeted: "靶向治疗", Immuno: "免疫治疗", Investigational: "研究性治疗",
  Never: "从不吸烟", "Former/Current Smoker": "既往或目前吸烟", "Radiation Therapy": "放射治疗",
  "Lung Adenocarcinoma": "肺腺癌", "Lung Squamous Cell Carcinoma": "肺鳞癌",
  "Non-Small Cell Lung Cancer": "非小细胞肺癌", "Lung Adenosquamous Carcinoma": "肺腺鳞癌",
  "Large Cell Neuroendocrine Carcinoma": "大细胞神经内分泌癌", TripleNeg: "三阴性",
  "Adrenal Glands": "肾上腺", Bone: "骨", "CNS/Brain": "中枢神经系统 / 脑", "Intra-Abdominal": "腹腔内",
  Liver: "肝", Lung: "肺", "Lymph Nodes": "淋巴结", Other: "其他", Pleura: "胸膜", "Reproductive Organs": "生殖器官",
  HRposHER2neg: "HR 阳性 / HER2 阴性", HER2pos: "HER2 阳性", Primary: "原发", Metastasis: "转移",
};
export const phaseName: Record<string, string> = {
  T1: "治疗前", T2: "治疗早期", T3: "治疗中期", T4: "术前", POST: "术后", FOLLOW: "随访", NA: "阶段不明",
};
export function display(value: Value | undefined, field = "") {
  if (value === undefined || value === null || value === "") return "未提供";
  if (field === "PCR" || field === "RFS_EVENT") return value === 1 ? "是" : value === 0 ? "否" : "未确定";
  return descriptions[String(value)] ?? String(value);
}
export const number = (n?: number) => n === undefined ? "—" : n.toLocaleString("zh-CN");

export interface PatientProps {
  source: Source; patient: Patient; busy: boolean;
}

export function PatientProfile({ patient: p, source }: {patient: Patient; source: Source}) {
  const a = p.profile;
  const breast = source.study === "ispy";
  const data = breast
    ? [["受体分型", display(a.receptor)], ["病理完全缓解", display(a.pcr, "PCR")],
       ["无复发生存", a.rfsDays == null ? "未提供" : a.rfsDays + " 天"], ["结局事件", display(a.rfsEvent, "RFS_EVENT")]]
    : [["最高登记分期", display(p.stage)], ["吸烟史 · NLP", display(a.smoking)],
       ["PD-L1 阳性史", display(a.pdL1)], ["总生存随访", a.osMonths == null ? "未提供" : Number(a.osMonths).toFixed(1) + " 个月"]];
  return <>
    <div className="onc-person-head"><strong>{p.ref}</strong><span>{display(p.sex)} · {p.ageBand} 岁</span>
      <span>{display(p.outcome)}</span><span>{number(p.eventCount)} 条事件</span></div>
    <dl className="onc-facts">{data.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    {p.issues.length > 0 && <div className="onc-flags">{p.issues.map(k => <span key={k}>{source.issues[k]}</span>)}</div>}
    {p.issues.includes("MULTIPLE_PRIMARIES") && <p className="onc-warning">此人有多个癌种的标本。个别检查与治疗缺少癌种归属，以下按患者汇总。</p>}
    {p.issues.includes("NO_CLINICAL") && <p className="onc-warning">该影像患者没有对应临床与结局记录，不计入疗效队列。</p>}
  </>;
}

function Molecular({patient, source}: Pick<PatientProps, "patient" | "source">) {
  return <>{patient.samples.map(s => <details key={s.id} className="onc-molecular">
    <summary>{s.id} · {source.cohorts[s.cohort]} · {display(s.subtype)}　<span>{s.panel} · {s.mutations.length} 条变异</span></summary>
    <p>样本类型 {display(s.type)}　原发部位 {display(s.primarySite)}　OncoTree {display(s.oncotree)}</p>
    <p>TMB {display(s.tmb)}　MSI {display(s.msi)}　PD-L1 阳性 {display(s.pdL1)}　肿瘤纯度 {display(s.purity)}</p>
    <div className="onc-variants">{s.mutations.map((m, i) => <span key={i}>{m[0]} {m[1]} · {m[2]}</span>)}</div>
    <p>结构变异 {s.structural.length} 条　{s.structural.map(v => v.join(" / ")).join("、")}</p>
    <p>基因区间 {number(s.segments)} 条。{s.copyNumber ?
      <>拷贝数变化 {s.copyNumber.changes.length} 项，中性 {s.copyNumber.neutral} 项，未提供 {s.copyNumber.unavailable} 项。</> : "无拷贝数矩阵记录。"}</p>
    {s.copyNumber?.changes.length ? <div className="onc-variants">{s.copyNumber.changes.map((pair, i) =>
      <span key={i}>{pair.join(" × ")}</span>)}</div> : null}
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
    <p>以首份样本测序为第 0 天，负数表示更早。{c.drugsOnDay.length>0 && "首次记录用药 " + c.drugsOnDay.join("、") + "。"}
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
    const items = Object.entries(patient.events).flatMap(([group, vals]) => vals.map((v, idx) => ({
      group, vals:v, target:group+"."+idx, title:source.schema[group].title,
      at: msk ? Number(v[0]) : Object.keys(phaseName).indexOf(String(v[0])),
    })));
    return items.sort((a,b) => a.at-b.at);
  }, [patient, source, msk]);
  const [limit, setLimit] = useState(()=>Math.max(25,rows.findIndex(r=>r.target===props.focus)+1));
  useEffect(()=>{anchor.current?.scrollIntoView({block:"center"});},[props.focus]);
  const change = (value: string) => { setFilter(value); setLimit(25); };
  const term=query.trim().toLowerCase();
  const filtered = rows.filter(r => (!filter || filter === r.group) &&
    (!term || [r.title,...r.vals.map((v,i)=>display(v,source.schema[r.group].fields[i]))].join(" ").toLowerCase().includes(term)));
  return <>
    <div className="onc-row onc-360"><h2>患者 360° · 全病程</h2>
      <small>{msk&&rows.length?compactDay(rows[0].at)+" 至 "+compactDay(rows[rows.length-1].at):source.clock}</small>
    </div>
    <PatientProfile patient={patient} source={source} />
    {props.children}
    {msk && <>{patient.course && <Milestones course={patient.course} change={change}/>}
      <Molecular patient={patient} source={source} /><EventStrip rows={rows} filter={filter} change={change}/></>}
    <div className="onc-events">
      <div className="onc-row"><h3>病程事件 <span>{number(filtered.length)}</span></h3>
        <input type="search" aria-label="筛选本患者病程" placeholder="筛选本患者病程" maxLength={128} value={query} onChange={e=>{search(e.target.value);setLimit(25);}}/>
        <select aria-label="事件类别" value={filter} onChange={e => change(e.target.value)}>
          <option value="">全部事件</option>
          {Object.keys(patient.events).map(k => <option key={k} value={k}>{source.schema[k].title} ({patient.events[k].length})</option>)}
        </select>
      </div>
      <p className="onc-caption">{source.clock} {msk ? "NLP 项为原研究从报告中提取的标签。" : "无对应原片的长径记录单列保留。"}</p>
      {filtered.slice(0,limit).map(r => {
        const keys = source.schema[r.group].fields;
        return <article key={r.target} className="onc-event" ref={r.target===props.focus?anchor:null} aria-current={r.target===props.focus?true:undefined}>
          <div className="onc-date" style={{borderColor:colors[r.group]}}>{msk ? compactDay(r.at) :
            (String(r.vals[0]).startsWith("T") ? r.vals[0] + " · " : "") + phaseName[String(r.vals[0])]}</div>
          <div className="onc-event-data"><strong>{r.title}</strong>
            <div>{r.vals.slice(1).map((value, i) => value != null && <span key={i}>
              <small>{fields[keys[i+1]] || keys[i+1]}</small> {display(value,keys[i+1])}</span>)}</div>
          </div>
        </article>;
      })}
      {!filtered.length && <p className="onc-caption">当前筛选下没有事件。</p>}
      {filtered.length > limit && <button type="button" className="btn btn-sm" onClick={() => setLimit(limit+50)}>继续查看剩余 {filtered.length-limit} 条</button>}
    </div>
  </>;
}
