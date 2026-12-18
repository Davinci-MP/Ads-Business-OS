/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: 'class',
  content: [
    './app/**/*.{js,ts,jsx,tsx}',
    './components/**/*.{js,ts,jsx,tsx}',
    './lib/**/*.{js,ts,jsx,tsx}',
  ],
  theme: {
    extend: {
      colors: {
        adsos: {
          slate: 'var(--surface)',
          slateHover: 'var(--surface-2)',
          border: 'var(--line)',
          muted: 'var(--muted)',
          ok: 'var(--accent)',
          warn: 'var(--warning)',
          bad: 'var(--danger)',
        },
      },
      borderRadius: {
        card: '12px',
        control: '8px',
      },
    },
  },
  plugins: [],
};
