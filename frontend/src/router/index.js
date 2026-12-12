import { createRouter, createWebHistory } from 'vue-router'
import { getToken } from '../api/http'
import MainLayout from '../layout/MainLayout.vue'

const routes = [
  { path: '/login', name: 'Login', component: () => import('../views/Login.vue') },
  {
    path: '/',
    component: MainLayout,
    redirect: '/dashboard',
    children: [
      { path: 'dashboard', name: 'Dashboard', component: () => import('../views/Dashboard.vue'), meta: { title: '效率总览看板' } },
      { path: 'projects', name: 'Projects', component: () => import('../views/Projects.vue'), meta: { title: '被测项目管理' } },
      { path: 'locators', name: 'Locators', component: () => import('../views/Locators.vue'), meta: { title: '定位元素库中心' } },
      { path: 'generator', name: 'Generator', component: () => import('../views/Generator.vue'), meta: { title: 'AI生成与用例分析' } },
      { path: 'execution', name: 'ExecutionCenter', component: () => import('../views/ExecutionCenter.vue'), meta: { title: '实时执行监控中心' } },
      { path: 'allure-reports', name: 'AllureReports', component: () => import('../views/AllureReports.vue'), meta: { title: 'Allure报告中心' } },
      { path: 'storage-logs', name: 'StorageLogs', component: () => import('../views/StorageLogs.vue'), meta: { title: '日志与存储清理中心' } },
      { path: 'settings', name: 'Settings', component: () => import('../views/Settings.vue'), meta: { title: '模型与系统设置' } }
    ]
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

router.beforeEach((to, from, next) => {
  if (to.path !== '/login' && !getToken()) {
    next('/login')
  } else {
    next()
  }
})

export default router
