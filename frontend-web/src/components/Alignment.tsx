import type { MultimodalEpisode } from "../types/cdm";

const labels: Record<MultimodalEpisode["alignmentMethod"], string> = {
  EXACT_APPLY_NO: "主键精确关联",
  TEMPORAL_WINDOW: "时间窗关联",
  MANUAL_LINK: "人工挂接",
  STANDALONE: "独立资料",
  VISIT_ONLY: "仅就诊记录",
};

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
