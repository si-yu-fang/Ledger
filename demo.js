import http from 'node:http'
import { randomBytes } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { networkInterfaces } from 'node:os'
import { createApp } from './server.js'

const email = 'demo@example.com'
const port = 3000
mkdirSync('data', { recursive: true })
if (!existsSync('data/demo.key')) writeFileSync('data/demo.key', randomBytes(9).toString('base64url'), { mode: 0o600 })
const key = readFileSync('data/demo.key', 'utf8').trim()

let code
const { server, close } = await createApp({
  dbPath: 'data/demo.db',
  sendCode: async (to, value) => {
    if (to === email) code = value
    else console.log(`Sign-in code for ${to}: ${value}`)
  }
})

const post = (path, body) => fetch(`http://127.0.0.1:${port}/api${path}`, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
})

const demo = http.createServer(async (req, res) => {
  if (req.url !== `/open/${key}`) return server.emit('request', req, res)
  try {
    await post('/login', { email })
    const signedIn = await post('/verify', { email, code })
    res.writeHead(302, { Location: '/', 'Set-Cookie': signedIn.headers.get('set-cookie'), 'Cache-Control': 'no-store' }).end()
  } catch {
    res.writeHead(500).end('Could not open the demo. Try the link again')
  }
})

demo.listen(port, '0.0.0.0', () => {
  const lan = Object.values(networkInterfaces()).flat().filter(n => n.family === 'IPv4' && !n.internal)
  for (const n of lan) console.log(`Demo on your phone: http://${n.address}:${port}/open/${key}`)
})
for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, () => {
  demo.close(() => close().then(() => process.exit()))
  demo.closeAllConnections()
})
