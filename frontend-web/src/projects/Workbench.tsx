import { Link } from "react-router-dom";
import { count } from "../types/batches";
import { active, canAct, canReview, closed, link } from "./model";
import { Metric, Status, useCenter } from "./shared";

export function Workbench(){
  const {tid,project,board,editor,reviewer,study,user,unit}=useCenter();
  const pid=project?.id;
  const list=project?[project]:board.projects;
  const jobs=list.filter(active).flatMap(p=>p.tasks)
    .filter(t=>!closed(t)&&(canAct(t,user)||(reviewer&&canReview(t,user))));
  const group=board.assets.find(a=>a.id===project?.governanceId);
  const params={batchId:group?.id,cohort:group?.cohort};
  const scoped=group&&!group.stale&&!group.inactive;
  const canInspect=!project||scoped;
  const inv=project?.inventory??board.inventory;
  const sources=link("assets",tid,pid,{step:"ingest"});
  const govern=link("assets",tid,pid,{step:"govern",id:group?.id});
  const tools=editor&&canInspect;
  const studyPath=link("oncology",tid,pid,{cohort:group?.cohort});
  const ratio=inv.members?Math.round(inv.passed*1000/inv.members)/10+"%":"—";
  const checks=[
    {label:"待完成映射",value:inv.pending,unit:"批",path:sources,action:"查看来源"},
    {label:"待关联资料",value:inv.unlinked,unit:"项",path:tools&&!study?link("fusion",tid,pid,params):govern,action:"核对范围"},
    {label:"扫描件待核对",value:inv.ocr,unit:"份",path:tools?link("quality",tid,pid,{...params,view:"issues"}):govern,action:"查看质控"},
    {label:"质控阻断",value:inv.blocked,unit,path:study&&canInspect?studyPath:tools?link("quality",tid,pid,{...params,view:"issues"}):govern,action:"查看明细"},
    {label:"含质控提示",value:inv.flagged,unit,path:study&&canInspect?studyPath:tools?link("quality",tid,pid,{...params,view:"issues"}):govern,action:"核对提示"},
  ].filter(c=>!!c.value);
  return <div className="pc-stack">
    <div className="pc-metrics" aria-label="当前范围">
      <Metric title="接入批次" value={count(inv.sources)} note={project?"项目来源":"科研库全部来源"} to={sources}/>
      <Metric title={study?"入库患者":"融合事件"} value={count(inv.members)}
        note={study?"病程事件 "+count(inv.events)+" 条":"独立原件 "+count(inv.standalone)+" 项"} to={govern}/>
      <Metric title="质控通过" value={count(inv.passed)} note={"通过率 "+ratio+" · 阻断 "+count(inv.blocked)} to={govern}/>
      <Metric title={study?"病程已关联":"跨源关联"} value={count(inv.linked)}
        note={study?"按研究定义核对":"人工关联 "+count(inv.manual)+" · 待关联 "+count(inv.unlinked)}
        to={canInspect&&study?studyPath:tools?link("fusion",tid,pid,params):govern}/>
    </div>
    <section className="pc-card">
      <div className="pc-heading">
        <div><h2>{project?.title||"全库治理进度"}</h2>
          <p>{project?(group?"治理批次 · "+group.name:"此项目还没有关联批次"):"按当前科研库统计。选择项目后，可核对该项目范围。"}</p>
        </div>
        {project?<Link to={link("projects",tid,pid)}>项目详情 →</Link>:<Link to={link("projects",tid)}>项目管理 →</Link>}
      </div>
      {group&&!scoped&&<p className="pc-warn">治理批次已暂停或范围发生变化，请先从数据资产中心恢复或重新核验。</p>}
      <div className="pc-desks">
        <article>
          <h3>01　接入与脱敏</h3>
          <p>{study?"核对研究来源、患者化名和接入清单。":"核对字段映射、文书去标识和影像隐私记录。"}</p>
          <strong>{study?count(inv.members)+" 位患者":count(inv.documents)+" 份文书 · "+count(inv.series)+" 个影像序列"}</strong>
          <div className="pc-actions">
            {(editor||study)&&<Link className="btn" to={link("ingestion",tid,pid)}>{study?"专题来源":project?"全库数据接入":"数据接入"}</Link>}
            {tools&&!study&&<Link className="btn" to={link("privacy",tid,pid,params)}>隐私保护</Link>}
            <Link to={sources}>来源清单</Link>
          </div>
        </article>
        <article>
          <h3>02　标准化与质控</h3>
          <p>{study?"核对队列纳入条件与缺失提示，检查关键时间点。":"核对术语和单位，处理质量问题，复核扫描件。"}</p>
          <strong>{count(inv.flagged)} {unit}有提示 · {count(inv.blocked)} {unit}阻断</strong>
          <div className="pc-actions">
            {study?<Link className="btn" to={link("ingestion",tid,pid)}>接入与质控</Link>:
              tools&&<Link className="btn" to={link("quality",tid,pid,{...params,view:"issues"})}>质量校验</Link>}
            {!study&&<Link to={link("governance",tid,pid)}>数据标准映射</Link>}
            <Link to={govern}>治理批次</Link>
          </div>
        </article>
        <article>
          <h3>03　{study?"病程关联":"数据融合"}</h3>
          <p>{study?"按患者核对诊断、治疗及随访记录。":"按就诊事件关联文书、检验和影像，核实未匹配记录。"}</p>
          <strong>{study?count(inv.events)+" 条事件 · "+count(inv.series)+" 个序列":
            count(inv.labs)+" 条检验 · "+count(inv.slides)+" 页切片或图像"}</strong>
          <div className="pc-actions">
            {canInspect&&study?<Link className="btn" to={studyPath}>{project?"核对项目病程":"全病程专题"}</Link>:
              tools&&<Link className="btn" to={link("fusion",tid,pid,params)}>数据融合</Link>}
            <Link to={link("tasks",tid,pid)}>治理复核</Link>
          </div>
        </article>
      </div>
    </section>
    <div className="pc-two">
      <section className="pc-card">
        <div className="pc-heading"><h2>待核对数据</h2><Link to={govern}>治理范围 →</Link></div>
        {checks.map(c=><div className="pc-kind" key={c.label}>
          <span>{c.label}　<strong>{count(c.value)} {c.unit}</strong></span><Link to={c.path}>{c.action} →</Link>
        </div>)}
        {!checks.length&&<p className="pc-help">{inv.members?"当前范围内未发现未处理的质控或关联问题。":"关联数据后可查看核对清单。"}</p>}
        {!!checks.length&&<small>同一成员可能有多项提示，以上数字不相加。</small>}
      </section>
      <section className="pc-card">
        <div className="pc-heading"><h2>我的待办 · {jobs.length}</h2><Link to={link("tasks",tid,pid)}>任务中心 →</Link></div>
        {!jobs.length&&<p className="pc-help">暂无待执行或待复核任务。</p>}
        {jobs.slice(0,6).map(t=><div className="pc-kind" key={t.id}>
          <span><strong>{list.find(p=>p.id===t.projectId)?.title}</strong>
            <small>{t.title} · 通过 {count(t.done)} / {count(t.total)}</small></span>
          <div className="pc-actions"><Status task state={t.state}/>
            <Link to={link("tasks",tid,t.projectId,{jobId:t.id})}>{t.state==="SUBMITTED"?"复核任务":"处理任务"}</Link>
          </div>
        </div>)}
      </section>
    </div>
    <section className="pc-card">
      <div className="pc-heading"><h2>科研与交付</h2></div>
      <div className="pc-actions">
        <Link className="btn" to={link("assets",tid,pid,{step:"dataset"})}>科研集与版本对比</Link>
        {!study&&editor&&<Link className="btn" to={link("archive",tid,pid)}>全库数据归档</Link>}
        {!study&&<Link className="btn" to={link("search",tid,pid)}>全库检索</Link>}
        <Link className="btn" to={link("datasets",tid,pid,{datasetId:project?.versions[0]})}>{study?"专题数据集":"科研数据集"}</Link>
        <Link className="btn" to={link("release",tid,pid)}>发布与导出</Link>
      </div>
    </section>
  </div>;
}
