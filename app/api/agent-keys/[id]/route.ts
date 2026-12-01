import { NextResponse } from "next/server"
import { proxyAgentKeys } from "@/lib/agent-keys-proxy"

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

// DELETE /api/agent-keys/[id] — revoke a key
export async function DELETE(_req: Request, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  if (!UUID_RE.test(id)) {
    return NextResponse.json({ error: "not_found", message: "API key not found" }, { status: 404 })
  }
  return proxyAgentKeys(`/${id}`, { method: "DELETE" })
}
