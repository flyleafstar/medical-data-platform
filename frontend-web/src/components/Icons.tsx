import React from "react";

interface IconProps {
  size?: number;
}

const baseProps = (size: number) => ({
  width: size,
  height: size,
  viewBox: "0 0 16 16",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.4,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
});

export const IconSync: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)} aria-hidden="true">
    <path d="M2 7a6 6 0 0 1 10-3l1.5 1.5M14 9a6 6 0 0 1-10 3l-1.5-1.5M13.5 2v3.5H10M2.5 14v-3.5H6"/>
  </svg>
);

export const IconReview: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)} aria-hidden="true">
    <circle cx="7" cy="7" r="5.4"/><path d="M11 11l3.5 3.5M7 4.3v3M7 9.5v.1"/>
  </svg>
);

export const IconChecklist: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)} aria-hidden="true">
    <path d="M2 4l1.6 1.6L6.5 2.5M2 10.5l1.6 1.6L6.5 9M9 4.5h5m-5 6.4h5"/>
  </svg>
);

export const IconImages: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)} aria-hidden="true">
    <rect x="1.5" y="2" width="13" height="12" rx="2"/>
    <circle cx="5.5" cy="6" r="1.25"/>
    <path d="m2 12 3.5-3 2 1.5L11 7l3.5 3.5"/>
  </svg>
);

export const IconIngestion: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <path d="M8 2.5v7.5" />
    <path d="M5.2 7.2L8 10l2.8-2.8" />
    <path d="M2.5 11.5v1.5a1 1 0 0 0 1 1h9a1 1 0 0 0 1-1v-1.5" />
  </svg>
);

export const IconPrivacy: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <path d="M8 1.8L13 3.8v3.7c0 3.2-2.1 5.6-5 6.7-2.9-1.1-5-3.5-5-6.7V3.8L8 1.8z" />
    <path d="M6.2 8l1.3 1.3 2.5-2.6" />
  </svg>
);

export const IconQuality: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <rect x="2.2" y="2.2" width="11.6" height="11.6" rx="1.6" />
    <path d="M5 8.2l2 2 4-4.2" />
  </svg>
);

export const IconGovernance: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <path d="M2.5 4h11" />
    <path d="M2.5 8h11" />
    <path d="M2.5 12h11" />
    <circle cx="5.5" cy="4" r="1.3" fill="#ffffff" />
    <circle cx="10.5" cy="8" r="1.3" fill="#ffffff" />
    <circle cx="6.5" cy="12" r="1.3" fill="#ffffff" />
  </svg>
);

export const IconFusion: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <circle cx="4" cy="4" r="1.8" />
    <circle cx="12" cy="4" r="1.8" />
    <circle cx="8" cy="12" r="1.8" />
    <path d="M5.4 5.2L7.2 10.4" />
    <path d="M10.6 5.2L8.8 10.4" />
    <path d="M5.8 4h4.4" />
  </svg>
);

export const IconArchive: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <rect x="2" y="2.5" width="12" height="3" rx="0.8" />
    <path d="M3 5.5v7.2a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1V5.5" />
    <path d="M6.2 8.8h3.6" />
  </svg>
);

export const IconSearch: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <circle cx="7" cy="7" r="4.5" />
    <path d="M10.5 10.5L13.8 13.8" />
  </svg>
);

export const IconSystem: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <circle cx="8" cy="8" r="2.2" />
    <path d="M8 2v1.6M8 12.4V14M2 8h1.6M12.4 8H14M3.7 3.7l1.2 1.2M11.1 11.1l1.2 1.2M12.3 3.7l-1.2 1.2M4.9 11.1l-1.2 1.2" />
  </svg>
);

export const IconClose: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <path d="M4 4l8 8M12 4l-8 8" />
  </svg>
);

export const IconUploadCloud: React.FC<IconProps> = ({ size = 24 }) => (
  <svg {...baseProps(size)}>
    <path d="M4.5 11.8a2.8 2.8 0 0 1-.4-5.5A4 4 0 0 1 11.8 5a2.8 2.8 0 0 1 .7 5.5" />
    <path d="M8 13.5V7.8" />
    <path d="M5.8 9.8L8 7.6l2.2 2.2" />
  </svg>
);

export const IconDataset: React.FC<IconProps> = ({ size = 15 }) => (
  <svg {...baseProps(size)}>
    <ellipse cx="8" cy="3.6" rx="5.2" ry="1.8" />
    <path d="M2.8 3.6v4.4c0 1 2.3 1.8 5.2 1.8s5.2-.8 5.2-1.8V3.6" />
    <path d="M2.8 8v4.4c0 1 2.3 1.8 5.2 1.8s5.2-.8 5.2-1.8V8" />
  </svg>
);
