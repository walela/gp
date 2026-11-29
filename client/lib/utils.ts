import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

// Averages are whole points unless `decimals` lists the column.
export function formatAverage(value: number, column: string, decimals?: string[]): string {
  return decimals?.includes(column) ? value.toFixed(1) : String(Math.round(value))
}
