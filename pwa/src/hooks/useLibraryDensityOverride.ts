'use client'

import { useEffect } from 'react'
import { useStoredState } from '@/hooks/useStoredState'
import {
  GRID_DENSITY_OVERRIDE_KEY,
  loadLibraryDensityOverride,
  type GridDensityPreference,
} from '@/lib/uiPreferences'

export function useLibraryDensityOverride(): GridDensityPreference | null {
  const [override, setOverride] = useStoredState(loadLibraryDensityOverride, null)

  useEffect(() => {
    const refresh = (event?: StorageEvent) => {
      if (event && event.key && event.key !== GRID_DENSITY_OVERRIDE_KEY) return
      setOverride(loadLibraryDensityOverride())
    }
    window.addEventListener('storage', refresh)
    return () => window.removeEventListener('storage', refresh)
  }, [setOverride])

  return override
}
