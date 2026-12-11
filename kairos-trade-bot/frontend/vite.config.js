import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig(({ mode }) => {
  // Read the project's existing backend .env, but expose only these three
  // explicitly selected browser-safe values. Server secrets stay server-side.
  const env = loadEnv(mode, '..', '');
  const browserEnv = {
    VITE_API_BASE_URL: env.VITE_API_BASE_URL || 'http://127.0.0.1:8000',
    VITE_SUPABASE_URL: env.SUPABASE_URL || '',
    VITE_SUPABASE_ANON_KEY: env.VITE_SUPABASE_ANON_KEY || '',
  };

  return {
    envDir: '..',
    envPrefix: [],
    define: Object.fromEntries(Object.entries(browserEnv).map(([name, value]) => [
      `import.meta.env.${name}`,
      JSON.stringify(value),
    ])),
    plugins: [react(), tailwindcss()],
    server: {
      host: '127.0.0.1',
      port: 5173,
      strictPort: true,
    },
    preview: {
      host: '127.0.0.1',
      port: 4173,
      strictPort: true,
    },
  };
});
