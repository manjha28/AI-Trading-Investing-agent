import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig(() => {
	const codespaceName = process.env.CODESPACE_NAME;
	const portForwardingDomain = process.env.GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN;
	const isCodespaces = process.env.CODESPACES === 'true' || Boolean(codespaceName);
	const codespacesHost =
		codespaceName && portForwardingDomain
			? `${codespaceName}-5173.${portForwardingDomain}`
			: undefined;
	const allowedHosts = ['.app.github.dev', '.github.dev', 'localhost', '127.0.0.1'];
	const proxyTarget = 'http://127.0.0.1:8000';

	return {
		plugins: [react],
		test: {
			environment: 'jsdom',
			css: { include: [/signals\.css/] },
			include: ['src/**/*.test.{ts,tsx}'],
		},
		build: {
			rollupOptions: {
				output: {
					// Libraries change rarely, so they get their own files: a deploy re-downloads the app code, not the chart library or React.
					manualChunks(id: string) {
						if (id.includes('node_modules/lightweight-charts')) return 'charts';
						if (id.includes('node_modules/react') || id.includes('node_modules/scheduler')) return 'react';
						return undefined;
					},
				},
			},
		},
		server: {
			host: '0.0.0.0',
			port: 5173,
			strictPort: true,
			allowedHosts,
			hmr: isCodespaces
				? {
						protocol: 'wss',
						clientPort: 443,
						...(codespacesHost ? { host: codespacesHost } : {}),
					}
				: undefined,
			watch: {
				usePolling: true,
			},
			proxy: {
				'/api': {
					target: proxyTarget,
					changeOrigin: true,
					ws: true,
				},
				'/health': {
					target: proxyTarget,
					changeOrigin: true,
					rewrite: () => '/api/v1/health',
				},
				'/ready': {
					target: proxyTarget,
					changeOrigin: true,
					rewrite: () => '/api/v1/ready',
				},
			},
		},
		preview: {
			allowedHosts,
			proxy: {
				'/api': {
					target: proxyTarget,
					changeOrigin: true,
					ws: true,
				},
				'/health': {
					target: proxyTarget,
					changeOrigin: true,
					rewrite: () => '/api/v1/health',
				},
				'/ready': {
					target: proxyTarget,
					changeOrigin: true,
					rewrite: () => '/api/v1/ready',
				},
			},
		},
	};
});
