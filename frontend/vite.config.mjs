import {defineConfig, loadEnv} from 'vite';

export default defineConfig(({mode}) => {
  const {AU_BACKEND_TARGET} = loadEnv(mode, process.cwd(), 'AU_');
  const target = AU_BACKEND_TARGET || 'http://127.0.0.1:8001';
  const route = {target, changeOrigin: false};
  const proxy = {'/v1': route, '/api': route, '/health': route};
  return {
    // This widget uses relative URLs. No environment variables belong in the client.
    envPrefix: [],
    resolve: {dedupe: ['react', 'react-dom'], preserveSymlinks: true},
    esbuild: {jsx: 'automatic'},
    server: {host: '127.0.0.1', port: 5173, strictPort: true, proxy},
    preview: {host: '127.0.0.1', port: 5173, strictPort: true, proxy},
  };
});
