import { useEffect, useRef } from "react";
import { ColorType, UTCTimestamp, createChart } from "lightweight-charts";
import type { CandlePoint, Position } from "../types";

interface Props {
  candles: CandlePoint[];
  positions: Position[];
}

export function CandlestickChart({ candles, positions }: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: "#0f172a" },
        textColor: "#cbd5e1"
      },
      grid: {
        vertLines: { color: "#1e293b" },
        horzLines: { color: "#1e293b" }
      },
      width: el.clientWidth,
      height: 420,
      timeScale: { timeVisible: true, secondsVisible: false }
    });

    const series = chart.addCandlestickSeries({
      upColor: "#10b981",
      downColor: "#ef4444",
      borderVisible: false,
      wickUpColor: "#10b981",
      wickDownColor: "#ef4444"
    });

    const data = candles.map((c) => ({
      time: Math.floor(new Date(c.ts).getTime() / 1000) as UTCTimestamp,
      open: c.open,
      high: c.high,
      low: c.low,
      close: c.close
    }));
    series.setData(data);

    for (const pos of positions) {
      const entry = Number(pos.entry_price);
      if (!Number.isNaN(entry)) {
        series.createPriceLine({
          price: entry,
          color: "#38bdf8",
          lineWidth: 1,
          title: `${pos.side.toUpperCase()} Entry`
        });
      }
      if (pos.sl) {
        series.createPriceLine({
          price: Number(pos.sl),
          color: "#ef4444",
          lineWidth: 1,
          title: "SL"
        });
      }
      if (pos.tp) {
        series.createPriceLine({
          price: Number(pos.tp),
          color: "#10b981",
          lineWidth: 1,
          title: "TP"
        });
      }
    }

    const onResize = () => {
      if (containerRef.current) {
        chart.applyOptions({ width: containerRef.current.clientWidth });
      }
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      chart.remove();
    };
  }, [candles, positions]);

  return <div ref={containerRef} className="w-full rounded-lg border border-slate-800" />;
}
