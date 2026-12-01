import { proxyAgentKeys } from "@/lib/agent-keys-proxy"

// GET /api/agent-keys — list the signed-in user's agent API keys
export async function GET() {
  return proxyAgentKeys("", { method: "GET" })
}

// POST /api/agent-keys — create a key ({ name }); the plaintext is returned once
export async function POST(req: Request) {
  const body = await req.json().catch(() => ({}))
  return proxyAgentKeys("", { method: "POST", body: { name: typeof body?.name === "string" ? body.name : "" } })
}
