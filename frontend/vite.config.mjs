import {readFileSync} from 'node:fs';
import {defineConfig, loadEnv} from 'vite';

export default defineConfig(({mode}) => {
  const {AU_BACKEND_TARGET} = loadEnv(mode, process.cwd(), 'AU_');
  const target = AU_BACKEND_TARGET || 'http://127.0.0.1:8003';
  const route = {target, changeOrigin: false};
  const proxy = {'/voice/': {target:'http://127.0.0.1:8014', ws:true, changeOrigin:false}, '/v1': route, '/api': route, '/health': route};
  const routes = JSON.parse(readFileSync(new URL('./vercel.json', import.meta.url), 'utf8'));
  const chat = routes.rewrites.find(rule => rule.source === '/v1/chat/sessions');
  const voiceOrigin = new URL(chat.destination).origin;
  if (!voiceOrigin.startsWith('https://')) throw Error('Expected an HTTPS chat API');
  return {
    define: {'import.meta.env.VOICE_ORIGIN': JSON.stringify(mode === 'production' ? voiceOrigin : '')},
    // This widget uses relative URLs. No environment variables belong in the client.
    envPrefix: [],
    resolve: {dedupe: ['react', 'react-dom'], preserveSymlinks: true},
    esbuild: {jsx: 'automatic'},
    server: {host: '127.0.0.1', port: 5175, strictPort: true, proxy},
    preview: {host: '127.0.0.1', port: 5175, strictPort: true, proxy},
  };
});
