import { cn } from "@/lib/utils"

/** A plain-text title rises in word by word (globals.css, .title-in); anything else renders as is. */
function Title({ children }: { children: React.ReactNode }) {
  if (typeof children !== "string") return <>{children}</>
  const words = children.split(" ")
  return (
    <>
      <span className="sr-only">{children}</span>
      <span className="title-in" aria-hidden="true">
        {words.map((w, i) => (
          <span key={i}>
            <span className="w">
              <span style={{ "--i": i } as React.CSSProperties}>{w}</span>
            </span>
            {i < words.length - 1 ? " " : null}
          </span>
        ))}
      </span>
    </>
  )
}

/** Page title row: display-md title, one plain sentence, actions on the right. */
export function PageHeader({
  title,
  description,
  actions,
  className,
  children,
}: {
  title: React.ReactNode
  description?: React.ReactNode
  actions?: React.ReactNode
  className?: string
  children?: React.ReactNode
}) {
  return (
    <header className={cn("flex flex-wrap items-end justify-between gap-x-6 gap-y-4 pt-4 pb-6 sm:pt-6 sm:pb-8", className)}>
      <div className="flex min-w-0 max-w-[62ch] flex-col gap-2">
        <h1 className="type-display-md text-ink">
          <Title>{title}</Title>
        </h1>
        {description ? <p className="type-body text-muted-ink">{description}</p> : null}
        {children}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  )
}

/** Section title inside a page (h2), with an optional action on the right. */
export function SectionTitle({
  children,
  action,
  id,
  className,
}: {
  children: React.ReactNode
  action?: React.ReactNode
  id?: string
  className?: string
}) {
  return (
    <div className={cn("flex items-center justify-between gap-4", className)}>
      <h2 id={id} className="type-title text-ink">
        {children}
      </h2>
      {action}
    </div>
  )
}
