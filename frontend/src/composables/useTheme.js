import { ref, computed } from 'vue'

const THEME_STORAGE_KEY = 'autotest_theme_mode'

const themeMode = ref(localStorage.getItem(THEME_STORAGE_KEY) || 'system')
const systemPrefersDark = ref(
  typeof window !== 'undefined' && window.matchMedia
    ? window.matchMedia('(prefers-color-scheme: dark)').matches
    : false
)

let mediaBound = false

export const resolvedTheme = computed(() => {
  if (themeMode.value === 'dark') return 'dark'
  if (themeMode.value === 'light') return 'light'
  return systemPrefersDark.value ? 'dark' : 'light'
})

export const isDarkTheme = computed(() => resolvedTheme.value === 'dark')

function applyThemeToDom() {
  const dark = isDarkTheme.value
  const root = document.documentElement
  root.classList.toggle('dark', dark)
  root.style.colorScheme = dark ? 'dark' : 'light'
}

export function setThemeMode(mode) {
  if (!['light', 'dark', 'system'].includes(mode)) return
  themeMode.value = mode
  localStorage.setItem(THEME_STORAGE_KEY, mode)
  applyThemeToDom()
}

export function initTheme() {
  if (!mediaBound && typeof window !== 'undefined' && window.matchMedia) {
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    systemPrefersDark.value = mq.matches
    const handler = (e) => {
      systemPrefersDark.value = e.matches
      if (themeMode.value === 'system') {
        applyThemeToDom()
      }
    }
    if (mq.addEventListener) {
      mq.addEventListener('change', handler)
    } else if (mq.addListener) {
      mq.addListener(handler)
    }
    mediaBound = true
  }
  applyThemeToDom()
}

export function useTheme() {
  return {
    themeMode,
    resolvedTheme,
    isDarkTheme,
    setThemeMode
  }
}
