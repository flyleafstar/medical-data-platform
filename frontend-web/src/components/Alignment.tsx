import type { MultimodalEpisode } from "../types/cdm";

const labels: Record<MultimodalEpisode["alignmentMethod"], string> = {
  REVIEWED_WINDOW: "已复核住院时间窗",
  REVIEWED_VISIT: "已复核补入就诊号",
  STUDY_TIMELINE: "检查时间线与所见配对",
  SAME_DAY_STUDY: "入院同日唯一胸片",
  EXACT_APPLY_NO: "主键精确关联",
  TEMPORAL_WINDOW: "时间窗关联",
  MANUAL_LINK: "人工挂接",
  STANDALONE: "独立资料",
  VISIT_ONLY: "仅就诊记录",
};

export function sourceLabel(source:string){
  const [code,suffix]=source.split("(");
  return (labels[code as keyof typeof labels]||code)+(suffix?"("+suffix:"");
}

export function Alignment({ episode }: { episode: MultimodalEpisode }) {
  const { alignmentConfidence, alignmentMethod } = episode;
  return <>
    <div>{labels[alignmentMethod]}</div>
    {alignmentConfidence != null && (
      <div className="mono text-muted" style={{ fontSize: 11 }}>
        {Math.round(alignmentConfidence * 100)}%
      </div>
    )}
  </>;
}
