export function QualifierBadge({ title = 'Qualified' }: { title?: string }) {
  return (
    <span
      title={title}
      aria-label={title}
      className="inline-flex items-center justify-center rounded-sm bg-green-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-green-700 sm:h-5 sm:rounded-full sm:border sm:border-green-600 sm:bg-green-50 sm:px-2 sm:text-[11px] sm:leading-tight">
      Q
    </span>
  )
}
