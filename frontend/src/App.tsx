import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import Dashboard from "./pages/Dashboard";
import Screener from "./pages/Screener";
import PaperTrade from "./pages/PaperTrade";
import NavBar from "./components/layout/NavBar";

export default function App() {
  return (
    <BrowserRouter>
      <div className="h-full flex flex-col">
        <NavBar />
        <div className="flex-1 min-h-0">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/dashboard" element={<Dashboard />} />
            <Route path="/screener" element={<Screener />} />
            <Route path="/papertrade" element={<PaperTrade />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </div>
      </div>
    </BrowserRouter>
  );
}
