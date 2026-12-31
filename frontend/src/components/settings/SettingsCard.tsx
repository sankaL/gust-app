import type { LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'

export function SettingsCard({ icon: Icon, title, children }: { icon: LucideIcon; title: string; children: ReactNode }) {
  return (
    <section className="animate-rise-in space-y-3 rounded-[1.4rem] bg-surface-container p-4 shadow-card ring-1 ring-inset ring-outline/40">
      <div className="flex items-center gap-2.5">
        <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-primary/[0.12] text-primary"><Icon className="h-[1.1rem] w-[1.1rem]" strokeWidth={2.1} /></span>
        <h2 className="font-display text-lg font-bold text-on-surface">{title}</h2>
      </div>
      {children}
    </section>
  )
}

type SelectOption = { value: string; label: string; disabled?: boolean }

export function SelectRow({ label, value, options, disabled, onChange }: { label: string; value: string; options: SelectOption[]; disabled?: boolean; onChange: (value: string) => void }) {
  return (
    <label className="flex min-h-12 items-center justify-between gap-3 rounded-card bg-surface-container-high px-3 text-sm">
      <span>{label}</span>
      <select className="min-w-0 max-w-[60%] bg-transparent text-right text-primary" value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)}>
        {options.map((option) => <option key={option.value} value={option.value} disabled={option.disabled}>{option.label}</option>)}
      </select>
    </label>
  )
}
