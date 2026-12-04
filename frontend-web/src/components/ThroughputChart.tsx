import React, { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, LineChart } from "echarts/charts";
import { GridComponent, LegendComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";

echarts.use([BarChart, LineChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer]);

export const ThroughputChart: React.FC = () => {
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = echarts.init(el);
    chart.setOption({
      animation: false,
      grid: { left: 46, right: 20, top: 28, bottom: 26 },
      tooltip: {
        trigger: "axis",
        backgroundColor: "#ffffff",
        borderColor: "#e5e6eb",
        borderWidth: 1,
        textStyle: { color: "#1d2129", fontSize: 12 },
      },
      legend: {
        top: 0,
        right: 8,
        itemWidth: 10,
        itemHeight: 10,
        textStyle: { color: "#4e5969", fontSize: 12 },
      },
      xAxis: {
        type: "category",
        data: ["04-12", "04-13", "04-14", "04-15", "04-16", "04-17", "04-18"],
        axisLine: { lineStyle: { color: "#e5e6eb" } },
        axisLabel: { color: "#86909c", fontSize: 11 },
      },
      yAxis: {
        type: "value",
        splitLine: { lineStyle: { color: "#f0f1f4" } },
        axisLabel: { color: "#86909c", fontSize: 11 },
      },
      series: [
        {
          name: "贴源入湖事件数",
          type: "bar",
          barMaxWidth: 18,
          itemStyle: { color: "#165dff", borderRadius: [2, 2, 0, 0] },
          data: [9820, 11240, 10680, 13410, 12190, 14080, 15260],
        },
        {
          name: "多模态融合事件包",
          type: "line",
          smooth: false,
          symbolSize: 5,
          itemStyle: { color: "#4e5969" },
          lineStyle: { width: 2, color: "#4e5969" },
          data: [1420, 1680, 1590, 1980, 1840, 2110, 2390],
        },
      ],
    });

    const onResize = () => chart.resize();
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      chart.dispose();
    };
  }, []);

  return <div ref={containerRef} style={{ width: "100%", height: 210 }} />;
};
