import { useEffect, useRef, useState } from "react";
import { readLocalStack } from "./localDicom";
import DicomReader from "./DicomReader";
import "./source.css";

type Stack = Awaited<ReturnType<typeof readLocalStack>>;

export default function LocalPreview({ close }: { close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef(0);
  const [preview, setPreview] = useState<{ id: number; stack: Stack }>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => { request.current++; el.close(); };
  }, []);

  async function inspect(files: File[]) {
    if (!files.length) return;
    const id = ++request.current;
    setPreview(undefined);
    setError("");
    setBusy(true);
    try {
      const stack = await readLocalStack(files);
      if (id === request.current) setPreview({ id, stack });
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
    <label className="src-local-picker">
      <span>选择或拖入同一序列的 DCM、DICOM 或 IMA 文件，合计不超过 128 MiB。</span>
      <input type="file" multiple accept=".dcm,.dicom,.ima" aria-label="选择本地影像"
        onChange={e=>{void inspect(Array.from(e.currentTarget.files || []));e.currentTarget.value="";}}/>
    </label>
    {busy && <p role="status">正在核对序列与帧数…</p>}
    {error && <p className="src-error" role="alert">{error}</p>}
    {preview && <div className="src-preview">
      <DicomReader local={preview.stack} key={preview.id} />
    </div>}
  </dialog>;
}
