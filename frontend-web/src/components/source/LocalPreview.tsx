import { useEffect, useRef, useState } from "react";
import { dicomFile, readLocalStudies } from "./localDicom";
import { SeriesSwitch } from "./SeriesSwitch";
import DicomReader from "./DicomReader";
import "./source.css";

type Studies = Awaited<ReturnType<typeof readLocalStudies>>;

export default function LocalPreview({ close }: { close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef(0);
  const [studies, setStudies] = useState<Studies>([]);
  const [exam, setExam] = useState(0);
  const [series, pick] = useState(0);
  const current = studies[exam];
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [skipped, setSkipped] = useState(0);
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => { request.current++; el.close(); };
  }, []);

  async function inspect(files: File[], folder=false) {
    if (!files.length) return;
    const id = ++request.current;
    const selected=folder?files.filter(dicomFile):files;
    setSkipped(files.length-selected.length);
    setStudies([]);
    setExam(0);
    pick(0);
    setError("");
    setBusy(true);
    try {
      const result = await readLocalStudies(selected);
      if (id === request.current) setStudies(result);
    } catch (e) {
      if (id === request.current) setError(e instanceof Error ? e.message : "原片读取失败，请检查文件格式。");
    } finally {
      if (id === request.current) setBusy(false);
    }
  }

  return <dialog ref={dialog} className="src-dialog src-local" aria-labelledby="preview-title"
    onCancel={e=>{e.preventDefault();close();}}
    onDragOver={e=>e.preventDefault()}
    onDrop={e=>{e.preventDefault();e.stopPropagation();void inspect(Array.from(e.dataTransfer.files));}}>
    <header><h2 id="preview-title">本地 DICOM 预览</h2>
      <button type="button" className="btn" onClick={close}>关闭预览</button>
    </header>
    <p>文件只在当前浏览器中查看，不上传、不入库。请核对原片中可能存在的身份信息。</p>
    <div className="src-local-picker">
      {[false,true].map(folder=><label key={String(folder)} className="btn btn-sm">
        {folder?"选择文件夹":"选择文件"}
        <input type="file" multiple ref={node=>{if(folder)node?.setAttribute("webkitdirectory","");}}
          accept={folder?undefined:".dcm,.dicom,.ima"} aria-label={folder?"选择 DICOM 文件夹":"选择本地影像"}
          onChange={e=>{void inspect(Array.from(e.currentTarget.files || []),folder);e.currentTarget.value="";}}/>
      </label>)}
      <span>也可拖入 DCM、DICOM 或 IMA 文件。合计最多 128 MiB。</span>
    </div>
    {!!skipped&&<p>已跳过 {skipped} 个目录索引、隐藏文件或不支持的文件。</p>}
    {busy && <p role="status">正在核对序列与帧数…</p>}
    {error && <p className="src-error" role="alert">{error}</p>}
    {current && <div className="src-preview">
      <div className="src-row">
        <strong>共 {studies.length} 次检查</strong>
        {studies.length>1&&<select aria-label="选择本地检查" value={exam} onChange={e=>{setExam(Number(e.target.value));pick(0);}}>
          {studies.map((v,i)=><option key={i} value={i}>检查 {i+1} · {[...new Set(v.series.map(s=>s.meta.modality))].join(" / ")} · {v.series.length} 个序列</option>)}
        </select>}
        <span>本次检查共 {current.series.length} 个序列 · {current.frames.toLocaleString("zh-CN")} 帧</span>
      </div>
      {current.series.length>1&&<SeriesSwitch index={series} pick={pick}
        labels={current.series.map(({meta,number})=>[meta.modality,number!=null?"序列号 "+number:"",
          meta.cols+" × "+meta.rows+" px",meta.sliceCount+" 帧"].filter(Boolean).join(" · "))}/>}
      <DicomReader local={current.series[series]} key={exam+":"+series} />
    </div>}
  </dialog>;
}
