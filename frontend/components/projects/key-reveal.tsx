import { CopyButton } from "@/components/app/bits"

/**
 * A new API key, shown in full exactly once. The server keeps only a hash, so
 * this is the person’s one chance to copy it. The copy button takes focus, so
 * a dialog that swaps to this step keeps keyboard focus inside it.
 */
export function KeyReveal({ rawKey }: { rawKey: string }) {
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-2 rounded-[12px] bg-surface-2 p-3 ring-1 ring-hairline sm:flex-row sm:items-center sm:gap-3 sm:py-2 sm:pr-2">
        <code aria-label="New API key" className="min-w-0 flex-1 type-mono break-all text-ink select-all">
          {rawKey}
        </code>
        <CopyButton
          value={rawKey}
          label="Copy key"
          variant="outline"
          size="sm"
          className="shrink-0 self-start sm:self-auto"
          autoFocus
        >
          Copy key
        </CopyButton>
      </div>
      <p className="type-small text-muted-ink">
        This is the only time the full key is shown. Store it where your agent runs, as{" "}
        <span className="type-mono text-ink">AEGIS_API_KEY</span>. If you lose it, rotate the key to get a new one.
      </p>
    </div>
  )
}
