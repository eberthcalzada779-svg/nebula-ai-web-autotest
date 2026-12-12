<template>
  <div class="eng-shell">
    <!-- 分组式可折叠左侧严肃工程导航栏 -->
    <aside class="eng-sidebar" :class="{ collapsed: isCollapsed }">
      <div class="sidebar-brand" @click="$router.push('/dashboard')">
        <div class="brand-mark">QA</div>
        <div v-show="!isCollapsed" class="brand-text">
          <div class="brand-name">智测星云</div>
          <div class="brand-ver mono">AUTOTEST v3.4</div>
        </div>
      </div>

      <nav class="sidebar-nav">
        <div v-for="group in navGroups" :key="group.key" class="nav-group">
          <div v-show="!isCollapsed" class="nav-group-label">{{ group.label }}</div>
          <el-tooltip
            v-for="item in group.items"
            :key="item.path"
            :content="item.title"
            placement="right"
            :disabled="!isCollapsed"
          >
            <router-link
              :to="item.path"
              class="nav-item"
              :class="{ active: $route.path === item.path }"
            >
              <el-icon class="nav-icon"><component :is="item.icon" /></el-icon>
              <span v-show="!isCollapsed" class="nav-label">{{ item.title }}</span>
            </router-link>
          </el-tooltip>
        </div>
      </nav>

      <div class="sidebar-footer">
        <div v-show="!isCollapsed" class="engine-status">
          <span class="status-pill pass"><span class="dot"></span>引擎就绪</span>
        </div>
        <button
          class="collapse-btn"
          :title="isCollapsed ? '展开导航栏' : '收起导航栏'"
          @click="toggleCollapse"
        >
          <el-icon><component :is="isCollapsed ? 'Expand' : 'Fold'" /></el-icon>
          <span v-show="!isCollapsed">收起侧栏</span>
        </button>
      </div>
    </aside>

    <!-- 右侧主体区：极简顶部状态条 + 宽屏画布 -->
    <div class="eng-workspace">
      <header class="eng-topbar">
        <div class="topbar-left">
          <div class="breadcrumb">
            <span class="crumb-root">测试工程台</span>
            <span class="crumb-sep">/</span>
            <span class="crumb-curr">{{ $route.meta.title || '工作区' }}</span>
          </div>

          <div class="project-picker">
            <span class="picker-label">项目</span>
            <el-select
              v-model="activeProjectId"
              placeholder="选择被测项目"
              size="small"
              style="width: 240px"
              @change="onProjectChange"
            >
              <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
            </el-select>
          </div>

          <el-button size="small" plain @click="openDemoMall">
            <el-icon style="margin-right: 4px"><Link /></el-icon>
            靶场演示商城
          </el-button>
        </div>

        <div class="topbar-right">
          <!-- 三态主题分段切换器：白色 / 黑色 / 跟随系统设备 -->
          <div class="theme-switcher" role="group" aria-label="界面主题切换">
            <button
              class="theme-btn"
              :class="{ active: themeMode === 'light' }"
              title="白色浅色主题"
              @click="setThemeMode('light')"
            >
              <el-icon><Sunny /></el-icon>
              <span>浅色</span>
            </button>
            <button
              class="theme-btn"
              :class="{ active: themeMode === 'dark' }"
              title="黑色深色主题"
              @click="setThemeMode('dark')"
            >
              <el-icon><Moon /></el-icon>
              <span>深色</span>
            </button>
            <button
              class="theme-btn"
              :class="{ active: themeMode === 'system' }"
              title="自动跟随设备系统主题"
              @click="setThemeMode('system')"
            >
              <el-icon><Monitor /></el-icon>
              <span>系统</span>
            </button>
          </div>

          <div class="user-box">
            <span class="user-avatar mono">{{ (user.username || 'A').slice(0, 1).toUpperCase() }}</span>
            <span class="user-name mono">{{ user.username || 'admin' }}</span>
            <el-button size="small" link @click="logout">退出</el-button>
          </div>
        </div>
      </header>

      <main class="eng-main">
        <router-view :key="projectRefreshKey" :project-id="activeProjectId" />
      </main>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, provide } from 'vue'
import { useRouter } from 'vue-router'
import http, { ACTIVE_PROJECT_KEY, clearAuthSession, getStoredUser } from '../api/http'
import { useTheme } from '../composables/useTheme'

const router = useRouter()
const { themeMode, setThemeMode } = useTheme()
const user = ref(getStoredUser())
const projects = ref([])
const activeProjectId = ref(Number(localStorage.getItem(ACTIVE_PROJECT_KEY) || 0) || null)
const projectRefreshKey = ref(0)
const isCollapsed = ref(localStorage.getItem('autotest_sidebar_collapsed') === '1')

const navGroups = [
  {
    key: 'overview',
    label: '工作台',
    items: [
      { path: '/dashboard', title: '效率总览看板', icon: 'DataAnalysis' },
      { path: '/projects', title: '被测项目与靶场', icon: 'FolderOpened' }
    ]
  },
  {
    key: 'assets',
    label: '测试资产',
    items: [
      { path: '/locators', title: '自定义定位元素库', icon: 'Aim' },
      { path: '/generator', title: '用例分析与脚本生成', icon: 'Cpu' }
    ]
  },
  {
    key: 'execution',
    label: '执行与报告',
    items: [
      { path: '/execution', title: '实时执行监控中心', icon: 'VideoPlay' },
      { path: '/allure-reports', title: 'Allure 报告中心', icon: 'Document' }
    ]
  },
  {
    key: 'ops',
    label: '系统运维',
    items: [
      { path: '/storage-logs', title: '日志与存储清理', icon: 'Files' },
      { path: '/settings', title: '模型与限流设置', icon: 'Setting' }
    ]
  }
]

function toggleCollapse() {
  isCollapsed.value = !isCollapsed.value
  localStorage.setItem('autotest_sidebar_collapsed', isCollapsed.value ? '1' : '0')
}

async function loadProjects() {
  try {
    const res = await http.get('/api/projects')
    projects.value = res.data || []
    if (projects.value.length) {
      const exists = projects.value.some((p) => p.id === activeProjectId.value)
      if (!exists) {
        activeProjectId.value = projects.value[0].id
        localStorage.setItem(ACTIVE_PROJECT_KEY, String(activeProjectId.value))
      }
    }
  } catch {}
}

function onProjectChange(val) {
  localStorage.setItem(ACTIVE_PROJECT_KEY, String(val))
  projectRefreshKey.value += 1
}

function openDemoMall() {
  window.open('/mall/', '_blank')
}

function logout() {
  clearAuthSession()
  router.push('/login')
}

provide('activeProjectId', activeProjectId)
provide('reloadProjects', loadProjects)

onMounted(loadProjects)
</script>

<style scoped>
.eng-shell {
  display: flex;
  height: 100vh;
  width: 100%;
  overflow: hidden;
  background: var(--bg-canvas);
}

.eng-sidebar {
  width: 228px;
  flex-shrink: 0;
  background: var(--bg-surface);
  border-right: 1px solid var(--border-color);
  display: flex;
  flex-direction: column;
  transition: width 0.18s ease;
}

.eng-sidebar.collapsed {
  width: 60px;
}

.sidebar-brand {
  height: 52px;
  padding: 0 14px;
  display: flex;
  align-items: center;
  gap: 10px;
  border-bottom: 1px solid var(--border-color);
  cursor: pointer;
}

.brand-mark {
  width: 30px;
  height: 30px;
  border-radius: 6px;
  background: var(--accent-bg);
  color: var(--accent-fg);
  font-family: var(--font-mono);
  font-weight: 700;
  font-size: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.brand-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.2;
}

.brand-ver {
  font-size: 10.5px;
  color: var(--text-muted);
  margin-top: 2px;
}

.sidebar-nav {
  flex: 1;
  overflow-y: auto;
  padding: 10px 8px;
}

.nav-group {
  margin-bottom: 14px;
}

.nav-group-label {
  padding: 4px 10px 6px;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 34px;
  padding: 0 10px;
  margin-bottom: 2px;
  border-radius: var(--radius-md);
  color: var(--text-secondary);
  text-decoration: none;
  font-size: 13px;
  font-weight: 500;
  transition: background-color 0.12s, color 0.12s;
}

.eng-sidebar.collapsed .nav-item {
  justify-content: center;
  padding: 0;
}

.nav-item:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.nav-item.active {
  background: var(--accent-bg);
  color: var(--accent-fg);
}

.nav-icon {
  font-size: 15px;
  flex-shrink: 0;
}

.sidebar-footer {
  border-top: 1px solid var(--border-color);
  padding: 10px 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.engine-status {
  padding: 0 4px;
}

.collapse-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 32px;
  width: 100%;
  background: transparent;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  color: var(--text-secondary);
  font-size: 12px;
  cursor: pointer;
}

.collapse-btn:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.eng-workspace {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.eng-topbar {
  height: 52px;
  flex-shrink: 0;
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-color);
  padding: 0 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.topbar-left, .topbar-right {
  display: flex;
  align-items: center;
  gap: 14px;
}

.breadcrumb {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}

.crumb-root { color: var(--text-muted); }
.crumb-sep { color: var(--border-strong); }
.crumb-curr { font-weight: 600; color: var(--text-primary); }

.project-picker {
  display: flex;
  align-items: center;
  gap: 6px;
  padding-left: 12px;
  border-left: 1px solid var(--border-color);
}

.picker-label {
  font-size: 12px;
  color: var(--text-muted);
}

/* 三态主题切换器 */
.theme-switcher {
  display: inline-flex;
  background: var(--bg-subtle);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  padding: 2px;
  gap: 2px;
}

.theme-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 9px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.12s;
}

.theme-btn:hover {
  color: var(--text-primary);
}

.theme-btn.active {
  background: var(--bg-surface);
  color: var(--text-primary);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
}

.user-box {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-left: 12px;
  border-left: 1px solid var(--border-color);
}

.user-avatar {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: var(--bg-subtle);
  border: 1px solid var(--border-strong);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 600;
}

.user-name {
  font-size: 12.5px;
  color: var(--text-primary);
}

.eng-main {
  flex: 1;
  overflow-y: auto;
  padding: 20px 24px;
}
</style>
