// Read only the header and first data record. A prefix at EOF may be an incomplete field.
export function parseCsvPreview(text: string, truncated = false, delimiter = ",") {
  const records: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  let closed = false;
  const finishField = () => {
    row.push(field);
    field = "";
    closed = false;
  };
  const finishRecord = () => {
    if (!row.length && !field && !closed) return; // Empty line, not an explicit empty field.
    finishField();
    records.push(row);
    row = [];
  };
  for (let i = text.startsWith("\uFEFF") ? 1 : 0; i < text.length && records.length < 2; i++) {
    const c = text[i];
    if (quoted) {
      if (c !== '"') field += c;
      else if (text[i + 1] === '"') { field += '"'; i++; }
      else { quoted = false; closed = true; }
    } else if (c === delimiter) {
      finishField();
    } else if (c === "\n" || c === "\r") {
      finishRecord();
      if (c === "\r" && text[i + 1] === "\n") i++;
    } else if (closed || (c === '"' && field)) {
      throw new Error("CSV 引号位置不正确，无法预览字段。");
    } else if (c === '"') quoted = true;
    else field += c;
  }
  if (records.length < 2) {
    if (truncated) throw new Error("CSV 预览范围内没有完整的表头和样本行，请检查文件。");
    if (quoted) throw new Error("CSV 引号未闭合，请检查文件。");
    finishRecord();
  }
  const headers = records[0]?.map(c => c.trim());
  if (!headers?.length || headers.includes("") || new Set(headers).size !== headers.length) {
    throw new Error("CSV 表头为空或有重复列，无法准确对应字段。");
  }
  const samples = records[1] ?? [];
  if (samples.length && samples.length !== headers.length) {
    throw new Error("CSV 表头与样本行列数不一致，请检查文件。");
  }
  return { headers, samples };
}
