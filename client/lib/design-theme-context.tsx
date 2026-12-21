'use client'

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
} from 'react'
import { usePathname } from 'next/navigation'
import {
  DEFAULT_THEME,
  THEME_STORAGE_KEY,
  isThemedPath,
  isDesignThemeId,
  type DesignThemeId,
} from '@/lib/design-themes'

interface DesignThemeContextValue {
  theme: DesignThemeId
  setTheme: (theme: DesignThemeId) => void
}

const DesignThemeContext = createContext<DesignThemeContextValue | null>(null)

function readTheme(): DesignThemeId {
  if (typeof window === 'undefined') return DEFAULT_THEME
  try {
    const saved = window.localStorage.getItem(THEME_STORAGE_KEY)
    return isDesignThemeId(saved) ? saved : DEFAULT_THEME
  } catch {
    return DEFAULT_THEME
  }
}

export function DesignThemeProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname()
  const [theme, setChoice] = useState<DesignThemeId>(readTheme)
  const isThemedRoute = isThemedPath(pathname)

  useEffect(() => {
    const root = document.documentElement
    if (isThemedRoute && theme !== DEFAULT_THEME) {
      root.setAttribute('data-theme', theme)
    } else {
      root.removeAttribute('data-theme')
    }
    return () => {
      root.removeAttribute('data-theme')
    }
  }, [isThemedRoute, theme])

  const setTheme = useCallback((next: DesignThemeId) => {
    setChoice(next)
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next)
    } catch {
      // The selection still applies for this session if storage is blocked.
    }
  }, [])

  return (
    <DesignThemeContext.Provider value={{ theme, setTheme }}>
      {children}
    </DesignThemeContext.Provider>
  )
}

export function useDesignTheme() {
  const ctx = useContext(DesignThemeContext)
  if (!ctx) {
    throw new Error('useDesignTheme must be used within a DesignThemeProvider')
  }
  return ctx
}
