/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: {
          DEFAULT: "#0a0e17",
          panel: "#111726",
          card: "#161d2e",
          hover: "#1c2438",
        },
        edge: "#222b40",
        accent: {
          DEFAULT: "#3b82f6",
          hover: "#2563eb",
        },
        bull: "#22c55e",
        bear: "#ef4444",
        muted: "#64748b",
      },
      fontFamily: {
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
    },
  },
  plugins: [],
};
