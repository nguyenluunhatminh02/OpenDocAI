/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  env: {
    NEXT_PUBLIC_API_BASE: process.env.NEXT_PUBLIC_API_BASE || 'http://localhost:8000',
    // Non-secret flag: when set (e.g. '/api/proxy') the client bundle calls
    // the same-origin Next.js proxy route instead of the cross-origin
    // NEXT_PUBLIC_API_BASE. Empty default = direct mode (deployments without
    // the proxy route keep working). The server-only secret is NEVER added
    // here — it lives in the route handler's server environment.
    NEXT_PUBLIC_API_PROXY: process.env.NEXT_PUBLIC_API_PROXY || '',
  },
};

export default nextConfig;
