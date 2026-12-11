"use client"

import { KeyRoundIcon, Link2Icon, ShieldXIcon } from "lucide-react"

import { AegisMark } from "@/components/brand"
import { StatusChip } from "@/components/landing/status-chip"
import DecryptedText from "@/components/reactbits/decrypted-text"

// 64 bytes as base64url is 86 characters. Illustration only.
const SIGNATURE =
  "kQ3vT0b8mXr2Lw9pYc1nZa7eHd5uJf4sGq6iVk0oBt2yNx8lRm3wCe9aPz1hUj7gDs5fKv4qLx6bMn0rTy2Ow8"

const fields: [string, string][] = [
  ["approval_id", "apr_01JF8Z3K2QH7"],
  ["tool_name", "refund_payment"],
  [
    "args_hash",
    "sha256:4be1c09a52e8d6f1b07c3a9e14d2c77f0e5a8b61d3f92c4ae07b5d18c6a97d2f",
  ],
  ["execution_id", "exe_7d21c4e9b0"],
  ["client_nonce", "n_5f0a93c1e8"],
  ["decided_by", "maya@acme.example"],
  ["decided_at", "2026-12-08 14:32:07 UTC"],
  ["expires_at", "2026-12-08 14:47:07 UTC"],
  ["key_id", "aegis-prod-2026-11"],
]

const facts = [
  {
    icon: Link2Icon,
    title: "Bound to the exact call",
    body: "The tool, a SHA-256 hash of its arguments, the run and a one-time nonce.",
  },
  {
    icon: KeyRoundIcon,
    title: "Keys you can rotate",
    body: "Each receipt names its key, so old and new keys can be trusted side by side.",
  },
  {
    icon: ShieldXIcon,
    title: "Fails closed",
    body: "Denied, expired or unverifiable approvals stop the call.",
  },
]

export function ReceiptsSection() {
  return (
    <section
      id="receipts"
      aria-labelledby="receipts-title"
      className="flex min-h-[100svh] scroll-mt-16 items-center py-24"
    >
      <div className="shell grid items-center gap-14 lg:grid-cols-12 lg:gap-6">
        <div className="order-2 flex justify-center lg:order-1 lg:col-span-6 lg:justify-start">
          <Receipt />
        </div>

        <div className="order-1 flex flex-col gap-6 lg:order-2 lg:col-span-5 lg:col-start-8">
          <h2
            id="receipts-title"
            className="max-w-[13ch] type-display-lg text-ink"
          >
            A signed receipt for every decision
          </h2>
          <p className="max-w-[30rem] type-body-lg text-body">
            When someone approves or denies a call, the server signs a receipt
            with Ed25519. Your agent checks that signature with your public key
            before the tool runs.
          </p>
          <ul className="mt-2 flex flex-col gap-5">
            {facts.map(({ icon: Icon, title, body }) => (
              <li key={title} className="flex gap-4">
                <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-surface ring-1 ring-hairline">
                  <Icon aria-hidden="true" className="size-4 text-ink" />
                </span>
                <span className="flex flex-col gap-0.5">
                  <span className="type-title text-ink">{title}</span>
                  <span className="type-body text-body">{body}</span>
                </span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  )
}

function Receipt() {
  return (
    <div className="w-full max-w-[29rem] drop-shadow-[0_24px_36px_rgb(17_19_16/0.12)] dark:drop-shadow-none">
      <figure
        aria-label="Example approval receipt"
        className="receipt-edge receipt-edge-both bg-surface px-6 pt-8 pb-8 sm:px-8"
      >
        <div className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-2.5">
            <AegisMark className="size-5" />
            <span className="type-title text-ink">Approval receipt</span>
          </span>
          <StatusChip tone="signal" size="default">
            Approved
          </StatusChip>
        </div>

        <dl className="mt-6 flex flex-col">
          {fields.map(([k, v]) => (
            <div
              key={k}
              className="grid grid-cols-[7.5rem_1fr] gap-3 border-b border-dashed border-hairline-strong py-2 last:border-b-0"
            >
              <dt className="type-small text-muted-ink">{k}</dt>
              <dd className="type-mono break-all text-ink">{v}</dd>
            </div>
          ))}
        </dl>

        <div className="mt-5 rounded-xl bg-surface-2 p-4">
          <div className="flex items-center justify-between">
            <span className="type-small text-muted-ink">signature</span>
            <span className="type-mono text-muted-ink">Ed25519</span>
          </div>
          <DecryptedText
            text={SIGNATURE.match(/.{1,22}/g)!.join(" ")}
            animateOn="view"
            sequential
            speed={22}
            revealDirection="start"
            characters="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
            parentClassName="type-mono mt-2 block break-all text-ink"
            encryptedClassName="text-muted-ink"
          />
        </div>
      </figure>
    </div>
  )
}
