import { NextResponse } from "next/server"
import { createClient } from "@/lib/supabase/server"

const BACKEND_API_URL = process.env.BACKEND_API_URL || "https://metusa-deal-analyzer.onrender.com"

/**
 * Forward an agent-key request to Flask (/v1/agent/keys…) with the signed-in
 * user's Supabase access token. Flask hashes keys, enforces limits and only
 * accepts session tokens here (an API key can never mint another key).
 */
export async function proxyAgentKeys(path: string, init: { method: string; body?: unknown }) {
  const supabase = await createClient()
  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser()
  if (authError || !user) {
    return NextResponse.json({ error: "unauthorised", message: "Sign in to manage API keys" }, { status: 401 })
  }
  const {
    data: { session },
  } = await supabase.auth.getSession()
  if (!session?.access_token) {
    return NextResponse.json({ error: "unauthorised", message: "Session expired — sign in again" }, { status: 401 })
  }

  try {
    const res = await fetch(`${BACKEND_API_URL}/v1/agent/keys${path}`, {
      method: init.method,
      headers: {
        Authorization: `Bearer ${session.access_token}`,
        ...(init.body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
      cache: "no-store",
    })
    const data = await res.json().catch(() => ({ error: "bad_gateway", message: "Unexpected backend response" }))
    return NextResponse.json(data, { status: res.status, headers: { "Cache-Control": "no-store" } })
  } catch {
    return NextResponse.json(
      { error: "backend_unavailable", message: "Could not reach the Metalyzi backend" },
      { status: 502 },
    )
  }
}
