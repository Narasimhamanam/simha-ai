/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      fontFamily: {sans:["var(--font-ui)"], display:["var(--font-display)"], serif:["var(--font-display)"], mono:["var(--font-mono)"], divine:["var(--font-display)"]},
      colors: {
        ...Object.fromEntries(["bg","surface","elevated","primary","primary-fg","accent","text","muted"].map(name => [name,`rgb(var(--${name}-rgb) / <alpha-value>)`])),
        border:"var(--border)",success:"var(--success)",warning:"var(--warning)",error:"var(--error)",
      },
      animation: {
        'fade-in': 'fadeIn 0.35s cubic-bezier(0.16, 1, 0.3, 1) forwards',
        'scale-in': 'scaleIn 0.25s cubic-bezier(0.16, 1, 0.3, 1) forwards',
        'drift': 'drift 8s infinite ease-in-out',
        'indicator-pulse': 'pulseGold 3s infinite ease-in-out',
      },
      keyframes: {
        fadeIn: {
          '0%': { opacity: '0', transform: 'translateY(8px)' },
          '100%': { opacity: '1', transform: 'translateY(0)' },
        },
        scaleIn: {
          '0%': { opacity: '0', transform: 'scale(0.95)' },
          '100%': { opacity: '1', transform: 'scale(1)' },
        },
        drift: {
          '0%, 100%': { transform: 'translateY(0px)' },
          '50%': { transform: 'translateY(-4px)' },
        },
        pulseGold: {
          '0%, 100%': { opacity: '1' },
          '50%': { opacity: '0.7' },
        },
      },
    },
  },
  plugins: [],
}