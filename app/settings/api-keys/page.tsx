"use client"

import { useEffect, useState } from "react"
import Link from "next/link"
import Image from "next/image"
import { ArrowLeft, Bot, Check, Copy, KeyRound, Plus, Trash2 } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"

const AGENT_API_URL = (
  process.env.NEXT_PUBLIC_AGENT_API_URL || "https://metusa-deal-analyzer.onrender.com"
).replace(/\/$/, "")
const MCP_URL = `${AGENT_API_URL}/mcp`

interface ApiKey {
  id: string
  name: string
  prefix: string
  createdAt: string
  lastUsedAt: string | null
  revokedAt: string | null
}

function formatDate(value: string | null) {
  if (!value) return "Never"
  return new Date(value).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })
}

function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          setCopied(true)
          setTimeout(() => setCopied(false), 1500)
        } catch {
          toast.error("Could not copy — select and copy manually")
        }
      }}
    >
      {copied ? <Check className="mr-1.5 size-4" /> : <Copy className="mr-1.5 size-4" />}
      {copied ? "Copied" : label}
    </Button>
  )
}

function Snippet({ title, code }: { title: string; code: string }) {
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-medium">{title}</p>
        <CopyButton text={code} />
      </div>
      <pre className="overflow-x-auto rounded-lg bg-muted p-3 text-xs leading-relaxed">
        <code>{code}</code>
      </pre>
    </div>
  )
}

export default function ApiKeysPage() {
  const [keys, setKeys] = useState<ApiKey[]>([])
  const [loading, setLoading] = useState(true)
  const [creating, setCreating] = useState(false)
  const [name, setName] = useState("")
  const [newKey, setNewKey] = useState<string | null>(null)

  async function load() {
    try {
      const res = await fetch("/api/agent-keys", { cache: "no-store" })
      const data = await res.json()
      if (!res.ok) throw new Error(data.message || "Failed to load keys")
      setKeys(data.keys || [])
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to load keys")
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
  }, [])

  async function createKey(e: React.FormEvent) {
    e.preventDefault()
    setCreating(true)
    try {
      const res = await fetch("/api/agent-keys", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim() || "Agent key" }),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.message || "Failed to create key")
      setNewKey(data.key)
      setName("")
      await load()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to create key")
    } finally {
      setCreating(false)
    }
  }

  async function revokeKey(key: ApiKey) {
    if (!confirm(`Revoke "${key.name}"? Agents using it will stop working immediately.`)) return
    const res = await fetch(`/api/agent-keys/${key.id}`, { method: "DELETE" })
    if (res.ok) {
      toast.success("Key revoked")
      load()
    } else {
      const data = await res.json().catch(() => ({}))
      toast.error(data.message || "Failed to revoke key")
    }
  }

  const keyForSnippets = newKey || "mlz_live_YOUR_KEY"
  const claudeCode = `claude mcp add --transport http metalyzi ${MCP_URL} \\\n  --header "Authorization: Bearer ${keyForSnippets}"`
  const jsonConfig = JSON.stringify(
    {
      mcpServers: {
        metalyzi: {
          type: "http",
          url: MCP_URL,
          headers: { Authorization: `Bearer ${keyForSnippets}` },
        },
      },
    },
    null,
    2,
  )
  const curl = `curl -X POST ${AGENT_API_URL}/v1/agent/tools/calculate_deal \\\n  -H "Authorization: Bearer ${keyForSnippets}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"purchasePrice": 185000, "monthlyRent": 950, "postcode": "M14 6LT"}'`

  const active = keys.filter((k) => !k.revokedAt)
  const revoked = keys.filter((k) => k.revokedAt)

  return (
    <div className="min-h-screen bg-background">
      <header className="sticky top-0 z-50 border-b border-border/50 bg-background/80 backdrop-blur-xl">
        <div className="mx-auto flex h-16 max-w-4xl items-center justify-between px-4 sm:px-6">
          <Link href="/" className="flex items-center gap-2.5">
            <Image src="/logo.png" alt="Metalyzi" width={32} height={32} className="rounded-lg" />
            <span className="text-lg font-semibold">Metalyzi</span>
          </Link>
          <Button variant="ghost" size="sm" asChild>
            <Link href="/analyse">
              <ArrowLeft className="mr-2 size-4" />
              Back
            </Link>
          </Button>
        </div>
      </header>

      <main className="mx-auto max-w-4xl space-y-8 px-4 py-8 sm:px-6">
        <div>
          <h1 className="flex items-center gap-2 text-3xl font-bold">
            <Bot className="size-7 text-primary" />
            AI agents &amp; API keys
          </h1>
          <p className="mt-2 text-muted-foreground">
            Connect Claude, ChatGPT, Cursor or your own agent to Metalyzi. Agents can analyse deals, pull
            comparables, check licensing and save deals to your account.
          </p>
        </div>

        <section className="rounded-xl border border-border bg-card p-5">
          <h2 className="mb-4 text-lg font-semibold">Create a key</h2>
          <form onSubmit={createKey} className="flex flex-col gap-3 sm:flex-row sm:items-end">
            <div className="flex-1 space-y-1.5">
              <Label htmlFor="key-name">Name</Label>
              <Input
                id="key-name"
                placeholder="e.g. Claude Desktop"
                maxLength={80}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </div>
            <Button type="submit" disabled={creating}>
              <Plus className="mr-2 size-4" />
              {creating ? "Creating…" : "Create key"}
            </Button>
          </form>

          {newKey && (
            <div className="mt-4 space-y-2 rounded-lg border border-primary/40 bg-primary/5 p-4">
              <p className="text-sm font-medium">Copy your key now — it won&apos;t be shown again.</p>
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                <code className="flex-1 break-all rounded bg-muted px-3 py-2 text-xs">{newKey}</code>
                <CopyButton text={newKey} label="Copy key" />
              </div>
            </div>
          )}
        </section>

        <section className="rounded-xl border border-border bg-card p-5">
          <h2 className="mb-4 text-lg font-semibold">Your keys</h2>
          {loading ? (
            <p className="text-sm text-muted-foreground">Loading…</p>
          ) : active.length === 0 ? (
            <div className="py-6 text-center">
              <KeyRound className="mx-auto mb-2 size-8 text-muted-foreground" />
              <p className="text-sm text-muted-foreground">No active keys yet.</p>
            </div>
          ) : (
            <ul className="divide-y divide-border">
              {active.map((key) => (
                <li key={key.id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
                  <div className="min-w-0">
                    <p className="font-medium">{key.name}</p>
                    <p className="text-xs text-muted-foreground">
                      <code>{key.prefix}…</code> · created {formatDate(key.createdAt)} · last used{" "}
                      {formatDate(key.lastUsedAt)}
                    </p>
                  </div>
                  <Button variant="outline" size="sm" onClick={() => revokeKey(key)}>
                    <Trash2 className="mr-1.5 size-4" />
                    Revoke
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {revoked.length > 0 && (
            <p className="mt-3 text-xs text-muted-foreground">{revoked.length} revoked key(s) hidden.</p>
          )}
        </section>

        <section className="space-y-5 rounded-xl border border-border bg-card p-5">
          <div>
            <h2 className="text-lg font-semibold">Connect an agent</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              MCP server URL: <code className="break-all">{MCP_URL}</code>
            </p>
          </div>
          <Snippet title="Claude Code" code={claudeCode} />
          <Snippet title="Cursor / Windsurf / other MCP clients (mcp.json)" code={jsonConfig} />
          <Snippet title="Any HTTP client" code={curl} />
          <p className="text-sm text-muted-foreground">
            ChatGPT Actions, LangChain, n8n and Zapier can import the OpenAPI spec at{" "}
            <code className="break-all">{AGENT_API_URL}/v1/agent/openapi.json</code> and authenticate with
            “API key → Bearer”.
          </p>
        </section>
      </main>
    </div>
  )
}
