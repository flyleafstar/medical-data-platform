import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { governanceClient as client, type ResearchExport } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { Confirm, date, Status } from "../pilot/ui";

type Review =
  | { kind: "publish" | "revoke"; version: number }
  | { kind: "APPROVE" | "REJECT" | "REVOKE"; item: ResearchExport };

const titles = {
  publish: "审核并发布科研库", revoke: "撤回科研库发布",
  APPROVE: "批准导出", REJECT: "驳回申请", REVOKE: "撤销导出授权",
};

export function ResearchReleasePage() {
  const { session, activeTenant, release, reload, notify } = usePlatform();
  const [params, setParams] = useSearchParams();
  const preset = params.get("datasetId") || "";
  const [creating, setCreating] = useState(Boolean(preset));
  const [datasetId, setDatasetId] = useState(preset);
  const [format, setFormat] = useState<ResearchExport["format"]>("csv");
  const [purpose, setPurpose] = useState("");
  const [hours, setHours] = useState("24");
  const [maxDownloads, setMaxDownloads] = useState("1");
  const [requests, setRequests] = useState<ResearchExport[]>([]);
  const [filter, setFilter] = useState("");
  const [review, setReview] = useState<Review | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const seq = useRef(0);
  const projectId = session.user.role !== "VIEWER" ? params.get("projectId") : null;
  const versions = client.getDatasetsSnapshot().filter(d => !projectId || d.projectId === projectId);
  const ids = new Set(versions.map(d => d.datasetId));
  const datasets = versions.filter(d => !d.archived);
  const matching = requests.filter(r => !projectId || ids.has(r.datasetId));
  const visible = matching.filter(r => !filter || (filter === "review" ? r.canReview :
    filter === "download" ? r.canDownload : filter === "done" ? r.downloadCount > 0 :
    r.status === "PENDING_FIRST" || r.status === "PENDING_SECOND"));
  const selected = datasets.find(d => d.datasetId === datasetId);
  const isReviewer = ["REVIEWER", "ADMIN"].includes(session.user.role);
  const published = release.status === "PUBLISHED";
  const pendingPixels = client.getDicomDeidSnapshot().filter(item => !item.pixelBurnInCleared).length;
  const url = "?tenantId=" + encodeURIComponent(activeTenant.tenantId);

  async function refresh(initial = false) {
    const request = ++seq.current;
    setError("");
    setLoading(true);
    try {
      if (!initial) await reload();
      const next = await client.exportRequests();
      if (seq.current === request) setRequests(next);
    } catch (err) {
      if (seq.current === request) {
        setRequests([]);
        setError(errorMessage(err));
      }
    } finally {
      if (seq.current === request) setLoading(false);
    }
  }

  useEffect(() => {
    void refresh(true);
    return () => { seq.current++; };
  }, []);

  async function run(action: () => Promise<void>, message: string) {
    if (busy || loading) return;
    setBusy(true);
    setError("");
    try {
      await action();
      setReview(null);
      notify(message, "success");
      await refresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function closeForm() {
    setCreating(false);
    setFilter("");
    setPurpose("");
    setDatasetId("");
    if (preset) {
      const next = new URLSearchParams(params);
      next.delete("datasetId");
      setParams(next, { replace: true });
    }
  }

  function confirm(comment: string) {
    if (!review) return;
    void run(async () => {
      if ("item" in review) {
        await client.reviewExport(review.item.id, review.kind, comment);
      } else {
        await client.updateRelease(review.kind, review.version, comment);
      }
    }, titles[review.kind] + "操作已记录");
  }

  return (
    <div className="release-page">
      <div className="page-header">
        <div>
          <h1 className="page-title">发布与导出</h1>
          <p className="page-desc">科研库由未参与本轮编辑的审核员发布。导出需两名不同审核人批准，只有申请人能下载。</p>
          <p className="page-desc">{activeTenant.oncologyStudy==="msk"?"本库包含影像评估记录，未接入对应扫描原片。":"受控导出不包含原始影像文件。"}</p>
        </div>
        <button className="btn" disabled={busy || loading} onClick={() => void refresh()}>刷新</button>
      </div>

      {error && !review && <div role="alert" className="inline-banner danger">
        {error}<button className="btn" disabled={busy || loading} onClick={() => void refresh()}>刷新状态</button>
      </div>}
      {projectId && <section className="panel" aria-label="项目交付范围">
        <div className="panel-body">
          <strong>{versions[0]?.projectTitle || "当前项目"} · {versions.length} 个冻结版本</strong>
          <p>下方仅列出本项目的版本与导出申请。审核发布和撤回作用于整个科研库。</p>
          {!versions.length && <p>还没有可查看的项目版本，请回到项目核对范围与冻结进度。</p>}
          <Link to={"/release" + url} onClick={() => { setCreating(false);setFilter("");setDatasetId("");setPurpose(""); }}>
            查看全库申请 →
          </Link>
        </div>
      </section>}

      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">{activeTenant.hospitalName} · 第 {release.version} 版</h2>
            <div className="panel-subtitle">
              {published ? "已发布" : release.status === "REVOKED" ? "已撤回" : "待独立审核"}
              {release.reviewerName && " · " + release.reviewerName}
            </div>
          </div>
          <div className="page-actions">
            {release.canPublish && <button className="btn btn-primary" disabled={busy || loading}
              onClick={() => setReview({ kind: "publish", version: release.version })}>审核并发布</button>}
            {release.canRevoke && <button className="btn" disabled={busy || loading}
              onClick={() => setReview({ kind: "revoke", version: release.version })}>撤回发布</button>}
          </div>
        </div>
        <div className="panel-body">
          {release.comment && <p>审核意见 · {release.comment}</p>}
          {session.user.role !== "VIEWER" ? <>
            <p>通过质控 {release.validRows} 条　未通过 {release.blockedRows} 条　未处理重要问题 {release.openBlockers} 项</p>
            {release.blockedRows > 0 && <p>未通过的事件不进入查询与导出范围。<Link to={"/quality" + url}>查看质控详情</Link></p>}
            {activeTenant.oncologyStudy === "ispy" && <p>仅发布结构化结果与阶段索引。像素内的身份信息未经逐帧人工核验，查询账号不能查看原片，下载包不含影像像素。</p>}
            {pendingPixels > 0 && <p>{pendingPixels} 组影像尚未核验像素。发布仅提供去标识后的字段与关联索引，原始影像不随包导出。<Link to={"/privacy" + url}>查看隐私保护记录</Link></p>}
            <p>请先核对<Link to={(activeTenant.oncologyStudy ? "/oncology" : "/search") + url}>检索结果</Link>和<Link to={"/datasets" + url}>科研数据集</Link>。修改内容或撤回发布后，原导出授权将失效。</p>
            {release.isSample && <p>示例库仅供练习操作。发布只包含质控通过的记录。</p>}
            {!published && !release.canPublish && <p className="text-secondary">
              {release.validRows === 0 ? "请先准备通过质控的记录。" : !release.isSample && release.openBlockers ?
                "还有未处理的重要问题，请操作员先处理。" :
                "请未参与本轮编辑的其他审核员登录并发布。"}
            </p>}
          </> : <p>{published ? "可申请导出当前版本中的科研数据集。" : "当前版本未发布，暂不可查询或申请导出。"}</p>}
        </div>
      </section>

      {published && creating && <section className="panel">
        <div className="panel-header"><h2 className="panel-title">申请导出科研数据集</h2></div>
        <form className="panel-body release-form" onSubmit={event => {
          event.preventDefault();
          if (!selected || busy) return;
          void run(async () => {
            await client.applyForExport({ datasetId, format, purpose: purpose.trim(), expiresInHours: Number(hours), maxDownloads: Number(maxDownloads) });
            closeForm();
          }, "申请已提交，等待两名审核人分别审批。");
        }}>
          <label>科研数据集
            <select className="field-control" required value={datasetId} onChange={e => setDatasetId(e.target.value)}>
              <option value="">选择数据集与版本</option>
              {datasets.map(d => <option key={d.datasetId} value={d.datasetId}>{d.name} · {d.versionTag} · {d.stats.patientCount && activeTenant.oncologyStudy ? d.stats.patientCount+" 人" : d.stats.episodeCount+" 条"}</option>)}
            </select>
          </label>
          <label>文件格式
            <select className="field-control" value={format} onChange={e => setFormat(e.target.value as ResearchExport["format"])}>
              <option value="csv">CSV 统计表</option>
              <option value="jsonl">JSONL 结构化记录</option>
              <option value="zip">ZIP 科研包（含融合明细和清单）</option>
            </select>
          </label>
          {activeTenant.oncologyStudy && <p className="release-span">{activeTenant.oncologyStudy === "msk"
            ? "MSK-CHORD 使用 CC BY-NC-ND 4.0 许可。限本地非商业研究验证，请勿对外分发加工结果。"
            : "I-SPY 1 使用 CC BY 3.0 许可，须保留来源署名。导出不含原片。"}</p>}
          <p className="release-span">申请范围是选中数据集的全部样本。系统将固定文件内容、格式和版本。有效期从申请时开始计算。</p>
          <label className="release-span">使用目的
            <textarea className="field-control" required minLength={4} maxLength={500} value={purpose}
              placeholder="说明用途、使用者和授权范围" onChange={e => setPurpose(e.target.value)} />
          </label>
          <label>有效时长（小时）
            <input className="field-control" required type="number" min={1} max={72} value={hours} onChange={e => setHours(e.target.value)} />
          </label>
          <label>最多下载次数
            <input className="field-control" required type="number" min={1} max={5} value={maxDownloads} onChange={e => setMaxDownloads(e.target.value)} />
          </label>
          <div className="page-actions release-span">
            <button className="btn" type="button" onClick={closeForm} disabled={busy}>取消</button>
            <button className="btn btn-primary" disabled={busy || loading || !selected || purpose.trim().length < 4}>提交导出申请</button>
          </div>
        </form>
      </section>}

      <section className="panel">
        <header className="panel-header">
          <h2 className="panel-title">{isReviewer ? projectId ? "项目导出申请" : "本库导出申请" : "我的导出申请"}</h2>
          <select aria-label="筛选导出申请" value={filter} onChange={e=>setFilter(e.target.value)}>
            <option value="">全部申请（{matching.length}）</option>
            {isReviewer && <option value="review">待我审批</option>}
            <option value="pending">审批中</option>
            <option value="download">我可下载</option>
            <option value="done">有下载记录</option>
          </select>
          {published && !creating && <button className="btn btn-primary" disabled={busy || loading || !datasets.length}
            onClick={() => setCreating(true)}>新建导出申请</button>}
        </header>
        {loading ? <p className="empty-state" role="status">正在读取申请…</p> :
          !visible.length ? <p className="empty-state">{error ? "无法确认申请状态，请重试。" : filter ? "此条件下没有申请。" : "暂无导出申请。"}</p> :
          visible.map(item => <article className="release-item" key={item.id}>
            <div className="release-row">
              <strong>{item.datasetName} · {item.versionTag} · {item.format.toUpperCase()}</strong>
              <Status value={item.status} />
            </div>
            <p>{item.requestedByName} 申请 · 科研库第 {item.version} 版 · {date(item.createdAt)}</p>
            <p>{item.purpose}</p>
            {item.legacyFormat && <p className="text-secondary">旧版文件已停止下载，保留审批与下载记录。如需数据，请重新申请治理版导出。</p>}
            <p className="text-secondary">有效至 {date(item.expiresAt)} · 已下载 {item.downloadCount} / {item.maxDownloads} 次</p>
            <details>
              <summary>申请详情与审核意见</summary>
              <p>申请 {item.id} · 数据集 {item.datasetId}</p>
              {item.reviewComments.map((comment, i) => <p key={i}>{comment}</p>)}
              {item.fileHash && <p>文件摘要 SHA-256 · <code>{item.fileHash}</code></p>}
            </details>
            <div className="page-actions">
              {item.canReview && <>
                <button className="btn btn-primary" disabled={busy} onClick={() => setReview({ kind: "APPROVE", item })}>
                  {item.status === "PENDING_FIRST" ? "第一人审核" : "第二人审核"}
                </button>
                <button className="btn" disabled={busy} onClick={() => setReview({ kind: "REJECT", item })}>驳回</button>
              </>}
              {item.canDownload && <button className="btn btn-primary" disabled={busy}
                onClick={() => void run(() => client.download(item), "已交给浏览器下载，请查看下载列表。")}>
                下载 {item.format.toUpperCase()}
              </button>}
              {item.status === "APPROVED" && item.maxDownloads <= item.downloadCount && <span>下载次数已用完</span>}
              {item.canRevoke && <button className="btn" disabled={busy} onClick={() => setReview({ kind: "REVOKE", item })}>撤销授权</button>}
            </div>
          </article>)}
      </section>

      {review && <div className="pilot-root release-confirm"><Confirm
        title={titles[review.kind]}
        description={"item" in review ?
          `${review.item.datasetName} · ${review.item.versionTag} · ${review.item.format.toUpperCase()}。用途为${review.item.purpose}。` :
          review.kind === "publish" ? `将发布整个科研库第 ${review.version} 版的有效记录，发布后查询者可以访问。` :
            "撤回后将停止查询者访问，并使该版本的导出授权失效。已下载的文件无法从设备上收回。"}
        actionLabel={"确认" + titles[review.kind]} reasonLabel="审核意见或原因"
        onConfirm={confirm} busy={busy} error={error}
        onClose={() => { setReview(null); setError(""); }}
      /></div>}
    </div>
  );
}
