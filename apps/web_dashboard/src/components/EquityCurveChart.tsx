import { useEffect, useRef } from "react";
import { ColorType, UTCTimestamp, createChart } from "lightweight-charts";
import type { EquityPoint } from "../types";

export function EquityCurveChart({ points }: { points: EquityPoint[] }) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;

    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: "#090d16" },
        textColor: "#94a3b8"
      },
      grid: {
        vertLines: { color: "#1e293b" },
        horzLines: { color: "#1e293b" }
      },
      width: el.clientWidth,
      height: 220,
      timeScale: { timeVisible: true, secondsVisible: false }
    });

    const area = chart.addAreaSeries({
      lineColor: "#10b981",
      topColor: "rgba(16, 185, 129, 0.35)",
      bottomColor: "rgba(16, 185, 129, 0.02)",
      lineWidth: 2
    });

    const data = points.map((p) => ({
      time: Math.floor(new Date(p.ts).getTime() / 1000) as UTCTimestamp,
      value: Number(p.equity)
    }));
    area.setData(data);
    chart.timeScale().fitContent();

    const onResize = () => {
      if (ref.current) {
        chart.applyOptions({ width: ref.current.clientWidth });
      }
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      chart.remove();
    };
  }, [points]);

  return <div ref={ref} className="w-full rounded-lg border border-slate-800" />;
}
