/**
 * Main trading dashboard — responsive multi-panel layout.
 * Desktop: chart + ladder + tape + signals grid.
 * Mobile: stacked, swipeable tabs.
 */

import { useEffect, useState } from "react";
import Header from "../components/layout/Header";
import PriceChart from "../components/charts/PriceChart";
import Ladder from "../components/orderbook/Ladder";
import TradeTape from "../components/orderbook/TradeTape";
import SignalFeed from "../components/signals/SignalFeed";
import { useMarket } from "../store/market";

type MobileTab = "chart" | "book" | "tape" | "signals";

export default function Dashboard() {
  const loadSymbols = useMarket((s) => s.loadSymbols);
  const initFeeds = useMarket((s) => s.initFeeds);
  const stopFeeds = useMarket((s) => s.stopFeeds);
  const [tab, setTab] = useState<MobileTab>("chart");

  useEffect(() => {
    loadSymbols();
    initFeeds();
    return () => stopFeeds();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const tabs: { id: MobileTab; label: string }[] = [
    { id: "chart", label: "Chart" },
    { id: "book", label: "Book" },
    { id: "tape", label: "Tape" },
    { id: "signals", label: "Signals" },
  ];

  return (
    <div className="h-full flex flex-col">
      <Header />

      {/* Mobile tab bar */}
      <div className="lg:hidden flex border-b border-edge bg-bg-panel">
        {tabs.map((t) => (
          <button
            key={t.id}
            onClick={() => setTab(t.id)}
            className={`flex-1 py-2 text-sm font-medium ${
              tab === t.id ? "text-accent border-b-2 border-accent" : "text-muted"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {/* Desktop grid */}
      <div className="hidden lg:grid flex-1 min-h-0 grid-cols-12 grid-rows-2 gap-2 p-2">
        <div className="col-span-8 row-span-2">
          <PriceChart />
        </div>
        <div className="col-span-2 row-span-2">
          <Ladder />
        </div>
        <div className="col-span-2 row-span-1">
          <TradeTape />
        </div>
        <div className="col-span-2 row-span-1">
          <SignalFeed />
        </div>
      </div>

      {/* Mobile stacked */}
      <div className="lg:hidden flex-1 min-h-0 p-2">
        <div className="h-full">
          {tab === "chart" && <PriceChart />}
          {tab === "book" && <Ladder />}
          {tab === "tape" && <TradeTape />}
          {tab === "signals" && <SignalFeed />}
        </div>
      </div>
    </div>
  );
}
