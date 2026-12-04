import React from "react";

export type StatusTone = "success" | "warning" | "danger" | "info" | "neutral";

interface StatusDotProps {
  tone: StatusTone;
  label: string;
}

export const StatusDot: React.FC<StatusDotProps> = ({ tone, label }) => {
  return (
    <span className="status-cell">
      <span className={`status-dot ${tone}`} />
      <span>{label}</span>
    </span>
  );
};
