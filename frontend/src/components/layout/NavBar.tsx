/**
 * NavBar — top-level navigation between Dashboard, Screener, and PaperTrade.
 * Rendered once at the App level above all routed pages.
 */

import { NavLink } from "react-router-dom";

const links = [
  { to: "/", label: "Dashboard", end: true },
  { to: "/screener", label: "Screener", end: false },
  { to: "/papertrade", label: "Paper Trade", end: false },
];

export default function NavBar() {
  return (
    <nav className="bg-bg-panel border-b border-edge px-3 py-1.5 flex items-center gap-1">
      {links.map((l) => (
        <NavLink
          key={l.to}
          to={l.to}
          end={l.end}
          className={({ isActive }) =>
            `px-3 py-1.5 rounded-md text-sm font-medium transition-colors ${
              isActive
                ? "bg-accent/20 text-accent"
                : "text-muted hover:text-gray-100 hover:bg-bg-hover"
            }`
          }
        >
          {l.label}
        </NavLink>
      ))}
    </nav>
  );
}
