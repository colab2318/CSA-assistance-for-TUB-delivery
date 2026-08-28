/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        azure: {
          50: '#eaf3fb',
          500: '#0078d4',
          600: '#106ebe',
          700: '#005a9e',
        },
      },
    },
  },
  plugins: [],
};
