import { readFileSync, writeFileSync } from 'node:fs'

if (!process.env.VITE_API_URL) throw new Error('Set the repository variable VITE_API_URL')
const api = new URL(process.env.VITE_API_URL)
if (api.protocol !== 'https:' || api.pathname !== '/api' || api.search || api.hash || api.username || api.password) {
  throw new Error('Set VITE_API_URL to the public HTTPS backend URL ending in /api')
}

const file = 'dist/staticwebapp.config.json'
const config = JSON.parse(readFileSync(file, 'utf8'))
const headers = config.globalHeaders
headers['Content-Security-Policy'] = headers['Content-Security-Policy'].replace(
  'https://*.azurecontainerapps.io', api.origin,
)
writeFileSync(file, JSON.stringify(config, null, 2) + '\n')
