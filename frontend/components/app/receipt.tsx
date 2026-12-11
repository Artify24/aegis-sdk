import { CopyButton } from "@/components/app/bits"
import { StatusChip } from "@/components/status-chip"
import type { ApprovalReceipt } from "@/lib/approvals"
import { formatTimestamp } from "@/lib/format"
import { cn } from "@/lib/utils"

function Row({ label, children, mono = true }: { label: string; children: React.ReactNode; mono?: boolean }) {
  return (
    <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] items-baseline gap-3 py-1.5">
      <dt className="type-small text-muted-ink">{label}</dt>
      <dd className={cn("min-w-0 break-words text-ink", mono ? "type-mono" : "type-small")}>{children}</dd>
    </div>
  )
}

/**
 * A signed approval receipt (DESIGN.md, Components): perforated top edge,
 * label and mono value rows, the signature block at the foot. The agent’s SDK
 * checks this signature before it runs the held call.
 */
export function Receipt({ receipt, className }: { receipt: ApprovalReceipt; className?: string }) {
  const approved = String(receipt.decision ?? "APPROVE").toUpperCase().startsWith("APPROV")
  const subject = receipt.tool_name || (receipt.action_scope === "PROMPT" ? "Flagged prompt" : "Tool call")
  return (
    <article
      aria-label="Signed approval receipt"
      className={cn("receipt-edge flex flex-col gap-4 rounded-b-[16px] bg-surface px-5 pt-7 pb-5 sm:px-6", className)}
    >
      <header className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <p className="type-small text-muted-ink">Signed approval receipt</p>
          <p className={cn("truncate text-ink", receipt.tool_name ? "type-mono text-[0.9rem]" : "type-title")}>{subject}</p>
        </div>
        <StatusChip tone={approved ? "signal" : "blocked"}>{approved ? "Approved" : "Denied"}</StatusChip>
      </header>

      <dl className="flex flex-col border-y border-dashed border-hairline-strong py-2">
        <Row label="Decided by" mono={false}>
          {receipt.decided_by_email || receipt.decided_by}
          {receipt.decided_by_role ? <span className="text-muted-ink">, {receipt.decided_by_role}</span> : null}
        </Row>
        <Row label="Decided at">{formatTimestamp(receipt.decided_at)}</Row>
        <Row label="Valid until">{formatTimestamp(receipt.expires_at)}</Row>
        <Row label="Arguments hash">
          <span className="flex items-center gap-1">
            <span className="truncate">{receipt.args_hash}</span>
            <CopyButton value={receipt.args_hash} label="Copy arguments hash" className="-my-1 shrink-0" />
          </span>
        </Row>
        <Row label="Approval ID">{receipt.approval_id}</Row>
        {receipt.key_id ? <Row label="Signing key">{receipt.key_id}</Row> : null}
        {receipt.override_acknowledged ? (
          <Row label="Override" mono={false}>
            Acknowledged by the admin who approved it
          </Row>
        ) : null}
      </dl>

      <div className="flex flex-col gap-2">
        <p className="type-small text-muted-ink">{receipt.signature_algorithm || "Ed25519"} signature</p>
        <p className="type-mono break-all text-ink">{receipt.signature}</p>
      </div>

      <CopyButton
        value={JSON.stringify(receipt, null, 2)}
        label="Copy receipt"
        variant="outline"
        size="sm"
        className="self-start"
      >
        Copy receipt
      </CopyButton>
    </article>
  )
}
