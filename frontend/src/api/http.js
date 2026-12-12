import axios from 'axios'
import { ElMessage } from 'element-plus'

export const PLATFORM_TOKEN_KEY = 'autotest_platform_jwt'
export const PLATFORM_USER_KEY = 'autotest_platform_user'
export const ACTIVE_PROJECT_KEY = 'autotest_active_project_id'

export function getToken() {
  return localStorage.getItem(PLATFORM_TOKEN_KEY) || ''
}

export function setAuthSession(token, user) {
  localStorage.setItem(PLATFORM_TOKEN_KEY, token)
  localStorage.setItem(PLATFORM_USER_KEY, JSON.stringify(user || {}))
}

export function clearAuthSession() {
  localStorage.removeItem(PLATFORM_TOKEN_KEY)
  localStorage.removeItem(PLATFORM_USER_KEY)
}

export function getStoredUser() {
  try {
    return JSON.parse(localStorage.getItem(PLATFORM_USER_KEY) || '{}')
  } catch {
    return {}
  }
}

const http = axios.create({
  baseURL: '',
  timeout: 120000
})

http.interceptors.request.use((config) => {
  const token = getToken()
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

http.interceptors.response.use(
  (response) => {
    if (response.config.responseType === 'blob') {
      return response
    }
    const body = response.data
    if (body && typeof body.code === 'number' && body.code !== 0) {
      ElMessage.error(body.message || '业务请求失败')
      return Promise.reject(new Error(body.message || '业务请求失败'))
    }
    return body
  },
  (error) => {
    const status = error?.response?.status
    const msg = error?.response?.data?.message || error.message || '网络请求异常'
    if (status === 401) {
      clearAuthSession()
      if (window.location.hash !== '#/login' && window.location.pathname !== '/login') {
        window.location.href = '/login'
      }
    }
    ElMessage.error(msg)
    return Promise.reject(error)
  }
)

export async function downloadWithAuth(url, fallbackName = 'download.dat', method = 'GET', data = null) {
  const res = await http.request({
    url,
    method,
    data,
    responseType: 'blob'
  })
  const cd = res.headers['content-disposition'] || ''
  let filename = fallbackName
  const match = cd.match(/filename\*=UTF-8''([^;]+)/i)
  if (match && match[1]) {
    filename = decodeURIComponent(match[1])
  }
  const blobUrl = window.URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = blobUrl
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.URL.revokeObjectURL(blobUrl)
}

export default http
